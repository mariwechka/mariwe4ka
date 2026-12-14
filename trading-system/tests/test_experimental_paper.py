"""Deterministic market replay through the experimental worker, HTTP API and Telegram."""
import asyncio
import json
import time

import httpx
import pandas as pd
import pytest
from sqlalchemy import func, select

from backend.app import create_app
from core.events import EventBus
from database.models import PositionRow, ResearchHypothesis, VirtualAccount, VirtualTrade
from paper_trading import experimental_control as control
from paper_trading.experimental import ExperimentalWorker
from research.market import Instrument
from risk_management.engine import RiskLimits
from telegram_bot.bot import TelegramBot
from tests.test_api_bot import PW, idem, settings


def market_book(mid: float) -> dict:
    now = int(time.time() * 1000)
    return {"bids": [[mid - 0.01, 8]], "asks": [[mid + 0.01, 8]], "ts": now, "recv_ms": now}


class ReplayMarket:
    symbol = "ETH/USDT"

    def __init__(self):
        last = int(time.time() * 1000) - 1_801_000
        rows = [{"ts": last - (250 - i) * 1_800_000, "open": 100.0, "high": 100.15,
                 "low": 99.85, "close": 100.0, "volume": 100} for i in range(251)]
        rows[-1].update(high=102.05, close=102.0)
        self.frame = pd.DataFrame(rows)
        self.mid = 102.0
        self.stream = asyncio.Queue()

    async def candles(self, symbol, tf):
        assert symbol == self.symbol and tf == "30m"
        return self.frame

    async def book(self, symbol, market):
        return market_book(self.mid)

    async def instrument(self, symbol, market):
        return Instrument(symbol, market, "ETH-USDT-SWAP", 0.001, 0.001, 0.1, 0.01, True, True)

    async def watch_books(self, symbol, market):
        while True:
            yield await self.stream.get()


@pytest.fixture
def frozen_wall_clock(monkeypatch):
    """Wall time stands still during the replay.

    A live book counts as fresh for 3 s of wall time (research.market.MAX_BOOK_AGE_MS, read via time.time_ns) and
    scans for 120 s. The replay sets the book, then runs a full strategy step with database writes; on a loaded
    1-CPU runner (or one paused by research-job.ps1) that step took longer than 3 s, the book aged out and the
    worker correctly answered "no fresh websocket book". The freshness rules stay as they are; this test checks the
    lifecycle, test_stale_book_and_size_cap_fail_before_open checks staleness. asyncio timers use the monotonic clock.
    """
    start_ns = time.time_ns()
    monkeypatch.setattr(time, "time_ns", lambda: start_ns)
    monkeypatch.setattr(time, "time", lambda: start_ns / 1e9)
    return start_ns / 1e9


async def test_experimental_lifecycle_with_real_strategy_and_mocked_okx_and_telegram(db, frozen_wall_clock):
    cfg = settings()
    bus = EventBus()
    mkt = ReplayMarket()
    outgoing = []

    async def transport(req):
        outgoing.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True})

    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(cfg, db, bus)), base_url="http://test") as client,
        httpx.AsyncClient(transport=httpx.MockTransport(transport)) as telegram_http,
    ):
        login = await client.post("/api/auth/login", json={"username": "admin", "password": PW})
        client.headers["Authorization"] = f"Bearer {login.json()['token']}"
        manual = await client.post("/api/experimental/start", json={"password": PW}, headers=idem())
        assert manual.status_code == 200, manual.text
        result = manual.json()
        assert len(result["account_ids"]) == 5 and "216" in result["unavailable"]
        assert (await client.post("/api/experimental/start", json={"password": PW}, headers=idem())).status_code == 409
        overview = (await client.get("/api/experimental")).json()
        assert all(a["cash"] == 10 for a in overview["accounts"])
        selected = next(a for a in overview["accounts"] if a["name"].startswith("#162"))
        async with db.session() as session:
            acc = await session.get(VirtualAccount, selected["id"])
        worker = ExperimentalWorker(db, mkt, bus, cfg)
        worker.tickers[(mkt.symbol, "swap")] = {"turnover": 5_000_000, "range_24h": 0.02, "ask": 102.01}
        worker.last_scan = int(time.time() * 1000)
        worker.quotes[(mkt.symbol, "swap")] = market_book(mkt.mid)
        telegram = TelegramBot(cfg, db, bus, telegram_http)
        listener = asyncio.create_task(telegram.notify_loop())
        await asyncio.sleep(0)
        try:
            await worker.step(acc, RiskLimits(), {})
            assert acc.position["symbol"] == mkt.symbol
            assert 0 < acc.position["qty"] * acc.position["entry"] <= 2.50
            await worker.step(acc, RiskLimits(), {})
            async with db.session() as session:
                assert await session.scalar(select(func.count()).select_from(VirtualTrade)) == 1
                recovered = await session.get(VirtualAccount, acc.id)
            assert recovered.position["entry"] == 102.01 and recovered.cash < 10
            resumed = ExperimentalWorker(db, mkt, bus, cfg)
            resumed.open_positions[acc.id] = recovered.position
            mkt.mid = recovered.position["tp"] + 0.05
            feed = asyncio.create_task(resumed._watch((mkt.symbol, "swap")))
            try:
                await mkt.stream.put(market_book(mkt.mid))
                await asyncio.wait_for(resumed.wake.wait(), 2)
                assert acc.id in resumed.triggered
                await resumed.step(recovered, RiskLimits(), {})
            finally:
                feed.cancel()
                await asyncio.gather(feed, return_exceptions=True)
            detail = (await client.get(f"/api/virtual/{acc.id}")).json()
            assert not detail["position"] and len(detail["trades"]) == 1
            trade = detail["trades"][0]
            assert "take-profit" in trade["reason_close"] and trade["fees"] > 0 and trade["pnl"] > 0
            assert detail["cash"] == pytest.approx(10 + trade["pnl"])
            assert detail["equity"] and detail["stats"]["trade_count"] == 1
            async with db.session() as session:
                assert not await session.scalar(select(func.count()).select_from(PositionRow))
            for _ in range(20):
                if any("experimental_close" in message["text"] for message in outgoing):
                    break
                await asyncio.sleep(0.02)
            assert any("Experimental Paper Trading" in message["text"] and "experimental_open" in message["text"] for message in outgoing)
            assert any("experimental_close" in message["text"] for message in outgoing)
            await telegram.handle(42, 42, "/challenge")
            assert "target $100" in outgoing[-1]["text"]
            await telegram.handle(42, 42, "/report")
            assert "trades 1" in outgoing[-1]["text"] and "drawdown" in outgoing[-1]["text"]
            await telegram.handle(42, 42, "/pause")
            assert (await db.kv_get(control.command_key(result["run"])))["action"] == "pause"
            await resumed.step(recovered, RiskLimits(), await db.kv_get(control.command_key(result["run"])))
            assert recovered.status == "paused"
            for cmd in ("resume", "stop"):
                r = await client.post(f"/api/experimental/{result['run']}/control/{cmd}",
                                      headers=idem(), json={"password": PW})
                assert r.status_code == 200, r.text
            await resumed.step(recovered, RiskLimits(), await db.kv_get(control.command_key(result["run"])))
            assert recovered.status == "stopped"
            report = await client.get(f"/api/experimental/{result['run']}/report")
            assert report.status_code == 200 and report.json()["trades"][0]["pnl"] == trade["pnl"]
        finally:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)


async def test_stale_book_and_size_cap_fail_before_open(db):
    cfg = settings()
    await control.start_run(db, cfg)
    async with db.session() as session:
        acc = (await session.scalars(select(VirtualAccount).where(VirtualAccount.profile == "#162"))).one()
    mkt = ReplayMarket()
    worker = ExperimentalWorker(db, mkt, EventBus(), cfg)
    worker.last_scan = int(time.time() * 1000)
    worker.tickers[(mkt.symbol, "swap")] = {"turnover": 5_000_000, "range_24h": 0.02, "ask": 102.01}
    stale = market_book(mkt.mid)
    stale["ts"] -= 20_000
    worker.quotes[(mkt.symbol, "swap")] = stale
    await worker.step(acc, RiskLimits(), {})
    assert acc.stats["signal"]["category"] == "data" and not acc.position
    worker.tickers[(mkt.symbol, "swap")]["ask"] = 4000
    await worker.step(acc, RiskLimits(), {})
    assert acc.stats["signal"]["category"] == "risk"
    assert "exchange minimum" in acc.stats["signal"]["reason"]


async def test_losing_trade_creates_separate_review_without_editing_strategy(db):
    cfg = settings()
    await control.start_run(db, cfg)
    async with db.session() as session, session.begin():
        acc = (await session.scalars(select(VirtualAccount).where(VirtualAccount.profile == "#162"))).one()
        session.add(VirtualTrade(account_id=acc.id, symbol="ETH/USDT", direction=1, qty=0.02,
                                 entry_ts=1, exit_ts=2, entry_price=100, exit_price=101, pnl=-0.01,
                                 fees=0.03, detail={"context": {"regime": "range"}, "gross": 0.02}))
    worker = ExperimentalWorker(db, ReplayMarket(), EventBus(), cfg)
    saved_hash = acc.config_hash
    await worker.summarize(acc, {})
    await worker.summarize(acc, {})
    async with db.session() as session:
        proposals = (await session.scalars(select(ResearchHypothesis))).all()
        assert len(proposals) == 1 and proposals[0].status == "review"
        assert proposals[0].spec["cause"] == "fees_and_funding"
        assert (await session.get(VirtualAccount, acc.id)).config_hash == saved_hash
