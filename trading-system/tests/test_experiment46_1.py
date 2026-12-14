import json
import sqlite3

import pytest

from research.predictive import experiment46_1 as exp


def test_idempotent_start_gaps_and_72_hour_cutoff(tmp_path):
    t = 1_797_300_000_000
    exp.start(tmp_path, t)
    assert exp.step(tmp_path, t)["holds"] == 1
    exp.start(tmp_path, t + 1024)
    assert exp.step(tmp_path, t + 1500)["holds"] == 1

    hour = exp.step(tmp_path, t + exp.HOUR)
    first = hour["checkpoints"][0]
    assert first["holds"] == 1 and first["expected_slots"] == 20
    assert first["win_rate"] is None and first["profit_factor"] is None
    assert hour["holds"] == 2

    final = exp.step(tmp_path, t + 72 * exp.HOUR)
    assert not final["active"] and final["holds"] == 2
    assert [c["hour"] for c in final["checkpoints"]] == list(exp.CHECKPOINTS)
    assert final["checkpoints"][0] == first
    assert final["balance_azn"] == 10 and final["net_usdt"] == 0
    assert final["max_stake_usdt"] == pytest.approx(0.58823529)
    assert final["rules"]["minimum_capital_usdt"] == 10
    assert final["open_positions"] == final["trades"] == final["fees_usdt"] == 0
    assert json.loads((tmp_path / "experiment46_1_status.json").read_text()) == final
    assert len(final["targets"]) == 6 and sum(bool(x["reached_at"]) for x in final["targets"]) == 1


def test_live_forecast_is_observed_but_never_filled(tmp_path):
    t = 1_797_300_000_000
    exp.start(tmp_path, t)
    predictive = tmp_path / "predictive.sqlite3"
    with sqlite3.connect(predictive) as db:
        db.executescript("CREATE TABLE meta(key TEXT, value TEXT); CREATE TABLE decisions(bar_ms INTEGER, track TEXT, detail TEXT);")
        best = {"symbol": "ETH-USDT", "horizon": 6, "direction": "UP", "p_up": .99, "p_down": .01,
                "p_flat": 0., "ev": .82, "ev_conservative": .78, "uncertainty": .1, "regime": "trend"}
        latest = {"control": {"decision_ms": t, "action": "UP", "best": best},
                  "adaptive": {"decision_ms": t - 1, "action": "UP", "best": best},
                  "meta": {"bar_ms": t, "decision_ms": t, "action": "UP", "best": best}}
        db.execute("INSERT INTO meta VALUES('latest_tracks', ?)", (json.dumps(latest),))
        db.execute("INSERT INTO decisions VALUES(?, 'meta', ?)", (t, '{"filters":{"H5_abnormal_volatility":false}}'))
    (tmp_path / "stage43_status.json").write_text(json.dumps({"generated_ms": t, "latest": [
        {"ts": t, "inst": "SOL-15MIN", "series": "SOL-15MIN", "p_up": .12, "side": "DOWN", "ev_cons_worst": .14,
         "up_bid": .08, "up_ask": .10, "remaining_s": 300, "action": "ENTER"},
    ]}))
    data = exp.step(tmp_path, t + 10)
    rows = {r["model"]: r for r in data["latest"]}
    assert rows["RF"]["available"] and not rows["Adaptive"]["available"]
    assert rows["E2+H5"]["available"] and not rows["E2+H6"]["available"]
    assert rows["Intelligent Entry"]["probability"] == pytest.approx(.88)
    assert rows["Intelligent Entry"]["up_ask"] == .10
    assert all(row["action"] == "HOLD" and row["stake_usdt"] == 0 and row["entry_price"] is None for row in rows.values())
    status = json.loads((tmp_path / "stage43_status.json").read_text())
    status["latest"][0]["remaining_s"] = 0
    (tmp_path / "stage43_status.json").write_text(json.dumps(status))
    assert not exp.event_observation(tmp_path, t + 10, t)[1]["available"]
