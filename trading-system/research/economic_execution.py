"""Hourly portfolio scenarios with the shared Experimental Paper entry gates."""
from collections import Counter
from datetime import datetime, timezone

import numpy as np

from paper_trading.entry import market_gate, plan_entry
from research.adaptive_execution import SPREAD_BPS
from research.economic_data import HOUR
from research.experimental_replay import proxy_book
from research.market import execute
from risk_management.engine import RiskEngine, RiskLimits

DAY = 24 * HOUR


def at_utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def simulate(signals, bars, instruments, begin, end, slip_bps):
    limits = RiskLimits(max_open_positions=1)
    risk = RiskEngine(limits)
    cash = peak = 10.0
    occupied = 0
    max_dd = 0.0
    rejections = Counter()
    trades = []
    blocked_until = 0
    days = np.zeros((end - begin) // DAY)

    def mark(value, ts):
        nonlocal peak, max_dd
        peak = max(peak, value)
        max_dd = max(max_dd, 1 - value / peak)
        risk.on_equity(value, at_utc(ts))

    for signal in sorted(signals, key=lambda x: (x["decision_ms"], -x["rank"], x["symbol"])):
        start, due, symbol = signal["entry_ms"], signal["due_ms"], signal["symbol"]
        if signal["decision_ms"] < blocked_until:
            rejections["position already open"] += 1
            continue
        if risk.state.breaker or cash >= 100:
            rejections["loss limit or target reached"] += 1
            continue
        if due > end or due <= start:
            continue
        market = instruments[symbol]
        segment = bars[symbol].loc[start:due - HOUR, ["open", "high", "low", "close"]]
        if len(segment) != (due - start) // HOUR or not np.isfinite(segment.to_numpy()).all():
            rejections["historical prices unavailable"] += 1
            continue
        mid = float(segment.open.iat[0])
        stop_distance = max(.01, 2 * signal["atr"]) * mid
        turnover = signal["turnover"]
        mark(cash, start)
        if risk.state.breaker:
            rejections["loss limit or target reached"] += 1
            continue
        book = proxy_book(mid, start, turnover, SPREAD_BPS, 0)
        ticker = {"turnover": turnover, "range_24h": signal["range_24h"], "ask": book["asks"][0][0]}
        plan = market_gate(ticker, market, cash, cash, limits) or plan_entry(
            risk, cash, cash, symbol, 1, stop_distance, float("nan"), market, book, start,
        )
        if not plan.qty:
            rejections[plan.stage + ": " + plan.reason] += 1
            continue
        opening = execute(proxy_book(mid, start, turnover, SPREAD_BPS, slip_bps), market, 1, plan.qty,
                          limits.max_slippage_bps, start)
        if not opening.ok or opening.qty * opening.avg > plan.values["position_cap"] + 1e-9:
            rejections["entry outside executable limits"] += 1
            continue
        risk.record_order(start / 1000)
        stop = opening.avg - stop_distance
        min_move = max_move = 0.0
        exit_mid, exit_ts, reason = float(segment.close.iat[-1]), due, "horizon"
        for ts, quote_open, quote_high, quote_low, quote_close in segment.itertuples(index=True, name=None):
            entry_cash = cash - opening.fee
            mark(entry_cash + (quote_open - opening.avg) * opening.qty, ts)
            risk_boundary = max(risk.state.day_start_equity * (1 - limits.max_daily_loss),
                                risk.state.week_start_equity * (1 - limits.max_weekly_loss),
                                risk.state.peak_equity * (1 - limits.max_drawdown))
            risk_stop = opening.avg + (risk_boundary - entry_cash) / opening.qty
            boundary = max(stop, risk_stop)
            if risk.state.breaker or quote_open <= boundary:
                exit_mid, exit_ts, reason = quote_open, ts, "gap or risk breaker"
                min_move = min(min_move, quote_open / mid - 1)
                break
            # Intrabar ordering is unknown: the protective exit takes priority over the high.
            min_move = min(min_move, quote_low / mid - 1)
            max_move = max(max_move, quote_high / mid - 1)
            if quote_low <= boundary:
                exit_mid, exit_ts = boundary, ts + HOUR
                reason = "risk breaker" if risk_stop >= stop else "protective stop"
                if reason == "risk breaker":
                    risk.trip("intrabar portfolio loss limit")
                break
            mark(entry_cash + (quote_close - opening.avg) * opening.qty, ts + HOUR - 1)
            if limits.trailing_stop:
                stop = max(stop, quote_close - stop_distance)
        closing = execute(proxy_book(exit_mid, exit_ts, turnover, SPREAD_BPS, slip_bps), market, -1, opening.qty,
                          limits.max_slippage_bps, exit_ts)
        if not closing.ok or closing.partial:
            raise RuntimeError("Historical proxy did not close an already executed position")
        fee = opening.fee + closing.fee
        execution_cost = ((opening.avg - mid) + (exit_mid - closing.avg)) * opening.qty
        gross = (exit_mid - mid) * opening.qty
        net = gross - fee - execution_cost
        cash += net
        mark(cash, exit_ts - 1 if exit_ts == end else exit_ts)
        index = min(len(days) - 1, (exit_ts - begin) // DAY)
        days[index] += net / 10
        occupied += exit_ts - start
        blocked_until = exit_ts
        trades.append({"symbol": symbol, "holding_hours": (exit_ts - start) / HOUR,
                       "possible_mae_bps": min_move * 10_000, "possible_mfe_bps": max_move * 10_000,
                       "reason": reason, "net": net, "gross": gross, "fees": fee, "execution": execution_cost})
    wins = sum(x["net"] for x in trades if x["net"] > 0)
    losses = -sum(x["net"] for x in trades if x["net"] < 0)
    report = {"closed": len(trades), "balance": cash, "net": cash - 10,
              "gross": sum(x["gross"] for x in trades), "fees": sum(x["fees"] for x in trades),
              "spread_and_slippage": sum(x["execution"] for x in trades), "profit_factor": wins / losses if losses else None,
              "drawdown": max_dd, "occupied_fraction": occupied / (end - begin),
              "median_holding_hours": float(np.median([x["holding_hours"] for x in trades])) if trades else None,
              "median_mae_envelope_bps": float(np.median([x["possible_mae_bps"] for x in trades])) if trades else None,
              "median_mfe_envelope_bps": float(np.median([x["possible_mfe_bps"] for x in trades])) if trades else None,
              "rejections": dict(rejections), "exits": dict(Counter(x["reason"] for x in trades)),
              "breaker": risk.state.breaker_reason}
    return report, days
