from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar

import pandas as pd

from core.types import Direction, MarketSnapshot, Regime, Signal


@dataclass
class StrategyContext:
    symbol: str
    timeframe: str                       # decision timeframe
    frames: dict[str, pd.DataFrame]      # tf -> closed candles with indicators (ta.compute_all)
    regime: Regime = Regime.UNKNOWN
    snapshot: MarketSnapshot | None = None
    forecast: dict[str, Any] | None = None   # ML output, may be None

    @property
    def df(self) -> pd.DataFrame:
        return self.frames[self.timeframe]


class Strategy(ABC):
    name: ClassVar[str]
    description: ClassVar[str] = ""
    default_params: ClassVar[dict[str, Any]] = {}
    # how suitable the strategy is per regime, 0..1. Used by the decision engine to weight votes.
    regime_fit: ClassVar[dict[Regime, float]] = {}

    def __init__(self, **params: Any) -> None:
        self.params = {**self.default_params, **params}

    def applicability(self, regime: Regime) -> float:
        return self.regime_fit.get(regime, 0.3)

    @abstractmethod
    def evaluate(self, ctx: StrategyContext) -> Signal: ...

    # helpers ---------------------------------------------------------------
    def flat(self, ctx: StrategyContext, reason: str) -> Signal:
        return Signal(self.name, ctx.symbol, ctx.timeframe, Direction.FLAT, 0.0, [reason])

    def directional(self, ctx: StrategyContext, direction: Direction, strength: float, reasons: list[str],
                    sl_atr: float = 2.0, tp_atr: float = 3.0, horizon: int = 10, risk: float = 0.5,
                    invalidation: float | None = None) -> Signal:
        last = ctx.df.iloc[-1]
        price, a = float(last["close"]), float(last["atr"])
        sign = 1 if direction == Direction.LONG else -1
        sl = price - sign * sl_atr * a
        return Signal(
            strategy=self.name, symbol=ctx.symbol, timeframe=ctx.timeframe, direction=direction,
            strength=max(0.0, min(1.0, strength)), reasons=reasons, entry=price,
            invalidation=invalidation if invalidation is not None else sl,
            stop_loss=sl, take_profit=price + sign * tp_atr * a,
            risk_score=risk, horizon_bars=horizon, extra={"atr": a, "trail_atr": sl_atr},
        )


def ready(df: pd.DataFrame, cols: list[str]) -> bool:
    return len(df) > 0 and all(pd.notna(df[c].iat[-1]) for c in cols)
