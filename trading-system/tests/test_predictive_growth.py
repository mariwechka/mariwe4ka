import numpy as np
import pytest

from research.predictive import accelerated as A
from research.predictive.growth import roadmap
from research.predictive.stake import POLICIES, kelly, propose


def test_scalar_and_vectorised_stakes_agree():
    rng = np.random.default_rng(0)
    for policy in POLICIES:
        for risk in ("R1", "R2", "R3"):
            p = rng.uniform(.45, .8, 300)
            cap = rng.uniform(3, 120, 300)
            peak = cap * rng.uniform(1, 1.6, 300)
            vec = A.stakes(policy, p, 1000, .85, cap, peak, risk)
            for i in range(300):
                prop = propose(policy, cap[i], peak[i], p[i], 1000, risk=risk, admitted=True)
                assert prop["stake"] == pytest.approx(vec[i], abs=1e-9), (policy, risk, p[i], cap[i], peak[i])


def test_stake_rules():
    assert kelly(.564, .85) == pytest.approx((.85 * .564 - .436) / .85)
    # Kelly at 10 USDT and 56.4% is about 0.5 USDT: below the 1 USDT minimum, so HOLD rather than rounding up
    k = propose("kelly_1", 10, 10, .564, 1430)
    assert k["stake"] == 0 and k["proposed"] < 1 and "below the 1 USDT minimum" in k["reasons"][0]
    # not admitted: the proposal is recorded but nothing is executed
    f = propose("fixed_1", 10, 10, .6, 1000)
    assert f["proposed"] == 1 and f["stake"] == 0 and "not admitted" in f["reasons"][-1]
    assert propose("fixed_1", 10, 10, None, None, admitted=True)["stake"] == 0
    assert propose("fixed_1", 10, 10, .5, 1000, admitted=True)["stake"] == 0  # negative EV
    assert propose("fixed_1", 7.9, 10, .7, 1000, admitted=True)["stake"] == 0  # 21% drawdown >= R1 stop
    assert propose("proportional_20", 10, 10, .7, 1000, risk="R1", admitted=True)["stake"] == 1  # capped at 10%
    # the stake never depends on a previous loss: same inputs, same stake
    assert propose("kelly_05", 30, 30, .62, 1000, admitted=True) == propose("kelly_05", 30, 30, .62, 1000, admitted=True)


def test_roadmap_milestones_and_pause():
    hist, cap = [], 10.
    for i in range(30):
        cap += .85
        hist.append({"ts": 1000 + i * 3_600_000, "stake": 1, "result": "WIN", "capital_after": cap})
    r = roadmap(hist, 1000, 1000 + 30 * 3_600_000)
    assert [m["milestone"] for m in r["reached"]] == [20, 30] and r["next"] == 40 and not r["pause"]
    hist += [{"ts": 0, "stake": 3, "result": "LOSS", "capital_after": cap - 4}]
    assert roadmap(hist, 1000, 1000)["pause"]  # 11% drawdown is above half of the 20% stop


def test_monte_carlo_sanity():
    coin = A.simulate("fixed_1", "R2", accuracy=.5, paths=4000, horizon_h=48)
    strong = A.simulate("fixed_1", "R2", accuracy=.9, signals_per_hour=10, paths=4000, horizon_h=48)
    assert coin["by_horizon"]["48"]["p100"] == 0
    assert strong["by_horizon"]["48"]["p20"] > .9
    assert strong["by_horizon"]["48"]["p100"] >= strong["by_horizon"]["24"]["p100"]
    kelly_small = A.simulate("kelly_1", "R2", accuracy=.564, paths=2000, horizon_h=48, block_sd=0, noise_sd=0)
    assert kelly_small["never_staked"] == 1.0  # a steady 56.4% gives a Kelly stake below 1 USDT at 10 USDT
    assert sum(coin["histogram"]) == 4000
