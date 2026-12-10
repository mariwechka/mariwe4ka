"""Domain types shared by every component. Pure data, no I/O."""
from __future__ import annotations

import time
from dataclasses import dataclass, field, asdict
from enum import StrEnum
from typing import Any


class Mode(StrEnum):
    BACKTEST = "backtest"
    PAPER = "paper"
    TESTNET = "testnet"
    LIVE = "live"


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


class Direction(StrEnum):
    LONG = "long"
    SHORT = "short"
    FLAT = "flat"


class Action(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"
    HOLD = "HOLD"
    CLOSE = "CLOSE"


class Regime(StrEnum):
    TREND_UP = "trend_up"
    TREND_DOWN = "trend_down"
    RANGE = "range"
    HIGH_VOLATILITY = "high_volatility"
    UNKNOWN = "unknown"


class OrderStatus(StrEnum):
    PENDING = "pending"        # written locally, not yet acknowledged by the exchange
    OPEN = "open"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    UNKNOWN = "unknown"        # send result unknown (timeout) -> must be reconciled


TIMEFRAMES: tuple[str, ...] = ("1m", "3m", "5m", "15m", "30m", "1h", "4h", "1d")
TF_SECONDS: dict[str, int] = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400, "1d": 86400,
}


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(slots=True)
class Signal:
    strategy: str
    symbol: str
    timeframe: str
    direction: Direction
    strength: float                     # 0..1
    reasons: list[str]
    entry: float | None = None
    invalidation: float | None = None   # price at which the idea is wrong (signal cancel condition)
    stop_loss: float | None = None
    take_profit: float | None = None
    risk_score: float = 0.5             # 0 (low) .. 1 (high)
    horizon_bars: int = 10
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MarketSnapshot:
    symbol: str
    ts: int                     # ms, exchange time corrected
    bid: float
    ask: float
    last: float
    bid_depth: float = 0.0      # quote currency within depth window
    ask_depth: float = 0.0
    funding_rate: float | None = None
    open_interest: float | None = None

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    @property
    def spread_bps(self) -> float:
        return (self.ask - self.bid) / self.mid * 1e4 if self.mid > 0 else float("inf")

    @property
    def imbalance(self) -> float:
        """-1 (all asks) .. +1 (all bids)."""
        tot = self.bid_depth + self.ask_depth
        return (self.bid_depth - self.ask_depth) / tot if tot > 0 else 0.0

    def age_s(self, now: int | None = None) -> float:
        return ((now or now_ms()) - self.ts) / 1000


@dataclass(slots=True)
class MarketInfo:
    symbol: str
    min_qty: float
    qty_step: float
    min_notional: float
    price_step: float
    supports_short: bool
    taker_fee: float
    maker_fee: float
    contract_size: float = 1.0


@dataclass(slots=True)
class OrderRequest:
    symbol: str
    side: Side
    qty: float
    client_id: str
    type: str = "market"
    price: float | None = None
    reduce_only: bool = False


@dataclass(slots=True)
class OrderResult:
    client_id: str
    exchange_id: str | None
    status: OrderStatus
    filled: float = 0.0
    avg_price: float | None = None
    fee: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Position:
    symbol: str
    direction: Direction
    qty: float
    entry_price: float
    stop_loss: float | None = None
    take_profit: float | None = None
    trail_distance: float | None = None
    opened_at: int = field(default_factory=now_ms)
    fees: float = 0.0
    id: int | None = None
    strategy: str = ""
    reason: str = ""

    def unrealized(self, price: float) -> float:
        sign = 1 if self.direction == Direction.LONG else -1
        return sign * (price - self.entry_price) * self.qty

    def notional(self, price: float) -> float:
        return abs(self.qty * price)


@dataclass(slots=True)
class Decision:
    action: Action
    symbol: str
    confidence: float
    reasons: list[str]
    entry: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    trail_distance: float | None = None
    strategy: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    ts: int = field(default_factory=now_ms)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["action"] = str(self.action)
        return d
