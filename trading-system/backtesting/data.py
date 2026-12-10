"""Historical candles for backtests/training: database first, then the exchange's
public API (paged forward), stored back so the next run is local."""
from __future__ import annotations

import pandas as pd

from core.types import TF_SECONDS, now_ms
from database.session import Database
from exchange_adapters.base import ExchangeAdapter
from market_data.quality import drop_unclosed


async def load_history(adapter: ExchangeAdapter, db: Database | None, exchange: str, symbol: str, tf: str, bars: int) -> pd.DataFrame:
    step = TF_SECONDS[tf] * 1000
    start = now_ms() - bars * step
    if db is not None:
        df = await db.load_candles(exchange, symbol, tf, bars + 10, start=start)
        if len(df) >= bars * 0.98:
            return df
    frames, since = [], start
    while since < now_ms() - step:
        chunk = await adapter.fetch_ohlcv(symbol, tf, since, 300)
        if chunk.empty:
            break
        frames.append(chunk)
        nxt = int(chunk["ts"].iloc[-1]) + step
        if nxt <= since:
            break
        since = nxt
    if not frames:
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
    df = pd.concat(frames)
    df = drop_unclosed(df[~df.index.duplicated(keep="last")].sort_index(), tf, now_ms())
    if db is not None:
        for i in range(0, len(df), 1000):
            await db.upsert_candles(exchange, symbol, tf, df.iloc[i:i + 1000])
    return df
