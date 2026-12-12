"""Walk-forward research exactly as registered in protocol.py. Run: python -m research.predictive.research DATA OUT"""
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from research.predictive.features import ALL_FEATURES, FAMILIES, HORIZONS, MINUTE, build, labels
from research.predictive.protocol import PROTOCOL, digest

DAY = 1440 * MINUTE
SYMBOLS = ("BTC-USDT", "ETH-USDT", "SOL-USDT")
P = PROTOCOL
EV_MIN = P["decision"]["ev_threshold"]
PAYOUT = P["decision"]["payout"]
WF = P["walk_forward"]
AR_LAGS = [f"lag{i}" for i in range(15)]
MODELS = ("logistic", "random_forest", "lightgbm", "xgboost", "catboost", "ar_logit")
ENSEMBLE_OF = ("logistic", "lightgbm", "xgboost", "catboost")
BASELINES = ("random", "always_up", "always_down", "trend", "reversion")
PANEL = None  # filled before forking workers


# ---------- data ----------
def load_panel(root):
    root = Path(root)
    okx = {s: pd.read_parquet(root / f"okx-{s}.parquet") for s in SYMBOLS}
    binance = {s: pd.read_parquet(root / f"binance-{s}.parquet") for s in SYMBOLS}
    features = build(okx, binance)
    parts = []
    for s, f in features.items():
        g = f.copy()
        close = okx[s].set_index("ts")["close"].reindex(g.index)
        r1 = np.log(close).diff()
        for i in range(15):
            g[f"lag{i}"] = r1.shift(i)
        okx_grid = okx[s].set_index("ts").reindex(g.index)
        for h in HORIZONS:
            y, flat = labels(okx_grid, h)
            g[f"y{h}"], g[f"flat{h}"] = y, flat
        g["symbol"] = s
        parts.append(g)
    panel = pd.concat(parts).reset_index()
    for c in ALL_FEATURES + AR_LAGS:
        panel[c] = panel[c].astype("float32")
    return panel


# ---------- models ----------
def factory(name, n_jobs=2):
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    if name in ("logistic", "ar_logit"):
        return make_pipeline(StandardScaler(), LogisticRegression(C=.1, max_iter=500))
    if name == "random_forest":
        from sklearn.ensemble import RandomForestClassifier
        return RandomForestClassifier(200, max_depth=6, min_samples_leaf=200, n_jobs=n_jobs, random_state=38)
    if name == "lightgbm":
        from lightgbm import LGBMClassifier
        return LGBMClassifier(n_estimators=300, learning_rate=.03, num_leaves=15, min_child_samples=200,
                              subsample=.8, subsample_freq=1, colsample_bytree=.8, n_jobs=n_jobs, verbosity=-1,
                              random_state=38)
    if name == "xgboost":
        from xgboost import XGBClassifier
        return XGBClassifier(n_estimators=300, max_depth=4, learning_rate=.03, min_child_weight=50, subsample=.8,
                             colsample_bytree=.8, n_jobs=n_jobs, random_state=38, verbosity=0)
    if name == "catboost":
        from catboost import CatBoostClassifier
        return CatBoostClassifier(iterations=300, depth=4, learning_rate=.05, verbose=False, thread_count=n_jobs,
                                  allow_writing_files=False, random_seed=38)
    raise KeyError(name)


def columns_for(name, drop_family=None):
    if name == "ar_logit":
        return AR_LAGS
    cols = ALL_FEATURES
    if drop_family:
        cols = [c for c in cols if c not in FAMILIES[drop_family]]
    return cols


def platt(raw, y):
    from sklearn.linear_model import LogisticRegression
    z = np.log(np.clip(raw, 1e-6, 1 - 1e-6) / np.clip(1 - raw, 1e-6, 1)).reshape(-1, 1)
    fit = LogisticRegression(C=1e6, max_iter=200).fit(z, y)
    return float(fit.coef_[0, 0]), float(fit.intercept_[0])


def apply_platt(raw, ab):
    z = np.log(np.clip(raw, 1e-6, 1 - 1e-6) / np.clip(1 - raw, 1e-6, 1))
    return 1 / (1 + np.exp(-(ab[0] * z + ab[1])))


# ---------- windows ----------
def windows(start, fold, test_days=None):
    t0 = start + fold * WF["step_days"] * DAY
    train = (t0, t0 + WF["train_days"] * DAY)
    cal = (train[1], train[1] + WF["calibration_days"] * DAY)
    test = (cal[1], cal[1] + (test_days or WF["test_days"]) * DAY)
    return train, cal, test


def rows(panel, span, every=1, embargo=True):
    lo, hi = span
    hi = hi - (WF["embargo_minutes"] * MINUTE if embargo else 0)  # labels of the last rows reach into the next window
    m = (panel.ts >= lo) & (panel.ts < hi)
    if every > 1:
        m &= (panel.ts // MINUTE) % every == 0
    return panel.index[m]


# ---------- scoring ----------
def finite(frame, cols):
    return np.isfinite(frame[cols].to_numpy(np.float64)).all(axis=1)


def fit_predict(name, panel, tr, ca, te, h, drop_family=None):
    """Calibrated P(UP) on test rows; NaN where inputs are missing."""
    cols = columns_for(name, drop_family)
    y = f"y{h}"
    trf = panel.loc[tr]
    trf = trf[finite(trf, cols) & trf[y].notna()]
    caf = panel.loc[ca]
    caf = caf[finite(caf, cols) & caf[y].notna()]
    model = factory(name).fit(trf[cols].to_numpy(np.float32), trf[y].to_numpy(int))
    ab = platt(model.predict_proba(caf[cols].to_numpy(np.float32))[:, 1], caf[y].to_numpy(int))
    tef = panel.loc[te]
    ok = finite(tef, cols)
    out = np.full(len(te), np.nan)
    if ok.any():
        out[ok] = apply_platt(model.predict_proba(tef.loc[ok, cols].to_numpy(np.float32))[:, 1], ab)
    return out, model, ab, cols


def baseline(name, frame, h):
    rng = np.random.default_rng(38 + h)
    if name == "random":
        return rng.integers(0, 2, len(frame)).astype(float)
    if name == "always_up":
        return np.ones(len(frame))
    if name == "always_down":
        return np.zeros(len(frame))
    if name == "trend":
        return (frame["roc15"].to_numpy() > 0).astype(float)
    if name == "reversion":
        return (frame["sma_gap_20"].to_numpy() < 0).astype(float)
    raise KeyError(name)


def prob_metrics(p, y):
    ok = np.isfinite(p) & np.isfinite(y)
    p, y = p[ok], y[ok]
    if not len(y):
        return {}
    clim = y.mean()
    brier, base = float(((p - y) ** 2).mean()), float(((clim - y) ** 2).mean())
    pc = np.clip(p, 1e-6, 1 - 1e-6)
    logloss = float(-(y * np.log(pc) + (1 - y) * np.log(1 - pc)).mean())
    bins = np.minimum((p * 10).astype(int), 9)
    ece = float(sum(abs(p[bins == b].mean() - y[bins == b].mean()) * (bins == b).mean() for b in range(10) if (bins == b).any()))
    acc = float(((p >= .5) == (y == 1)).mean())
    return dict(n=int(len(y)), accuracy=acc, brier=brier, brier_climatology=base, logloss=logloss, ece=ece)


def outcome(direction_up, y, flat):
    """Per-stake result: +payout, -1, 0 for FLAT; NaN when the label is unavailable (VOID)."""
    res = np.where(flat, 0., np.where(np.isnan(y), np.nan, np.where((y == 1) == direction_up, PAYOUT, -1.)))
    return res


def simulate(ts, p_up, y, flat, pflat, horizons_allowed, payout=PAYOUT, conflict=None):
    """One account, one open contract. ts: (T,), p_up/y/flat: (T, S, H). Returns list of trades."""
    pdir = np.maximum(p_up, 1 - p_up)
    win, lose = pdir * (1 - pflat), (1 - pdir) * (1 - pflat)
    ev = payout * win - lose
    mask = np.zeros(ev.shape[2], bool)
    mask[horizons_allowed] = True
    ev = np.where(mask[None, None, :] & np.isfinite(ev), ev, -np.inf)
    if conflict is not None:
        ev = np.where(conflict, -np.inf, ev)
    trades, busy = [], -1
    flat_idx = ev.reshape(len(ts), -1)
    best = flat_idx.argmax(axis=1)
    best_ev = flat_idx.max(axis=1)
    H = ev.shape[2]
    for t in range(len(ts)):
        if t < busy or best_ev[t] <= EV_MIN:
            continue
        s, hi = divmod(best[t], H)
        h = HORIZONS[hi]
        up = p_up[t, s, hi] >= .5
        r = np.where(flat[t, s, hi], 0., np.nan if np.isnan(y[t, s, hi]) else (payout if (y[t, s, hi] == 1) == up else -1.))
        trades.append((int(ts[t]), s, h, float(best_ev[t]), float(r), bool(up)))
        busy = t + h
    return trades


def trade_stats(trades, adjustment=1, boot=20000):
    if not trades:
        return dict(trades=0)
    ts = np.array([t[0] for t in trades])
    r = np.array([t[4] for t in trades])
    void = np.isnan(r)
    ts, r = ts[~void], r[~void]
    wins, losses = int((r > 0).sum()), int((r < 0).sum())
    equity = 10 + .10 * np.r_[0, np.cumsum(r)]
    dd = float(np.max(1 - equity / np.maximum.accumulate(equity)))
    lower = None
    days = ts // DAY
    uniq = np.unique(days)
    if len(uniq) >= 8 and len(r):
        totals = np.array([r[days == d].sum() for d in uniq])
        counts = np.array([(days == d).sum() for d in uniq])
        idx = np.random.default_rng(38).integers(0, len(uniq), (boot, len(uniq)))
        means = totals[idx].sum(axis=1) / np.maximum(counts[idx].sum(axis=1), 1)
        lower = float(np.quantile(means, .05 / adjustment))
    gain, loss = r[r > 0].sum(), -r[r < 0].sum()
    return dict(trades=int(len(r)), voids=int(void.sum()), wins=wins, losses=losses, flats=int((r == 0).sum()),
                accuracy=wins / (wins + losses) if wins + losses else None, net_units=float(r.sum()),
                net_per_trade=float(r.mean()) if len(r) else None, profit_factor=float(gain / loss) if loss else None,
                max_drawdown=dd, lower_bound=lower, days=int(len(uniq)))


# ---------- one fold ----------
def cube(frame_idx, panel, values):
    """Arrange per-row values into (T, S, H) by minute."""
    sub = panel.loc[frame_idx, ["ts", "symbol"]]
    ts = np.sort(sub.ts.unique())
    t_pos = np.searchsorted(ts, sub.ts.to_numpy())
    s_pos = sub.symbol.map({s: i for i, s in enumerate(SYMBOLS)}).to_numpy()
    out = {}
    for key, per_h in values.items():
        arr = np.full((len(ts), len(SYMBOLS), len(HORIZONS)), np.nan)
        for hi, v in enumerate(per_h):
            arr[t_pos, s_pos, hi] = v
        out[key] = arr
    return ts, out


def run_fold(args):
    start, fold, test_days, with_ablation = args
    panel = PANEL
    tr_span, ca_span, te_span = windows(start, fold, test_days)
    tr = rows(panel, tr_span, WF["train_every_nth_minute"])
    ca = rows(panel, ca_span)
    te = rows(panel, te_span, embargo=False)
    tef = panel.loc[te]
    preds = {m: [] for m in MODELS + ("ensemble",) + BASELINES}
    ys, flats, pflat = [], [], np.zeros((len(SYMBOLS), len(HORIZONS)))
    metrics, ablation = {}, {}
    for hi, h in enumerate(HORIZONS):
        trf = panel.loc[tr]
        for si, s in enumerate(SYMBOLS):
            sel = trf[trf.symbol == s]
            avail = sel[f"y{h}"].notna() | sel[f"flat{h}"]
            pflat[si, hi] = float(sel.loc[avail, f"flat{h}"].mean()) if avail.any() else 0.
        y = tef[f"y{h}"].to_numpy(float)
        ys.append(y)
        flats.append(tef[f"flat{h}"].to_numpy(bool))
        for m in MODELS:
            p, *_ = fit_predict(m, panel, tr, ca, te, h)
            preds[m].append(p)
            metrics[(m, h)] = prob_metrics(p, y)
        ens = np.nanmean(np.vstack([preds[m][-1] for m in ENSEMBLE_OF]), axis=0)
        preds["ensemble"].append(ens)
        metrics[("ensemble", h)] = prob_metrics(ens, y)
        for b in BASELINES:
            p = baseline(b, tef, h)
            preds[b].append(p)
            metrics[(b, h)] = prob_metrics(p, y)
        if with_ablation and h in (1, 5, 10):
            for m in ("logistic", "lightgbm"):
                for fam in FAMILIES:
                    p, *_ = fit_predict(m, panel, tr, ca, te, h, drop_family=fam)
                    ablation[(m, h, fam)] = prob_metrics(p, y)
    ts, c = cube(te, panel, {"y": ys, "flat": flats, **{m: v for m, v in preds.items()}})
    c["flat"] = np.nan_to_num(c["flat"]).astype(bool)
    # conflict flags (same for every model; direction-dependent flags use each model's own direction later)
    tcols = {k: tef[k].to_numpy(float) for k in ("roc5", "delta5", "roc60", "ema_gap_9_21", "momentum_fade",
                                                 "breakout", "volume_ratio", "dist_high_atr", "dist_low_atr")}
    _, flags = cube(te, panel, {k: [v] * len(HORIZONS) for k, v in tcols.items()})
    regimes = tef[["ts", "symbol", "regime"]]
    trades, raw = {}, {}
    for m in MODELS + ("ensemble",):
        p = c[m]
        trades[(m, "adaptive")] = simulate(ts, p, c["y"], c["flat"], pflat[None], list(range(len(HORIZONS))))
        for hi, h in enumerate(HORIZONS):
            trades[(m, f"h{h}")] = simulate(ts, p, c["y"], c["flat"], pflat[None], [hi])
        up = p >= .5
        conflict = conflicts(flags, up)
        for name, flag in conflict.items():
            trades[(m, f"adaptive_skip_{name}")] = simulate(ts, p, c["y"], c["flat"], pflat[None],
                                                             list(range(len(HORIZONS))), conflict=flag)
        for pay in P["payout_scenarios"]:
            trades[(m, f"adaptive_payout_{int(pay * 100)}")] = simulate(ts, p, c["y"], c["flat"], pflat[None],
                                                                        list(range(len(HORIZONS))), payout=pay)
    for b in BASELINES:  # raw outcome of always trading the rule, every minute, per horizon
        for hi, h in enumerate(HORIZONS):
            r = outcome(c[b][:, :, hi] >= .5, c["y"][:, :, hi], c["flat"][:, :, hi])
            raw[(b, h)] = (float(np.nanmean(r)), int(np.isfinite(r).sum()))
    for m in MODELS + ("ensemble",):
        for hi, h in enumerate(HORIZONS):
            r = outcome(c[m][:, :, hi] >= .5, c["y"][:, :, hi], c["flat"][:, :, hi])
            r = np.where(np.isnan(c[m][:, :, hi]), np.nan, r)
            raw[(m, h)] = (float(np.nanmean(r)), int(np.isfinite(r).sum()))
    # regime-wise accuracy of raw direction (every minute), per model
    reg = {}
    tpos = np.searchsorted(ts, regimes.ts.to_numpy())
    spos = regimes.symbol.map({s: i for i, s in enumerate(SYMBOLS)}).to_numpy()
    rcube = np.full((len(ts), len(SYMBOLS)), None, dtype=object)
    rcube[tpos, spos] = regimes.regime.to_numpy()
    for m in MODELS + ("ensemble",) + BASELINES:
        for rname in pd.unique(regimes.regime.dropna()):
            sel = rcube == rname
            yy, pp = c["y"][sel], c[m][sel]
            ok = np.isfinite(yy) & np.isfinite(pp)
            reg[(m, rname)] = (int(((pp[ok] >= .5) == (yy[ok] == 1)).sum()), int(ok.sum()))
    return dict(fold=fold, test=te_span, metrics=metrics, ablation=ablation, trades=trades, raw=raw, regimes=reg,
                pflat=pflat.tolist())


def conflicts(flags, up):
    """Direction-aware conflict masks, shape (T, S, H)."""
    sgn = lambda a: np.sign(np.nan_to_num(a))
    return {
        "chart_vs_flow": sgn(flags["roc5"]) * sgn(flags["delta5"]) < 0,
        "trend_vs_fading_momentum": (sgn(flags["ema_gap_9_21"]) == sgn(flags["roc5"])) & (np.nan_to_num(flags["momentum_fade"]) < 0),
        "into_level": (up & (np.nan_to_num(flags["dist_high_atr"], nan=9) < .5)) | (~up & (np.nan_to_num(flags["dist_low_atr"], nan=9) < .5)),
        "weak_breakout": (np.nan_to_num(flags["breakout"]) != 0) & (np.nan_to_num(flags["volume_ratio"]) < 0),
        "short_vs_long": sgn(flags["roc5"]) * sgn(flags["roc60"]) < 0,
    }


# ---------- orchestration ----------
def merge(results, key):
    out = {}
    for r in results:
        for k, v in r[key].items():
            out.setdefault(k, []).append(v)
    return out


def main(data_root, out_root):
    global PANEL
    t0 = time.time()
    out = Path(out_root)
    out.mkdir(parents=True, exist_ok=True)
    PANEL = load_panel(data_root)
    start = int(PANEL.ts.min()) // DAY * DAY + DAY  # first full UTC day (feature warm-up inside it)
    end = int(PANEL.ts.max()) // DAY * DAY + DAY
    dev_end = start + P["data"]["development_days"] * DAY
    log = {"protocol": digest(), "start": start, "end": end, "dev_end": dev_end,
           "rows": int(len(PANEL)), "symbols": SYMBOLS}
    print("panel", len(PANEL), "rows", round(time.time() - t0), "s", flush=True)
    jobs = [(start, f, None, True) for f in range(WF["folds"])]
    workers = int(os.environ.get("WORKERS", "4"))
    if workers == 1:  # no fork: forking a process that already runs threads can deadlock
        dev = list(map(run_fold, jobs))
    else:
        with ProcessPoolExecutor(workers) as pool:
            dev = list(pool.map(run_fold, jobs))
    print("development done", round(time.time() - t0), "s", flush=True)
    dev_trades = merge(dev, "trades")
    dev_trades = {k: [t for fold in v for t in fold] for k, v in dev_trades.items()}
    dev_stats = {f"{m}|{pol}": trade_stats(t) for (m, pol), t in dev_trades.items()}
    # Screening (registered): trades >= 300, net per trade > 0, unadjusted lower bound > 0; at most 5.
    screened = sorted(((s["lower_bound"], k) for k, s in dev_stats.items()
                       if "_skip_" not in k and "_payout_" not in k and s.get("trades", 0) >= 300
                       and (s.get("net_per_trade") or 0) > 0 and (s.get("lower_bound") or -1) > 0), reverse=True)[:5]
    candidates = [k for _, k in screened]
    # Holdout: last 30 days, fit on the 60+10 days before it, scored once.
    hold = run_holdout(start, dev_end)
    hold_stats = {f"{m}|{pol}": trade_stats(t, adjustment=max(1, len(candidates)))
                  for (m, pol), t in hold["trades"].items()}
    promoted = []
    for k in candidates:
        s = hold_stats.get(k, {})
        m, pol = k.split("|")
        per_symbol = [sum(t[4] for t in hold["trades"][(m, pol)] if t[1] == i and np.isfinite(t[4])) for i in range(3)]
        hs = [int(pol[1:])] if pol.startswith("h") else list(HORIZONS)
        scored = [hold["metrics"].get((m, h)) or {} for h in hs]
        better = all(x.get("brier", 1) < x.get("brier_climatology", 0) for x in scored)
        ok = (s.get("trades", 0) >= 150 and (s.get("lower_bound") or -1) > 0 and s["max_drawdown"] <= .20
              and sum(x > 0 for x in per_symbol) >= 2 and better)
        promoted.append({"key": k, "holdout": s, "per_symbol_net": per_symbol, "promoted": bool(ok)})
    result = dict(log, seconds=round(time.time() - t0), candidates=candidates, promotion=promoted,
                  development={"policies": dev_stats,
                               "metrics": summarize_metrics(merge(dev, "metrics")),
                               "raw": summarize_raw(merge(dev, "raw")),
                               "ablation": summarize_metrics(merge(dev, "ablation")),
                               "regimes": summarize_regimes(merge(dev, "regimes")),
                               "regimes_by_half": regime_halves(dev)},
                  holdout={"policies": hold_stats, "metrics": summarize_metrics({k: [v] for k, v in hold["metrics"].items()}),
                           "raw": summarize_raw({k: [v] for k, v in hold["raw"].items()})})
    (out / "research.json").write_text(json.dumps(result, indent=1, default=float), encoding="utf-8")
    trades_out = [dict(model=m, policy=pol, ts=t[0], symbol=SYMBOLS[t[1]], h=t[2], ev=t[3], result=t[4], up=t[5], period="development")
                  for (m, pol), tl in dev_trades.items() if pol == "adaptive" for t in tl]
    trades_out += [dict(model=m, policy=pol, ts=t[0], symbol=SYMBOLS[t[1]], h=t[2], ev=t[3], result=t[4], up=t[5], period="holdout")
                   for (m, pol), tl in hold["trades"].items() if pol == "adaptive" for t in tl]
    pd.DataFrame(trades_out).to_parquet(out / "trades.parquet", index=False)
    print("done", round(time.time() - t0), "s; candidates", candidates, flush=True)
    return result


def run_holdout(start, dev_end):
    """Train on the 60 days and calibrate on the 10 days that precede the holdout."""
    first = (dev_end - (WF["train_days"] + WF["calibration_days"]) * DAY - start) / (WF["step_days"] * DAY)
    return run_fold((start, first, P["data"]["holdout_days"], False))


def summarize_metrics(merged):
    out = {}
    for key, folds in merged.items():
        folds = [f for f in folds if f]
        if not folds:
            continue
        n = sum(f["n"] for f in folds)
        out["|".join(map(str, key))] = {k: (n if k == "n" else sum(f[k] * f["n"] for f in folds) / n) for k in folds[0]}
    return out


def summarize_raw(merged):
    out = {}
    for key, folds in merged.items():
        n = sum(c for _, c in folds)
        out["|".join(map(str, key))] = {"net_per_sample": sum(v * c for v, c in folds if c) / n if n else None, "n": n}
    return out


def summarize_regimes(merged):
    out = {}
    for (m, r), folds in merged.items():
        hits, n = sum(a for a, _ in folds), sum(b for _, b in folds)
        out[f"{m}|{r}"] = {"accuracy": hits / n if n else None, "n": n}
    return out


def regime_halves(dev):
    half = len(dev) // 2
    return {"first": summarize_regimes(merge(dev[:half], "regimes")),
            "second": summarize_regimes(merge(dev[half:], "regimes"))}


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
