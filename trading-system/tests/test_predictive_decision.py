import time
import asyncio
import json

import pytest

from research.predictive import shadow
from research.predictive.clock import OKXClock
from research.predictive.bundle import Predictor
from research.predictive.decision import conservative_ev, decide, expected_value


def test_ev_and_hold_rules():
    assert expected_value(.5, 0) == pytest.approx(-.075)
    assert expected_value(1 / 1.85, 0) == pytest.approx(0, abs=1e-12)
    assert conservative_ev(.6, 0, 100) < expected_value(.6, 0)
    strong = {"BTC-USDT": {5: {"p_up": .7, "p_flat": .01}, 1: None}}
    d = decide(strong, {"BTC-USDT": {"roc5": .001, "delta5": -.2, "regime": "uptrend"}}, "shadow", busy=False)
    assert d["action"] == "UP" and not d["paper_allowed"]
    assert d["best"]["explanation"]["supporting"] == ["5-minute momentum"]
    assert d["best"]["explanation"]["opposing"] == ["aggressive flow (5 min)"]
    assert any("holdout" in r for r in d["reasons"])
    assert decide(strong, {}, "champion", busy=True)["action"] == "HOLD"
    weak = {"BTC-USDT": {5: {"p_up": .52, "p_flat": 0}}}
    assert decide(weak, {}, "champion", busy=False)["action"] == "HOLD"
    assert decide({}, {}, "champion", busy=False)["reasons"][0].startswith("no complete feature row")


def test_monte_carlo_respects_account_stops():
    from research.predictive.montecarlo import simulate
    losing = simulate([-1.] * 50 + [.85] * 40, [0] * 45 + [1] * 45, paths=300, horizon_days=60)
    assert losing["probabilities"]["reached_goal"] == 0
    assert losing["probabilities"]["stopped_drawdown"] + losing["probabilities"]["stopped_floor"] > .9
    assert losing["final_equity"]["median"] < 10  # a path may rise first and stop later on the 20% drawdown
    winning = simulate([.85] * 95 + [-1.] * 5, list(range(100)), paths=200, horizon_days=2000)
    assert winning["probabilities"]["reached_goal"] > .9


def test_logistic_bundle_prediction_is_platt_calibrated():
    bundle = {"version": "t", "features": ["a"], "horizons": {"1": {"mean": [0], "scale": [1], "coef": [1], "intercept": 0,
                                                                     "platt": [1, 0], "pflat": {"BTC-USDT": .02}}}}
    p = Predictor(json.loads(json.dumps(bundle)))
    assert p.predict({"a": 0.}, "BTC-USDT")[1] == {"p_up": pytest.approx(.5), "p_flat": .02}
    assert p.predict({"a": float("nan")}, "BTC-USDT")[1] is None


def test_shadow_entry_and_settlement_follow_tick_rules(tmp_path):
    db = shadow.open_db(tmp_path)
    t0 = 1_790_000_000_000  # in the past, so enter() does not wait
    db.execute("INSERT INTO decisions(bar_ms, decision_ms, action, symbol, horizon, reference, detail, state) "
               "VALUES(?,?,?,?,?,?,?,?)", (t0, t0, "UP", "BTC-USDT", 1, 100., "{}", "queued"))

    class Feed:
        def __init__(self, rows):
            self.rows = rows

        async def trades(self, symbol):
            return self.rows

    # 50 ms is too early, 900 ms is the first eligible tick
    feed = Feed([{"ts": str(t0 + 50), "px": "99"}, {"ts": str(t0 + 900), "px": "100.1"}, {"ts": str(t0 + 1000), "px": "101"}])
    asyncio.run(shadow.enter(db, feed, OKXClock(), 1, "BTC-USDT", t0 - 10_000, 100.))  # decision far in the past: no sleep
    row = db.execute("SELECT state, outcome, void_reason FROM decisions").fetchone()
    assert row == ("closed", "VOID", "no_entry_tick")
    db.execute("UPDATE decisions SET state='queued', outcome=NULL, void_reason=NULL, decision_ms=?", (t0,))
    asyncio.run(shadow.enter(db, feed, OKXClock(), 1, "BTC-USDT", t0 - 0, 100.))
    assert db.execute("SELECT state, entry_ms, entry, expires_ms FROM decisions").fetchone() == ("open", t0 + 900, 100.1, t0 + 60_900)
    exp = t0 + 60_900
    feed.rows = [{"ts": str(exp - 1), "px": "90"}, {"ts": str(exp + 1500), "px": "100.2"}, {"ts": str(exp + 2500), "px": "50"}]
    asyncio.run(shadow.settle_due(db, feed, time.time() * 1000))
    assert db.execute("SELECT outcome, result, exit FROM decisions").fetchone() == ("WIN", .85, 100.2)
    assert shadow.outcome("DOWN", 1., 1.) == ("FLAT", 0.)


def test_forest_bundle_matches_sklearn():
    import numpy as np
    from sklearn.ensemble import RandomForestClassifier
    from research.predictive.bundle import forest_spec
    rng = np.random.default_rng(1)
    X = rng.normal(size=(2000, 3)).astype(np.float32)
    y = (X[:, 0] + rng.normal(size=2000) > 0).astype(int)
    rf = RandomForestClassifier(20, max_depth=6, min_samples_leaf=20, random_state=0).fit(X, y)
    spec = dict(forest_spec(rf), platt=[1, 0], pflat={})
    p = Predictor({"version": "t", "features": ["a", "b", "c"], "horizons": {"6": json.loads(json.dumps(spec))}})
    for row in X[:50]:
        got = p.predict(dict(zip("abc", map(float, row))), "BTC-USDT")[6]["p_up"]
        assert got == pytest.approx(rf.predict_proba(row.reshape(1, -1))[0, 1], abs=1e-9)


def test_shadow_migrates_stage38_rows_and_books_stakes_once(tmp_path):
    import sqlite3
    old = sqlite3.connect(tmp_path / "predictive.sqlite3")
    old.execute("CREATE TABLE decisions(id INTEGER PRIMARY KEY, bar_ms INTEGER NOT NULL UNIQUE, decision_ms INTEGER NOT NULL, "
                "action TEXT NOT NULL, model TEXT, symbol TEXT, horizon INTEGER, p_up REAL, p_flat REAL, ev REAL, reference REAL, "
                "detail TEXT NOT NULL, state TEXT NOT NULL, entry_ms INTEGER, entry REAL, expires_ms INTEGER, exit_ms INTEGER, "
                "exit REAL, outcome TEXT, result REAL, void_reason TEXT)")
    old.execute("INSERT INTO decisions(bar_ms, decision_ms, action, detail, state) VALUES(1, 1, 'HOLD', '{}', 'hold')")
    old.commit()
    old.close()
    db = shadow.open_db(tmp_path)
    assert db.execute("SELECT bar_ms, track FROM decisions").fetchall() == [(1, "control")]
    db.execute("INSERT INTO decisions(bar_ms, decision_ms, action, detail, state, track) VALUES(1, 1, 'HOLD', '{}', 'hold', 'adaptive')")
    shadow.ensure_ledgers(db, "adaptive", 0)
    cur = db.execute("INSERT INTO decisions(bar_ms, decision_ms, action, symbol, horizon, detail, state, track) "
                     "VALUES(2, 2, 'UP', 'BTC-USDT', 6, '{}', 'queued', 'adaptive')")
    shadow.record_stakes(db, cur.lastrowid, "adaptive", {"p_up": .7, "p_flat": 0.}, 1000)
    staked = dict(db.execute("SELECT ledger, proposed FROM stakes").fetchall())
    assert staked["adaptive|fixed_1|R1"] == 1 and staked["adaptive|proportional_20|R1"] == 1  # capped at 10% in R1
    assert all(v >= 1 for v in staked.values()) and db.execute("SELECT MAX(executed) FROM stakes").fetchone()[0] == 0
    db.execute("UPDATE decisions SET state='closed', outcome='LOSS' WHERE id=?", (cur.lastrowid,))
    shadow.apply_settled(db)
    shadow.apply_settled(db)  # idempotent
    assert db.execute("SELECT capital FROM ledgers WHERE name='adaptive|fixed_1|R1'").fetchone()[0] == 9
    assert db.execute("SELECT capital FROM ledgers WHERE name='adaptive|kelly_025|R1'").fetchone()[0] == 10  # HOLD: below 1 USDT

def test_meta_filter_keeps_only_nominated_horizons_above_threshold():
    import numpy as np
    from lightgbm import LGBMClassifier
    rng = np.random.default_rng(0)
    x = rng.normal(size=(2000, 4))
    y = (x[:, 1] > .5).astype(int)  # "first stage is right" whenever its probability is high
    model = LGBMClassifier(n_estimators=20, verbosity=-1).fit(x, y)
    f = shadow.MetaFilter({"version": "t", "status": "research", "threshold": .5505, "horizons": [10, 15],
                           "features": ["a", "p", "p_margin", "h"], "platt": [1., 0.],
                           "lightgbm": model.booster_.model_to_string()})
    preds = {6: {"p_up": .9, "p_flat": 0}, 10: {"p_up": .9, "p_flat": 0}, 15: {"p_up": .1, "p_flat": 0}}
    kept, meta = f.apply(preds, {"a": 0.})
    assert set(meta) == {10, 15} and set(kept) == {10}  # h6 not nominated; h15 has a low first-stage probability