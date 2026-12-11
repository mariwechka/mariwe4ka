"""Frozen entry gates and OKX OHLCV replay with documented book assumptions."""
from __future__ import annotations

import argparse
import asyncio
import json
import math
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone

from core.types import TF_SECONDS
from market_data.quality import validate_candles
from paper_trading.entry import STAGES, market_gate, plan_entry, transition, trigger_inputs
from paper_trading.experimental_control import UNIVERSE, candidates
from research.data import Downloader, load
from research.market import OKXPublic, execute
from research.strategies import Features, SPECS, run_spec
from risk_management.engine import RiskEngine, RiskLimits

DAY = 86_400_000
CAPITALS = (10, 25, 50, 100)


def tape(item):
    root, cfg, symbol, days, *audit = item
    tf, market = cfg["tf"], cfg["market"]
    signal = load(root, symbol, tf)
    prices = load(root, symbol, tf, market)
    if len(signal) < 300 or len(prices) < 300:
        return []
    end = min(int(prices["ts"].iat[-1]), int(signal["ts"].iat[-1]))
    quotes = prices.set_index("ts")
    roll = quotes.rolling(86_400 // TF_SECONDS[tf])
    metrics = quotes.assign(turnover=roll["quote_volume"].sum().shift(1),
                            high24=roll["high"].max().shift(1), low24=roll["low"].min().shift(1))
    interval = TF_SECONDS[tf] * 1000
    result = []
    for i in range(299, len(signal)):
        ts = int(signal["ts"].iat[i]) + interval
        if not end - days * DAY < ts <= end or ts not in metrics.index:
            continue
        window, bar = signal.iloc[i - 299:i + 1], metrics.loc[ts]
        if validate_candles(window, tf, ts, min_bars=120) or not math.isfinite(bar.turnover):
            result.append((ts, symbol, None))
            continue
        features = Features(window, tf)
        dirs, stop, tp, hold = run_spec(SPECS[cfg["strategy"]], features, cfg["params"])
        row = {
            "current": int(dirs[-1]), "previous": int(dirs[-2]), "stop": float(stop[-1]), "tp": float(tp[-1]),
            "hold_ms": hold * interval, "interval": interval,
            "open": float(bar.open), "high": float(bar.high), "low": float(bar.low), "close": float(bar.close),
            "turnover": float(bar.turnover), "range_24h": (bar.high24 - bar.low24) / bar.open,
        }
        if audit and audit[0] and transition(row["previous"], row["current"]):
            mode = str(features.regime().iat[-1])
            row["audit"] = {"strategy": cfg["strategy"], "timeframe": tf, "market": market, "regime": mode,
                            "atr_fraction": float(features.atr().iat[-1] / features.close.iat[-1]),
                            "trigger": trigger_inputs(features, cfg["strategy"], cfg["params"], mode)}
        result.append((ts, symbol, row))
    return result


def proxy_book(mid, ts, turnover, spread, slip):
    half = mid * spread / 20_000
    size = max(0, turnover * 0.0001 / mid)
    return {"ts": ts, "recv_ms": ts, "bids": [[(mid - half) * (1 - slip / 10_000), size]],
            "asks": [[(mid + half) * (1 + slip / 10_000), size]]}


def exit_trigger(position, row, ts, breaker, just_opened):
    side, target, stop = position["side"], position["target"], position["stop"]
    trailing = side * (stop - position["entry"]) > -position["stop_distance"] + 1e-9
    if not just_opened:
        opening = row["open"]
        if side * (opening - stop) <= 0:
            return opening, "trailing_stop_gap" if trailing else "stop_gap", True
        if target is not None and side * (opening - target) >= 0:
            return opening, "target_gap", True
        if breaker:
            return opening, "risk_halt", True
        if row["current"] != side:
            return opening, "signal_exit", True
        if row["hold_ms"] and ts - position["ts"] >= row["hold_ms"]:
            return opening, "time_exit", True
    if row["low"] <= stop if side > 0 else row["high"] >= stop:
        return stop, "trailing_stop" if trailing else "stop", False
    if target is not None and (row["high"] >= target if side > 0 else row["low"] <= target):
        return target, "target", False
    return None, "", False


def replay(events, instruments, window, capital, limits, spread, slip, *, ledger=None):
    risk = RiskEngine(limits)
    position = None
    cash = peak = float(capital)
    count, rejected = Counter(), Counter()
    closed = []
    fees = slippage = drawdown = 0.0
    busy_through = 0
    end = events[-1][0]
    if events[0][0] > end - window * DAY + 4 * 3_600_000:
        return {"available": False, "coverage_days": (end - events[0][0]) / DAY}
    for ts, symbol, row in events:
        if ts <= end - window * DAY:
            continue
        count["slots"] += 1
        if row is None:
            rejected["candle validation"] += 1
            continue
        count["bars"] += 1
        ins = instruments[symbol]
        direction = transition(row["previous"], row["current"])
        count["raw_directional"] += int(row["current"] != 0)
        count["transitions"] += bool(direction)
        just_opened = False
        if ts < busy_through or (position and position["symbol"] != symbol):
            if direction:
                rejected["position already open"] += 1
            continue
        equity = cash if position is None else cash + position["side"] * (row["open"] - position["entry"]) * position["qty"]
        risk.on_equity(equity, datetime.fromtimestamp(ts / 1000, timezone.utc))
        peak = max(peak, equity)
        drawdown = max(drawdown, (peak - equity) / peak)
        if position is None:
            if not direction:
                continue
            book = proxy_book(row["open"], ts, row["turnover"], spread, 0)
            tick = {"turnover": row["turnover"], "range_24h": row["range_24h"], "ask": book["asks"][0][0]}
            plan = market_gate(tick, ins, cash, cash, limits) or plan_entry(
                risk, cash, cash, symbol, direction, row["stop"], row["tp"], ins, book, ts)
            for stage in STAGES[:STAGES.index(plan.stage)]:
                count["passed_" + stage] += 1
            if not plan.qty:
                rejected[plan.reason] += 1
                continue
            actual = proxy_book(row["open"], ts, row["turnover"], spread, slip)
            fill = execute(actual, ins, direction, plan.qty, limits.max_slippage_bps, ts)
            if (not fill.ok or fill.qty * fill.avg > plan.values["position_cap"] + 1e-9
                    or direction * (fill.avg / plan.values["reference_price"] - 1) * 10_000 > limits.max_slippage_bps):
                rejected["execution: proxy fill outside allowed price or size"] += 1
                continue
            count["passed_execution"] += 1
            target = plan.values["target_distance"]
            position = {"ts": ts, "symbol": symbol, "qty": fill.qty, "entry": fill.avg, "side": direction,
                        "fee": fill.fee, "pre_exit": 0.0, "stop_distance": row["stop"],
                        "stop": fill.avg - direction * row["stop"], "target": fill.avg + direction * target if target else None}
            if ledger is not None:
                top = book["asks"][0][0] if direction > 0 else book["bids"][0][0]
                position["audit"] = {**row.get("audit", {}), "symbol": symbol, "direction": direction, "entry_ms": ts,
                    "entry_reason": "fresh directional transition; " + plan.reason, "entry_mid": row["open"],
                    "entry_price": fill.avg, "qty": fill.qty, "requested_qty": plan.qty, "capital_before": cash,
                    "turnover_24h": row["turnover"], "range_24h": row["range_24h"], "mfe_bound": 0.0,
                    "mae_bound": 0.0, "entry_bar_low": row["low"], "entry_bar_high": row["high"],
                    "entry_min_qty": ins.min_qty, "lot_qty": ins.qty_step, "entry_bar_interval_ms": row["interval"],
                    "stop_distance": row["stop"], "target_distance": target, "exits": [], "gross_mid": 0.0,
                    "fee": fill.fee, "spread_cost": abs(top - row["open"]) * fill.qty,
                    "extra_slippage": abs(fill.avg - top) * fill.qty}
            cash -= fill.fee
            fees += fill.fee
            slippage += abs(fill.avg - row["open"]) * fill.qty
            risk.record_order(ts / 1000)
            just_opened = True
        elif direction:
            rejected["position already open"] += 1
        side = position["side"]
        mid, why, at_open = exit_trigger(position, row, ts, risk.state.breaker, just_opened)
        if ledger is not None:
            audit = position["audit"]
            low, high = (row["open"], row["open"]) if at_open else (row["low"], row["high"])
            origin = audit["entry_mid"]
            audit["mfe_bound"] = max(audit["mfe_bound"], side * ((high if side > 0 else low) / origin - 1))
            audit["mae_bound"] = min(audit["mae_bound"], side * ((low if side > 0 else high) / origin - 1))
        if mid is None:
            if limits.trailing_stop:
                proposal = row["close"] - side * position["stop_distance"]
                if side * (proposal - position["stop"]) > 0:
                    position["stop"] = proposal
            continue
        fill = execute(proxy_book(mid, ts, row["turnover"], spread, slip), ins, -side,
                       position["qty"], limits.max_slippage_bps, ts)
        if not fill.ok:
            continue
        pnl = side * (fill.avg - position["entry"]) * fill.qty - fill.fee
        if ledger is not None:
            audit = position["audit"]
            top = mid * (1 - side * spread / 20_000)
            audit["gross_mid"] += side * (mid - audit["entry_mid"]) * fill.qty
            audit["fee"] += fill.fee
            audit["spread_cost"] += abs(top - mid) * fill.qty
            audit["extra_slippage"] += abs(fill.avg - top) * fill.qty
            audit["exits"].append({"bar_ms": ts, "at_open": at_open, "bar_interval_ms": row["interval"], "reason": why,
                                   "mid": mid, "price": fill.avg, "qty": fill.qty})
        cash += pnl
        fees += fill.fee
        slippage += abs(fill.avg - mid) * fill.qty
        if fill.partial:
            position["qty"] -= fill.qty
            position["pre_exit"] += pnl
        else:
            net = pnl + position["pre_exit"] - position["fee"]
            closed.append(net)
            if ledger is not None:
                notional = audit["entry_mid"] * audit["qty"]
                audit.update(net=net, net_return=net / notional, gross_return=audit["gross_mid"] / notional,
                             exit_reason=why, holding_min_ms=ts - position["ts"],
                             holding_max_ms=ts - position["ts"] + (0 if at_open else row["interval"]))
                ledger.append(audit)
            position = None
            busy_through = ts + row["interval"]
    final_mark = next((row["close"] for _, symbol, row in reversed(events)
                       if position and symbol == position["symbol"] and row), None)
    equity = cash if position is None else cash + position["side"] * (final_mark - position["entry"]) * position["qty"]
    return {"available": True, "start": end - window * DAY, "end": end, "cash": cash, "equity": equity,
            "fees": fees, "spread_and_slip": slippage, "closed": len(closed), "open": int(position is not None),
            "closed_net": sum(closed), "drawdown": drawdown, "risk_breaker": risk.state.breaker_reason,
            "funnel": dict(count), "rejections": rejected.most_common(12)}


async def instrument_snapshot(keys):
    market = OKXPublic()
    try:
        return {key: await market.instrument(*key) for key in keys}
    finally:
        await market.close()


async def refresh(root, jobs):
    downloader = Downloader(root, rate_per_s=7)
    try:
        requests = {}
        for _, cfg, symbol, days in jobs:
            tf = cfg["tf"]
            warmup = math.ceil(300 * TF_SECONDS[tf] / 86400) + 1
            for market in {"spot", cfg["market"]}:
                requests[symbol, tf, market] = days + warmup
        await asyncio.gather(*(downloader.update(symbol, tf, days, market=market)
                               for (symbol, tf, market), days in requests.items()))
    finally:
        await downloader.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--spot-days", type=int, choices=(90, 365), default=365)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--audit", action="store_true", help="only run the 365-day $10 scenario and emit its trade ledger")
    args = parser.parse_args()
    archived, _ = candidates()
    jobs = [([(r["symbol"], 365)], r) for r in archived] + [
        ([(s, args.spot_days) for s in ("BTC/USDT", "ETH/USDT", "SOL/USDT")], UNIVERSE)]
    flattened = [(args.data, cfg, symbol, days, args.audit) for instruments, cfg in jobs for symbol, days in instruments]
    if args.refresh:
        asyncio.run(refresh(args.data, [job[:4] for job in flattened]))
    snapshot = asyncio.run(instrument_snapshot({(symbol, cfg["market"]) for _, cfg, symbol, _, _ in flattened}))
    result = {"source": "OKX confirmed OHLCV; next-bar open; proxy depth; current instrument rules; no historical funding",
              "spread_bps": 6, "extra_slippage_bps": 5, "accounts": {}, "sensitivity": {}}
    limits = RiskLimits(max_open_positions=1)
    result["limits"] = limits.model_dump()
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        tapes = iter(pool.map(tape, flattened))
        for instruments, cfg in jobs:
            events = sorted((event for _ in instruments for event in next(tapes)), key=lambda row: (row[0], row[1]))
            name = str(cfg.get("candidate_id", "Liquid spot"))
            if not events:
                result["accounts"][name] = {"available": False}
                continue
            by_symbol = {symbol: snapshot[symbol, cfg["market"]] for symbol, _ in instruments}
            if args.audit:
                ledger = []
                outcome = replay(events, by_symbol, 365, 10, limits, 6, 5, ledger=ledger)
                result["accounts"][name] = {"symbols": list(by_symbol), "365d_10usd": outcome, "ledger": ledger}
                print(name, len(ledger), outcome.get("closed_net"), flush=True)
                with open(args.output, "w", encoding="utf-8") as f:
                    json.dump(result, f, indent=2, allow_nan=False)
                continue
            result["accounts"][name] = {"symbols": list(by_symbol), **{
                f"{window}d_{capital}usd": replay(events, by_symbol, window, capital, limits, 6, 5)
                for window in (30, 90, 365) for capital in CAPITALS}}
            result["sensitivity"][name] = {f"{window}d": replay(events, by_symbol, window, 10, limits, 6, 0)
                                           for window in (30, 90, 365)}
            print(name, len(events), result["accounts"][name]["30d_10usd"], flush=True)
            with open(args.output, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
