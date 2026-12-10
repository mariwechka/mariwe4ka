from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.types import Direction, MarketInfo, MarketSnapshot, OrderRequest, OrderResult, OrderStatus, Position, Side, now_ms  # noqa: E402
from database.session import Database  # noqa: E402
from exchange_adapters.base import ExchangeAdapter, ExchangeError, ExchangeUnavailable  # noqa: E402


def load_csv(tf: str) -> pd.DataFrame:
    """Real OKX BTC/USDT candles saved from the public API (see docs/WORKLOG.md)."""
    df = pd.read_csv(ROOT / "tests" / "fixtures" / f"okx_btcusdt_{tf}.csv.gz")
    df.index = pd.to_datetime(df["ts"], unit="ms", utc=True)
    return df


@pytest.fixture(scope="session")
def btc15() -> pd.DataFrame:
    return load_csv("15m")


@pytest.fixture(scope="session")
def btc1h() -> pd.DataFrame:
    return load_csv("1h")


def synthetic(n: int = 400, drift: float = 0.0, vol: float = 0.01, seed: int = 1, start_price: float = 100.0, tf_min: int = 15) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = start_price * np.exp(np.cumsum(drift + vol * rng.standard_normal(n)))
    open_ = np.r_[close[0], close[:-1]]
    spread = np.abs(rng.standard_normal(n)) * vol * close * 0.5
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    ts = (pd.Timestamp("2026-01-01", tz="UTC").value // 1_000_000) + np.arange(n) * tf_min * 60_000
    df = pd.DataFrame({"ts": ts, "open": open_, "high": high, "low": low, "close": close,
                       "volume": rng.uniform(50, 150, n)})
    df.index = pd.to_datetime(df["ts"], unit="ms", utc=True)
    return df


@pytest.fixture
async def db(tmp_path):
    d = Database(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    await d.create_all()
    yield d
    await d.close()


class FakeExchange(ExchangeAdapter):
    """Test double. Scriptable fills/errors; NOT used outside tests."""

    def __init__(self, price: float = 100.0, supports_short: bool = False) -> None:
        self.name, self.mode, self.market_type = "fake", "testnet", "swap"
        self.price, self.supports_short = price, supports_short
        self.fill_ratio = 1.0
        self.reject = False
        self.ambiguous_send = False     # raise ExchangeUnavailable after "accepting" the order
        self.orders: dict[str, OrderResult] = {}
        self.positions: dict[str, float] = {}
        self.sent: list[OrderRequest] = []

    async def server_time_offset_ms(self): return 0
    async def fetch_ohlcv(self, symbol, timeframe, since=None, limit=300): return synthetic(limit)
    async def fetch_order_book(self, symbol, depth=20):
        return {"bids": [[self.price - 0.05, 1e6]], "asks": [[self.price + 0.05, 1e6]], "timestamp": now_ms()}

    async def fetch_snapshot(self, symbol):
        return MarketSnapshot(symbol, now_ms(), self.price - 0.05, self.price + 0.05, self.price, 1e7, 1e7)

    async def market_info(self, symbol):
        return MarketInfo(symbol, 0.001, 0.001, 1.0, 0.01, self.supports_short, 0.001, 0.0005)

    async def fetch_balance(self): return {"USDT": {"free": 10_000.0, "total": 10_000.0}}

    async def fetch_positions(self, symbols):
        return [Position(s, Direction.LONG if q > 0 else Direction.SHORT, abs(q), self.price) for s, q in self.positions.items() if q]

    async def create_order(self, req: OrderRequest) -> OrderResult:
        self.sent.append(req)
        if req.client_id in self.orders:
            return self.orders[req.client_id]
        if self.reject:
            raise ExchangeError("insufficient funds")
        q = req.qty * self.fill_ratio
        st = OrderStatus.FILLED if self.fill_ratio >= 1 else OrderStatus.CANCELED
        px = self.price + (0.05 if req.side == Side.BUY else -0.05)
        r = OrderResult(req.client_id, f"x{len(self.orders)}", st, q, px, q * px * 0.001)
        self.orders[req.client_id] = r
        self.positions[req.symbol] = self.positions.get(req.symbol, 0) + (q if req.side == Side.BUY else -q)
        if self.ambiguous_send:
            raise ExchangeUnavailable("timeout")
        return r

    async def cancel_order(self, client_id, symbol, exchange_id=None): return self.orders[client_id]
    async def fetch_order(self, client_id, symbol, exchange_id=None): return self.orders.get(client_id)


@pytest.fixture
def fake() -> FakeExchange:
    return FakeExchange()


def pytest_collection_modifyitems(config, items):
    if os.environ.get("RUN_NETWORK_TESTS") != "1":
        skip = pytest.mark.skip(reason="network test: set RUN_NETWORK_TESTS=1")
        for it in items:
            if "network" in it.keywords:
                it.add_marker(skip)
    if os.environ.get("RUN_DEMO_TESTS") != "1":
        skip = pytest.mark.skip(reason="OKX demo-trading test: set RUN_DEMO_TESTS=1 and TESTNET_* keys")
        for it in items:
            if "demo" in it.keywords:
                it.add_marker(skip)
