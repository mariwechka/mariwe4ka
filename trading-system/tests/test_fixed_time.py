from contextlib import closing
from types import SimpleNamespace

import pytest

from research.fixed_time import HORIZONS, START, _fresh, initialize, issue, open_db, resolve
from research.fixed_time_models import calibrate, summary


def test_parallel_horizons_same_source_expiry_and_no_unqualified_stakes(tmp_path):
    with closing(open_db(tmp_path)) as db:
        initialize(db)
        features = [1.0] * 11
        issue(db, "BTC-USDT", 10_000, (9990, 100.0, 10), features, {}, 100_000)
        issue(db, "BTC-USDT", 10_000, (9990, 100.0, 10), features, {}, 100_000)
        assert db.execute("SELECT count(*) FROM forecasts").fetchone()[0] == len(HORIZONS)
        resolve(db, "ETH-USDT", (15000, 999, 20))
        resolve(db, "BTC-USDT", (14999, 999, 20))
        resolve(db, "BTC-USDT", (15100, 101.0, 20))
        resolve(db, "BTC-USDT", (20100, 98.0, 20))
        resolve(db, "BTC-USDT", (25100, 100.0, 20))
    for horizon, outcome in [(5, "UP"), (10, "DOWN"), (15, "FLAT")]:
        result = summary(tmp_path, "BTC-USDT", horizon)
        assert result["rows"][0]["outcome"] == outcome
        assert result["figures"]["correct"] == int(outcome == "UP")
        assert all(a["balance"] == START for a in result["accounts"])


@pytest.mark.parametrize("exit_price,delay,result,pnl", [
    (101.0, 0, "win", 85_000),
    (99.0, 1, "loss", -100_000),
    (100.0, 0, "refund", 0),
    (101.0, 2001, "refund", 0),
])
def test_wager_conservation_on_exact_expiry_and_idempotent_recovery(tmp_path, exit_price, delay, result, pnl):
    with closing(open_db(tmp_path)) as db:
        initialize(db)
        model = {"version": "test", "cells": {"UP": {"probabilities": {"UP": 0.70, "DOWN": 0.25, "FLAT": 0.05},
                                                   "lower": 0.60}}}
        issue(db, "BTC-USDT", 10_000, (9900, 100.0, 100), [1.0] * 11, {("BTC-USDT", 60): model}, 100_000)
        issue(db, "ETH-USDT", 10_000, (9900, 100.0, 100), [1.0] * 11, {("ETH-USDT", 60): model}, 100_000)
        assert db.execute("SELECT balance FROM accounts WHERE payout=85").fetchone()[0] == START - 100_000
        resolve(db, "BTC-USDT", (70_000 + delay, exit_price, 10))
        resolve(db, "BTC-USDT", (70_000 + delay, exit_price + 10, 10))
        resolve(db)
        assert tuple(db.execute("SELECT result,pnl FROM wagers WHERE payout=85").fetchone()) == (result, pnl)
        assert db.execute("SELECT balance FROM accounts WHERE payout=85").fetchone()[0] == START + pnl


def test_clock_and_overlap_gate():
    assert _fresh(SimpleNamespace(age_bounds=lambda _: (-210, -1)), 1) is None
    assert _fresh(SimpleNamespace(age_bounds=lambda _: (-210, 44)), 1) == (-210, 44)
    rows = [{"issued_ms": i * 100, "exit_ms": i * 100 + 60_000, "direction": "UP", "outcome": "UP"}
            for i in range(200)]
    assert calibrate(rows, 60) is None
