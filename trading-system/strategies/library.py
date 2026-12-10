"""The eight strategy modules. Each is independent and returns a Signal with reasons,
entry, invalidation, exit levels, risk and horizon. None of them sizes positions."""
from __future__ import annotations

from typing import ClassVar

from core.types import Direction as D, Regime as R, Signal
from indicators import patterns
from .base import Strategy, StrategyContext, ready

L, S = D.LONG, D.SHORT


class TrendFollowing(Strategy):
    name = "trend_following"
    description = "EMA 21/50 alignment with ADX trend strength, enters with the trend."
    default_params = {"adx_min": 20.0}
    regime_fit = {R.TREND_UP: 1.0, R.TREND_DOWN: 1.0, R.RANGE: 0.2, R.HIGH_VOLATILITY: 0.4}

    def evaluate(self, ctx: StrategyContext) -> Signal:
        df = ctx.df
        if not ready(df, ["ema21", "ema50", "adx", "atr"]):
            return self.flat(ctx, "not enough data")
        x = df.iloc[-1]
        if x["adx"] < self.params["adx_min"]:
            return self.flat(ctx, f"ADX {x['adx']:.1f} below {self.params['adx_min']}: no trend")
        strength = min(1.0, (x["adx"] - self.params["adx_min"]) / 25 + 0.3)
        if x["close"] > x["ema21"] > x["ema50"] and x["plus_di"] > x["minus_di"]:
            return self.directional(ctx, L, strength, [f"close>EMA21>EMA50, ADX {x['adx']:.1f}, +DI>-DI"],
                                    horizon=20, invalidation=float(x["ema50"]))
        if x["close"] < x["ema21"] < x["ema50"] and x["minus_di"] > x["plus_di"]:
            return self.directional(ctx, S, strength, [f"close<EMA21<EMA50, ADX {x['adx']:.1f}, -DI>+DI"],
                                    horizon=20, invalidation=float(x["ema50"]))
        return self.flat(ctx, "EMAs not aligned")


class MeanReversion(Strategy):
    name = "mean_reversion"
    description = "Fades Bollinger band extremes confirmed by RSI, only when the market ranges."
    default_params = {"rsi_low": 30.0, "rsi_high": 70.0}
    regime_fit = {R.RANGE: 1.0, R.TREND_UP: 0.2, R.TREND_DOWN: 0.2, R.HIGH_VOLATILITY: 0.1}

    def evaluate(self, ctx: StrategyContext) -> Signal:
        df = ctx.df
        if not ready(df, ["bb_pct", "rsi", "bb_mid", "atr"]):
            return self.flat(ctx, "not enough data")
        x = df.iloc[-1]
        if x["bb_pct"] < 0 and x["rsi"] < self.params["rsi_low"]:
            sig = self.directional(ctx, L, min(1.0, (self.params["rsi_low"] - x["rsi"]) / 15 + 0.4),
                                   [f"close below lower band (%B {x['bb_pct']:.2f}), RSI {x['rsi']:.1f}"],
                                   sl_atr=1.5, horizon=8, risk=0.6)
            sig.take_profit = float(x["bb_mid"])
            return sig
        if x["bb_pct"] > 1 and x["rsi"] > self.params["rsi_high"]:
            sig = self.directional(ctx, S, min(1.0, (x["rsi"] - self.params["rsi_high"]) / 15 + 0.4),
                                   [f"close above upper band (%B {x['bb_pct']:.2f}), RSI {x['rsi']:.1f}"],
                                   sl_atr=1.5, horizon=8, risk=0.6)
            sig.take_profit = float(x["bb_mid"])
            return sig
        return self.flat(ctx, "price inside bands")


class BreakoutTrading(Strategy):
    name = "breakout"
    description = "20-bar range breakout with volume confirmation; skips detected false breakouts."
    default_params = {"vol_z_min": 1.0}
    regime_fit = {R.RANGE: 0.7, R.TREND_UP: 0.7, R.TREND_DOWN: 0.7, R.HIGH_VOLATILITY: 0.5}

    def evaluate(self, ctx: StrategyContext) -> Signal:
        df = ctx.df
        if not ready(df, ["hh20", "ll20", "vol_z", "atr"]):
            return self.flat(ctx, "not enough data")
        x = df.iloc[-1]
        fb = patterns.false_breakout(df)
        if fb:
            d = L if fb > 0 else S
            return self.directional(ctx, d, 0.5, ["false breakout of the 20-bar range, reversal expected"],
                                    sl_atr=1.5, horizon=8, risk=0.6)
        b = patterns.breakout(df, self.params["vol_z_min"])
        if b > 0:
            return self.directional(ctx, L, min(1.0, 0.4 + x["vol_z"] / 6),
                                    [f"close {x['close']:.2f} broke 20-bar high {x['hh20']:.2f}, volume z {x['vol_z']:.1f}"],
                                    horizon=12, invalidation=float(x["hh20"]))
        if b < 0:
            return self.directional(ctx, S, min(1.0, 0.4 + x["vol_z"] / 6),
                                    [f"close {x['close']:.2f} broke 20-bar low {x['ll20']:.2f}, volume z {x['vol_z']:.1f}"],
                                    horizon=12, invalidation=float(x["ll20"]))
        return self.flat(ctx, "no breakout")


class MomentumTrading(Strategy):
    name = "momentum"
    description = "MACD histogram expansion plus Stochastic RSI direction."
    default_params: ClassVar[dict] = {}
    regime_fit = {R.TREND_UP: 0.8, R.TREND_DOWN: 0.8, R.RANGE: 0.3, R.HIGH_VOLATILITY: 0.5}

    def evaluate(self, ctx: StrategyContext) -> Signal:
        df = ctx.df
        if len(df) < 3 or not ready(df, ["macd_hist", "stoch_k", "stoch_d", "atr"]):
            return self.flat(ctx, "not enough data")
        x, p = df.iloc[-1], df.iloc[-2]
        rising = x["macd_hist"] > 0 and x["macd_hist"] > p["macd_hist"]
        falling = x["macd_hist"] < 0 and x["macd_hist"] < p["macd_hist"]
        if rising and x["stoch_k"] > x["stoch_d"] and x["stoch_k"] < 85:
            return self.directional(ctx, L, 0.55, ["MACD histogram positive and rising", "StochRSI K>D"], horizon=10)
        if falling and x["stoch_k"] < x["stoch_d"] and x["stoch_k"] > 15:
            return self.directional(ctx, S, 0.55, ["MACD histogram negative and falling", "StochRSI K<D"], horizon=10)
        return self.flat(ctx, "no momentum alignment")


class VolumeBased(Strategy):
    name = "volume"
    description = "OBV trend versus price and VWAP position, with volume spike confirmation."
    default_params: ClassVar[dict] = {}
    regime_fit = {R.TREND_UP: 0.6, R.TREND_DOWN: 0.6, R.RANGE: 0.5, R.HIGH_VOLATILITY: 0.4}

    def evaluate(self, ctx: StrategyContext) -> Signal:
        df = ctx.df
        if len(df) < 25 or not ready(df, ["obv", "vwap", "vol_z", "atr"]):
            return self.flat(ctx, "not enough data")
        x = df.iloc[-1]
        obv_slope = df["obv"].iloc[-1] - df["obv"].iloc[-20]
        reasons = []
        if obv_slope > 0 and x["close"] > x["vwap"]:
            reasons = ["OBV rising over 20 bars", f"close above VWAP {x['vwap']:.2f}"]
            d = L
        elif obv_slope < 0 and x["close"] < x["vwap"]:
            reasons = ["OBV falling over 20 bars", f"close below VWAP {x['vwap']:.2f}"]
            d = S
        else:
            return self.flat(ctx, "volume and price disagree")
        strength = 0.4 + (0.2 if x["vol_z"] > 1 else 0.0)
        if x["vol_z"] > 1:
            reasons.append(f"volume spike z={x['vol_z']:.1f}")
        if patterns.volume_anomaly(df):
            reasons.append("anomalous volume: elevated risk")
        return self.directional(ctx, d, strength, reasons, horizon=10, risk=0.7 if patterns.volume_anomaly(df) else 0.5)


class MultiTimeframe(Strategy):
    name = "multi_timeframe"
    description = "Higher timeframe trend (EMA50) must agree with the decision timeframe direction."
    default_params: ClassVar[dict] = {}
    regime_fit = {R.TREND_UP: 0.9, R.TREND_DOWN: 0.9, R.RANGE: 0.4, R.HIGH_VOLATILITY: 0.5}

    def evaluate(self, ctx: StrategyContext) -> Signal:
        from core.types import TF_SECONDS
        base = TF_SECONDS[ctx.timeframe]
        higher = sorted([tf for tf in ctx.frames if TF_SECONDS[tf] > base], key=TF_SECONDS.get)[:2]
        if not higher or not ready(ctx.df, ["ema21", "atr"]):
            return self.flat(ctx, "no higher timeframe data")
        votes, reasons = [], []
        for tf in higher:
            h = ctx.frames[tf]
            if not ready(h, ["ema50"]):
                continue
            up = h["close"].iloc[-1] > h["ema50"].iloc[-1]
            votes.append(1 if up else -1)
            reasons.append(f"{tf}: close {'above' if up else 'below'} EMA50")
        if not votes:
            return self.flat(ctx, "higher timeframes not ready")
        x = ctx.df.iloc[-1]
        local = 1 if x["close"] > x["ema21"] else -1
        if all(v == local for v in votes):
            reasons.append(f"{ctx.timeframe}: close {'above' if local > 0 else 'below'} EMA21")
            return self.directional(ctx, L if local > 0 else S, 0.5 + 0.1 * len(votes), reasons, horizon=20)
        return self.flat(ctx, "timeframes disagree: " + "; ".join(reasons))


class RegimeDetection(Strategy):
    """Signals only in clear trend regimes; its main job is to label context for the engine."""
    name = "market_regime"
    description = "Classifies the market (trend/range/high volatility) and votes with clear trends."
    default_params: ClassVar[dict] = {}
    regime_fit = {R.TREND_UP: 0.7, R.TREND_DOWN: 0.7, R.RANGE: 0.5, R.HIGH_VOLATILITY: 0.5}

    def evaluate(self, ctx: StrategyContext) -> Signal:
        r = ctx.regime
        if r == R.TREND_UP and ready(ctx.df, ["atr"]):
            return self.directional(ctx, L, 0.4, ["regime: uptrend"], horizon=20)
        if r == R.TREND_DOWN and ready(ctx.df, ["atr"]):
            return self.directional(ctx, S, 0.4, ["regime: downtrend"], horizon=20)
        s = self.flat(ctx, f"regime: {r}")
        s.extra["regime"] = str(r)
        if r == R.HIGH_VOLATILITY:
            s.risk_score = 0.9
        return s


class MLStrategy(Strategy):
    """Experimental. Uses an approved model's calibrated probabilities; never the sole basis
    of a trade (the decision engine requires agreement from rule-based strategies)."""
    name = "ml_experimental"
    description = "Experimental gradient boosting forecast (needs a user-approved model)."
    default_params = {"min_prob": 0.5, "max_uncertainty": 0.9}
    regime_fit = {R.TREND_UP: 0.5, R.TREND_DOWN: 0.5, R.RANGE: 0.5, R.HIGH_VOLATILITY: 0.3}

    def evaluate(self, ctx: StrategyContext) -> Signal:
        f = ctx.forecast
        if not f or not ready(ctx.df, ["atr"]):
            return self.flat(ctx, "no approved model / forecast")
        if f["uncertainty"] > self.params["max_uncertainty"]:
            return self.flat(ctx, f"forecast too uncertain ({f['uncertainty']:.2f})")
        if f["p_up"] >= self.params["min_prob"] and f["p_up"] > f["p_down"]:
            return self.directional(ctx, L, f["p_up"] - f["p_down"], [f"model P(up)={f['p_up']:.2f} P(down)={f['p_down']:.2f}"],
                                    horizon=f["horizon"], risk=0.7)
        if f["p_down"] >= self.params["min_prob"] and f["p_down"] > f["p_up"]:
            return self.directional(ctx, S, f["p_down"] - f["p_up"], [f"model P(down)={f['p_down']:.2f} P(up)={f['p_up']:.2f}"],
                                    horizon=f["horizon"], risk=0.7)
        return self.flat(ctx, f"no edge: P(up)={f['p_up']:.2f} P(down)={f['p_down']:.2f} P(flat)={f['p_flat']:.2f}")


ALL_STRATEGIES: dict[str, type[Strategy]] = {c.name: c for c in (
    TrendFollowing, MeanReversion, BreakoutTrading, MomentumTrading, VolumeBased, MultiTimeframe, RegimeDetection, MLStrategy)}


def build(config: dict[str, dict] | None = None) -> list[Strategy]:
    """config: name -> {"enabled": bool, "params": {...}}. Missing names use defaults (enabled)."""
    config = config or {}
    out = []
    for name, cls in ALL_STRATEGIES.items():
        c = config.get(name, {})
        if c.get("enabled", True):
            out.append(cls(**c.get("params", {})))
    return out
