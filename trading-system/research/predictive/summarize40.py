"""Compact stage 40 summary for the dashboard: historical (development folds, holdout) and hypothetical (Monte Carlo)
results, each labelled. Run: python -m research.predictive.summarize40 E2.json FILTERS.json GROWTH.jsonl OUT.json"""
import json
import sys
from pathlib import Path

from research.predictive.protocol40 import digest

HERE = Path(__file__).parent


def growth_rows(path):
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    out = []
    for r in rows:
        kind, *rest = r["key"].split("|")
        bh = r["by_horizon"]
        last = bh[max(bh, key=int)]
        out.append({"key": r["key"], "kind": kind, "scenario": rest[0] if kind == "main" else rest[0],
                    "policy": r["policy"], "risk": r["risk"], "accuracy": r["accuracy"], "horizon_h": r["horizon_h"],
                    "p100": {h: v["p100"] for h, v in bh.items()},
                    "milestones": {h: v["milestones"] for h, v in bh.items()},
                    "lost_half": {h: v["lost_most"] for h, v in bh.items()},
                    "lost_half_30d": last["lost_most"], "stopped_30d": r["end"]["risk_stop"] + r["end"]["cannot_stake"],
                    "frozen": r["end"]["frozen_below_minimum"], "median_capital_30d": last["capital"]["median"],
                    "median_max_drawdown": r["max_drawdown"]["median"], "contracts": r["contracts"]["median"],
                    "contracts_to_goal": (r.get("contracts_to_goal") or {}).get("median")})
    return out


def main(e2_path, filters_path, growth_path, out):
    e2 = json.loads(Path(e2_path).read_text(encoding="utf-8"))
    flt = json.loads(Path(filters_path).read_text(encoding="utf-8"))
    research = json.loads((HERE / "results.json").read_text(encoding="utf-8"))
    rf = next(m for m in research["models"] if m.get("holdout"))
    hist = [{"model": "RF 6 min (stage 38)", "sample": "stage 38 holdout", "trades": rf["holdout"]["trades"],
             "accuracy": rf["holdout"]["accuracy"], "net_per_trade": rf["holdout"]["net_per_trade"],
             "lower_bound": rf["holdout"]["lower_bound"], "independent": True}]
    for h in ("h10", "h15"):
        m = e2["policies"][h]["meta"]
        hist.append({"model": f"E2 {h[1:]} min", "sample": "development folds 4-7", "trades": m["trades"],
                     "accuracy": m["accuracy"], "net_per_trade": m["net_per_trade"],
                     "lower_bound": e2["policies"][h]["meta_holm_lower"], "independent": False})
    tiers = [{"horizon": h, **row} for h, v in flt["tiers"].items() for row in v["rows"]]
    hyps = [{"name": n, "horizon": h, "trades": s["trades"], "accuracy": s.get("accuracy"),
             "net_per_trade": s.get("net_per_trade"), "holm_lower": s.get("holm_lower"), "passes": s.get("passes", False)}
            for h, v in flt["hypotheses"].items() for n, s in v.items() if n.startswith("H")]
    growth = growth_rows(growth_path)
    doc = {"protocol": digest(), "historical": hist, "calibration": e2["calibration"], "tiers": tiers,
           "tiers_reached": {h: v["reached"] for h, v in flt["tiers"].items()}, "hypotheses": hyps,
           "nominated": flt["nominated"], "growth": [g for g in growth if g["kind"] == "main"],
           "sensitivity": [g for g in growth if g["kind"] == "sens"],
           "required": [g for g in growth if g["kind"].startswith("req")],
           "notes": ["Hypothetical: Monte Carlo with E2's development-fold accuracy as a condition, not a measured "
                     "current probability; E2 has no independent shadow result yet.",
                     "Development folds 4-7 also selected the stage 38 RF and E2, so historical E2 figures can be optimistic."]}
    Path(out).write_text(json.dumps(doc, indent=1, default=float), encoding="utf-8")
    print(len(hist), len(tiers), len(hyps), len(growth))


if __name__ == "__main__":
    main(*sys.argv[1:5])
