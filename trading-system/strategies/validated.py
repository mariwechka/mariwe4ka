"""Bridge from the Strategy Research Engine to live decisions.

Only experiments that PASSED every independent check AND were approved by the user (panel, password)
are loaded. Each one trades only in the market regimes where it showed an edge on both development and
out-of-sample data. No approved strategy for the current regime -> the system does not trade.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from sqlalchemy import select

from core.types import Direction, Regime, Signal
from database.models import ResearchExperiment
from research.strategies import SPECS, Features, run_spec
from strategies.base import Strategy, StrategyContext


class ValidatedStrategy(Strategy):
    name = "validated"

    def __init__(self, exp_id: int, strategy: str, timeframe: str, params: dict, regimes: list[str]) -> None:
        super().__init__(**params)
        self.exp_id, self.strategy, self.timeframe, self.regimes = exp_id, strategy, timeframe, regimes
        self.name = f"validated:{strategy}#{exp_id}"

    def applicability(self, regime: Regime) -> float:
        return 1.0

    def targets(self, df) -> tuple[int, int, float, float]:
        """(previous target, current target, stop distance, target distance) on the last closed bar."""
        F = Features(df[["ts", "open", "high", "low", "close", "volume"]].reset_index(drop=True), self.timeframe)
        sig, stop, tp, _ = run_spec(SPECS[self.strategy], F, self.params)
        return int(sig[-2]), int(sig[-1]), float(stop[-1]), float(tp[-1])

    def evaluate(self, ctx: StrategyContext) -> Signal:
        df = ctx.frames.get(self.timeframe)
        if df is None or len(df) < 300:
            return self.flat(ctx, "not enough history for the validated strategy")
        prev, cur, stop_d, tp_d = self.targets(df)
        if cur == 0 or cur == prev:
            return self.flat(ctx, "no fresh entry signal")
        if not np.isfinite(stop_d) or stop_d <= 0:
            return self.flat(ctx, "no valid stop distance")
        price = float(df["close"].iat[-1])
        d = Direction.LONG if cur > 0 else Direction.SHORT
        # strategies validated without a profit target exit on their own signal; the far target only
        # satisfies the order plumbing (the protective OCO needs one) and is never the planned exit
        tp = tp_d if np.isfinite(tp_d) and tp_d > 0 else 10 * stop_d
        return Signal(self.name, ctx.symbol, self.timeframe, d, 1.0,
                      [f"research experiment #{self.exp_id} ({self.strategy}) entry signal"],
                      entry=price, invalidation=price - cur * stop_d, stop_loss=price - cur * stop_d,
                      take_profit=price + cur * tp, extra={"experiment_id": self.exp_id})


async def load_approved(db, symbol: str, timeframe: str) -> list[ValidatedStrategy]:
    async with db.session() as s:
        rows = (await s.execute(select(ResearchExperiment).where(
            ResearchExperiment.symbol == symbol, ResearchExperiment.timeframe == timeframe,
            ResearchExperiment.status == "passed", ResearchExperiment.approval == "approved"))).scalars().all()
    return [ValidatedStrategy(r.id, r.strategy, r.timeframe, r.params, r.approved_regimes or []) for r in rows
            if r.strategy in SPECS]


def select_for(strategies: list[ValidatedStrategy], state: str) -> tuple[list[ValidatedStrategy], str]:
    chosen = [s for s in strategies if state in s.regimes]
    if not strategies:
        return [], "no research-validated, user-approved strategy for this market"
    if not chosen:
        return [], f"no validated strategy for the current market state '{state}'"
    return chosen, ""


def exit_signal(strategies: list[ValidatedStrategy], position_strategy: str, df) -> Any:
    """Target position of the strategy that opened the position (None if it is not a validated one)."""
    for s in strategies:
        if s.name in position_strategy.split(","):
            return s.targets(df)[1]
    return None
