"""Combines strategy signals, regime, data quality, costs and the (optional) ML forecast
into LONG / SHORT / HOLD / CLOSE with a full explanation.

Confidence is reported but never used for position size: several strategies agreeing
does not increase risk (sizing is done only by the risk engine from the stop distance).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median

from core.types import Action, Decision, Direction, MarketInfo, MarketSnapshot, Position, Regime, Signal
from strategies.base import Strategy


@dataclass
class DecisionConfig:
    min_score: float = 0.30           # normalised weighted vote, -1..1
    min_agree: int = 2                # rule-based strategies agreeing on the direction
    close_score: float = 0.30         # opposite consensus that closes an open position
    high_vol_mult: float = 1.5        # stricter threshold in high volatility
    min_reward_risk: float = 1.3
    min_reward_cost: float = 3.0      # expected move must cover round-trip costs N times
    slippage_bps: float = 5.0
    ml_veto_margin: float = 0.10
    ml_weight_cap: float = 0.5
    # trade only research-validated, user-approved strategies (always enforced outside paper mode);
    # False = the legacy 8-strategy vote, allowed in PAPER only, for comparison
    require_validated: bool = True


@dataclass
class DataQuality:
    ok: bool
    issues: list[str] = field(default_factory=list)


class DecisionEngine:
    def __init__(self, cfg: DecisionConfig | None = None) -> None:
        self.cfg = cfg or DecisionConfig()

    def decide(self, symbol: str, signals: list[Signal], strategies: list[Strategy], regime: Regime,
               quality: DataQuality, info: MarketInfo, snapshot: MarketSnapshot | None,
               position: Position | None, forecast: dict | None = None) -> Decision:
        c = self.cfg
        by_name = {s.name: s for s in strategies}
        details: dict = {"regime": str(regime), "signals": [s.to_dict() for s in signals], "quality": quality.issues}

        if not quality.ok:
            return Decision(Action.HOLD, symbol, 0.0, ["data quality check failed: " + "; ".join(quality.issues)], details=details)

        # weighted vote ---------------------------------------------------------
        total_w = 0.0
        score = 0.0
        agree = {Direction.LONG: 0, Direction.SHORT: 0}
        for s in signals:
            strat = by_name.get(s.strategy)
            w = strat.applicability(regime) if strat else 0.3
            if s.strategy == "ml_experimental":
                w = min(w, c.ml_weight_cap)
            total_w += w
            if s.direction == Direction.FLAT:
                continue
            sign = 1 if s.direction == Direction.LONG else -1
            score += sign * w * s.strength
            if s.strategy != "ml_experimental":
                agree[s.direction] += 1
        score = score / total_w if total_w else 0.0
        details.update(score=round(score, 4), agree={str(k): v for k, v in agree.items()})

        # open position: only CLOSE on strong opposite consensus; never add to it ----------
        if position is not None:
            opp = -score if position.direction == Direction.LONG else score
            if opp >= c.close_score and agree[Direction.SHORT if position.direction == Direction.LONG else Direction.LONG] >= c.min_agree:
                return Decision(Action.CLOSE, symbol, round(opp, 3),
                                [f"opposite consensus {opp:.2f} >= {c.close_score} against open {position.direction}"], details=details)
            return Decision(Action.HOLD, symbol, abs(score), [f"position already open ({position.direction}); no pyramiding"], details=details)

        threshold = c.min_score * (c.high_vol_mult if regime == Regime.HIGH_VOLATILITY else 1.0)
        direction = Direction.LONG if score > 0 else Direction.SHORT
        if abs(score) < threshold:
            return Decision(Action.HOLD, symbol, abs(score), [f"weighted score {score:+.2f} below threshold {threshold:.2f}"], details=details)
        if agree[direction] < c.min_agree:
            return Decision(Action.HOLD, symbol, abs(score), [f"only {agree[direction]} rule-based strategies agree (need {c.min_agree})"], details=details)
        if direction == Direction.SHORT and not info.supports_short:
            return Decision(Action.HOLD, symbol, abs(score), ["short signal but instrument does not support shorting"], details=details)

        # ML veto (ML can block, never trigger alone) -------------------------------
        if forecast:
            p_dir, p_opp = (forecast["p_up"], forecast["p_down"]) if direction == Direction.LONG else (forecast["p_down"], forecast["p_up"])
            details["forecast"] = forecast
            if p_opp > p_dir + c.ml_veto_margin:
                return Decision(Action.HOLD, symbol, abs(score), [f"ML forecast opposes ({p_opp:.2f} vs {p_dir:.2f})"], details=details)

        # levels from agreeing signals --------------------------------------------
        agreeing = [s for s in signals if s.direction == direction and s.stop_loss and s.take_profit]
        if not agreeing:
            return Decision(Action.HOLD, symbol, abs(score), ["agreeing signals carry no exit levels"], details=details)
        ref = agreeing[0].entry or 0.0
        entry = (snapshot.ask if direction == Direction.LONG else snapshot.bid) if snapshot else ref
        sl = median(s.stop_loss for s in agreeing)
        tp = median(s.take_profit for s in agreeing)
        # shift levels to the real entry price
        sl, tp = entry + (sl - ref), entry + (tp - ref)
        risk_d, reward_d = abs(entry - sl), abs(tp - entry)
        if risk_d <= 0 or (direction == Direction.LONG and not sl < entry < tp) or (direction == Direction.SHORT and not tp < entry < sl):
            return Decision(Action.HOLD, symbol, abs(score), ["inconsistent stop/target levels"], details=details)

        spread_bps = snapshot.spread_bps if snapshot else 0.0
        cost_bps = 2 * info.taker_fee * 1e4 + spread_bps + 2 * c.slippage_bps
        reward_bps = reward_d / entry * 1e4
        rr = reward_d / risk_d
        details.update(cost_bps=round(cost_bps, 2), reward_bps=round(reward_bps, 2), reward_risk=round(rr, 2))
        if rr < c.min_reward_risk:
            return Decision(Action.HOLD, symbol, abs(score), [f"reward/risk {rr:.2f} < {c.min_reward_risk}"], details=details)
        if reward_bps < c.min_reward_cost * cost_bps:
            return Decision(Action.HOLD, symbol, abs(score),
                            [f"expected move {reward_bps:.1f}bps does not cover costs {cost_bps:.1f}bps x{c.min_reward_cost}"], details=details)

        trail = median(s.extra.get("atr", 0) * s.extra.get("trail_atr", 2) for s in agreeing) or None
        reasons = [f"{s.strategy}: {'; '.join(s.reasons)}" for s in agreeing]
        reasons.insert(0, f"score {score:+.2f}, {agree[direction]} strategies agree, regime {regime}, R/R {rr:.2f}, costs {cost_bps:.1f}bps")
        return Decision(Action.LONG if direction == Direction.LONG else Action.SHORT, symbol, round(abs(score), 3), reasons,
                        entry=entry, stop_loss=sl, take_profit=tp, trail_distance=trail,
                        strategy=",".join(s.strategy for s in agreeing), details=details)
