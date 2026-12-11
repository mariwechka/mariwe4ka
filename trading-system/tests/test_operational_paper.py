"""Deterministic operations checks. This database and order book are fixtures."""
import asyncio
import json
import time
from datetime import datetime, timezone

import pytest
import httpx
from sqlalchemy import func, select

from core.events import EventBus
from core.config import Settings
from core.types import Mode
from database.models import ExperimentalAssessment, VirtualAccount, VirtualTrade
from paper_trading import activity, experimental_control, incidents
from paper_trading.experimental import ExperimentalWorker
from exchange_adapters.base import ExchangeError
from exchange_adapters.factory import build_adapter
from research.market import Instrument
from research.virtual import close_position, now_ms, open_position
from risk_management.engine import RiskLimits, RiskState
from tests.test_api_bot import settings
from tests.test_experimental_paper import ReplayMarket, market_book
from telegram_bot.bot import TelegramBot


async def test_demo_credentials_are_separate_from_paper_and_live():
    cfg = Settings(_env_file=None, exchange_id="okx", testnet_api_key="demo-fixture",
                   testnet_api_secret="demo-secret", testnet_api_password="demo-pass",
                   exchange_api_key="unused-live-fixture", live_trading_allowed=False)
    demo, paper = build_adapter(cfg, Mode.TESTNET), build_adapter(cfg, Mode.PAPER)
    try:
        assert demo.ex.headers["x-simulated-trading"] == "1" and demo.ex.apiKey == "demo-fixture"
        assert not paper.data.ex.apiKey
        assert "x-simulated-trading" not in paper.data.ex.headers
        with pytest.raises(ExchangeError, match="LIVE_TRADING_ALLOWED"):
            build_adapter(cfg, Mode.LIVE)
    finally:
        await demo.close()
        await paper.close()


async def test_full_spot_catalog_not_limited_to_six(db):
    class Catalog:
        async def spot_usdt(self):
            return {f"COIN{i}/USDT": Instrument(f"COIN{i}/USDT", "spot", f"COIN{i}-USDT",
                    0.03 if i == 24 else 0.001, 0.001, 1, 0.01, True, False) for i in range(25)}

        async def tickers(self, market):
            return ([] if market == "swap" else [
                {"instId": f"COIN{i}-USDT", "bidPx": "99.99", "askPx": "100", "last": "100",
                 "high24h": "105", "low24h": "97", "volCcy24h": str(3_000_000 + i), "ts": str(now_ms())}
                for i in range(25)])

    worker = ExperimentalWorker(db, Catalog(), EventBus(), settings())
    await worker.scan(RiskLimits())
    assert len(worker.universe) == 24 and worker.universe[0]["symbol"] == "COIN23/USDT"
    assert worker.discovery == {"seen": 25, "eligible": 24, "excluded": {"minimum order above position cap": 1},
                                "scanned_ms": worker.last_scan}


async def test_forward_scoring_dedup_and_daily_history(db):
    run = await experimental_control.start_run(db, settings())
    aid = run["account_ids"][0]
    start = now_ms() - activity.DAY_MS - 3_600_000
    async with db.session() as session, session.begin():
        for account in (await session.scalars(select(VirtualAccount))).all():
            account.started_at = datetime.fromtimestamp(start / 1000, timezone.utc)
    horizon = 60_000
    first = now_ms() - 60 * horizon
    for index in range(30):
        ts = first + index * horizon
        signal = {"category": "cost", "reason": "cost exceeds expected move"}
        await activity.record(db, aid, "ETH/USDT", ts, 1, signal, {}, due_ms=ts + horizon, reference=100)
        await activity.record(db, aid, "ETH/USDT", ts, 1, signal, {}, due_ms=ts + horizon, reference=100)
    prices = {first + (i + 1) * horizon: 101 if i < 20 else 99 for i in range(30)}
    p = await activity.settle_and_estimate(db, aid, "ETH/USDT", prices, first + 30 * horizon, 1)
    assert p["sample"] == 30 and p["probability"] == pytest.approx(21 / 32)
    assert p["expected_move_pct"] == pytest.approx(0.1 / 30)
    async with db.session() as session:
        assert await session.scalar(select(func.count()).select_from(ExperimentalAssessment)) == 30
    await activity.build_daily_reports(db, run["run"], start + 7 * activity.DAY_MS)
    await activity.build_daily_reports(db, run["run"], start + 7 * activity.DAY_MS)
    reports = await db.kv_prefix(activity.report_prefix(run["run"]))
    assert len(reports) == 7 and reports["07"]["milestone"]
    assert len(reports["01"]["accounts"]) == 5
    assert (await activity.activity(db, run["run"]))["rejected"] == 30
    sent = []

    async def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        bot = TelegramBot(settings(), db, EventBus(), client)
        await bot.send_daily_report()
        await bot.send_daily_report()
        assert len(sent) == 1 and "day 7 milestone" in sent[0]["text"] and "virtual" in sent[0]["text"]
        assert await bot.handle(41, 41, "/experiment_emergency") is None
        assert "still active" in await bot.handle(42, 42, "/experiment_start")
        assert "emergency queued" in await bot.handle(42, 42, "/experiment_emergency")


async def test_position_isolation_partial_execution_gap_and_halts(db):
    cfg = settings()
    result = await experimental_control.start_run(db, cfg)
    one, two = result["account_ids"][:2]

    class SpotMarket(ReplayMarket):
        def __init__(self):
            super().__init__()
            self.mid, self.depth = 100, 0.015

        async def instrument(self, symbol, market):
            return Instrument(symbol, market, "ETH-USDT", 0.001, 0.001, 1, 0.01, True, False)

        async def book(self, symbol, market):
            book = market_book(self.mid)
            book["asks"][0][1] = book["bids"][0][1] = self.depth
            return book

    market = SpotMarket()

    async def get(account_id):
        async with db.session() as session:
            return await session.get(VirtualAccount, account_id)

    async def buy(account, reference=None):
        return await open_position(db, market, account, symbol=market.symbol, market="spot", direction=1, qty=0.02,
                                   stop_d=1, tp_d=2, reason="replay", max_slip_bps=15, decided_ms=now_ms(),
                                   reference_price=reference, max_notional=2.5)

    a, b = await get(one), await get(two)
    assert not (await buy(a, 98))[0]                  # quote moved before the fill
    market.depth = 0.0005
    assert not (await buy(a))[0]                     # below minimum inside limit
    market.depth = 0.015
    assert (await buy(a))[0] and (await buy(b))[0]
    assert a.position["qty"] == b.position["qty"] == pytest.approx(0.015)
    assert not (await buy(await get(one)))[0]         # duplicate event, one position per account
    a, b = await get(one), await get(two)             # restart from persisted state
    market.mid, market.depth = 98, 0.005
    assert not await close_position(db, market, a, "partial")
    assert a.position["qty"] == pytest.approx(0.01) and b.position["qty"] == pytest.approx(0.015)
    worker = ExperimentalWorker(db, market, EventBus(), cfg)
    risk = RiskState.from_dict(a.state["risk"])
    risk.day_start_equity = 20
    risk.peak_equity = 20
    a.state = {**a.state, "risk": risk.to_dict()}
    market.depth = 1
    await worker.step(a, RiskLimits(), {"action": "pause"})
    assert a.status == "stopped" and not a.position   # gap hits stop and equity trips drawdown
    assert (await get(two)).position["qty"] == pytest.approx(0.015)
    await experimental_control.request_control(db, result["run"], "emergency")
    await worker.step(b, RiskLimits(), await db.kv_get(experimental_control.command_key(result["run"])))
    assert b.status == "stopped" and not b.position
    async with db.session() as session:
        tr = await session.scalar(select(VirtualTrade).where(VirtualTrade.account_id == one))
    qty, buy_price, sell_price = 0.015, 100.01, 97.99
    fees = qty * (buy_price + sell_price) * 0.001
    assert tr.fees == pytest.approx(fees)
    assert tr.pnl == pytest.approx(qty * (sell_price - buy_price) - fees)
    assert a.cash == pytest.approx(10 + tr.pnl)


async def test_websocket_disconnect_reconnect_and_duplicate_book(db):
    class Socket(ReplayMarket):
        def __init__(self):
            super().__init__()
            self.connections = 0
            self.reconnected = asyncio.Event()

        async def watch_books(self, symbol, market):
            self.connections += 1
            if self.connections == 1:
                yield market_book(101)
                raise ConnectionError("replay disconnect")
            packet = market_book(102)
            yield packet
            yield {**market_book(99), "ts": packet["ts"]}
            self.reconnected.set()
            await asyncio.Event().wait()

    socket = Socket()
    worker = ExperimentalWorker(db, socket, EventBus(), settings())
    key = (socket.symbol, "swap")
    task = asyncio.create_task(worker._watch(key))
    try:
        await asyncio.sleep(0.05)
        assert key not in worker.quotes
        await asyncio.wait_for(socket.reconnected.wait(), 3)
        assert worker.quotes[key]["asks"][0][0] == pytest.approx(102.01)
        assert time.time() * 1000 - worker.last_quote_ms < 3000
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_protection_gap_is_tagged_and_trigger_survives_restart(db):
    cfg = settings()
    run = await experimental_control.start_run(db, cfg)
    aid = run["account_ids"][0]

    class Market(ReplayMarket):
        mid = 100
        depth = 10
        disconnected = False

        async def instrument(self, symbol, market):
            return Instrument(symbol, market, "ETH-USDT", 0.001, 0.001, 1, 0.01, True, False)

        async def book(self, symbol, market):
            if self.disconnected:
                raise RuntimeError("fixture outage")
            book = market_book(self.mid)
            book["bids"][0][1] = self.depth
            return book

    async def account():
        async with db.session() as session:
            return await session.get(VirtualAccount, aid)

    market = Market()
    acc = await account()
    ok, _ = await open_position(db, market, acc, symbol=market.symbol, market="spot", direction=1,
                                qty=0.02, stop_d=1, tp_d=2, reason="fixture", max_slip_bps=20, decided_ms=now_ms())
    assert ok
    worker = ExperimentalWorker(db, market, EventBus(), cfg)
    market.disconnected = True
    await worker.step(acc, RiskLimits(), {"action": "pause"})
    assert worker.protection == {aid: "market_data_gap"} and acc.position
    market.disconnected = False
    market.mid, market.depth = 98, 0.0001
    await worker.step(acc, RiskLimits(), {"action": "pause"})
    assert worker.protection == {aid: "protection_execution"}
    acc = await account()
    assert acc.position["protection_exit"].startswith("stop")
    market.mid, market.depth = 100, 10
    worker = ExperimentalWorker(db, market, EventBus(), cfg)
    await worker.step(acc, RiskLimits(), {"action": "pause"})
    assert not acc.position and not worker.protection
    async with db.session() as session:
        trade = await session.get(VirtualTrade, 1)
        assert trade.reason_close.startswith("stop") and trade.exit_price == pytest.approx(99.99)
    before = trade.pnl
    await incidents.annotate_trade(db, trade.id, aid, trade.symbol, trade.entry_ts, "clock_sync",
                                   trade.entry_ts, trade.exit_ts, "fixture annotation")
    with pytest.raises(ValueError, match="fingerprint"):
        await incidents.annotate_trade(db, trade.id, aid, trade.symbol, trade.entry_ts + 1, "clock_sync",
                                       trade.entry_ts + 1, trade.exit_ts + 1, "wrong trade")
    async with db.session() as session:
        trade = await session.get(VirtualTrade, 1)
    comparison = incidents.trade_results([trade])
    assert comparison["net"] == before and comparison["clean_closed"] == 0
    assert comparison["technical_incidents"] == {"market_data_gap": 1, "clock_sync": 1}

    started = now_ms() - 30 * activity.DAY_MS - 60_000
    async with db.session() as session, session.begin():
        for row in (await session.scalars(select(VirtualAccount))).all():
            row.started_at = datetime.fromtimestamp(started / 1000, timezone.utc)
    # The fixture trade happened after the 30-day cutoff and must be absent from that report.
    assert await activity.build_daily_reports(db, run["run"]) == (30, [])
    snapshots = await db.kv_prefix(activity.report_prefix(run["run"]))
    assert len(snapshots) == 30
    assert {r["day"] for r in snapshots.values() if r["milestone"]} == {1, 3, 7, 14, 30}
    final = snapshots["30"]["accounts"][0]
    assert final["equity"] == 10 and final["net"] == 0 and final["profit_factor"] is None
