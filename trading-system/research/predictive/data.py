"""Official public history for stage 38.

OKX 1-minute candles (REST v5 history-candles) are the settlement venue. Binance spot 1-minute klines from the
official dump site data.binance.vision add taker-buy volume (aggressive buying), used only as features.
Prices of the two venues are never mixed when a contract result is computed.
"""
import asyncio
import io
import json
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pandas as pd

SYMBOLS = ("BTC-USDT", "ETH-USDT", "SOL-USDT")
MINUTE = 60_000
DAY = 1440 * MINUTE
OKX = "https://www.okx.com"
VISION = "https://data.binance.vision/data/spot"
OKX_COLUMNS = ["ts", "open", "high", "low", "close", "volume", "quote_volume"]
BIN_COLUMNS = ["ts", "open", "high", "low", "close", "volume", "close_time", "quote_volume", "trades",
               "taker_buy_base", "taker_buy_quote", "ignore"]


async def _get_json(client, url, params):
    for attempt in range(5):
        try:
            r = await client.get(url, params=params)
            if r.status_code == 429:
                raise httpx.HTTPStatusError("rate limited", request=r.request, response=r)
            r.raise_for_status()
            body = r.json()
            if str(body.get("code")) != "0":
                raise ValueError(f"OKX refused: {body.get('code')} {body.get('msg')}")
            return body["data"]
        except (httpx.HTTPError, ValueError):
            if attempt == 4:
                raise
            await asyncio.sleep(1.5 * 2 ** attempt)


def valid_bars(frame):
    ok = (frame.ts.mod(MINUTE).eq(0) & frame.low.gt(0) & frame.volume.ge(0)
          & frame.high.ge(frame[["open", "close"]].max(axis=1)) & frame.low.le(frame[["open", "close"]].min(axis=1)))
    return frame.loc[ok].drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


async def okx_candles(client, symbol, start, end):
    """Confirmed 1m bars in [start, end). Pages backwards with `after`."""
    rows, cursor = {}, end
    while cursor > start:
        page = await _get_json(client, f"{OKX}/api/v5/market/history-candles",
                               {"instId": symbol, "bar": "1m", "limit": 100, "after": cursor})
        if not page:
            break
        for row in page:
            ts = int(row[0])
            if start <= ts < end and row[8] == "1":  # confirm flag: never use a still-forming bar
                rows[ts] = [float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5]), float(row[7])]
        nxt = min(int(r[0]) for r in page)
        if nxt >= cursor:
            break
        cursor = nxt
        await asyncio.sleep(.22)  # documented limit: 20 requests / 2 s per IP
    frame = pd.DataFrame([[ts, *v] for ts, v in sorted(rows.items())], columns=OKX_COLUMNS)
    return valid_bars(frame)


async def binance_klines(client, symbol, start, end):
    """Monthly and daily dumps; timestamps in the dumps switched to microseconds in 2025."""
    pair = symbol.replace("-", "")
    first = datetime.fromtimestamp(start / 1000, timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last = datetime.fromtimestamp(end / 1000, timezone.utc)
    urls, month = [], first
    while month < last.replace(day=1):
        urls.append(f"{VISION}/monthly/klines/{pair}/1m/{pair}-1m-{month:%Y-%m}.zip")
        month = (month + timedelta(days=32)).replace(day=1)
    day = last.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while day + timedelta(days=1) <= last:
        urls.append(f"{VISION}/daily/klines/{pair}/1m/{pair}-1m-{day:%Y-%m-%d}.zip")
        day += timedelta(days=1)
    parts, missing = [], []
    for url in urls:
        r = await client.get(url)
        if r.status_code == 404:
            missing.append(url.rsplit("/", 1)[1])
            continue
        r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            frame = pd.read_csv(z.open(z.namelist()[0]), header=None, names=BIN_COLUMNS)
        if frame.ts.iloc[0] > 10 ** 14:
            frame["ts"] //= 1000
        parts.append(frame)
    frame = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=BIN_COLUMNS)
    frame = frame[(frame.ts >= start) & (frame.ts < end)]
    frame = frame[["ts", "open", "high", "low", "close", "volume", "quote_volume", "trades", "taker_buy_base"]]
    frame = frame.astype({"ts": "int64"})
    return valid_bars(frame), missing


async def probe(client):
    """What else the public APIs offer. Recorded, not assumed."""
    out = {}
    try:
        data = await _get_json(client, f"{OKX}/api/v5/market/history-trades", {"instId": "BTC-USDT", "limit": 100})
        out["okx_history_trades"] = {"available": True, "rows_per_page": len(data),
                                     "oldest_in_first_page_ms": int(data[-1]["ts"]) if data else None}
    except (httpx.HTTPError, ValueError) as exc:
        out["okx_history_trades"] = {"available": False, "error": str(exc)}
    r = await client.head(f"{VISION}/daily/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2026-12-01.zip")
    out["binance_aggtrades_dump"] = {"http_status": r.status_code}
    out["historical_order_book"] = ("not acquired: OKX REST v5 /market/books returns only the current book; "
                                    "no historical spot depth is published on data.binance.vision. Order-book "
                                    "features are collected live from now on.")
    return out


async def acquire(root, days, end_ms=None):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    end = (end_ms or int(time.time() * 1000)) // DAY * DAY  # end_ms: an earlier, untouched period (stage 41)
    start = end - days * DAY
    manifest = {"created_utc": datetime.now(timezone.utc).isoformat(), "start_ms": start, "end_ms": end, "days": days}
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        async def okx(symbol):
            frame = await okx_candles(client, symbol, start, end)
            frame.to_parquet(root / f"okx-{symbol}.parquet", index=False)
            return symbol, {"rows": len(frame), "expected": (end - start) // MINUTE,
                            "first": int(frame.ts.iloc[0]), "last": int(frame.ts.iloc[-1])}

        async def binance(symbol):
            frame, missing = await binance_klines(client, symbol, start, end)
            frame.to_parquet(root / f"binance-{symbol}.parquet", index=False)
            return symbol, {"rows": len(frame), "missing_files": missing}

        manifest["okx"] = dict(await asyncio.gather(*map(okx, SYMBOLS)))
        manifest["binance"] = dict(await asyncio.gather(*map(binance, SYMBOLS)))
        manifest["probe"] = await probe(client)
    (root / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    import sys
    print(json.dumps(asyncio.run(acquire(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else None)),
                     indent=1))
