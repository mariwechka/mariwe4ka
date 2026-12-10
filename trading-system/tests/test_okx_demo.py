"""OKX Demo Trading end-to-end check (virtual funds, real exchange API).

NOT run by default. Needs demo keys (OKX -> Trade -> Demo Trading -> API, permission "Trade" only) in .env:
  TESTNET_API_KEY / TESTNET_API_SECRET / TESTNET_API_PASSWORD
then:  RUN_DEMO_TESTS=1 python -m pytest -v tests/test_okx_demo.py
Every order is tiny (exchange minimum) and every test cleans up after itself.
"""
import asyncio

import pytest

from core.config import get_settings
from core.types import Action, Decision, Mode, OrderRequest, OrderStatus, Side
from exchange_adapters.factory import build_adapter
from execution_engine.engine import ExecutionEngine, client_id
from risk_management.engine import RiskEngine, RiskVerdict

pytestmark = pytest.mark.demo
SYM = "BTC/USDT"


@pytest.fixture
async def ex():
    a = build_adapter(get_settings(), Mode.TESTNET)
    yield a
    await a.close()


async def test_key_can_trade_but_not_withdraw(ex):
    p = await ex.check_key_permissions()
    assert p["can_trade"] is True and p["can_withdraw"] is False, p


async def test_balance_and_fee_tier(ex):
    bal = await ex.fetch_balance()
    assert bal.get("USDT", {}).get("free", 0) > 10, "top up the demo account with virtual USDT"
    fee = await ex.ex.privateGetAccountTradeFee({"instType": "SPOT", "instId": "BTC-USDT"})
    print("account fee tier:", fee["data"][0])


async def test_limit_order_lookup_by_client_id_and_cancel(ex):
    info = await ex.market_info(SYM)
    snap = await ex.fetch_snapshot(SYM)
    price = round(snap.bid * 0.8, 1)                         # far below market: will rest, not fill
    qty = max(info.min_qty, 5 / price)
    cid = client_id("demo", "limit", asyncio.get_running_loop().time())
    r = await ex.create_order(OrderRequest(SYM, Side.BUY, qty, cid, type="limit", price=price))
    assert r.status in (OrderStatus.OPEN, OrderStatus.PENDING)
    got = await ex.fetch_order(cid, SYM)
    assert got is not None and got.exchange_id == r.exchange_id
    dup = None
    try:                                                     # the venue must not create a second order for the same id
        dup = await ex.create_order(OrderRequest(SYM, Side.BUY, qty, cid, type="limit", price=price))
    except Exception as e:
        print("duplicate client id refused:", e)
    assert dup is None or dup.exchange_id == r.exchange_id
    c = await ex.cancel_order(cid, SYM, r.exchange_id)
    final = await ex.fetch_order(cid, SYM)
    assert final.status == OrderStatus.CANCELED, (c, final)


async def test_full_cycle_with_exchange_oco_protection(ex, db):
    info = await ex.market_info(SYM)
    snap = await ex.fetch_snapshot(SYM)
    qty = max(info.min_qty, 6 / snap.ask)
    eng = ExecutionEngine(ex, db, RiskEngine(), "testnet", poll_interval=0.5, fill_timeout=15)
    d = Decision(Action.LONG, SYM, 1.0, ["demo check"], snap.ask, snap.ask * 0.97, snap.ask * 1.05, None, "demo",
                 ts=int(asyncio.get_running_loop().time() * 1000))
    pos = await eng.open_position(d, RiskVerdict(True, qty), info, snap)
    assert pos is not None and pos.qty > 0
    from database.models import PositionRow
    async with db.session() as s:
        row = await s.get(PositionRow, pos.id)
    assert row.protective_state == "active", "OCO stop-loss/take-profit was not accepted by OKX"
    prot = await ex.fetch_protective(SYM, row.protective_id)
    assert prot.status == OrderStatus.OPEN
    assert await eng.close_position(pos.id, "demo check done") is True
    prot = await ex.fetch_protective(SYM, row.protective_id)
    assert prot.status == OrderStatus.CANCELED
    issues = await eng.reconcile([SYM])
    print("reconcile issues (base dust from fees is expected on spot):", issues)
