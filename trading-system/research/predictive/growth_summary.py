"""Compact dashboard summary of the stage 39 Monte Carlo study.
Run: python -m research.predictive.growth_summary STUDY.json OUT.json"""
import json
import sys

KELLY_NOTE = ("At 56.4% and an 85% payout the Kelly fraction is (0.85 x 0.564 - 0.436) / 0.85 = 5.1% of capital: "
              "0.51 USDT at 10 USDT. The 1 USDT minimum is about twice Kelly at the start; a Kelly-sized stake reaches "
              "1 USDT only at about 19.6 USDT. Expected log growth at full Kelly is about 0.0011 per contract, so x10 "
              "needs about 2,100 decisive contracts: about 42 days at 50 signals a day, not 48 hours.")


def row(r):
    b = r["by_horizon"]
    return {"policy": r["policy"], "risk": r["risk"], "accuracy": r["accuracy"], "rate": r["signals_per_hour"],
            "payout": r["payout"], "min_stake": r["min_stake"], "paths": r["paths"], "horizon_h": r["horizon_h"],
            "by_h": {h: {k: round(v[k], 5) for k in ("p20", "p50", "p100", "lost_most")} | {"median": round(v["capital"]["median"], 2)}
                     for h, v in b.items()},
            "end": {k: round(v, 5) for k, v in r["end"].items()}, "never_staked": round(r["never_staked"], 4),
            "median_drawdown": round(r["max_drawdown"]["median"], 4), "median_contracts": r["contracts"]["median"],
            "mean_stake": round(r["mean_stake"], 3)}


def main(src, out):
    d = json.load(open(src, encoding="utf-8"))
    res = d["results"]
    pick = lambda g, f=lambda r: True: [row(r) for r in res if r["grid"] == g and f(r)]
    doc = {"protocol": d["protocol"], "scenarios": len(res), "kelly_note": KELLY_NOTE,
           "empirical": pick("A", lambda r: r["accuracy"] == "empirical"),
           "accuracy_grid": pick("B"), "payouts": pick("C"), "min_stake": pick("E"),
           "required_accuracy_48h": d["required_accuracy_48h"], "pareto": d["pareto_empirical"]}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, separators=(",", ":"))
    print(len(json.dumps(doc)) // 1024, "KB")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
