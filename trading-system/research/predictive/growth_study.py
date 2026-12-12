"""Runs the registered stage 39 Monte Carlo grids. Run: python -m research.predictive.growth_study OUT.json"""
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from research.predictive.accelerated import simulate
from research.predictive.protocol39 import PROTOCOL, digest
from research.predictive.stake import POLICIES

MC = PROTOCOL["monte_carlo"]
EMPIRICAL = (808, 624)  # Beta(1 + 807 wins, 1 + 623 losses), stage 38 holdout of RF 6 min
RATES = MC["signals_per_hour"]
ACCURACIES = [a for a in MC["accuracy"] if isinstance(a, float)]


def job(kw):
    acc, grid = kw.pop("acc"), kw.pop("grid")
    if acc == "empirical":
        kw["beta"], kw["n_eff"] = EMPIRICAL, 1430
    else:
        kw["accuracy"] = acc
    r = simulate(**kw)
    r["grid"] = grid
    return r


def grids():
    jobs = []
    for acc in ("empirical", .564, .60, .65):  # A: every policy and risk level, 30 days
        for pol in POLICIES:
            for risk in ("R1", "R2", "R3"):
                jobs.append(dict(grid="A", acc=acc, policy=pol, risk=risk, signals_per_hour=RATES[0], horizon_h=720,
                                 paths=MC["paths"] if acc in ("empirical", .564) else 20_000))
    for acc in ACCURACIES:  # B: conditional accuracy x signal frequency, 48 hours
        for rate in RATES:
            for pol in ("fixed_1", "proportional_10", "kelly_05", "kelly_conservative", "risk_constrained_kelly"):
                jobs.append(dict(grid="B", acc=acc, policy=pol, risk="R2", signals_per_hour=rate, horizon_h=48,
                                 paths=MC["paths"]))
    for pay in MC["payouts"]:  # C: payouts
        for acc in ("empirical", .60):
            for pol in ("fixed_1", "kelly_05"):
                jobs.append(dict(grid="C", acc=acc, policy=pol, risk="R2", payout=pay, signals_per_hour=RATES[0],
                                 horizon_h=720, paths=20_000))
    for acc in np.round(np.arange(.50, .901, .025), 3).tolist():  # D: required accuracy (exploratory)
        for rate in RATES:
            for pol in ("fixed_1", "risk_constrained_kelly", "proportional_20"):
                for risk in ("R1", "R2", "R3"):
                    jobs.append(dict(grid="D", acc=acc, policy=pol, risk=risk, signals_per_hour=rate, horizon_h=48,
                                     paths=20_000))
    for ms in (1.0, .5, .1):  # E: effect of the 1 USDT minimum (0.5 and 0.1 are hypothetical)
        for pol in ("kelly_05", "kelly_conservative", "risk_constrained_kelly", "proportional_10", "fixed_1"):
            jobs.append(dict(grid="E", acc="empirical", policy=pol, risk="R2", min_stake=ms,
                             signals_per_hour=RATES[0], horizon_h=720, paths=20_000))
    return jobs


def pareto(rows):
    pts = [(r["by_horizon"]["48"]["p100"], r["by_horizon"]["720"]["p100"], r["by_horizon"]["720"]["lost_most"],
            r["max_drawdown"]["median"], f'{r["policy"]}/{r["risk"]}') for r in rows]
    front = []
    for i, a in enumerate(pts):
        dominated = any(b[1] >= a[1] and b[2] <= a[2] and b[3] <= a[3] and (b[1] > a[1] or b[2] < a[2] or b[3] < a[3])
                        for j, b in enumerate(pts) if j != i)
        if not dominated:
            front.append({"config": a[4], "p100_48h": a[0], "p100_30d": a[1], "lost_most_30d": a[2],
                          "median_max_drawdown": a[3], "acceptable": a[2] <= .05})
    return sorted(front, key=lambda x: -x["p100_30d"])


def main(out):
    t0 = time.time()
    with ProcessPoolExecutor(int(os.environ.get("WORKERS", "6"))) as pool:
        results = list(pool.map(job, grids(), chunksize=1))
    emp_a = [r for r in results if r["grid"] == "A" and r["accuracy"] == "empirical"]
    required = {}
    for rate in RATES:
        for pol in ("fixed_1", "risk_constrained_kelly", "proportional_20"):
            for risk in ("R1", "R2", "R3"):
                ok = [r["accuracy"] for r in results if r["grid"] == "D" and r["signals_per_hour"] == rate
                      and r["policy"] == pol and r["risk"] == risk and r["by_horizon"]["48"]["p100"] >= .5
                      and r["by_horizon"]["48"]["lost_most"] <= .05]
                required[f"{rate}|{pol}|{risk}"] = min(ok) if ok else None
    doc = {"protocol": digest(), "seconds": round(time.time() - t0), "pareto_empirical": pareto(emp_a),
           "required_accuracy_48h": required, "results": results}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, default=float)
    print("done", doc["seconds"], "s,", len(results), "scenarios")


if __name__ == "__main__":
    main(sys.argv[1])
