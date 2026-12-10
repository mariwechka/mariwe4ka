import pandas as pd
import pytest

from core.types import MarketSnapshot, OrderRequest, OrderStatus, Side, now_ms
from market_data import quality as q
from paper_trading.simulator import PaperExchange, walk_book
from tests.conftest import FakeExchange, synthetic


def test_walk_book_partial():
    assert walk_book([[100, 1], [101, 1]], 1.5) == (1.5, pytest.approx((100 + 50.5) / 1.5))
    assert walk_book([[100, 1]], 3)[0] == 1


async def test_paper_round_trip_accounting():
    data = FakeExchange(price=100)
    px = PaperExchange(data, 1000)
    r = await px.create_order(OrderRequest("BTC/USDT", Side.BUY, 5, "a"))
    assert r.status == OrderStatus.FILLED and r.avg_price == pytest.approx(100.05)
    data.price = 110
    await px.fetch_snapshot("BTC/USDT")
    r2 = await px.create_order(OrderRequest("BTC/USDT", Side.SELL, 5, "b", reduce_only=True))
    expected = 1000 + (109.95 - 100.05) * 5 - r.fee - r2.fee
    assert px.cash == pytest.approx(expected) and not px.positions
    assert (await px.create_order(OrderRequest("BTC/USDT", Side.BUY, 5, "a"))) is r   # idempotent


async def test_paper_rejects_short_on_spot_and_overspend():
    px = PaperExchange(FakeExchange(price=100, supports_short=False), 1000)
    assert (await px.create_order(OrderRequest("BTC/USDT", Side.SELL, 1, "s"))).status == OrderStatus.REJECTED
    assert (await px.create_order(OrderRequest("BTC/USDT", Side.BUY, 100, "big"))).status == OrderStatus.REJECTED


async def test_paper_state_roundtrip():
    px = PaperExchange(FakeExchange(), 1000)
    await px.create_order(OrderRequest("BTC/USDT", Side.BUY, 1, "a"))
    px2 = PaperExchange(FakeExchange(), 5)
    px2.load_state(px.state_dict())
    assert px2.cash == px.cash and px2.positions == px.positions and "a" in px2.orders


def test_quality_detects_problems():
    df = synthetic(200)
    now = int(df["ts"].iloc[-1]) + 15 * 60_000
    assert q.validate_candles(df, "15m", now) == []
    gap = df.drop(df.index[150:153])
    assert any("gap" in i for i in q.validate_candles(gap, "15m", now))
    assert q.find_gaps(gap, "15m")[0][0] == int(df["ts"].iloc[150])
    dup = pd.concat([df, df.iloc[[-1]]])
    assert any("duplicate" in i for i in q.validate_candles(dup, "15m", now))
    bad = df.copy()
    bad.iloc[-5, bad.columns.get_loc("low")] = bad["high"].iloc[-5] * 2
    assert any("corrupt" in i for i in q.validate_candles(bad, "15m", now))
    assert any("stale" in i for i in q.validate_candles(df, "15m", now + 3_600_000))
    assert any("only" in i for i in q.validate_candles(df.tail(10), "15m", now))


def test_drop_unclosed_and_merge():
    df = synthetic(10)
    last_open = int(df["ts"].iloc[-1])
    assert len(q.drop_unclosed(df, "15m", last_open + 60_000)) == 9
    newer = df.tail(3).copy()
    newer["close"] = 1.0
    m = q.merge_candles(df, newer, 100)
    assert len(m) == 10 and m["close"].iloc[-1] == 1.0


def test_snapshot_validation():
    s = MarketSnapshot("X", now_ms() - 60_000, 100, 101, 100)
    assert q.validate_snapshot(s, now_ms(), 30)
    assert q.validate_snapshot(MarketSnapshot("X", now_ms(), 101, 100, 100), now_ms(), 30)
    assert q.validate_snapshot(None, now_ms(), 30) == ["no live quote"]
