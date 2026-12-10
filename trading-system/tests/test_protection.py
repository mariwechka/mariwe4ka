"""Exchange-native protective orders, crash recovery of protection, ambiguous sends, migrations."""
import pytest
from sqlalchemy import select

from core.types import OrderResult, OrderStatus
from database.models import PositionRow
from database.session import Database
from exchange_adapters.base import ExchangeUnavailable
from tests.conftest import FakeExchange
from tests.test_execution import make, opened


class ProtectiveFake(FakeExchange):
    supports_protective = True

    def __init__(self):
        super().__init__()
        self.algos: dict[str, OrderResult] = {}
        self.placed: list[tuple] = []
        self.fail_place = False

    async def place_protective(self, symbol, side, qty, stop, take_profit, client_id):
        if self.fail_place:
            raise ExchangeUnavailable("timeout")
        aid = f"algo{len(self.algos)}"
        self.placed.append((side, qty, stop, take_profit))
        self.algos[aid] = OrderResult(client_id, aid, OrderStatus.OPEN)
        return self.algos[aid]

    async def cancel_protective(self, symbol, exchange_id):
        r = self.algos[exchange_id]
        if r.status == OrderStatus.OPEN:
            r.status = OrderStatus.CANCELED

    async def fetch_protective(self, symbol, exchange_id):
        return self.algos.get(exchange_id)

    def trigger(self, aid, price):
        r = self.algos[aid]
        r.status, r.filled, r.avg_price, r.fee = OrderStatus.FILLED, 2.0, price, 0.2


async def pos_row(db, pid):
    async with db.session() as s:
        return await s.get(PositionRow, pid)


async def test_open_places_exchange_oco_with_position_levels(db):
    fx = ProtectiveFake()
    eng, pos = await opened(db, fx)
    assert fx.placed == [("sell", 2.0, pytest.approx(98.0), pytest.approx(106.0))]
    p = await pos_row(db, pos.id)
    assert p.protective_state == "active" and p.protective_id == "algo0"


async def test_exchange_stop_trigger_is_booked_once(db):
    fx = ProtectiveFake()
    eng, pos = await opened(db, fx)
    fx.trigger("algo0", 97.9)
    await eng.sync_protection()
    p = await pos_row(db, pos.id)
    assert p.status == "closed" and "stop-loss" in p.close_reason and p.exit_price == 97.9 and p.pnl < 0
    sent = len(fx.sent)
    assert await eng.close_position(pos.id, "later") is True and len(fx.sent) == sent   # no second exit order


async def test_close_cancels_protection_before_market_exit(db):
    fx = ProtectiveFake()
    eng, pos = await opened(db, fx)
    assert await eng.close_position(pos.id, "signal") is True
    assert fx.algos["algo0"].status == OrderStatus.CANCELED
    assert (await pos_row(db, pos.id)).protective_state == "canceled"


async def test_close_skipped_when_protection_already_triggered(db):
    fx = ProtectiveFake()
    eng, pos = await opened(db, fx)
    fx.trigger("algo0", 106.1)
    sent = len(fx.sent)
    assert await eng.close_position(pos.id, "signal") is True
    p = await pos_row(db, pos.id)
    assert len(fx.sent) == sent and "take-profit" in p.close_reason and p.pnl > 0


async def test_partial_close_resizes_protection(db):
    fx = ProtectiveFake()
    eng, pos = await opened(db, fx)
    fx.fill_ratio = 0.5
    assert await eng.close_position(pos.id, "reduce") is False
    assert fx.placed[-1][1] == pytest.approx(1.0) and (await pos_row(db, pos.id)).protective_state == "active"


async def test_failed_protection_is_retried_and_cancelled_outside_is_restored(db):
    fx = ProtectiveFake()
    fx.fail_place = True
    eng, pos = await opened(db, fx)
    assert (await pos_row(db, pos.id)).protective_state == "failed"
    fx.fail_place = False
    await eng.sync_protection()
    assert (await pos_row(db, pos.id)).protective_state == "active"
    aid = (await pos_row(db, pos.id)).protective_id
    fx.algos[aid].status = OrderStatus.CANCELED          # someone cancelled it on the exchange
    await eng.sync_protection()
    assert (await pos_row(db, pos.id)).protective_id != aid


async def test_protection_survives_restart(db):
    fx = ProtectiveFake()
    _, pos = await opened(db, fx)
    eng2 = make(db, fx)                                  # new process, same DB and exchange
    await eng2.recover()
    fx.trigger("algo0", 97.0)
    await eng2.sync_protection()
    assert (await pos_row(db, pos.id)).status == "closed"


async def test_trailing_moves_exchange_stop_only_on_meaningful_change(db):
    fx = ProtectiveFake()
    eng, pos = await opened(db, fx)
    await eng.update_stop(pos.id, 98.05)                 # 0.05 % move: no API churn
    assert len(fx.placed) == 1
    await eng.update_stop(pos.id, 99.0)
    assert len(fx.placed) == 2 and fx.placed[-1][2] == 99.0 and fx.algos["algo0"].status == OrderStatus.CANCELED


async def test_ambiguous_send_resolved_by_lookup_not_resend(db):
    fx = ProtectiveFake()
    fx.ambiguous_send = True
    _, pos = await opened(db, fx)
    assert pos is not None and len(fx.sent) == 1         # found by client id, never re-sent


async def test_ccxt_create_order_does_not_retry_on_timeout(monkeypatch):
    import ccxt
    from exchange_adapters.ccxt_adapter import CCXTAdapter
    from core.types import OrderRequest, Side
    a = CCXTAdapter("okx", mode="testnet", api_key="k", secret="s", password="p", retries=3)
    calls = []

    async def create_order(*args, **kw):
        calls.append(args)
        raise ccxt.RequestTimeout("timeout")

    async def fetch_order(*args, **kw):
        raise ccxt.OrderNotFound("no")

    monkeypatch.setattr(a.ex, "create_order", create_order)
    monkeypatch.setattr(a.ex, "fetch_order", fetch_order)
    with pytest.raises(ExchangeUnavailable):
        await a.create_order(OrderRequest("BTC/USDT", Side.BUY, 0.001, "atsx"))
    assert len(calls) == 1
    assert a.supports_protective
    await a.close()


async def test_migrations_upgrade_legacy_create_all_database(tmp_path):
    """A database created by the pre-Alembic create_all is stamped and upgraded in place, keeping data."""
    from sqlalchemy import create_engine, inspect, text
    url = f"sqlite:///{tmp_path}/legacy.db"
    eng = create_engine(url)
    with eng.begin() as c:   # the old schema (revision 0001) with a row in it
        from alembic import command
        from alembic.config import Config
        cfg = Config("database/alembic.ini")
        cfg.attributes["connection"] = c
        command.upgrade(cfg, "0001")
        c.execute(text("drop table alembic_version"))
        c.execute(text("insert into kv(key, value, updated_at) values ('x', '1', '2026-01-01')"))
    db = Database(f"sqlite+aiosqlite:///{tmp_path}/legacy.db")
    await db.create_all()
    await db.create_all()                                # idempotent
    await db.close()
    with eng.connect() as c:
        cols = {x["name"] for x in inspect(c).get_columns("positions")}
        assert {"protective_id", "protective_state"} <= cols
        assert "research_experiments" in inspect(c).get_table_names()
        assert c.execute(text("select value from kv where key='x'")).scalar() in (1, "1")
