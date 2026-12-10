"""Asynchronous market data collector.

* real-time order book / quotes over WebSocket, REST polling fallback;
* closed candles for every configured timeframe, fetched when a bar closes;
* gap detection with backfill, de-duplication, persistence to the database;
* exchange clock synchronisation (all freshness checks use exchange time);
* reconnect with exponential backoff; rate limits handled by the adapter (CCXT throttle + retry).
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import aclosing

import pandas as pd

from core.events import EventBus
from core.types import TF_SECONDS, MarketSnapshot, now_ms
from database.models import SnapshotRow
from database.session import Database
from exchange_adapters.base import ExchangeAdapter, ExchangeError, ExchangeUnavailable
from . import quality as q

log = logging.getLogger(__name__)


class MarketDataCollector:
    def __init__(self, adapter: ExchangeAdapter, db: Database | None, symbols: list[str], timeframes: list[str],
                 bus: EventBus | None = None, keep_bars: int = 600, exchange_name: str | None = None) -> None:
        self.adapter, self.db, self.bus = adapter, db, bus
        self.symbols, self.timeframes, self.keep = symbols, timeframes, keep_bars
        self.exchange = exchange_name or adapter.name.replace("paper:", "")
        self.frames: dict[tuple[str, str], pd.DataFrame] = {}
        self.snapshots: dict[str, MarketSnapshot] = {}
        self.offset_ms = 0
        self.last_ok = time.time()
        self.errors = 0
        self._tasks: list[asyncio.Task] = []
        self._last_snap_saved: dict[str, float] = {}
        self.on_quote: Callable[[MarketSnapshot], Awaitable[None]] | None = None
        self.quote_sources: dict[str, str] = {}

    def now(self) -> int:
        return now_ms() + self.offset_ms

    # --- lifecycle --------------------------------------------------------------------
    async def start(self) -> None:
        await self.sync_time()
        for s in self.symbols:
            for tf in self.timeframes:
                await self.refresh(s, tf, initial=True)
        self._tasks = [asyncio.create_task(self._candle_loop(), name="candles"),
                       asyncio.create_task(self._time_loop(), name="timesync")]
        self._tasks += [asyncio.create_task(self._snapshot_loop(s), name=f"book:{s}") for s in self.symbols]
        for _ in range(40):   # give the first quotes a moment so the first decision has data
            if all(s in self.snapshots for s in self.symbols):
                break
            await asyncio.sleep(0.5)

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def sync_time(self) -> None:
        try:
            self.offset_ms = await self.adapter.server_time_offset_ms()
            if abs(self.offset_ms) > 2000:
                log.warning("local clock off by %d ms from exchange; using exchange time", self.offset_ms)
        except (ExchangeError, ExchangeUnavailable, NotImplementedError) as e:
            log.warning("time sync failed: %s", e)

    async def _time_loop(self) -> None:
        while True:
            await asyncio.sleep(600)
            await self.sync_time()

    # --- candles -------------------------------------------------------------------------
    async def _fetch(self, symbol: str, tf: str, since: int | None, limit: int) -> pd.DataFrame:
        df = await self.adapter.fetch_ohlcv(symbol, tf, since, limit)
        self._ok()
        return df

    async def refresh(self, symbol: str, tf: str, initial: bool = False) -> None:
        key = (symbol, tf)
        step = TF_SECONDS[tf] * 1000
        try:
            if initial:
                old = await self.db.load_candles(self.exchange, symbol, tf, self.keep) if self.db else None
                new = await self._fetch(symbol, tf, None, 300)
                df = q.merge_candles(old if old is not None and not old.empty else None, new, self.keep)
            else:
                cur = self.frames.get(key)
                since = int(cur["ts"].iloc[-1]) - 2 * step if cur is not None and len(cur) else None
                df = q.merge_candles(cur, await self._fetch(symbol, tf, since, 100), self.keep)
            df = q.drop_unclosed(df, tf, self.now())
            for a, b in q.find_gaps(df, tf)[-5:]:   # backfill recent gaps
                fill = await self._fetch(symbol, tf, a, min(300, (b - a) // step + 1))
                df = q.drop_unclosed(q.merge_candles(df, fill, self.keep), tf, self.now())
            self.frames[key] = df
            if self.db:
                await self.db.upsert_candles(self.exchange, symbol, tf, df.tail(300 if initial else 5))
        except (ExchangeError, ExchangeUnavailable) as e:
            self._fail(f"candles {symbol} {tf}: {e}")

    async def _candle_loop(self) -> None:
        while True:
            now = self.now()
            for s in self.symbols:
                for tf in self.timeframes:
                    df = self.frames.get((s, tf))
                    step = TF_SECONDS[tf] * 1000
                    # a newer candle has closed (2s grace for the exchange to finalise it)
                    if df is None or df.empty or int(df["ts"].iloc[-1]) + 2 * step + 2000 <= now:
                        await self.refresh(s, tf)
            await asyncio.sleep(2)

    # --- order book / quotes --------------------------------------------------------------
    async def _snapshot_loop(self, symbol: str) -> None:
        use_ws = True
        while True:
            if use_ws:
                try:
                    async with aclosing(self.adapter.watch_snapshots(symbol)) as stream:
                        while True:
                            snap = await asyncio.wait_for(anext(stream), timeout=5)
                            if snap.symbol != symbol or not await self._on_snapshot(snap, "ws"):
                                break
                except NotImplementedError:
                    use_ws = False
                except (TimeoutError, StopAsyncIteration, ExchangeError, ExchangeUnavailable) as e:
                    self._fail(f"websocket {symbol}: {e or type(e).__name__}")
            try:
                snap = await self.adapter.fetch_snapshot(symbol)
                if snap.symbol == symbol:
                    await self._on_snapshot(snap, "rest")
            except (ExchangeError, ExchangeUnavailable) as e:
                self._fail(f"snapshot {symbol}: {e}")
            await asyncio.sleep(2)

    async def _on_snapshot(self, snap: MarketSnapshot, source: str) -> bool:
        # Candle traffic and WebSocket reconnects do not refresh a quote.
        if q.validate_snapshot(snap, self.now(), 5 if source == "ws" else 30):
            return False
        prev = self.snapshots.get(snap.symbol)
        if prev and snap.ts < prev.ts:
            return False
        if prev and (prev.funding_rate is not None) and snap.funding_rate is None:
            snap.funding_rate, snap.open_interest = prev.funding_rate, prev.open_interest
        self.snapshots[snap.symbol] = snap
        self.quote_sources[snap.symbol] = source
        self._ok()
        if self.on_quote is not None:
            await self.on_quote(snap)
        if self.db and time.time() - self._last_snap_saved.get(snap.symbol, 0) >= 60:
            self._last_snap_saved[snap.symbol] = time.time()
            async with self.db.session() as s, s.begin():
                s.add(SnapshotRow(symbol=snap.symbol, ts=snap.ts, bid=snap.bid, ask=snap.ask, spread_bps=snap.spread_bps,
                                  imbalance=snap.imbalance, bid_depth=snap.bid_depth, ask_depth=snap.ask_depth,
                                  funding_rate=snap.funding_rate, open_interest=snap.open_interest))
        return True

    # --- health ---------------------------------------------------------------------------
    def _ok(self) -> None:
        self.last_ok = time.time()
        self.errors = 0

    def _fail(self, msg: str) -> None:
        self.errors += 1
        log.warning("market data: %s", msg)

    # --- read API for the trading loop ------------------------------------------------
    def frame(self, symbol: str, tf: str) -> pd.DataFrame:
        df = self.frames.get((symbol, tf))
        return df.copy() if df is not None else pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])

    def quality_issues(self, symbol: str, tfs: list[str], max_quote_age_s: float) -> list[str]:
        now = self.now()
        issues = q.validate_snapshot(self.snapshots.get(symbol), now, max_quote_age_s)
        for tf in tfs:
            issues += q.validate_candles(self.frames.get((symbol, tf)), tf, now)
        return issues
