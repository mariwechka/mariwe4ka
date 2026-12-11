"""Offline execution sensitivities. No database or exchange order interface."""
from collections import Counter
from datetime import datetime, timezone
from math import ceil, floor

import numpy as np

from paper_trading.entry import market_gate, plan_entry
from research.experimental_replay import proxy_book
from research.market import FEES, execute, round_down, round_trip_budget_bps
from risk_management.engine import RiskEngine, RiskLimits

SPREAD_BPS = 6
BOOK_SLIP_BPS = 5
ENTROPY_LIMIT = 0.95
MAKER_SCENARIOS = {"maker_through_3bps": (3, 0.00010), "maker_through_8bps": (8, 0.00001)}
TAKER_COST = 2 * FEES["spot"]["taker"] + (SPREAD_BPS + 2 * BOOK_SLIP_BPS) / 10_000


def maker_entry(mid, extreme, volume, instrument, requested, scenario, *, side=1):
    """Trade-through and a small participation cap. OHLCV cannot identify FIFO position."""
    through_bps, participation = MAKER_SCENARIOS[scenario]
    ticks = mid * (1 - side * SPREAD_BPS / 20_000) / instrument.tick
    limit = (floor(ticks) if side > 0 else ceil(ticks)) * instrument.tick
    if limit <= 0 or side * (extreme - limit) > -limit * through_bps / 10_000:
        return None
    qty = round_down(min(requested, volume * participation), instrument.qty_step)
    if qty < instrument.min_qty:
        return None
    return limit, qty, qty * limit * FEES[instrument.market]["maker"]


def eligible(row, limits):
    fee = FEES["spot"]["taker"]
    cost = round_trip_budget_bps(fee, fee, SPREAD_BPS, limits.max_slippage_bps, limits.max_slippage_bps) / 10_000
    if row["expected"] <= cost:
        return "expected return below conservative costs"
    if row["entropy"] > ENTROPY_LIMIT:
        return "uncertainty above limit"
    if row["regime"] == "trend_down":
        return "long disabled in downward regime"
    return None


def simulate(candidates, minute_by_symbol, instruments, scenario="taker"):
    limits = RiskLimits(max_open_positions=1)
    risk = RiskEngine(limits)
    capital = 10.0
    busy_through = 0
    rejects = Counter()
    counts = Counter()
    trades = []
    unfills = []
    equity = [capital]
    for row in sorted(candidates, key=lambda x: (x["decision_ms"], -x["expected"], x["symbol"])):
        if capital >= 100:
            break
        if row["decision_ms"] < busy_through:
            rejects["position or pending order already open"] += 1
            continue
        start, end = row["entry_ms"], row["due_ms"]
        risk.on_equity(capital, datetime.fromtimestamp(start / 1000, timezone.utc))
        if risk.state.breaker:
            rejects["loss or drawdown breaker"] += 1
            continue
        if reason := eligible(row, limits):
            rejects[reason] += 1
            continue
        instrument = instruments[row["symbol"]]
        candles = minute_by_symbol[row["symbol"]]
        segment = candles.loc[start:end - 60_000, ["open", "low", "close", "volume"]]
        if len(segment) != (end - start) // 60_000 or not np.isfinite(segment.to_numpy()).all():
            rejects["historical prices missing"] += 1
            continue
        found = segment.iloc[0]
        mid = float(found.open)
        stop_distance = mid * max(0.005, 2 * row["atr"])
        base_book = proxy_book(mid, start, row["turnover"], SPREAD_BPS, 0)
        ticker = {"turnover": row["turnover"], "range_24h": row["range_24h"], "ask": base_book["asks"][0][0]}
        plan = market_gate(ticker, instrument, capital, capital, limits) or plan_entry(
            risk, capital, capital, instrument.symbol, 1, stop_distance, mid * row["expected"], instrument, base_book, start)
        if not plan.qty:
            rejects[plan.stage + ": " + plan.reason] += 1
            continue
        counts["attempted"] += 1
        if scenario == "taker":
            fill = execute(proxy_book(mid, start, row["turnover"], SPREAD_BPS, BOOK_SLIP_BPS), instrument,
                           1, plan.qty, limits.max_slippage_bps, start)
            if not fill.ok or fill.avg * fill.qty > plan.values["position_cap"] + 1e-9:
                rejects["taker did not fill within cap"] += 1
                continue
            price, qty, entry_fee = fill.avg, fill.qty, fill.fee
        else:
            maker = maker_entry(mid, found.low, found.volume, instrument, plan.qty, scenario)
            if maker is None:
                rejects["post-only limit not filled in first minute"] += 1
                unfills.append(float(found.close / mid - 1))
                busy_through = start + 60_000
                continue
            price, qty, entry_fee = maker
        counts["partial_entries"] += int(qty < plan.qty - 1e-12)
        stop = price - stop_distance
        hit = segment.loc[segment.low <= stop]
        if hit.empty:
            exit_mid, exit_time, exit_reason = float(segment.close.iat[-1]), end, "horizon"
        else:
            # With minute bars, an adverse touch in the limit entry bar is charged in full.
            exit_mid, exit_time, exit_reason = min(float(hit.open.iat[0]), stop), int(hit.index[0]) + 60_000, "stop"
        exit_fill = execute(proxy_book(exit_mid, exit_time, row["turnover"], SPREAD_BPS, BOOK_SLIP_BPS),
                            instrument, -1, qty, limits.max_slippage_bps, exit_time)
        if not exit_fill.ok or exit_fill.partial:
            # With a fixed depth proxy entry fills are tiny; abort instead of silently losing a position.
            raise RuntimeError("offline exit could not close its complete quantity")
        gross = (exit_mid - mid) * qty
        fee = entry_fee + exit_fill.fee
        execution_cost = ((price - mid) + (exit_mid - exit_fill.avg)) * qty
        net = gross - fee - execution_cost
        trades.append({"gross": gross, "net": net, "fee": fee, "execution_cost": execution_cost,
                       "return_on_capital": net / capital, "exit_ms": exit_time, "exit_reason": exit_reason,
                       "selection_move": float(found.close / mid - 1), "symbol": instrument.symbol})
        capital += net
        risk.on_equity(capital, datetime.fromtimestamp(exit_time / 1000, timezone.utc))
        risk.record_order(start / 1000)
        busy_through = exit_time
        equity.append(capital)
    pnls = [t["net"] for t in trades]
    wins = sum(p for p in pnls if p > 0)
    losses = -sum(p for p in pnls if p < 0)
    curve = np.asarray(equity)
    result = {"scenario": scenario, "closed": len(trades), "attempted": counts["attempted"],
              "partial_entries": counts["partial_entries"], "balance": capital, "net": capital - 10,
              "gross": sum(t["gross"] for t in trades), "fees": sum(t["fee"] for t in trades),
              "execution_cost": sum(t["execution_cost"] for t in trades), "pf": wins / losses if losses else None,
              "drawdown": float((1 - curve / np.maximum.accumulate(curve)).max()),
              "rejections": dict(rejects), "breaker": risk.state.breaker_reason,
              "filled_next_minute_move": float(np.mean([t["selection_move"] for t in trades])) if trades else None,
              "unfilled_next_minute_move": float(np.mean(unfills)) if unfills else None}
    return result, trades
