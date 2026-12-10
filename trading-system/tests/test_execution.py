import pytest
from sqlalchemy import select

from core.types import Action, Decision, MarketInfo, OrderStatus
from database.models import OrderRow, PositionRow
from execution_engine.engine import ExecutionEngine, client_id
from risk_management.engine import RiskEngine, RiskVerdict


def make(db, fake, **kw):
    return ExecutionEngine(fake, db, RiskEngine(), "testnet", poll_interval=0.01, fill_timeout=0.2, **kw)


def decision(ts=1):
    return Decision(Action.LONG, "BTC/USDT", 0.8, ["because"], 100.05, 98.0, 106.0, 2.0, "trend", ts=ts)


async def opened(db, fake, eng=None, ts=1):
    eng = eng or make(db, fake)
    info = await fake.market_info("BTC/USDT")
    return eng, await eng.open_position(decision(ts), RiskVerdict(True, 2.0), info, await fake.fetch_snapshot("BTC/USDT"))


async def test_open_creates_position_and_order(db, fake):
    eng, pos = await opened(db, fake)
    assert pos.qty == 2.0 and pos.entry_price == pytest.approx(100.05) and pos.stop_loss == pytest.approx(98.0)
    async with db.session() as s:
        o = (await s.execute(select(OrderRow))).scalar_one()
    assert o.status == "filled" and o.position_id == pos.id


async def test_duplicate_open_refused(db, fake):
    eng, _ = await opened(db, fake)
    with pytest.raises(ValueError):
        await opened(db, fake, eng, ts=2)    # position exists for the symbol
    assert len(fake.sent) == 1


async def test_same_decision_never_sent_twice(db, fake):
    eng = make(db, fake)
    assert client_id("testnet", "BTC/USDT", Action.LONG, 1) == client_id("testnet", "BTC/USDT", Action.LONG, 1)
    await opened(db, fake, eng)
    async with db.session() as s, s.begin():
        for p in (await s.execute(select(PositionRow))).scalars():
            p.status = "closed"
    with pytest.raises(Exception):
        await opened(db, fake, eng)          # same decision ts -> same client id -> refused
    assert len(fake.sent) == 1


async def test_partial_fill_opens_partial_position(db, fake):
    fake.fill_ratio = 0.5
    _, pos = await opened(db, fake)
    assert pos.qty == pytest.approx(1.0)


async def test_rejection_creates_no_position(db, fake):
    fake.reject = True
    _, pos = await opened(db, fake)
    assert pos is None
    async with db.session() as s:
        assert (await s.execute(select(OrderRow))).scalar_one().status == "rejected"
        assert (await s.execute(select(PositionRow))).first() is None


async def test_ambiguous_send_is_looked_up_not_assumed(db, fake):
    fake.ambiguous_send = True
    _, pos = await opened(db, fake)
    assert pos is not None and pos.qty == 2.0     # found on the venue by client id


async def test_permission_rechecked_before_sending(db, fake):
    eng = make(db, fake, permission=lambda: (False, "revoked"))
    with pytest.raises(PermissionError):
        await opened(db, fake, eng)
    assert fake.sent == []


async def test_close_books_pnl_net_of_fees(db, fake):
    eng, pos = await opened(db, fake)
    fake.price = 110.0
    assert await eng.close_position(pos.id, "take_profit")
    async with db.session() as s:
        p = await s.get(PositionRow, pos.id)
    gross = (109.95 - 100.05) * 2
    assert p.status == "closed" and p.pnl == pytest.approx(gross - p.fees, rel=1e-6) and p.fees > 0


async def test_recover_pending_never_sent(db, fake):
    async with db.session() as s, s.begin():
        s.add(OrderRow(client_id="ghost", mode="testnet", symbol="BTC/USDT", side="buy", qty=1, status="pending", purpose="open"))
    eng = make(db, fake)
    notes = await eng.recover()
    async with db.session() as s:
        assert (await s.execute(select(OrderRow))).scalar_one().status == "rejected"
    assert notes and not eng.risk.state.breaker


async def test_recover_filled_without_position_halts(db, fake):
    from core.types import OrderRequest, Side
    await fake.create_order(OrderRequest("BTC/USDT", Side.BUY, 1.0, "crash1"))
    async with db.session() as s, s.begin():
        s.add(OrderRow(client_id="crash1", mode="testnet", symbol="BTC/USDT", side="buy", qty=1, status="unknown", purpose="open"))
    eng = make(db, fake)
    await eng.recover()
    assert len(await eng.open_positions()) == 1
    assert eng.risk.state.breaker            # user must review stops of a recovered position


async def test_reconcile_mismatch_trips_breaker(db, fake):
    eng, _ = await opened(db, fake)
    assert await eng.reconcile(["BTC/USDT"]) == []
    fake.positions["BTC/USDT"] = 0
    assert await eng.reconcile(["BTC/USDT"])
    assert eng.risk.state.breaker
