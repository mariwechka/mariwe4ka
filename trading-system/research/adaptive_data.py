"""Bounded public OKX inputs for the frozen stage 28 protocol."""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

import pandas as pd

from research.data import COLS, Downloader

MINUTE_MS = 60_000
DEVELOPMENT = ("BTC/USDT", "ETH/USDT")
CONTROL = ("LTC/USDT", "LINK/USDT")
WINDOWS = {
    "BTC/USDT": ("2026-10-20", "2026-12-10"),
    "ETH/USDT": ("2026-10-20", "2026-11-26"),
    "LTC/USDT": ("2026-11-20", "2026-12-10"),
    "LINK/USDT": ("2026-11-20", "2026-12-10"),
}


def ms(day: str) -> int:
    return int(pd.Timestamp(day, tz="UTC").timestamp() * 1000)


def file_for(root: Path, symbol: str) -> Path:
    return root / (symbol.replace("/", "-") + "-1m.parquet")


async def download_market(dl: Downloader, root: Path, symbol: str, begin: int, end: int):
    target = file_for(root, symbol)
    if target.exists():
        cached = pd.read_parquet(target)
        if not cached.empty and cached.ts.min() == begin and cached.ts.max() == end - MINUTE_MS:
            return cached
    cursor, chunks = end, []
    while cursor > begin:
        raw = await dl._get("/api/v5/market/history-candles",
                            {"instId": symbol.replace("/", "-"), "bar": "1m", "limit": "300", "after": str(cursor)})
        if not raw:
            break
        next_cursor = min(int(x[0]) for x in raw)
        if next_cursor >= cursor:
            raise RuntimeError(f"OKX pagination did not progress for {symbol}")
        chunks.append(dl._rows(raw))
        cursor = next_cursor
    frame = (pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame(columns=COLS))
    frame = frame.loc[frame.ts.between(begin, end - MINUTE_MS)].drop_duplicates("ts").sort_values("ts")
    if frame.empty:
        raise RuntimeError(f"No confirmed minute candles in frozen period for {symbol}")
    frame.to_parquet(target.with_suffix(".tmp"), index=False)
    target.with_suffix(".tmp").replace(target)
    return frame


async def fetch(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    dl = Downloader(root, rate_per_s=6.0)
    try:
        results = await asyncio.gather(*(download_market(dl, root, s, ms(a), ms(b)) for s, (a, b) in WINDOWS.items()))
        for symbol, frame in zip(WINDOWS, results):
            print(symbol, len(frame), int(frame.ts.min()), int(frame.ts.max()), flush=True)
    finally:
        await dl.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    asyncio.run(fetch(parser.parse_args().data))
