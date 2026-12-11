"""Historical OHLCV from OKX's official public REST API (no keys), cached as parquet.

Pages backwards through /market/history-candles (100 bars per call, OKX public limit 20 req/2 s),
then appends newer bars on each refresh. Only confirmed (closed) bars are stored.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

import httpx
import pandas as pd

from core.types import TF_SECONDS

log = logging.getLogger("research.data")
BASE = "https://www.okx.com"
OKX_BAR = {"1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1H", "4h": "4H", "1d": "1Dutc"}
# how far back to go per timeframe (days): enough bars for walk-forward, bounded download time
DEPTH_DAYS = {"1m": 120, "3m": 240, "5m": 365, "15m": 1095, "30m": 1460, "1h": 2190, "4h": 2920, "1d": 3000}
COLS = ["ts", "open", "high", "low", "close", "volume", "quote_volume"]


def path_for(root: str | Path, symbol: str, tf: str, market: str = "spot") -> Path:
    suffix = "-SWAP" if market == "swap" else ""
    return Path(root) / "history" / "okx" / f"{symbol.replace('/', '-')}{suffix}_{tf}.parquet"


def load(root: str | Path, symbol: str, tf: str, market: str = "spot") -> pd.DataFrame:
    p = path_for(root, symbol, tf, market)
    return pd.read_parquet(p) if p.exists() else pd.DataFrame(columns=COLS)


class Downloader:
    def __init__(self, root: str | Path, rate_per_s: float = 9.0):
        self.root = Path(root)
        self.client = httpx.AsyncClient(base_url=BASE, timeout=20, trust_env=True)
        self.min_gap = 1.0 / rate_per_s
        self._last = 0.0
        self._rate_lock = asyncio.Lock()

    async def _get(self, path: str, params: dict) -> list:
        for attempt in range(6):
            async with self._rate_lock:
                wait = self._last + self.min_gap - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last = time.monotonic()
            try:
                r = await self.client.get(path, params=params)
                j = r.json()
                if r.status_code == 200 and j.get("code") == "0":
                    return j["data"]
                if r.status_code == 429 or j.get("code") == "50011":
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise RuntimeError(f"okx {path} {r.status_code} {j.get('code')} {j.get('msg')}")
            except (httpx.TransportError, ValueError) as e:
                log.warning("okx request failed (%s), retry %d", e, attempt)
                await asyncio.sleep(2 ** attempt)
        raise RuntimeError(f"okx {path} failed after retries")

    @staticmethod
    def _rows(data: list) -> pd.DataFrame:
        rows = [[int(d[0]), *map(float, d[1:5]), float(d[5]), float(d[7])] for d in data if d[8] == "1"]
        return pd.DataFrame(rows, columns=COLS)

    async def update(self, symbol: str, tf: str, depth_days: int | None = None, *, market: str = "spot") -> pd.DataFrame:
        inst = symbol.replace("/", "-") + ("-SWAP" if market == "swap" else "")
        bar = OKX_BAR[tf]
        old = load(self.root, symbol, tf, market)
        start = int((time.time() - (depth_days or DEPTH_DAYS[tf]) * 86400) * 1000)
        parts = [old]
        # 1) newer bars than we have (or everything if empty), paging backwards from now
        after = None
        stop = int(old["ts"].max()) if len(old) else start
        while True:
            params = {"instId": inst, "bar": bar, "limit": "100"}
            if after:
                params["after"] = str(after)
            data = await self._get("/api/v5/market/history-candles", params)
            if not data:
                break
            df = self._rows(data)
            parts.append(df)
            after = int(data[-1][0])
            if after <= stop:
                break
        # 2) older bars than we have, if the cache does not reach the requested depth
        if len(old) and int(old["ts"].min()) > start:
            after = int(old["ts"].min())
            while after > start:
                data = await self._get("/api/v5/market/history-candles",
                                       {"instId": inst, "bar": bar, "limit": "100", "after": str(after)})
                if not data:
                    break  # listing date reached
                parts.append(self._rows(data))
                after = int(data[-1][0])
        available = [p for p in parts if len(p)]
        if not available:
            return pd.DataFrame(columns=COLS)
        out = (pd.concat(available, ignore_index=True)
               .drop_duplicates("ts").sort_values("ts").reset_index(drop=True))
        out = out[out["ts"] >= start].reset_index(drop=True)
        p = path_for(self.root, symbol, tf, market)
        p.parent.mkdir(parents=True, exist_ok=True)
        out.to_parquet(p.with_suffix(".tmp"), index=False)
        p.with_suffix(".tmp").replace(p)
        return out

    async def instruments(self, inst_type: str = "SPOT") -> list[dict]:
        return await self._get("/api/v5/public/instruments", {"instType": inst_type})

    async def tickers(self, inst_type: str = "SPOT") -> list[dict]:
        return await self._get("/api/v5/market/tickers", {"instType": inst_type})

    async def close(self) -> None:
        await self.client.aclose()


def quality(df: pd.DataFrame, tf: str) -> dict:
    """Gap/duplicate/OHLC-consistency report for a cached series."""
    if df.empty:
        return {"bars": 0}
    step = TF_SECONDS[tf] * 1000
    d = df["ts"].diff().dropna()
    bad = ((df["high"] < df[["open", "close"]].max(axis=1)) | (df["low"] > df[["open", "close"]].min(axis=1))).sum()
    return {"bars": len(df), "start": pd.to_datetime(df["ts"].iat[0], unit="ms", utc=True).isoformat(),
            "end": pd.to_datetime(df["ts"].iat[-1], unit="ms", utc=True).isoformat(),
            "gaps": int((d > step).sum()), "missing_bars": int(((d - step) / step).clip(lower=0).sum()),
            "bad_ohlc": int(bad), "zero_volume_bars": int((df["volume"] == 0).sum())}


async def _main(symbols: list[str], tfs: list[str], root: str) -> None:
    dl = Downloader(root)
    try:
        for tf in tfs:
            for s in symbols:
                t = time.time()
                df = await dl.update(s, tf)
                print(s, tf, quality(df, tf), f"{time.time() - t:.0f}s", flush=True)
    finally:
        await dl.close()


if __name__ == "__main__":
    import sys
    syms = sys.argv[1].split(",") if len(sys.argv) > 1 else ["BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "DOGE/USDT", "NEAR/USDT"]
    tfs = sys.argv[2].split(",") if len(sys.argv) > 2 else ["4h", "1h", "30m", "15m", "5m", "3m", "1m"]
    asyncio.run(_main(syms, tfs, sys.argv[3] if len(sys.argv) > 3 else "./data"))
