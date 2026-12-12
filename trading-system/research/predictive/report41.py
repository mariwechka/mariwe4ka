"""Stage 41 compact summary for the report and the dashboard (served by the rare growth endpoint).
    python -m research.predictive.report41 DEV.json REP.json|- EXEC.json VOID.json SENS.jsonl STALE.json OUT.json
"""
import json
import sys
from collections import defaultdict

from research.predictive.protocol41 import VERSION, digest

LABEL = {"always_up": "Always UP", "trend": "Trend (sign roc15)", "logistic": "Logistic (stage 38)",
         "random_forest": "Random forest (stage 38 recipe)", "catboost": "CatBoost (stage 38 recipe)",
         "n1_gru": "N1 GRU, joint 11 horizons", "n1_tab": "N1 ablation: no sequence", "n1_noflow": "N1 ablation: no flow",
         "n1_nopeer": "N1 ablation: no peers", "n2_gru_single": "N2 GRU, one net per horizon",
         "n3_tcn": "N3 TCN, joint", "p1_chronos": "P1 Chronos-Bolt-small (pretrained)",
         "r1_hmm_rf": "R1 HMM regimes + RF per state", "m1_moe": "M1 mixture of experts"}


def _load(path):
    if not path or path == "-":
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def models_table(dev, rep):
    out = []
    for m in dev["models"] + [m for m in ("always_up", "trend") if m in dev["probabilities"]]:
        p = dev["probabilities"].get(m, {})
        row = {"model": m, "label": LABEL.get(m, m), "accuracy": p.get("accuracy"), "brier_skill": p.get("brier_skill"),
               "logloss": p.get("logloss"), "ece": p.get("ece")}
        for pol in ("adaptive", "adaptive_per_minute", "h10", "event_adaptive", "index_rules_adaptive"):
            t = dev["trades"].get(f"{m}|{pol}") or {}
            sc = dev["screening"].get(f"{m}|{pol}") or {}
            row[pol] = {"trades": t.get("trades"), "accuracy": t.get("accuracy"), "net_per_trade": t.get("net_per_trade"),
                        "profit_factor": t.get("profit_factor"), "max_drawdown": t.get("max_drawdown"),
                        "p_holm": sc.get("p_holm"), "passed": sc.get("passed")}
        if rep:
            rp = rep["probabilities"].get(m)
            row["replication"] = None if not rp else {
                "accuracy": rp.get("accuracy"), "brier_skill": rp.get("brier_skill"),
                "policies": {k.split("|")[1]: {"trades": v.get("trades"), "accuracy": v.get("accuracy"),
                                               "net_per_trade": v.get("net_per_trade"),
                                               "p_holm": (rep["screening"].get(k) or {}).get("p_holm"),
                                               "passed": (rep["screening"].get(k) or {}).get("passed")}
                             for k, v in rep["trades"].items() if k.startswith(m + "|")}}
        out.append(row)
    return out


def feasibility(path):
    rows = [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]
    best = defaultdict(dict)
    for r in rows:
        key = (r["policy"], r["risk"], r["void_rate"], r["payout"], r["signals_per_hour"], r["expiry_min"])
        best[key]  # unreachable combinations stay in the table with empty thresholds
        for target in (.1, .5):
            if r["p100_48"] >= target and (target not in best[key] or r["accuracy"] < best[key][target]["accuracy"]):
                best[key][target] = {"accuracy": r["accuracy"], "p100_48": r["p100_48"], "lost_most_48": r["lost_most_48"]}
    table = []
    for (pol, risk, void, pay, rate, exp), v in sorted(best.items()):
        table.append({"policy": pol, "risk": risk, "void": void, "payout": pay, "signals_per_hour": rate, "expiry_min": exp,
                      "min_accuracy_p100_10pct": (v.get(.1) or {}).get("accuracy"),
                      "min_accuracy_p100_50pct": (v.get(.5) or {}).get("accuracy"),
                      "lost_half_at_50pct": (v.get(.5) or {}).get("lost_most_48")})
    current = [r for r in rows if r["accuracy"] in (.55, .60, .625) and r["void_rate"] in (.4, .6) and r["payout"] == .85
               and r["expiry_min"] == 15 and r["signals_per_hour"] in (.75, 2)]
    return {"cells": len(rows), "feasible_cells_p100_50pct": sum(1 for r in rows if r["p100_48"] >= .5),
            "table": table, "near_current": current,
            "max_p100_48_at_accuracy_le_0625": max((r["p100_48"] for r in rows if r["accuracy"] <= .625), default=None)}


def main(dev_p, rep_p, exec_p, void_p, sens_p, stale_p, out, ec_p="-"):
    dev, rep, ex, void, stale, ec = map(_load, (dev_p, rep_p, exec_p, void_p, stale_p, ec_p))
    result = {
        "protocol": VERSION, "digest": digest(),
        "models": models_table(dev, rep),
        "nominated": dev["nominated"],
        "replication_passed": sorted(k for k, v in (rep or {}).get("screening", {}).items() if v["passed"]),
        "joint_vs_separate": dev["joint_vs_separate"],
        "distribution": dev["distribution"].get("n1_gru"),
        "regimes": dev["regimes"],
        "execution": {m: {k: v[k] for k in ("brier", "logloss", "auc", "ece")} | {"keep_06": v["selection"]["0.6"]}
                      for m, v in ex["models"].items()} if ex else None,
        "execution_joint": ex and ex["joint"],
        "void_check": void and void["by_kind"],
        "stale": stale,
        "sensitivity": feasibility(sens_p) if sens_p and sens_p != "-" else None,
        "fixed_time_rules": [
            {"rule": "price source", "laboratory": "first OKX spot trade in the window", "okx_event_contracts":
             "OKX index (srcName okx_index), per-second candles"},
            {"rule": "strike / entry", "laboratory": "first trade 0.1-1.8 s after the decision", "okx_event_contracts":
             "index at the window start second (verified: floorStrike = 1 s index close at the start)"},
            {"rule": "expiry", "laboratory": "first trade 0-2 s after expiry, else VOID", "okx_event_contracts":
             "mean of 30 (5 min) or 60 (15 min) per-second index closes before expiry (verified to the cent); "
             "< 50% of points -> dispute review"},
            {"rule": "equal price", "laboratory": "FLAT, stake returned", "okx_event_contracts": "settlement >= strike -> Up"},
            {"rule": "durations", "laboratory": "1-10 and 15 min", "okx_event_contracts":
             "Up/Down 5 and 15 min for BTC, ETH, SOL; daily Up/Down, Above, Between, Hit series"},
            {"rule": "payout", "laboratory": "fixed 85%", "okx_event_contracts":
             "1 USDT per share; share price 0.01-0.99 from the contract order book"},
            {"rule": "fees", "laboratory": "none", "okx_event_contracts":
             "taker 0.045 x P x (1-P) per share, maker rebate 0.009 x P x (1-P) (from the 06.05.2026 notice table); "
             "settlement fee waived by the notice, still mentioned in the FAQ"},
            {"rule": "minimum", "laboratory": "1 USDT research minimum", "okx_event_contracts":
             "minimum order 0.01 share (instrument minSz), price tick 0.001-0.01"},
            {"rule": "API", "laboratory": "none (virtual)", "okx_event_contracts":
             "public v5 endpoints for series, events, markets, books, trades, candles (verified without keys); "
             "orders through the v5 trade API per the changelog; demo market data present, demo trading unverified"},
            {"rule": "region", "laboratory": "-", "okx_event_contracts":
             "offered to eligible users in Asia, CIS and Latin America, not US/UK/EEA; Azerbaijan not named"}],
        "event_contracts": ec,
    }
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=1, default=float)
    return result


if __name__ == "__main__":
    main(*sys.argv[1:9])
