"""Stage 40 instrument screen (protocol40 INSTRUMENTS): public OKX REST only, no keys, no orders.

Run: python -m research.predictive.instruments40 OUT.json [ROUNDS] [PAUSE_S]
"""
import json
import statistics
import sys
import time

import httpx

OKX = "https://www.okx.com/api/v5"
TOP = 25


def window_share(ts_ms, lo=100, hi=1800, step=50):
    """Share of decision instants in the sampled span with at least one trade in [t + lo, t + hi] ms."""
    ts = sorted(ts_ms)
    if len(ts) < 2:
        return None
    hits = total = 0
    j = 0
    for t in range(ts[0], ts[-1] - hi, step):
        while j < len(ts) and ts[j] < t + lo:
            j += 1
        hits += j < len(ts) and ts[j] <= t + hi
        total += 1
    return hits / total if total else None


def sample(client, inst):
    trades = client.get(f"{OKX}/market/trades", params={"instId": inst, "limit": 500}).json()["data"]
    ts = [int(t["ts"]) for t in trades]
    span = (max(ts) - min(ts)) / 1000 if len(ts) > 1 else None
    book = client.get(f"{OKX}/market/books", params={"instId": inst, "sz": 5}).json()["data"][0]
    bid, ask = float(book["bids"][0][0]), float(book["asks"][0][0])
    mid = (bid + ask) / 2
    depth = sum(float(p) * float(q) for p, q, *_ in book["bids"] + book["asks"])
    return {"trades_per_s": len(ts) / span if span else None, "window_share": window_share(ts),
            "spread_bp": (ask - bid) / mid * 1e4, "depth5_usdt": depth, "span_s": span}


def main(out, rounds=3, pause=60):
    with httpx.Client(timeout=10, headers={"User-Agent": "ats-research"}) as client:
        tickers = client.get(f"{OKX}/market/tickers", params={"instType": "SPOT"}).json()["data"]
        usdt = sorted((t for t in tickers if t["instId"].endswith("-USDT")), key=lambda t: -float(t["volCcy24h"]))[:TOP]
        names = [t["instId"] for t in usdt]
        for core in ("BTC-USDT", "ETH-USDT", "SOL-USDT"):
            if core not in names:
                names.append(core)
        samples = {n: [] for n in names}
        for r in range(int(rounds)):
            for n in names:
                try:
                    samples[n].append(sample(client, n))
                except (httpx.HTTPError, KeyError, IndexError, ValueError):
                    pass
                time.sleep(.25)
            if r < int(rounds) - 1:
                time.sleep(float(pause))
    vol = {t["instId"]: float(t["volCcy24h"]) for t in tickers}
    rows = []
    for n, ss in samples.items():
        ok = [s for s in ss if s["window_share"] is not None]
        med = lambda k: statistics.median(s[k] for s in ok) if ok else None
        rows.append({"inst": n, "quote_volume_24h": vol.get(n), "samples": len(ok), "trades_per_s": med("trades_per_s"),
                     "window_share": med("window_share"), "spread_bp": med("spread_bp"), "depth5_usdt": med("depth5_usdt")})
    btc = next(r for r in rows if r["inst"] == "BTC-USDT")
    for r in rows:
        r["candidate"] = bool(r["window_share"] is not None and btc["window_share"] is not None
                              and r["window_share"] >= btc["window_share"] and (r["spread_bp"] or 99) <= 2)
    rows.sort(key=lambda r: -(r["window_share"] or 0))
    doc = {"measured_at_ms": int(time.time() * 1000), "rounds": int(rounds), "rows": rows,
           "note": "snapshot of a weekend afternoon; weekday rates differ; candidates only enter an isolated collection"}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
    for r in rows[:12]:
        print(r["inst"], round(r["window_share"] or 0, 3), round(r["trades_per_s"] or 0, 2), round(r["spread_bp"] or 0, 2),
              int(r["depth5_usdt"] or 0), r["candidate"])


if __name__ == "__main__":
    main(*sys.argv[1:])
