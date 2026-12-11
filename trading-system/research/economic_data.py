"""Bounded hourly OKX data for the predetermined economic study."""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

import pandas as pd

from research.adaptive_data import ms
from research.data import Downloader

HOUR = 3_600_000
DEVELOPMENT = ("LTC/USDT", "LINK/USDT")
CONTROL = ("ADA/USDT", "AVAX/USDT", "AAVE/USDT", "UNI/USDT")
REFERENCE = "BTC/USDT"
DEV_START, DEV_END = ms("2025-02-01"), ms("2025-06-01")
TEST_START, TEST_END = ms("2025-07-01"), ms("2025-11-01")


def data_file(root: Path, symbol: str) -> Path:
    return root / (symbol.replace("/", "-") + "-1h.parquet")


async def hourly(dl: Downloader, symbol, begin, end):
    frames, cursor = [], end
    while cursor > begin:
        page = await dl._get("/api/v5/market/history-candles", {
            "instId": symbol.replace("/", "-"), "bar": "1H", "limit": "300", "after": str(cursor),
        })
        if not page:
            break
        older = min(int(row[0]) for row in page)
        if older >= cursor:
            raise RuntimeError(f"Pagination stalled for {symbol}")
        frames.append(dl._rows(page))
        cursor = older
    if not frames:
        raise ValueError(f"No historical bars for {symbol}")
    frame = pd.concat(frames, ignore_index=True).drop_duplicates("ts").sort_values("ts")
    return frame.loc[frame.ts.between(begin, end - HOUR)]


async def fetch(root):
    root.mkdir(parents=True, exist_ok=True)
    dl = Downloader(root, rate_per_s=5)

    async def one(symbol, begin, end):
        frame = await hourly(dl, symbol, begin - 192 * HOUR, end)
        frame.to_parquet(data_file(root, symbol), index=False)
        print(symbol, len(frame), int(frame.ts.min()), int(frame.ts.max()), flush=True)

    try:
        await asyncio.gather(one(REFERENCE, DEV_START, TEST_END),
                             *(one(s, DEV_START, DEV_END) for s in DEVELOPMENT),
                             *(one(s, TEST_START, TEST_END) for s in CONTROL))
    finally:
        await dl.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    asyncio.run(fetch(parser.parse_args().data))
