"""Real exchange public endpoints (OKX). Run with RUN_NETWORK_TESTS=1."""
import asyncio

import pytest

from core.types import OrderRequest, OrderStatus, Side
from exchange_adapters.ccxt_adapter import CCXTAdapter
from market_data.collector import MarketDataCollector
from market_data.quality import validate_candles
from paper_trading.simulator import PaperExchange

pytestmark = pytest.mark.network


async def test_okx_public_rest():
    a = CCXTAdapter("okx")
    try:
        assert abs(await a.server_time_offset_ms()) < 60_000
        df = await a.fetch_ohlcv("BTC/USDT", "1m", limit=100)
        assert len(df) >= 99 and df["ts"].is_monotonic_increasing
        s = await a.fetch_snapshot("BTC/USDT")
        assert 0 < s.bid < s.ask and s.bid_depth > 0
        info = await a.market_info("BTC/USDT")
        assert info.min_qty > 0 and info.supports_short is False
    finally:
        await a.close()


async def test_okx_swap_funding_and_oi():
    a = CCXTAdapter("okx", market_type="swap")
    try:
        s = await a.fetch_snapshot("BTC/USDT:USDT")
        assert s.funding_rate is not None and s.open_interest
        assert (await a.market_info("BTC/USDT:USDT")).supports_short
    finally:
        await a.close()


async def test_okx_websocket_order_book():
    a = CCXTAdapter("okx")
    try:
        it = a.watch_snapshots("BTC/USDT")
        s = await asyncio.wait_for(it.__anext__(), 30)
        assert s.ask > s.bid > 0
    finally:
        await a.close()


async def test_collector_and_paper_order_on_real_book(db):
    a = CCXTAdapter("okx")
    px = PaperExchange(a, 10_000)
    col = MarketDataCollector(px, db, ["BTC/USDT"], ["1m", "15m"])
    try:
        await col.start()
        assert col.snapshots.get("BTC/USDT")
        assert validate_candles(col.frame("BTC/USDT", "15m"), "15m", col.now()) == []
        r = await px.create_order(OrderRequest("BTC/USDT", Side.BUY, 0.001, "net1"))
        assert r.status == OrderStatus.FILLED and r.avg_price >= col.snapshots["BTC/USDT"].bid * 0.99
        stored = await db.load_candles("okx", "BTC/USDT", "15m")
        assert len(stored) >= 250
    finally:
        await col.stop()
        await px.close()
