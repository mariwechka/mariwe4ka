"""Stage 41 sensitivity matrix for 10 -> 100 USDT in 48 h (protocol ai41-v1 "sensitivity"). Hypothetical
parameters only. Resumable JSONL checkpoint. Run: python -m research.predictive.sens41 OUT.jsonl"""
import itertools
import json
import os
import sys

from research.predictive.accelerated import simulate
from research.predictive.protocol41 import PROTOCOL

S = PROTOCOL["sensitivity"]


def jobs():
    for (pol, risk), acc, void, pay, rate, exp in itertools.product(
            S["policies"], S["accuracy"], S["void"], S["payout"], S["signals_per_hour"], S["expiry_min"]):
        key = f"{pol}|{risk}|acc={acc}|void={void}|pay={pay}|rate={rate}|exp={exp}"
        yield key, dict(policy=pol, risk=risk, accuracy=acc, void_rate=void, payout=pay, signals_per_hour=rate,
                        expiry_min=exp, paths=S["paths"], horizon_h=S["horizon_h"], min_stake=S["min_stake"],
                        report_h=[24, 48], seed=41)


def main(out):
    done = set()
    if os.path.exists(out):
        with open(out, encoding="utf-8") as fh:
            done = {json.loads(line)["key"] for line in fh if line.strip()}
    with open(out, "a", encoding="utf-8") as fh:
        for key, kw in jobs():
            if key in done:
                continue
            r = simulate(**kw)
            b = r["by_horizon"]
            fh.write(json.dumps({"key": key, **{k: kw[k] for k in ("policy", "risk", "accuracy", "void_rate", "payout",
                                                                    "signals_per_hour", "expiry_min")},
                                 "p100_24": b["24"]["p100"], "p100_48": b["48"]["p100"], "p50_48": b["48"]["p50"],
                                 "p20_48": b["48"]["p20"], "lost_most_48": b["48"]["lost_most"],
                                 "risk_stop": r["end"]["risk_stop"], "cannot_stake": r["end"]["cannot_stake"],
                                 "median_final": r["final_capital"]["median"],
                                 "median_max_dd": r["max_drawdown"]["median"],
                                 "median_contracts": r["contracts"]["median"]}) + "\n")
            fh.flush()


if __name__ == "__main__":
    main(sys.argv[1])
