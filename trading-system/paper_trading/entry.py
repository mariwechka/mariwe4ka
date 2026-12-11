"""Entry gates shared by live Experimental Paper and historical replay."""
import math
from dataclasses import dataclass

from core.types import Action, Decision, MarketInfo, MarketSnapshot
from research.market import round_down

MIN_DAILY_TURNOVER = 2_000_000
ENTRY_WINDOW_MS = 90_000
STAGES = ("transition", "timing", "metadata", "market", "minimum", "book", "economics", "risk", "size", "execution")


def transition(previous: int, current: int) -> int:
    return current if current and current != previous else 0


def trigger_inputs(features, strategy: str, p: dict, regime: str) -> dict:
    """Expose pre-latch predicates and distances without changing the frozen strategy."""
    price = features.close.iat[-1]
    if strategy == "volatility_breakout":
        delta = price - features.df["open"].iat[-1]
        threshold = p["k"] * features.atr().iat[-2]
        raw = 1 if delta > threshold else -1 if delta < -threshold and p["side"] == "both" else 0
        candidates = {"breakout_headroom": (abs(delta) - threshold) / price}
    elif strategy == "trend_following" or strategy == "regime_switching" and regime in ("trend_up", "trend_down"):
        long = p["fast"] * p.get("slow_mult", 4)
        edge = features.ema(p["fast"]).iat[-1] - features.ema(long).iat[-1]
        adx = features.adx().iat[-1] - p.get("adx_min", 0)
        raw = 1 if adx >= 0 and edge > 0 else -1 if adx >= 0 and edge < 0 and p["side"] == "both" else 0
        candidates = {"ema_edge": edge / price, "adx_headroom": adx}
    elif strategy == "regime_switching" and regime in ("range", "low_volatility"):
        mid, width = features.sma(p["n"]).iat[-1], p["k"] * features.std(p["n"]).iat[-1]
        rsi = features.rsi(14).iat[-1]
        buy, sell = (mid - width - price) / price, (price - mid - width) / price
        raw = 1 if buy > 0 and rsi < 35 else -1 if sell > 0 and rsi > 65 and p["side"] == "both" else 0
        candidates = {"buy_band_headroom": buy, "sell_band_headroom": sell, "buy_rsi_headroom": 35 - rsi}
    else:
        raw, candidates = 0, {}
    return {"raw": raw, **{k: float(v) for k, v in candidates.items() if math.isfinite(v)}}


@dataclass
class EntryCheck:
    stage: str
    category: str
    reason: str
    values: dict
    qty: float = 0


def market_gate(ticker, ins, equity, cash, limits):
    if not (ins.min_qty > 0 and ins.qty_step > 0 and math.isfinite(ins.min_qty + ins.qty_step)):
        return EntryCheck("metadata", "data", "invalid instrument order sizes", {})
    if not ins.live or ticker["turnover"] < MIN_DAILY_TURNOVER or ticker["range_24h"] < 0.003:
        return EntryCheck("market", "risk", "market availability, volatility or liquidity requirement",
                          {"turnover": ticker["turnover"], "range_24h": ticker["range_24h"]})
    min_qty = math.ceil(ins.min_qty / ins.qty_step - 1e-9) * ins.qty_step
    minimum = min_qty * ticker["ask"]
    cap = min(cash, equity * limits.max_position_pct)
    if minimum * (1 + ins.taker) > cap:
        return EntryCheck("minimum", "risk", "exchange minimum exceeds the current position cap",
                          {"min_notional": minimum, "position_cap": cap, "minimum_with_fee": minimum * (1 + ins.taker)})
    return None


def capital_check(min_qty: float, price: float, fee: float, spread_bps: float, capital: float, limits, stop_pct=None) -> dict:
    minimum = min_qty * price
    cost_pct = spread_bps / 10_000 + 2 * (fee + limits.max_slippage_bps / 10_000)
    cap = min(capital * limits.max_position_pct, capital * limits.max_total_exposure, capital / (1 + fee))
    cap /= 1 + limits.max_slippage_bps / 10_000
    stop = max(0.001, stop_pct) if stop_pct is not None else 0.001
    risk_cap = capital * limits.max_risk_per_trade / (stop + cost_pct)
    return {"capital": capital, "minimum_notional": minimum, "minimum_qty": min_qty, "fee_open": minimum * fee,
            "fee_close_estimate": minimum * fee, "breakeven_move": cost_pct, "position_cap": cap,
            "risk_position_cap": risk_cap, "headroom": min(cap, risk_cap) - minimum,
            "fits_estimate": limits.max_open_positions > 0 and minimum * (1 + fee) <= capital * limits.max_position_pct
            and minimum <= min(cap, risk_cap), "stop_pct": stop, "stop_floor_assumption": stop_pct is None}


def plan_entry(risk, equity, cash, symbol, direction, stop, tp, ins, book, now_ms):
    bid, ask = book["bids"][0][0], book["asks"][0][0]
    price = ask if direction > 0 else bid
    target = float(tp) if math.isfinite(tp) and tp > 0 else None
    stop_value = float(stop) if math.isfinite(stop) else None
    limits = risk.limits
    cost = ask - bid + 2 * price * (ins.taker + limits.max_slippage_bps / 10_000)
    values = {"reference_price": price, "target_distance": target, "estimated_cost_per_unit": cost,
              "spread_bps": (ask - bid) / ((ask + bid) / 2) * 10_000, "position_cap": equity * limits.max_position_pct,
              "expected_move_per_unit": target or stop_value, "stop_distance": stop_value, "min_qty": ins.min_qty,
              "lot_qty": ins.qty_step}
    if not math.isfinite(stop) or stop <= 0 or price - direction * stop <= 0:
        return EntryCheck("economics", "risk", "invalid protective distance", values)
    values["cost_headroom"] = (target or stop) - cost
    if values["cost_headroom"] <= 0:
        return EntryCheck("economics", "cost", "projected move does not cover spread, fees and slippage", values)
    quote = MarketSnapshot(symbol, book["ts"], bid, ask, (bid + ask) / 2,
                           bid_depth=sum(p * q for p, q in book["bids"] if p >= bid * 0.999),
                           ask_depth=sum(p * q for p, q in book["asks"] if p <= ask * 1.001))
    info = MarketInfo(symbol, ins.min_qty, ins.qty_step, ins.min_qty * price, ins.tick, ins.shorts, ins.taker, 0.0)
    risk.state.last_exchange_ok = book["ts"] / 1000
    decision = Decision(Action.LONG if direction > 0 else Action.SHORT, symbol, 1, ["frozen strategy on closed candle"],
                        entry=price, stop_loss=price - direction * stop)
    verdict = risk.evaluate(decision, equity, cash, [], quote, info, now_ms=now_ms)
    values["risk_caps"] = verdict.checks
    if not verdict.approved:
        return EntryCheck("risk", "risk", "; ".join(verdict.reasons), values)
    worst_price = price * (1 + limits.max_slippage_bps / 10_000)
    qty = round_down(min(verdict.qty, equity * limits.max_risk_per_trade / (stop + cost),
                         equity * limits.max_position_pct / worst_price), ins.qty_step)
    values.update(qty=qty, size_headroom=qty - ins.min_qty)
    if qty < ins.min_qty:
        return EntryCheck("size", "risk", "risk budget including costs is below exchange minimum", values)
    return EntryCheck("execution", "approved", verdict.reasons[0], values, qty)
