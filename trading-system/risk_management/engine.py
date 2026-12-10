"""Risk Management Engine. Has the last word over every strategy, model and command.

Rules that hold everywhere:
* size comes only from equity * risk_per_trade / stop distance, capped by position,
  exposure, leverage and balance limits. Past losses never increase size (no martingale);
* one position per symbol, no averaging into a position;
* any breach trips the circuit breaker; only an explicit, authenticated user reset clears it;
* limits can be loosened only by an explicit user call (update_limits), never by code paths
  in the trading loop, and never beyond the hard caps from the environment.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from core.types import Action, Decision, Direction, MarketInfo, MarketSnapshot, Position


class RiskLimits(BaseModel):
    max_risk_per_trade: float = Field(0.01, gt=0, le=0.05)
    max_daily_loss: float = Field(0.03, gt=0, le=0.5)
    max_weekly_loss: float = Field(0.07, gt=0, le=0.5)
    max_drawdown: float = Field(0.15, gt=0, le=0.9)
    max_open_positions: int = Field(3, ge=0, le=50)
    max_position_pct: float = Field(0.25, gt=0, le=1.0)
    max_total_exposure: float = Field(0.6, gt=0, le=10.0)
    max_leverage: float = Field(1.0, ge=1.0, le=20.0)
    max_slippage_bps: float = Field(20.0, gt=0, le=500)
    max_spread_bps: float = Field(15.0, gt=0, le=500)
    max_data_age_s: float = Field(30.0, gt=0, le=600)
    max_orders_per_hour: int = Field(30, ge=1, le=1000)
    max_consecutive_errors: int = Field(5, ge=1, le=100)
    max_disconnect_s: float = Field(120.0, gt=0, le=3600)
    trailing_stop: bool = True


# fields where a larger value means more risk (bool trailing_stop: disabling = loosening)
_LOOSER_IF_HIGHER = {k for k in RiskLimits.model_fields if k != "trailing_stop"}


def loosened_fields(old: RiskLimits, new: RiskLimits) -> list[str]:
    out = [k for k in _LOOSER_IF_HIGHER if getattr(new, k) > getattr(old, k)]
    if old.trailing_stop and not new.trailing_stop:
        out.append("trailing_stop")
    return out


@dataclass
class RiskState:
    peak_equity: float = 0.0
    day_key: str = ""
    day_start_equity: float = 0.0
    week_key: str = ""
    week_start_equity: float = 0.0
    breaker: bool = False
    breaker_reason: str = ""
    kill_switch: bool = False
    kill_reason: str = ""
    paused: bool = False
    consecutive_errors: int = 0
    order_times: list[float] = field(default_factory=list)
    last_exchange_ok: float = field(default_factory=time.time)
    events: list[dict] = field(default_factory=list)   # recent warnings, newest last

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "RiskState":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


@dataclass
class RiskVerdict:
    approved: bool
    qty: float = 0.0
    reasons: list[str] = field(default_factory=list)
    checks: dict = field(default_factory=dict)


def round_step(qty: float, step: float) -> float:
    if step <= 0:
        return qty
    return math.floor(qty / step + 1e-9) * step


class RiskEngine:
    def __init__(self, limits: RiskLimits | None = None, state: RiskState | None = None,
                 hard_max_leverage: float = 1.0, hard_max_risk: float = 0.02) -> None:
        self.hard_max_leverage = hard_max_leverage
        self.hard_max_risk = hard_max_risk
        l = limits or RiskLimits()
        # stored limits above the env caps are tightened (never the other way round)
        self.limits = l.model_copy(update={"max_leverage": min(l.max_leverage, hard_max_leverage),
                                           "max_risk_per_trade": min(l.max_risk_per_trade, hard_max_risk)})
        self.state = state or RiskState()

    def _enforce_hard_caps(self, l: RiskLimits) -> RiskLimits:
        if l.max_leverage > self.hard_max_leverage:
            raise ValueError(f"leverage {l.max_leverage} exceeds hard cap {self.hard_max_leverage} (HARD_MAX_LEVERAGE)")
        if l.max_risk_per_trade > self.hard_max_risk:
            raise ValueError(f"risk per trade {l.max_risk_per_trade} exceeds hard cap {self.hard_max_risk}")
        return l

    # --- limits -----------------------------------------------------------------
    def update_limits(self, new: RiskLimits, confirm_loosen: bool) -> list[str]:
        """Explicit user action only. Returns loosened fields. Loosening needs confirm_loosen."""
        new = self._enforce_hard_caps(new)
        loose = loosened_fields(self.limits, new)
        if loose and not confirm_loosen:
            raise PermissionError(f"loosening {loose} requires explicit confirmation")
        self.limits = new
        return loose

    # --- state transitions ------------------------------------------------------
    def _warn(self, kind: str, msg: str) -> None:
        self.state.events = (self.state.events + [{"ts": time.time(), "kind": kind, "msg": msg}])[-50:]

    def trip(self, reason: str) -> None:
        if not self.state.breaker:
            self.state.breaker = True
            self.state.breaker_reason = reason
            self._warn("circuit_breaker", reason)

    def kill(self, reason: str) -> None:
        self.state.kill_switch = True
        self.state.kill_reason = reason
        self._warn("kill_switch", reason)

    def reset(self) -> None:
        """Manual, authenticated reset of breaker and kill switch (web panel only)."""
        self.state.breaker = False
        self.state.breaker_reason = ""
        self.state.kill_switch = False
        self.state.kill_reason = ""
        self.state.consecutive_errors = 0
        self.state.last_exchange_ok = time.time()
        self._warn("reset", "risk halts reset by user")

    def on_equity(self, equity: float, now: datetime | None = None) -> None:
        now = now or datetime.now(timezone.utc)
        s, l = self.state, self.limits
        day, week = now.strftime("%Y-%m-%d"), now.strftime("%G-W%V")
        if s.day_key != day:
            s.day_key, s.day_start_equity = day, equity
        if s.week_key != week:
            s.week_key, s.week_start_equity = week, equity
        s.peak_equity = max(s.peak_equity, equity)
        if s.day_start_equity > 0 and equity <= s.day_start_equity * (1 - l.max_daily_loss):
            self.trip(f"daily loss limit {l.max_daily_loss:.1%} reached")
        if s.week_start_equity > 0 and equity <= s.week_start_equity * (1 - l.max_weekly_loss):
            self.trip(f"weekly loss limit {l.max_weekly_loss:.1%} reached")
        if s.peak_equity > 0 and equity <= s.peak_equity * (1 - l.max_drawdown):
            self.trip(f"max drawdown {l.max_drawdown:.1%} reached")

    def drawdown(self, equity: float) -> float:
        return 1 - equity / self.state.peak_equity if self.state.peak_equity > 0 else 0.0

    def record_error(self, what: str) -> None:
        self.state.consecutive_errors += 1
        if self.state.consecutive_errors >= self.limits.max_consecutive_errors:
            self.trip(f"{self.state.consecutive_errors} consecutive errors (last: {what})")

    def record_exchange_ok(self) -> None:
        self.state.consecutive_errors = 0
        self.state.last_exchange_ok = time.time()

    def check_connection(self, now: float | None = None) -> None:
        gap = (now or time.time()) - self.state.last_exchange_ok
        if gap > self.limits.max_disconnect_s:
            self.trip(f"no successful exchange contact for {gap:.0f}s")

    def record_order(self, now: float | None = None) -> None:
        now = now or time.time()
        self.state.order_times = [t for t in self.state.order_times if now - t < 3600] + [now]
        if len(self.state.order_times) > self.limits.max_orders_per_hour:
            self.trip(f"anomaly: {len(self.state.order_times)} orders in the last hour")

    def can_open(self) -> tuple[bool, list[str]]:
        s = self.state
        r = []
        if s.kill_switch:
            r.append(f"kill switch: {s.kill_reason}")
        if s.breaker:
            r.append(f"circuit breaker: {s.breaker_reason}")
        if s.paused:
            r.append("trading paused by user")
        return not r, r

    # --- pre-trade check and sizing ----------------------------------------------
    def evaluate(self, d: Decision, equity: float, available: float, positions: list[Position],
                 snapshot: MarketSnapshot | None, info: MarketInfo, now_ms: int | None = None) -> RiskVerdict:
        l = self.limits
        if d.action == Action.CLOSE:
            return RiskVerdict(True, reasons=["closing always allowed"])
        if d.action not in (Action.LONG, Action.SHORT):
            return RiskVerdict(False, reasons=["not an entry"])
        ok, why = self.can_open()
        if not ok:
            return RiskVerdict(False, reasons=why)
        reasons: list[str] = []
        if any(p.symbol == d.symbol for p in positions):
            reasons.append("position already open for symbol (no averaging)")
        if len(positions) >= l.max_open_positions:
            reasons.append(f"max open positions {l.max_open_positions} reached")
        if d.action == Action.SHORT and not info.supports_short:
            reasons.append("instrument does not support shorts")
        if snapshot is None:
            reasons.append("no live quote")
        else:
            if snapshot.age_s(now_ms) > l.max_data_age_s:
                reasons.append(f"quote is {snapshot.age_s(now_ms):.0f}s old")
            if snapshot.spread_bps > l.max_spread_bps:
                reasons.append(f"spread {snapshot.spread_bps:.1f}bps > {l.max_spread_bps}")
        if not d.entry or not d.stop_loss or d.entry <= 0:
            reasons.append("decision has no entry/stop")
        if reasons:
            return RiskVerdict(False, reasons=reasons)

        price = d.entry
        stop_dist = abs(price - d.stop_loss)
        if stop_dist / price < 0.001:
            return RiskVerdict(False, reasons=["stop too close (<0.1%)"])
        exposure = sum(p.notional(p.entry_price) for p in positions)
        caps = {
            "risk": equity * l.max_risk_per_trade / stop_dist,
            "position": equity * l.max_position_pct * l.max_leverage / price,
            "exposure": max(0.0, equity * l.max_total_exposure * l.max_leverage - exposure) / price,
            "balance": max(0.0, available) / (price * (1 + info.taker_fee)) * l.max_leverage,
        }
        qty = round_step(min(caps.values()) / info.contract_size, info.qty_step) * info.contract_size
        checks = {k: round(v, 8) for k, v in caps.items()} | {"qty": qty, "binding": min(caps, key=caps.get)}
        if qty <= 0 or qty < info.min_qty:
            return RiskVerdict(False, reasons=[f"size {qty} below exchange minimum {info.min_qty}"], checks=checks)
        if qty * price < info.min_notional:
            return RiskVerdict(False, reasons=[f"notional {qty * price:.2f} below minimum {info.min_notional}"], checks=checks)
        if snapshot is not None:
            depth = snapshot.ask_depth if d.action == Action.LONG else snapshot.bid_depth
            if depth and qty * price > depth * 0.2:
                return RiskVerdict(False, reasons=[f"order {qty * price:.0f} > 20% of visible depth {depth:.0f} (slippage risk)"], checks=checks)
        risk_amt = qty * stop_dist
        return RiskVerdict(True, qty=qty, reasons=[f"risk {risk_amt:.2f} ({risk_amt / equity:.2%} of equity), bound by {checks['binding']}"], checks=checks)

    def check_slippage(self, expected: float, filled: float) -> float:
        bps = abs(filled - expected) / expected * 1e4 if expected else 0.0
        if bps > self.limits.max_slippage_bps:
            self._warn("slippage", f"slippage {bps:.1f}bps > {self.limits.max_slippage_bps}")
            self.record_error(f"slippage {bps:.1f}bps")
        return bps

    # --- protective exits ----------------------------------------------------------
    def update_trailing(self, p: Position, price: float) -> float | None:
        """Trailing stop only ever moves in the protective direction."""
        if not self.limits.trailing_stop or not p.trail_distance or p.stop_loss is None:
            return p.stop_loss
        if p.direction == Direction.LONG:
            return max(p.stop_loss, price - p.trail_distance)
        return min(p.stop_loss, price + p.trail_distance)

    @staticmethod
    def exit_reason(p: Position, high: float, low: float) -> tuple[str, float] | None:
        """Stop first if both touched in the same bar (conservative)."""
        if p.direction == Direction.LONG:
            if p.stop_loss is not None and low <= p.stop_loss:
                return "stop_loss", p.stop_loss
            if p.take_profit is not None and high >= p.take_profit:
                return "take_profit", p.take_profit
        else:
            if p.stop_loss is not None and high >= p.stop_loss:
                return "stop_loss", p.stop_loss
            if p.take_profit is not None and low <= p.take_profit:
                return "take_profit", p.take_profit
        return None
