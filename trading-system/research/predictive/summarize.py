"""Compact research.json into results.json for the dashboard and add the Monte Carlo of the best policy.

Run: python -m research.predictive.summarize OUT_DIR  (reads OUT_DIR/research.json and OUT_DIR/trades.parquet)
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from research.predictive.features import HORIZONS
from research.predictive.montecarlo import simulate

DAY = 86_400_000
day = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")


def main(out, paths=20000):
    out = Path(out)
    res = json.loads((out / "research.json").read_text(encoding="utf-8"))
    dev, hold = res["development"], res["holdout"]
    promoted = [p for p in res["promotion"] if p["promoted"]]
    keys = [k for k in dev["policies"] if k.endswith("|adaptive") or k in res["candidates"]]
    models = []
    for k in sorted(keys, key=lambda k: -(dev["policies"][k].get("net_per_trade") or -9)):
        m, pol = k.split("|")
        models.append({"model": m, "policy": pol, "development": dev["policies"][k],
                       "holdout": hold["policies"].get(k) if k in res["candidates"] else None,
                       "promoted": any(p["key"] == k for p in promoted)})
    horizons = []
    for h in HORIZONS:
        rows = [(k.split("|")[0], v) for k, v in dev["metrics"].items() if k.endswith(f"|{h}") and k.count("|") == 1
                and k.split("|")[0] not in ("random", "always_up", "always_down", "trend", "reversion")]
        name, best = min(rows, key=lambda x: x[1]["brier"])
        horizons.append({"h": h, "model": name, **{k: best[k] for k in ("accuracy", "brier", "brier_climatology", "ece", "n")}})
    baselines = [{"name": k.split("|")[0], "h": int(k.split("|")[1]), **v} for k, v in dev["raw"].items()
                 if k.split("|")[0] in ("random", "always_up", "always_down", "trend", "reversion")]
    best_key = (promoted[0]["key"] if promoted else models[0]["model"] + "|adaptive")
    bm = best_key.split("|")[0]
    payouts = [{"payout": int(k.rsplit("_", 1)[1]) / 100, "net_per_trade": v.get("net_per_trade"), "trades": v.get("trades", 0)}
               for k, v in dev["policies"].items() if k.startswith(f"{bm}|adaptive_payout_")]
    regimes = [{"regime": k.split("|")[1], **v} for k, v in dev["regimes"].items() if k.split("|")[0] == bm]
    trades = pd.read_parquet(out / "trades.parquet")
    sel = trades[(trades.model == bm) & (trades.policy == "adaptive")]
    source = "holdout" if promoted else "development"
    sel = sel[sel.period == source] if (sel.period == source).any() else sel
    mc = simulate(sel.result.to_numpy(float), (sel.ts // DAY).to_numpy(), paths=paths, horizon_days=365) if len(sel) else None
    if mc:
        mc["source"] = (f"{bm} adaptive, {len(sel)} {source} trades, {paths} paths × 365 days; stake 0.10, payout 85%, "
                        "stop at ≤8 USDT, 20% drawdown or 100 USDT")
    verdict = (f"{len(promoted)} policy passed the untouched holdout." if promoted else
               f"No model passed the pre-registered checks: {len(res['candidates'])} of {len(dev['policies'])} "
               "development policies reached the holdout screen, none was promoted. Decisions stay HOLD; no Paper account.")
    summary = {"protocol": res["protocol"], "verdict": verdict,
               "period": {"start": day(res["start"]), "end": day(res["end"] - 1), "holdout_start": day(res["dev_end"])},
               "paper": {"opened": bool(promoted), "reason": "the holdout criteria were met" if promoted else
                         "no model met the registered holdout criteria"},
               "models": models, "horizons": horizons, "baselines": baselines, "payouts": payouts, "regimes": regimes,
               "monte_carlo": mc, "candidates": res["candidates"], "promotion": res["promotion"],
               "ablation": dev["ablation"], "regimes_by_half": dev["regimes_by_half"]}
    (out / "results.json").write_text(json.dumps(summary, indent=1, default=float), encoding="utf-8")
    return summary


if __name__ == "__main__":
    s = main(sys.argv[1])
    print(s["verdict"])
    print(json.dumps({k: s[k] for k in ("models", "horizons", "payouts", "monte_carlo")}, indent=1, default=float)[:6000])
