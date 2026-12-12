"""Stage 40 growth re-study (protocol40 GROWTH). Each scenario is appended to a JSONL checkpoint; a rerun skips
scenarios already done, so a paused or stopped job resumes. Run: python -m research.predictive.growth40 OUT.jsonl"""
import json
import os
import sys
import time

from research.predictive.accelerated import simulate
from research.predictive.protocol40 import GROWTH

HOURS = GROWTH["horizons_hours"]
SCEN = {"RF": dict(beta=(808, 624), signals_per_hour=2.06, expiry_min=6),
        "E2_conditional": dict(beta=(436, 277), signals_per_hour=.75, expiry_min=15)}
EDGE_KEPT = {0: 1.0, 4: .9663, 10: .9194}  # stage 39 BTC direction agreement after the delay (latency_preliminary.json)


def jobs():
    for name, sc in SCEN.items():
        for pol in GROWTH["policies"]:
            for risk in GROWTH["risks"]:
                yield f"main|{name}|{pol}|{risk}", dict(sc, policy=pol, risk=risk)
    for pol, risk in (("kelly_05", "R3"), ("risk_constrained_kelly", "R2")):
        base = dict(SCEN["E2_conditional"], policy=pol, risk=risk)
        for v in GROWTH["sensitivity"]["payout"]:
            yield f"sens|payout={v}|{pol}|{risk}", dict(base, payout=v)
        for v in GROWTH["sensitivity"]["void_rate"]:
            yield f"sens|void={v}|{pol}|{risk}", dict(base, void_rate=v)
        for v in GROWTH["sensitivity"]["rate_factor"]:
            yield f"sens|rate_x{v}|{pol}|{risk}", dict(base, signals_per_hour=.75 * v)
        for v in GROWTH["sensitivity"]["accuracy"]:
            yield f"sens|accuracy={v}|{pol}|{risk}", dict({k: x for k, x in base.items() if k != "beta"}, accuracy=v)
        for v in GROWTH["sensitivity"]["latency_seconds"]:
            acc = .5 + (.612 - .5) * EDGE_KEPT[v]
            yield f"sens|latency={v}s|{pol}|{risk}", dict({k: x for k, x in base.items() if k != "beta"}, accuracy=acc)
    # Stage 39 required-accuracy figure: exactly its assumptions (risk-constrained Kelly, R2, 2.06/h, 6 min, 85 %).
    for acc in (.75, .775, .80, .825, .85, .875, .90):
        yield f"req39|{acc}", dict(policy="risk_constrained_kelly", risk="R2", accuracy=acc, signals_per_hour=2.06,
                                   expiry_min=6, horizon_h=48)
        yield f"reqE2|{acc}", dict(policy="kelly_05", risk="R3", accuracy=acc, signals_per_hour=.75, expiry_min=15,
                                   horizon_h=48)


def main(out):
    done = set()
    if os.path.exists(out):
        with open(out, encoding="utf-8") as f:
            done = {json.loads(line)["key"] for line in f if line.strip()}
    for key, kw in jobs():
        if key in done:
            continue
        t0 = time.time()
        kw = dict(kw)
        horizon = kw.pop("horizon_h", 720)
        r = simulate(paths=GROWTH["paths"], horizon_h=horizon, report_h=[h for h in HOURS if h <= horizon] or [horizon], **kw)
        with open(out, "a", encoding="utf-8") as f:
            f.write(json.dumps({"key": key, "seconds": round(time.time() - t0, 1), **r}, default=float) + "\n")
        print(key, round(time.time() - t0), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
