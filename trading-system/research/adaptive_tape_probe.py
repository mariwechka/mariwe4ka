"""Short public OKX spot coverage probe. No private API or orders."""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from collections import defaultdict
from pathlib import Path

from websockets.asyncio.client import connect

SYMBOLS = ("LTC-USDT", "LINK-USDT")


async def probe(seconds, symbols=SYMBOLS):
    books, flow = defaultdict(dict), defaultdict(dict)
    channels = [{"channel": channel, "instId": symbol} for channel in ("books5", "trades") for symbol in symbols]
    acknowledgements = set()
    async with connect("wss://ws.okx.com:8443/ws/v5/public", open_timeout=10) as socket:
        await socket.send(json.dumps({"op": "subscribe", "args": channels}))
        limit = time.monotonic() + seconds
        while (left := limit - time.monotonic()) > 0:
            try:
                raw = await asyncio.wait_for(socket.recv(), min(25, left))
            except TimeoutError:
                if time.monotonic() < limit:
                    await socket.send("ping")
                continue
            if raw == "pong":
                continue
            packet = json.loads(raw)
            if packet.get("event") == "error":
                raise RuntimeError("OKX rejected a public probe subscription")
            arg = packet.get("arg", {})
            name, channel = arg.get("instId"), arg.get("channel")
            if packet.get("event") == "subscribe":
                acknowledgements.add((name, channel))
            for row in packet.get("data", []):
                ts = int(row["ts"])
                if channel == "books5" and row["bids"] and row["asks"]:
                    bid, ask = float(row["bids"][0][0]), float(row["asks"][0][0])
                    bd = sum(float(level[0]) * float(level[1]) for level in row["bids"])
                    ad = sum(float(level[0]) * float(level[1]) for level in row["asks"])
                    if 0 < bid <= ask and bd + ad > 0:
                        mid = (bid + ask) / 2
                        books[name][ts] = (mid, (ask - bid) / mid * 10_000, (bd - ad) / (bd + ad))
                elif channel == "trades":
                    flow[name][row["tradeId"]] = (ts, float(row["sz"]) * float(row["px"]) *
                                                  (1 if row["side"] == "buy" else -1))
    result = {"seconds_requested": seconds, "subscriptions": sorted(acknowledgements), "markets": {}}
    for name in symbols:
        snapshots = books[name]
        trades = flow[name]
        values = list(snapshots.values())
        raw = [value for _, value in trades.values()]
        movements = [x[2] for x in values]
        result["markets"][name] = {
            "book_snapshots": len(values), "trade_messages": len(raw), "first_book_ms": min(snapshots, default=None),
            "last_book_ms": max(snapshots, default=None), "median_spread_bps": statistics.median(x[1] for x in values) if values else None,
            "spread_bps_min": min((x[1] for x in values), default=None), "spread_bps_max": max((x[1] for x in values), default=None),
            "median_book_imbalance": statistics.median(movements) if movements else None,
            "taker_imbalance": sum(raw) / sum(abs(x) for x in raw) if any(raw) else None,
            "nonoverlapping_minutes": int((max(snapshots) - min(snapshots)) // 60_000) if snapshots else 0,
            "predictive_status": "coverage probe only; insufficient independent outcomes"}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--symbols", nargs="+", default=SYMBOLS)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(json.dumps(asyncio.run(probe(args.seconds, args.symbols)), indent=2, allow_nan=False) + "\n", encoding="utf8")
