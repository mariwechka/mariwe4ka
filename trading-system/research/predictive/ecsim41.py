"""Stage 41 addendum: separate research simulator of OKX Event Contracts (Up/Down 5 and 15 min) vs the virtual
Fixed Time laboratory rule, on the same contract windows. The Fixed Time Engine is not touched.

Documented rule (OKX help pages, checked against the public markets endpoint): strike = OKX index at the window start,
settlement = mean of the per-second index closes over the last 30 s (5 min) or 60 s (15 min), settlement >= strike -> Up.
A share pays 1 USDT; its price is set by the contract order book. Taker fee per share = K1 * P * (1 - P) with K1 = 0.045
(derived from OKX's fee notice table, not stated as a formula there); settlement fee waived (notice of 29.04.2026; the FAQ
still mentions one, so a sensitivity with a winner fee is reported).

Prices are never invented: an entry needs a real contract trade on that side in the first minute of the window
(VWAP of buyer-initiated trades for Up; 1 - VWAP of seller-initiated trades for Down, i.e. selling the Up share).
Predictions are the out-of-sample walk-forward predictions of the stage 41 development folds.

  python -m research.predictive.ecsim41 prefetch EVENTS_DB TICKS.json      (network; outside the offline research job)
  python -m research.predictive.ecsim41 DEV_ROOT FOLD_DIR EVENTS_DB OUT.json MODELS(+) TICKS.json
"""
import json
import pickle
import sqlite3
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from research.fixed_lab import DEADLINE, DELAY
from research.fixed_time import SETTLE_WINDOW_MS
from research.predictive import research as R
from research.predictive.ai41 import load
from research.predictive.features import HORIZONS, MINUTE

LAB_PAYOUT, K1, WINNER_FEE_SENS = .85, .045, .02
DUR = {"5MIN": 5, "15MIN": 15}
URL = "https://www.okx.com/api/v5/market/history-trades"


def fill(client, symbol, lo, hi):
    """Earliest spot fill (ts, px) in [lo, hi] from OKX history, or None."""
    for attempt in range(5):
        r = client.get(URL, params={"instId": symbol, "type": 2, "after": hi + 1, "limit": 100})
        if r.status_code == 429:
            time.sleep(1 + attempt)
            continue
        r.raise_for_status()
        rows = [(int(x["ts"]), float(x["px"])) for x in r.json()["data"] if int(x["ts"]) >= lo]
        return min(rows) if rows else None
    raise RuntimeError("rate limited")


def ec_pnl(win, cost, winner_fee=0.):
    """P&L of 1 USDT spent on shares at `cost` (taker), paid 1 per share if right."""
    shares = 1 / (cost * (1 + K1 * (1 - cost)))  # 1 USDT covers price plus taker fee
    return (shares * (1 - winner_fee) if win else 0.) - 1


def windows(db):
    m = pd.read_sql_query("""SELECT inst, series, exp_ms, strike, settle, outcome, disputed, prices_fetched
        FROM markets WHERE state='expired' AND series LIKE '%UPDOWN%' AND (series LIKE '%-5MIN' OR series LIKE '%-15MIN')""", db)
    m["symbol"] = m.series.str.split("-").str[0] + "-USDT"
    m["h"] = m.series.str.split("-").str[-1].map(DUR)
    m["start"] = m.exp_ms - m.h * MINUTE
    m["up"] = m.outcome == "1"
    return m


def entry_prices(db, inst, start):
    t = pd.read_sql_query("SELECT ts, px, sz, side FROM trades WHERE inst=? AND ts>=? AND ts<?", db,
                          params=(inst, start, start + MINUTE))
    out = {}
    for side, col in (("UP", "buy"), ("DOWN", "sell")):
        s = t[t.side == col]
        if len(s) and s.sz.sum() > 0:
            vwap = float((s.px * s.sz).sum() / s.sz.sum())
            out[side] = (vwap if side == "UP" else 1 - vwap, float(s.sz.sum()))
    return out


def predictions(dev_root, fold_dir, models):
    panel = load(dev_root)
    parts = []
    for f in sorted(Path(fold_dir).glob("fold-*.pkl")):
        fold = pickle.load(open(f, "rb"))
        te = R.rows(panel, fold["test"], embargo=False)
        key = panel.loc[te, ["ts", "symbol"]].reset_index(drop=True)
        for m in models:
            c = Path(fold_dir) / f"{f.stem}-cache" / f"{m}.pkl"
            if not c.is_file():
                continue
            p = pickle.load(open(c, "rb"))["preds"][m]
            for h in (5, 15):
                parts.append(key.assign(model=m, h=h, p_up=p[:, HORIZONS.index(h)]))
    pr = pd.concat(parts)
    pr["start"] = pr.ts + MINUTE  # features of the bar that closes at the window start
    return pr.drop(columns="ts")


def summarize(rows, kind):
    out = {}
    for (m, pol), g in rows.groupby(["model", "policy"]):
        cand = len(g)
        ex = g[g.executed]
        pnl = ex.pnl.to_numpy()
        d = {"candidates": cand, "executed": len(ex), "not_executed_share": round(1 - len(ex) / cand, 4) if cand else None,
             "accuracy": round(float(ex.win.mean()), 4) if len(ex) else None,
             "ev_per_usdt": round(float(pnl.mean()), 4) if len(ex) else None, "net_usdt_per_1usdt_stake": round(float(pnl.sum()), 3)}
        if kind == "ec" and len(ex):
            d["fee_impact"] = round(float((ex.pnl_nofee - ex.pnl).sum()), 3)
            d["price_impact_vs_050"] = round(float((ex.pnl_at_050 - ex.pnl).sum()), 3)
            d["net_with_2pct_winner_fee"] = round(float(ex.pnl_winner_fee.sum()), 3)
            d["mean_entry_cost"] = round(float(ex.cost.mean()), 4)
        if len(ex) >= 10:
            d["p_ev_positive_bootstrap"] = round(float(np.mean(
                [np.random.default_rng(i).choice(pnl, len(pnl)).mean() > 0 for i in range(1000)])), 3)
            d["p_lose_half_48h_min_stake"] = ruin(pnl, g)
        out[f"{m}|{pol}"] = d
    return out


def ruin(pnl, g, start=10., stake=1., hours=48, paths=2000):
    """Share of bootstrap paths of 48 h (observed signal rate) that fall to half of 10 USDT with the 1 USDT minimum stake."""
    span_h = max((g.start.max() - g.start.min()) / 3.6e6, 1)
    n = max(int(round(len(pnl) / span_h * hours)), 1)
    rng = np.random.default_rng(41)
    paths_ = start + np.cumsum(rng.choice(pnl, (paths, n)) * stake, axis=1)
    return round(float((paths_.min(axis=1) <= start / 2).mean()), 4)


def prefetch(events_db, out):
    """Lab-rule spot fills (entry 0.1-1.8 s after the window start, settlement 0-2 s after expiry) of every priced window."""
    db = sqlite3.connect(f"file:{events_db}?mode=ro", uri=True)
    w = windows(db)
    w = w[w.prices_fetched == 1]
    path = Path(out)
    ticks = json.loads(path.read_text()) if path.is_file() else {}
    client = httpx.Client(timeout=15, headers={"User-Agent": "ats-research/41"})
    for r in w.itertuples():
        k = f"{r.symbol}|{r.start}|{r.h}"
        if k in ticks:
            continue
        e = fill(client, r.symbol, r.start + DELAY, r.start + DEADLINE)
        x = fill(client, r.symbol, r.exp_ms, r.exp_ms + SETTLE_WINDOW_MS) if e else None
        ticks[k] = [e, x]
        time.sleep(.12)
        if len(ticks) % 200 == 0:
            path.write_text(json.dumps(ticks))
    path.write_text(json.dumps(ticks))
    print("windows", len(ticks))


def main(dev_root, fold_dir, events_db, out, models, ticks_path):
    models = models.split("+")
    db = sqlite3.connect(f"file:{events_db}?mode=ro", uri=True)
    w = windows(db)
    pr = predictions(dev_root, fold_dir, models)
    j = w.merge(pr, on=["symbol", "h", "start"])
    res = {"windows_total": len(w), "windows_with_oos_prediction": int(j.inst.nunique()),
           "period": [int(j.start.min()), int(j.start.max())] if len(j) else None,
           "ties_settle_eq_strike": int((w.settle == w.strike).sum()), "disputed": int(w.disputed.sum()),
           "up_share_all_windows": round(float(w.up.mean()), 4)}
    # 1) direction under the documented rule, every window with an out-of-sample prediction (no prices needed)
    res["direction_real_rule"] = {f"{m}|{h}": {"n": len(g), "accuracy": round(float(((g.p_up >= .5) == g.up).mean()), 4)}
                                  for (m, h), g in j.groupby(["model", "h"])}
    # 2) economics where the contract's own trades exist (OKX serves them about two days)
    priced = j[j.prices_fetched == 1].copy()
    ec_rows, lab_rows = [], []
    ticks = json.loads(Path(ticks_path).read_text())
    for r in priced.itertuples():
        side = "UP" if r.p_up >= .5 else "DOWN"
        p = max(r.p_up, 1 - r.p_up)
        prices = entry_prices(db, r.inst, r.start)
        cost = prices.get(side, (None,))[0]
        win = (side == "UP") == r.up
        for pol in ("all", "ev"):
            take_ec = pol == "all" or (cost is not None and p - cost * (1 + K1 * (1 - cost)) > 0)
            take_lab = pol == "all" or p * LAB_PAYOUT - (1 - p) > 0
            if take_ec:
                ok = cost is not None and 0 < cost < 1
                ec_rows.append({"model": r.model, "policy": f"{pol}|{r.h}", "start": r.start, "executed": ok, "win": win,
                                "cost": cost, "pnl": ec_pnl(win, cost) if ok else 0.,
                                "pnl_nofee": ((1 / cost if win else 0) - 1) if ok else 0.,
                                "pnl_at_050": ec_pnl(win, .5) if ok else 0.,
                                "pnl_winner_fee": ec_pnl(win, cost, WINNER_FEE_SENS) if ok else 0.})
            if take_lab:
                k = f"{r.symbol}|{r.start}|{r.h}"
                if k not in ticks:  # window priced after the prefetch: left out rather than guessed
                    continue
                e, x = ticks[k]
                ok = bool(e and x) and x[1] != e[1]
                lwin = ok and ((x[1] > e[1]) == (side == "UP"))
                lab_rows.append({"model": r.model, "policy": f"{pol}|{r.h}", "start": r.start, "executed": ok, "win": lwin,
                                 "pnl": (LAB_PAYOUT if lwin else -1.) if ok else 0.,
                                 "void": "no_entry_trade" if not e else ("no_settle_trade" if not x else
                                                                         ("flat" if x[1] == e[1] else None))})
    ec, lab = pd.DataFrame(ec_rows), pd.DataFrame(lab_rows)
    res["priced_windows"] = int(priced.inst.nunique())
    res["event_contracts"] = summarize(ec, "ec") if len(ec) else {}
    res["fixed_time_lab_rule"] = summarize(lab, "lab") if len(lab) else {}
    res["lab_void_reasons"] = lab.void.value_counts().to_dict() if len(lab) else {}
    res["note"] = ("Same windows, same out-of-sample predictions. Event-contract costs are VWAPs of real contract trades in "
                   "the first minute; a side without trades counts as not executed. Small sample: OKX keeps contract "
                   "prices about two days; the collector keeps archiving them. Policy 'all' is the causal comparison. "
                   "Policy 'ev' (event contracts) filters on that first-minute price, which is not known at the "
                   "decision time: it is look-ahead, reported for reference only and never as evidence.")
    Path(out).write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k not in ("event_contracts", "fixed_time_lab_rule")}, indent=1))


if __name__ == "__main__":
    if sys.argv[1] == "prefetch":
        prefetch(*sys.argv[2:4])
    else:
        main(*sys.argv[1:7])
