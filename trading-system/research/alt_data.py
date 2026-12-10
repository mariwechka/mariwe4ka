"""Alternative data sources: audit, forward collection and a leakage-safe predictive study.

Every source is OKX's official public API (free, no keys). Depth is what OKX serves today; series are
appended to parquet every cycle so the usable history grows. Leakage rules (a value is used only from
the moment it was public):
* funding rate: the realised rate is known at its settlement time (fundingTime);
* rubik open interest / taker volume: a row stamped t covers [t, t+period) -> used from t+period on;
* liquidations / announcements: used from their own timestamp (publication time for announcements).
News beyond OKX announcements: no free, keyed-free, timestamped, low-latency source was found that the
system may use; nothing is scraped (platform terms).
"""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from research.data import Downloader, load
from research.engine import costs_for
from research.stats import bootstrap_mean

HOUR = 3600_000
MIN_TEST_TRADES = 100


def _path(root, sym, kind) -> Path:
    return Path(root) / "alt" / f"{sym.replace('/', '-')}_{kind}.parquet"


def _append(root, sym, kind, df: pd.DataFrame) -> pd.DataFrame:
    p = _path(root, sym, kind)
    p.parent.mkdir(parents=True, exist_ok=True)
    old = pd.read_parquet(p) if p.exists() else pd.DataFrame(columns=df.columns)
    out = pd.concat([old, df], ignore_index=True).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
    out.to_parquet(p.with_suffix(".tmp"), index=False)
    p.with_suffix(".tmp").replace(p)
    return out


async def _paged(dl: Downloader, path: str, params: dict, cursor: str, ts_of, pages: int) -> list:
    rows, after = [], None
    for _ in range(pages):
        q = dict(params) | ({cursor: after} if after else {})
        d = await dl._get(path, q)
        if not d:
            break
        rows += d
        m = min(ts_of(x) for x in d)
        if after and m >= int(after):
            break
        after = str(m)
    return rows


async def collect(dl: Downloader, root: str, symbols: list[str], pages: int = 3) -> dict:
    """Append the newest funding / OI / taker-volume rows (pages > 3 on the first run backfills what OKX keeps)."""
    n = {}
    for sym in symbols:
        inst = sym.replace("/", "-") + "-SWAP"
        f = await _paged(dl, "/api/v5/public/funding-rate-history", {"instId": inst, "limit": "100"}, "after",
                         lambda x: int(x["fundingTime"]), pages)
        if f:
            _append(root, sym, "funding", pd.DataFrame({"ts": [int(x["fundingTime"]) for x in f],
                                                        "rate": [float(x.get("realizedRate") or x["fundingRate"]) for x in f]}))
        oi = await _paged(dl, "/api/v5/rubik/stat/contracts/open-interest-history", {"instId": inst, "period": "1H", "limit": "100"},
                          "end", lambda x: int(x[0]), pages)
        if oi:
            _append(root, sym, "oi_1h", pd.DataFrame({"ts": [int(x[0]) for x in oi], "oi_usd": [float(x[3]) for x in oi]}))
        tv = await _paged(dl, "/api/v5/rubik/stat/taker-volume-contract", {"instId": inst, "period": "1H", "limit": "100"},
                          "end", lambda x: int(x[0]), pages)
        if tv:
            _append(root, sym, "taker_1h", pd.DataFrame({"ts": [int(x[0]) for x in tv], "sell": [float(x[1]) for x in tv],
                                                         "buy": [float(x[2]) for x in tv]}))
        liq = await dl._get("/api/v5/public/liquidation-orders", {"instType": "SWAP", "uly": sym.replace("/", "-"), "state": "filled"})
        det = [d for x in liq for d in x.get("details", [])]
        if det:
            _append(root, sym, "liquidations", pd.DataFrame({"ts": [int(d["ts"]) for d in det], "side": [d["side"] for d in det],
                                                             "sz": [float(d["sz"]) for d in det], "px": [float(d["bkPx"]) for d in det]}))
        n[sym] = {"funding": len(f), "oi": len(oi), "taker": len(tv), "liquidations": len(det)}
    ann = await dl._get("/api/v5/support/announcements", {})
    det = [d for x in ann for d in x.get("details", [])]
    if det:
        _append(root, "OKX", "announcements", pd.DataFrame({"ts": [int(d["pTime"]) for d in det], "type": [d["annType"] for d in det],
                                                            "title": [d["title"] for d in det]}))
    return n


async def audit(dl: Downloader, root: str, symbol: str = "ETH/USDT") -> list[dict]:
    """Availability, latency, depth on our disk, freshness, cost and leakage handling of every source."""
    inst = symbol.replace("/", "-") + "-SWAP"
    probes = [
        ("OHLCV candles", "/api/v5/market/history-candles", {"instId": symbol.replace("/", "-"), "bar": "1H", "limit": "1"},
         lambda d: int(d[0][0]), None, "closed bars only (confirm=1); signal on close, fill afterwards"),
        ("order book", "/api/v5/market/books", {"instId": inst, "sz": "5"}, lambda d: int(d[0]["ts"]), None,
         "no history from OKX: collected forward by this system"),
        ("funding rate", "/api/v5/public/funding-rate-history", {"instId": inst, "limit": "1"}, lambda d: int(d[0]["fundingTime"]),
         "funding", "used from its settlement time"),
        ("open interest (1H)", "/api/v5/rubik/stat/contracts/open-interest-history", {"instId": inst, "period": "1H", "limit": "1"},
         lambda d: int(d[0][0]), "oi_1h", "row t used from t+1h"),
        ("taker buy/sell volume (1H)", "/api/v5/rubik/stat/taker-volume-contract", {"instId": inst, "period": "1H", "limit": "1"},
         lambda d: int(d[0][0]), "taker_1h", "row t used from t+1h"),
        ("liquidations", "/api/v5/public/liquidation-orders", {"instType": "SWAP", "uly": symbol.replace("/", "-"), "state": "filled"},
         lambda d: max(int(x["ts"]) for x in d[0]["details"]), "liquidations", "recent orders only (no deep history): collected forward"),
        ("OKX announcements", "/api/v5/support/announcements", {}, lambda d: max(int(x["pTime"]) for x in d[0]["details"]), None,
         "publication time; mostly listings/delistings of other coins"),
    ]
    out = []
    for name, path, q, newest, kind, leak in probes:
        t = time.time()
        try:
            d = await dl._get(path, q)
            lat = (time.time() - t) * 1000
            fresh = time.time() - newest(d) / 1000
            row = {"source": name, "endpoint": path, "available": True, "request_ms": round(lat), "freshness_s": round(fresh)}
        except Exception as e:  # recorded, never hidden
            row = {"source": name, "endpoint": path, "available": False, "error": repr(e)[:200]}
        stored = _path(root, symbol, kind) if kind else None
        if stored and stored.exists():
            s = pd.read_parquet(stored)
            row |= {"rows_on_disk": len(s), "history_from": pd.to_datetime(int(s["ts"].min()), unit="ms", utc=True).isoformat()}
        out.append(row | {"cost": "free, public, no key", "leakage_rule": leak})
    out.append({"source": "news (third-party)", "available": False, "cost": "n/a",
                "leakage_rule": "not used: no free, keyless, timestamped source; scraping not allowed"})
    return out


def features(root: str, symbol: str) -> pd.DataFrame:
    """1h bars + alternative features, each aligned to when it became public."""
    df = load(root, symbol, "1h")[["ts", "close"]].copy()
    df["t_close"] = df["ts"] + HOUR
    out = df.sort_values("t_close")

    def asof(kind: str, cols: list[str], lag: int):
        nonlocal out
        p = _path(root, symbol, kind)
        if not p.exists():
            for c in cols:
                out[c] = np.nan
            return
        a = pd.read_parquet(p)
        a["t_pub"] = a["ts"] + lag
        out = pd.merge_asof(out, a[["t_pub", *cols]].sort_values("t_pub"), left_on="t_close", right_on="t_pub",
                            direction="backward", tolerance=2 * HOUR if lag else 9 * HOUR).drop(columns="t_pub")

    asof("funding", ["rate"], 0)
    asof("oi_1h", ["oi_usd"], HOUR)
    asof("taker_1h", ["buy", "sell"], HOUR)
    out["oi_chg"] = np.log(out["oi_usd"]).diff()
    out["taker_imb"] = (out["buy"] - out["sell"]) / (out["buy"] + out["sell"])
    out["funding"] = out["rate"]
    return out


def study(root: str, symbols: list[str], horizon_bars: int = 4) -> dict:
    """Sign and quintile thresholds chosen on the first 60 % of the overlapping sample, tested on the rest."""
    res = {}
    for sym in symbols:
        df = features(root, sym)
        df["fwd"] = df["close"].shift(-horizon_bars) / df["close"] - 1
        cost = 2 * costs_for(sym).per_side()
        for feat in ("funding", "oi_chg", "taker_imb"):
            d = df[["t_close", feat, "fwd"]].dropna().reset_index(drop=True)
            key = f"{sym} {feat}"
            if len(d) < 300:
                res[key] = {"rows": len(d), "verdict": f"insufficient data ({len(d)} aligned hours); collection continues"}
                continue
            cut = int(len(d) * 0.6)
            dev, test = d.iloc[:cut], d.iloc[cut:]
            ic_dev = spearmanr(dev[feat], dev["fwd"]).statistic
            sign = 1 if ic_dev >= 0 else -1
            hi, lo = dev[feat].quantile(0.8), dev[feat].quantile(0.2)
            pos = np.where(test[feat] >= hi, sign, np.where(test[feat] <= lo, -sign, 0))
            idx, last = [], -1
            for i in np.flatnonzero(pos):
                if i >= last + horizon_bars:   # non-overlapping holds
                    idx.append(i)
                    last = i
            idx = np.array(idx, int)
            net = pos[idx] * test["fwd"].to_numpy()[idx] - cost
            b = bootstrap_mean(net) if len(net) else {"mean": 0.0, "lo": float("nan"), "hi": float("nan")}
            ok = len(net) >= MIN_TEST_TRADES and b["lo"] > 0
            res[key] = {"rows": len(d), "from": pd.to_datetime(int(d["t_close"].iat[0]), unit="ms", utc=True).isoformat(),
                        "ic_dev": float(ic_dev), "ic_test": float(spearmanr(test[feat], test["fwd"]).statistic),
                        "test_trades": int(len(net)), "mean_net": b["mean"], "ci": [b["lo"], b["hi"]], "cost_rt": cost,
                        "verdict": "candidate: edge after costs" if ok else
                        ("no edge after costs" if len(net) >= MIN_TEST_TRADES else
                         f"insufficient: {len(net)} test trades < {MIN_TEST_TRADES}")}
    return res
