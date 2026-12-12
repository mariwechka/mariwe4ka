"""Stage 41 summary of ai41 folds: probability quality, trades, day-block bootstrap, Holm screening.
    python -m research.predictive.summ41 FOLD_DIR OUT.json [dev|replication] [NOMINATED_JSON]
"""
import json
import pickle
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

from research.predictive.ai41 import NETS, POLICIES, SINGLE_H
from research.predictive.features import HORIZONS
from research.predictive.research import DAY, SYMBOLS, trade_stats

CANDIDATES = NETS + ("p1_chronos", "r1_hmm_rf", "m1_moe")
REFERENCE = "random_forest"


def boot_p(trades, n=20000, seed=41):
    """One-sided day-block bootstrap p-value of mean result per trade <= 0."""
    r = np.array([t[4] for t in trades], float)
    ts = np.array([t[0] for t in trades])
    ok = np.isfinite(r)
    r, ts = r[ok], ts[ok]
    days = ts // DAY
    uniq = np.unique(days)
    if len(uniq) < 8:
        return None
    tot = np.array([r[days == d].sum() for d in uniq])
    cnt = np.array([(days == d).sum() for d in uniq])
    idx = np.random.default_rng(seed).integers(0, len(uniq), (n, len(uniq)))
    means = tot[idx].sum(1) / np.maximum(cnt[idx].sum(1), 1)
    return float((means <= 0).mean())


def holm(pvals):
    keys = sorted((k for k, p in pvals.items() if p is not None), key=lambda k: pvals[k])
    m, out, running = len(keys), {}, 0.
    for i, k in enumerate(keys):
        running = max(running, min(1., (m - i) * pvals[k]))
        out[k] = running
    return out


def load(fold_dir):
    folds = []
    for f in sorted(Path(fold_dir).glob("fold-*.pkl"), key=lambda p: int(p.stem.split("-")[1])):
        folds.append(pickle.loads(f.read_bytes()))
    return folds


def prob_summary(folds):
    acc = defaultdict(lambda: defaultdict(float))
    by_h = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    for f in folds:
        for (m, h), v in f["metrics"].items():
            if not v:
                continue
            n = v["n"]
            for k in ("accuracy", "brier", "brier_climatology", "logloss", "ece"):
                acc[m][k] += v[k] * n
                by_h[m][h][k] += v[k] * n
            acc[m]["n"] += n
            by_h[m][h]["n"] += n
    out = {}
    for m, v in acc.items():
        n = v.pop("n")
        out[m] = {k: x / n for k, x in v.items()}
        out[m]["n"] = int(n)
        out[m]["brier_skill"] = 1 - out[m]["brier"] / out[m]["brier_climatology"]
        out[m]["by_horizon"] = {str(h): {k: (x / hv["n"] if k != "n" else int(x)) for k, x in hv.items()}
                                for h, hv in sorted(by_h[m].items())}
    return out


def trade_summary(folds, models):
    pooled = defaultdict(list)
    for f in folds:
        for key, tr in f["trades"].items():
            if key[0] in models:
                pooled[key] += tr
    stats = {}
    for key, tr in pooled.items():
        s = trade_stats(tr, boot=20000)
        s["p_value"] = boot_p(tr) if s.get("trades") else None
        per_sym = {}
        for si, sym in enumerate(SYMBOLS):
            r = np.array([t[4] for t in tr if t[1] == si], float)
            r = r[np.isfinite(r)]
            per_sym[sym] = {"trades": int(len(r)), "net_units": float(r.sum())}
        s["by_symbol"] = per_sym
        s["by_expiry"] = {str(h): int(sum(1 for t in tr if t[2] == h)) for h in HORIZONS}
        stats[f"{key[0]}|{key[1]}"] = s
    return stats


def dist_summary(folds):
    out = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    for f in folds:
        for m, dm in f["dist"].items():
            for h, v in dm.items():
                n = v["n"]
                for k, x in v.items():
                    if k != "n":
                        out[m][h][k] += x * n
                out[m][h]["n"] += n
    return {m: {str(h): {k: (x / v["n"] if k != "n" else int(x)) for k, x in v.items()} for h, v in sorted(hv.items())}
            for m, hv in out.items()}


def regime_summary(folds):
    share = np.zeros(4)
    acc = defaultdict(list)
    experts = defaultdict(lambda: np.zeros(6))
    for f in folds:
        r = f.get("regime") or {}
        if "state_share" in r:
            share += np.array(r["state_share"])
        for m in ("random_forest", "r1_hmm_rf", "m1_moe"):
            if m in r:
                acc[m].append(r[m])
        for k, v in (r.get("moe_expert_by_state") or {}).items():
            experts[int(k)] += np.array(v)
    return {"state_share": (share / share.sum()).tolist() if share.sum() else None,
            "accuracy_h10_by_state_fold_mean": {m: np.nanmean(np.array(v, float), axis=0).tolist() for m, v in acc.items()},
            "note": "HMM state numbers are re-learned in every fold, so the per-state averages mix different "
                    "regimes; the pooled model results are the decisive comparison",
            "moe_dominant_expert_by_state": {k: v.tolist() for k, v in experts.items()}}


def main(fold_dir, out, kind="dev", nominated=None):
    folds = load(fold_dir)
    models = sorted({k[0] for f in folds for k in f["trades"]})
    probs = prob_summary(folds)
    trades = trade_summary(folds, models)
    if kind == "dev":
        keys = [f"{m}|{p}" for m in CANDIDATES if m in models for p in POLICIES]
    else:  # replication: only the model/policy pairs nominated on development
        keys = list(nominated or [])
    pv = {k: trades.get(k, {}).get("p_value") for k in keys}
    adj = holm(pv)
    screen = {}
    for key, padj in adj.items():
        m, pol = key.split("|")
        s, ref = trades[key], trades.get(f"{REFERENCE}|{pol}", {})
        npt, ref_npt = s.get("net_per_trade"), ref.get("net_per_trade")
        rules = {"trades": s["trades"] >= (300 if kind == "dev" else 150),
                 "beats_rf": npt is not None and (ref_npt is None or npt > ref_npt),
                 "brier_below_climatology": probs[m]["brier"] < probs[m]["brier_climatology"],
                 "holm_significant": padj < .05}
        if kind != "dev":
            rules["positive_on_2_of_3_symbols"] = sum(v["net_units"] > 0 for v in s["by_symbol"].values()) >= 2
            rules.pop("beats_rf")
        screen[key] = {"p_value": s["p_value"], "p_holm": padj, "net_per_trade": npt, "trades": s["trades"],
                       "rf_net_per_trade": ref_npt, "rules": rules, "passed": all(rules.values())}
    joint_vs_separate = {}
    for h in SINGLE_H:
        a = probs.get("n1_gru", {}).get("by_horizon", {}).get(str(h))
        b = probs.get("n2_gru_single", {}).get("by_horizon", {}).get(str(h))
        joint_vs_separate[str(h)] = {"joint_brier": a and a["brier"], "separate_brier": b and b["brier"],
                                     "joint_trades": trades.get(f"n1_gru|h{h}", {}),
                                     "separate_trades": trades.get(f"n2_gru_single|h{h}", {})}
    result = {"kind": kind, "folds": [f["fold"] for f in folds], "models": models, "probabilities": probs,
              "trades": trades, "distribution": dist_summary(folds), "regimes": regime_summary(folds),
              "screening": screen, "nominated": sorted({k for k, v in screen.items() if v["passed"]}),
              "joint_vs_separate": joint_vs_separate,
              "timing_s": {m: float(np.mean([f["timing"].get(m, np.nan) for f in folds])) for m in models}}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=1, default=float)
    return result


if __name__ == "__main__":
    nom = json.load(open(sys.argv[4]))["nominated"] if len(sys.argv) > 4 else None
    r = main(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "dev", nom)
    print(json.dumps({"nominated": r["nominated"], "folds": r["folds"]}, indent=1))
