from datetime import datetime, timedelta, timezone

import pytest

from core.types import Action, Decision, Direction, MarketInfo, MarketSnapshot, Position, now_ms
from risk_management.engine import RiskEngine, RiskLimits, round_step

INFO = MarketInfo("BTC/USDT", 0.001, 0.001, 5.0, 0.1, False, 0.001, 0.001)


def snap(age_s=0, spread=0.02, depth=1e9):
    return MarketSnapshot("BTC/USDT", now_ms() - int(age_s * 1000), 100 - spread / 2, 100 + spread / 2, 100, depth, depth)


def dec(action=Action.LONG, entry=100.0, sl=98.0):
    return Decision(action, "BTC/USDT", 0.9, ["x"], entry, sl, 106.0)


def test_position_sizing_from_stop_distance():
    r = RiskEngine(RiskLimits(max_risk_per_trade=0.01, max_position_pct=1.0, max_total_exposure=1.0))
    v = r.evaluate(dec(), 10_000, 10_000, [], snap(), INFO)
    assert v.approved and v.qty == pytest.approx(50.0)          # 100 risk / 2 stop distance
    assert v.qty * 2 <= 10_000 * 0.01 + 1e-9


def test_caps_bind():
    r = RiskEngine(RiskLimits(max_risk_per_trade=0.01, max_position_pct=0.1))
    v = r.evaluate(dec(), 10_000, 10_000, [], snap(), INFO)
    assert v.qty == pytest.approx(10.0) and v.checks["binding"] == "position"
    v = RiskEngine().evaluate(dec(), 10_000, 300, [], snap(), INFO)
    assert v.checks["binding"] == "balance" and v.qty * 100 <= 300


def test_no_averaging_and_max_positions():
    r = RiskEngine(RiskLimits(max_open_positions=1))
    p = Position("BTC/USDT", Direction.LONG, 1, 100)
    v = r.evaluate(dec(), 10_000, 10_000, [p], snap(), INFO)
    assert not v.approved and any("averaging" in x for x in v.reasons)


def test_rejects_stale_quote_wide_spread_short_on_spot():
    r = RiskEngine()
    assert not r.evaluate(dec(), 1e4, 1e4, [], snap(age_s=120), INFO).approved
    assert not r.evaluate(dec(), 1e4, 1e4, [], snap(spread=1.0), INFO).approved
    assert not r.evaluate(dec(Action.SHORT, sl=102), 1e4, 1e4, [], snap(), INFO).approved


def test_thin_book_rejected():
    v = RiskEngine().evaluate(dec(), 1e4, 1e4, [], snap(depth=1000), INFO)
    assert not v.approved and "depth" in v.reasons[0]


def test_daily_loss_trips_breaker_and_needs_manual_reset():
    r = RiskEngine(RiskLimits(max_daily_loss=0.03))
    t = datetime(2026, 1, 5, 10, tzinfo=timezone.utc)
    r.on_equity(10_000, t)
    r.on_equity(9_600, t + timedelta(hours=1))
    assert r.state.breaker and not r.can_open()[0]
    r.on_equity(11_000, t + timedelta(days=1))          # new day, equity recovered
    assert r.state.breaker, "breaker must not lift itself"
    r.reset()
    assert r.can_open()[0]


def test_drawdown_and_weekly():
    r = RiskEngine(RiskLimits(max_drawdown=0.1, max_weekly_loss=0.5, max_daily_loss=0.5))
    t = datetime(2026, 1, 5, tzinfo=timezone.utc)
    for i, eq in enumerate([10_000, 12_000, 10_700]):
        r.on_equity(eq, t + timedelta(days=i))
    assert r.state.breaker and "drawdown" in r.state.breaker_reason


def test_no_martingale_size_independent_of_losses():
    r = RiskEngine()
    before = r.evaluate(dec(), 10_000, 10_000, [], snap(), INFO).qty
    for _ in range(3):
        r.record_error("loss")  # errors/losses never enlarge size
    r.state.consecutive_errors = 0
    after = r.evaluate(dec(), 10_000, 10_000, [], snap(), INFO).qty
    assert after == before


def test_limits_loosening_requires_confirmation_and_hard_caps():
    r = RiskEngine(RiskLimits(max_risk_per_trade=0.01))
    r.update_limits(RiskLimits(max_risk_per_trade=0.005), confirm_loosen=False)   # tightening is fine
    with pytest.raises(PermissionError):
        r.update_limits(RiskLimits(max_risk_per_trade=0.02), confirm_loosen=False)
    with pytest.raises(ValueError):
        r.update_limits(RiskLimits(max_leverage=3), confirm_loosen=True)            # hard cap 1.0
    assert RiskEngine(RiskLimits(max_leverage=5), hard_max_leverage=1).limits.max_leverage == 1


def test_leverage_off_by_default():
    assert RiskLimits().max_leverage == 1.0


def test_trailing_only_tightens_and_exit_order():
    r = RiskEngine()
    p = Position("X", Direction.LONG, 1, 100, stop_loss=95, take_profit=110, trail_distance=3)
    assert r.update_trailing(p, 105) == 102
    p.stop_loss = 102
    assert r.update_trailing(p, 101) == 102
    assert RiskEngine.exit_reason(p, high=111, low=101) == ("stop_loss", 102)   # both touched: stop first
    s = Position("X", Direction.SHORT, 1, 100, stop_loss=105, take_profit=90, trail_distance=3)
    assert r.update_trailing(s, 95) == 98


def test_anomaly_and_connection_loss_trip():
    r = RiskEngine(RiskLimits(max_orders_per_hour=3))
    for _ in range(4):
        r.record_order()
    assert r.state.breaker
    r2 = RiskEngine(RiskLimits(max_disconnect_s=10))
    r2.state.last_exchange_ok -= 60
    r2.check_connection()
    assert r2.state.breaker and "exchange" in r2.state.breaker_reason


def test_kill_switch_blocks_but_close_allowed():
    r = RiskEngine()
    r.kill("test")
    assert not r.evaluate(dec(), 1e4, 1e4, [], snap(), INFO).approved
    assert r.evaluate(dec(Action.CLOSE), 1e4, 1e4, [], snap(), INFO).approved


def test_round_step():
    assert round_step(1.23456, 0.001) == pytest.approx(1.234)


def test_ten_dollar_account_sizing_respects_exchange_minimums():
    """Small Capital Challenge: $10 equity, OKX BTC-USDT spot limits (min 0.00001 BTC, step 1e-8)."""
    from core.types import Action, Decision, MarketInfo, MarketSnapshot, now_ms
    from risk_management.engine import RiskEngine
    info = MarketInfo("BTC/USDT", 0.00001, 0.00000001, 0.0, 0.1, False, 0.001, 0.0008)
    snap = MarketSnapshot("BTC/USDT", now_ms(), 47_000.0, 47_000.5, 47_000.2, 1e6, 1e6)
    r = RiskEngine()
    d = Decision(Action.LONG, "BTC/USDT", 0.9, ["t"], 47_000.5, 46_060.0, 49_000.0, ts=1)   # 2 % stop
    v = r.evaluate(d, 10.0, 10.0, [], snap, info)
    assert v.approved and v.qty * 47_000.5 <= 10.0
    assert v.qty * (47_000.5 - 46_060.0) <= 10.0 * r.limits.max_risk_per_trade * 1.0001       # never more than the risk budget
    tight = MarketInfo("NEAR/USDT", 1.0, 0.0001, 0.0, 0.001, False, 0.001, 0.0008)         # min 1 NEAR ~ $2.7
    d2 = Decision(Action.LONG, "NEAR/USDT", 0.9, ["t"], 2.7, 2.69, 2.75, ts=2)              # 0.4 % stop -> large size wanted
    v2 = r.evaluate(d2, 10.0, 10.0, [], MarketSnapshot("NEAR/USDT", now_ms(), 2.699, 2.7, 2.6995, 1e6, 1e6), tight)
    assert not v2.approved or v2.qty * 2.7 <= 10.0
