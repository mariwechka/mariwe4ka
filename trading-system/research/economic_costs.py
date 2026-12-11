"""Read-only economic ranking of the current liquid OKX universe."""
from __future__ import annotations

import argparse
import asyncio
import json
import math
from pathlib import Path

from paper_trading.entry import capital_check
from paper_trading.experimental import ExperimentalWorker, fresh
from research.adaptive_execution import BOOK_SLIP_BPS, SPREAD_BPS
from research.economic_data import HOUR, hourly
from research.market import FEES, FEE_SOURCE, OKXPublic, execute, round_down, round_trip_budget_bps
from research.virtual import now_ms
from risk_management.engine import RiskLimits

HORIZONS = (1, 4, 12, 24, 48, 72, 168)


def threshold(limits):
    fee = FEES["spot"]["taker"]
    slip = limits.max_slippage_bps
    return {"fee_open_bps": fee * 10_000, "fee_close_bps": fee * 10_000, "full_spread_bps": SPREAD_BPS,
            "slippage_open_bps": slip, "slippage_close_bps": slip, "extra_uncertainty_bps": 0,
            "extra_protective_bps": 0, "total_bps": round_trip_budget_bps(fee, fee, SPREAD_BPS, slip, slip),
            "exact_break_even_bps": break_even_bps(1 + SPREAD_BPS / 20_000, 1 - SPREAD_BPS / 20_000, fee, fee, slip, slip),
            "base_replay_bps": round_trip_budget_bps(fee, fee, SPREAD_BPS, BOOK_SLIP_BPS, BOOK_SLIP_BPS),
            "uncertainty_gate_entropy": 0.95, "fee_source": FEE_SOURCE}


def break_even_bps(ask, bid, fee_open, fee_close, slip_open_bps=0, slip_close_bps=0):
    return 10_000 * (ask * (1 + fee_open) * (1 + slip_open_bps / 10_000) /
                     (bid * (1 - fee_close) * (1 - slip_close_bps / 10_000)) - 1)


def book_economics(book, instrument, limits):
    if not fresh(book):
        return {"quote_status": "stale or missing book"}
    bid, ask = book["bids"][0][0], book["asks"][0][0]
    spread = (ask - bid) / ((ask + bid) / 2) * 10_000
    min_qty = math.ceil(instrument.min_qty / instrument.qty_step - 1e-9) * instrument.qty_step
    cap = capital_check(min_qty, ask, instrument.taker, spread, 10, limits, stop_pct=.01)
    max_qty = round_down(min(cap["position_cap"], cap["risk_position_cap"]) / ask, instrument.qty_step)
    opening = execute(book, instrument, 1, max_qty, limits.max_slippage_bps, book["recv_ms"])
    closing = execute(book, instrument, -1, opening.qty, limits.max_slippage_bps, book["recv_ms"])
    complete = opening.ok and not opening.partial and closing.ok and not closing.partial
    fee = instrument.taker
    extra = break_even_bps(opening.avg, closing.avg, fee, fee) if complete else None
    return {"quote_status": "complete visible depth" if complete else opening.reason or closing.reason or "partial",
            "ts": book["ts"], "spread_bps": spread, "ask": ask, "bid": bid, "min_order_qty": min_qty,
            "fee_per_side_bps": fee * 10_000, "min_order_usdt": min_qty * ask, "size_cap_usdt": max_qty * ask,
            "size_cap_qty": max_qty, "observed_round_trip_loss_usdt": (opening.avg - closing.avg) * opening.qty
            + opening.fee + closing.fee if complete else None,
            "visible_depth_break_even_bps": extra,
            "conservative_break_even_bps": break_even_bps(ask, bid, fee, fee, limits.max_slippage_bps,
                                                          limits.max_slippage_bps) if complete else None,
            "depth_only_bps": (opening.avg - ask + bid - closing.avg) / ((ask + bid) / 2) * 10_000 if complete else None,
            "maker_fill_probability": None, "maker_adverse_selection": None}


def movements(frame):
    out = {}
    ts = frame.ts
    for h in HORIZONS:
        change = frame.close.pct_change(h, fill_method=None).where(ts.diff(h) == h * HOUR).dropna().abs() * 10_000
        out[str(h)] = {"n": len(change), "mean_abs_bps": float(change.mean()) if len(change) else None,
                       "median_abs_bps": float(change.median()) if len(change) else None}
    return out


async def snapshot():
    market = OKXPublic()
    market.dl.min_gap = .2
    limits = RiskLimits(max_open_positions=1)
    try:
        scanner = ExperimentalWorker(None, market, None, None)
        await scanner.scan(limits)
        end = now_ms() // HOUR * HOUR
        semaphore = asyncio.Semaphore(6)

        async def measure(row):
            symbol = row["symbol"]
            ins = await market.instrument(symbol, "spot")
            try:
                async with semaphore:
                    book = await asyncio.wait_for(market.book(symbol, "spot"), 20)
                    costs = book_economics(book, ins, limits)
                    hist = await asyncio.wait_for(hourly(market.dl, symbol, end - 21 * 24 * HOUR, end), 25)
                move = movements(hist)
            except (TimeoutError, ValueError, RuntimeError, IndexError) as exc:
                return {"symbol": symbol, "quote_status": type(exc).__name__, "ratio_24h": None}
            breakeven = costs.get("conservative_break_even_bps")
            ratio = (move["24"]["median_abs_bps"] / breakeven if breakeven and move["24"]["median_abs_bps"]
                     and costs["spread_bps"] <= limits.max_spread_bps else None)
            return {"symbol": symbol, "turnover_24h": row["turnover"], **costs, "movement": move, "ratio_24h": ratio}

        rows = await asyncio.gather(*(measure(r) for r in scanner.universe))
        return {"threshold": threshold(limits), "discovery": scanner.discovery, "snapshot_ms": now_ms(),
                "ranking": sorted(rows, key=lambda row: (row["ratio_24h"] is None, -(row["ratio_24h"] or 0),
                                                         row.get("conservative_break_even_bps") or float("inf"), row["symbol"]))}
    finally:
        await market.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = asyncio.run(snapshot())
    args.output.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(data["discovery"], flush=True)
