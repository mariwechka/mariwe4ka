from core.types import Action, Direction, MarketInfo, MarketSnapshot, Position, Regime, Signal, now_ms
from decision_engine.engine import DataQuality, DecisionConfig, DecisionEngine
from indicators import patterns, ta
from strategies.base import StrategyContext
from strategies.library import ALL_STRATEGIES, build

SPOT = MarketInfo("BTC/USDT", 1e-5, 1e-8, 1.0, 0.1, False, 0.001, 0.001)
PERP = MarketInfo("BTC/USDT", 1e-5, 1e-8, 1.0, 0.1, True, 0.0005, 0.0002)


def test_all_eight_strategies_present():
    assert len(ALL_STRATEGIES) == 8


def test_strategies_return_complete_signals(btc15, btc1h):
    df = ta.compute_all(btc15)
    h = ta.compute_all(btc1h)
    seen = set()
    for end in range(300, len(df), 37):
        part = df.iloc[:end]
        ctx = StrategyContext("BTC/USDT", "15m", {"15m": part, "1h": h[h.index <= part.index[-1]]}, patterns.detect_regime(part))
        for s in build():
            sig = s.evaluate(ctx)
            assert 0 <= sig.strength <= 1 and sig.reasons
            if sig.direction != Direction.FLAT:
                seen.add(s.name)
                assert sig.entry and sig.stop_loss and sig.take_profit and sig.horizon_bars > 0 and sig.invalidation
                if sig.direction == Direction.LONG:
                    assert sig.stop_loss < sig.entry
                else:
                    assert sig.stop_loss > sig.entry
    assert {"trend_following", "breakout", "momentum", "volume"} <= seen


def sig(name, d, strength=0.8, entry=100.0, sl=95.0, tp=110.0):
    return Signal(name, "BTC/USDT", "15m", d, strength, [f"{name} says {d}"], entry, sl, sl, tp, extra={"atr": 2.5, "trail_atr": 2})


SNAP = MarketSnapshot("BTC/USDT", now_ms(), 99.99, 100.01, 100, 1e6, 1e6)
ENG = DecisionEngine()
STRATS = build()


def decide(signals, info=SPOT, quality=DataQuality(True), pos=None, forecast=None, regime=Regime.TREND_UP):
    return ENG.decide("BTC/USDT", signals, STRATS, regime, quality, info, SNAP, pos, forecast)


def test_hold_on_bad_data():
    d = decide([sig("trend_following", Direction.LONG), sig("momentum", Direction.LONG)], quality=DataQuality(False, ["stale"]))
    assert d.action == Action.HOLD and "data quality" in d.reasons[0]


def test_long_with_consensus():
    d = decide([sig("trend_following", Direction.LONG), sig("momentum", Direction.LONG), sig("multi_timeframe", Direction.LONG)])
    assert d.action == Action.LONG and d.stop_loss < d.entry < d.take_profit
    assert d.details["cost_bps"] > 0 and d.reasons


def test_single_strategy_is_not_enough():
    assert decide([sig("trend_following", Direction.LONG, 1.0)]).action == Action.HOLD


def test_no_short_on_spot():
    s = [sig("trend_following", Direction.SHORT, sl=105, tp=90), sig("momentum", Direction.SHORT, sl=105, tp=90),
         sig("multi_timeframe", Direction.SHORT, sl=105, tp=90)]
    assert decide(s, regime=Regime.TREND_DOWN).action == Action.HOLD
    assert decide(s, info=PERP, regime=Regime.TREND_DOWN).action == Action.SHORT


def test_costs_block_tiny_targets():
    s = [sig(n, Direction.LONG, tp=100.1, sl=99.95) for n in ("trend_following", "momentum", "multi_timeframe")]
    d = decide(s)
    assert d.action == Action.HOLD


def test_ml_cannot_trade_alone_but_can_veto():
    ml_only = [sig("ml_experimental", Direction.LONG, 1.0)]
    assert decide(ml_only).action == Action.HOLD
    s = [sig("trend_following", Direction.LONG), sig("momentum", Direction.LONG), sig("multi_timeframe", Direction.LONG)]
    veto = {"p_up": 0.2, "p_down": 0.6, "p_flat": 0.2, "horizon": 8, "uncertainty": 0.5}
    assert decide(s, forecast=veto).action == Action.HOLD


def test_more_agreement_does_not_change_levels():
    """Consensus raises confidence only; no size field exists on the decision."""
    a = decide([sig(n, Direction.LONG) for n in ("trend_following", "momentum")])
    b = decide([sig(n, Direction.LONG) for n in ("trend_following", "momentum", "multi_timeframe", "volume", "breakout")])
    assert a.action == b.action == Action.LONG
    assert a.stop_loss == b.stop_loss and not hasattr(b, "qty")


def test_open_position_no_pyramiding_and_close_on_reversal():
    pos = Position("BTC/USDT", Direction.LONG, 1, 100)
    assert decide([sig(n, Direction.LONG) for n in ("trend_following", "momentum")], pos=pos).action == Action.HOLD
    rev = [sig(n, Direction.SHORT, sl=105, tp=90) for n in ("trend_following", "momentum", "multi_timeframe")]
    assert decide(rev, pos=pos).action == Action.CLOSE
