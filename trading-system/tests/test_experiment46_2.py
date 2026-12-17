import json
import sqlite3

import pytest

from research.predictive import experiment46_2 as exp


START = 1_797_300_000_000


def signal(stamp, **changes):
    return {"inst": "BTC-TEST", "asset": "BTC", "p_up": .90, "p": .90,
            "p_low": .90 - exp.entry.Z * exp.entry.SE, "side": "UP",
            "edge": .30, "expiry_ms": stamp + 60_000,
            "book": {"recv_ms": stamp, "asks": [[.40, 1000]], "bids": [[.39, 1000]]}, **changes}


def test_shared_event_separate_balances_and_exact_floor(tmp_path, monkeypatch):
    market_snapshot = signal(START)
    monkeypatch.setattr(exp, "market_candidate", lambda *_: market_snapshot)
    exp.initialize(tmp_path, START)
    initial = exp.step(tmp_path, tmp_path, START, verify_clock=False)
    assert [a["initial_azn"] for a in initial["accounts"]] == list(exp.CAPITALS)
    assert [a["trades"] for a in initial["accounts"]] == [0, 1, 1, 1, 1, 1, 1]
    assert initial["distinct_contracts_entered"] == 1
    assert initial["accounts"][1]["average_stake"] == pytest.approx(1)
    assert initial["minimum_capital"]["observed_entry"] == 10
    with sqlite3.connect(exp.journal(tmp_path)) as db:
        row = json.loads(db.execute("SELECT record FROM slots").fetchone()[0])
        assert row["signal"]["inst"] == "BTC-TEST"
        for action, a in zip(row["actions"][1:], initial["accounts"][1:]):
            assert set(action["fills"]) == set(exp.SCENARIOS)
            assert 1 <= action["stake"] <= a["initial_usdt"] * .1
        assert row["actions"][0]["reason"] == "R1_cap_below_minimum"

    exp.initialize(tmp_path, START + 50)
    repeated = exp.step(tmp_path, tmp_path, START + 50, verify_clock=False)
    assert repeated["start"] == initial["start"] and repeated["observed_slots"] == 1

    with sqlite3.connect(tmp_path / "stage41-events.sqlite3") as db:
        db.execute("CREATE TABLE markets(inst TEXT, outcome TEXT, state TEXT, disputed INTEGER, settle REAL)")
        db.execute("INSERT INTO markets VALUES('BTC-TEST', '1', 'expired', 0, 101.0)")
    done = exp.step(tmp_path, tmp_path, START + exp.PERIOD, verify_clock=False)
    assert done["distinct_decisive_contracts"] == 1
    assert done["accounts"][0]["net_return"] is None
    assert done["accounts"][1]["wins"] == 1
    assert done["accounts"][1]["net_usdt"] > 0 and done["accounts"][1]["fees"] > 0
    assert done["accounts"][1]["holds"]["already_entered_contract"] == 1


def test_missing_slots_immutable_reports_and_cutoff(tmp_path, monkeypatch):
    monkeypatch.setattr(exp, "market_candidate", lambda *_: None)
    exp.initialize(tmp_path, START)
    exp.step(tmp_path, tmp_path, START, verify_clock=False)
    first = exp.step(tmp_path, tmp_path, START + 3 * exp.PERIOD, verify_clock=False)
    assert first["latest_gap"]["missed_slots"] == 2
    assert first["observed_slots"] == 2 and first["expected_slots"] == 4
    snap = exp.step(tmp_path, tmp_path, START + exp.HOUR, verify_clock=False)
    first_hour = snap["checkpoints"][0]
    assert first_hour["observed_slots"] == 2
    final = exp.step(tmp_path, tmp_path, START + 72 * exp.HOUR, verify_clock=False)
    assert not final["active"] and not final["entries_open"]
    assert final["observed_slots"] == 3
    assert final["expected_slots"] == 1440
    assert [r["hour"] for r in final["checkpoints"]] == list(exp.CHECKPOINTS)
    assert final["checkpoints"][0] == first_hour


def test_worst_case_drawdown_and_visible_liquidity():
    capital = exp.new_account(17)
    capital["peak"] = 12.
    result = exp.try_entry(capital, signal(START), START, set())
    assert result["action"] == "HOLD"
    thin = signal(START)
    thin["book"]["asks"] = [[.40, .2]]
    thin["book"]["bids"] = [[.39, .2]]
    assert exp.try_entry(exp.new_account(200), thin, START, set())["action"] == "HOLD"


def test_market_candidate_uses_f1_inputs_and_registered_book(tmp_path, monkeypatch):
    from research.predictive import ec43agent

    with sqlite3.connect(tmp_path / "stage42-ws.sqlite3") as ws:
        ws.executescript("CREATE TABLE books(inst TEXT,recv_ms INTEGER,bids TEXT,asks TEXT);"
                         "CREATE TABLE sessions(connect_ms INTEGER,alive_ms INTEGER);")
        ws.execute("INSERT INTO sessions VALUES(?,?)", (START - 2000, START))
        ws.execute("INSERT INTO books VALUES('BTC-TEST',?,?,?)", (START, '[[0.39,1000]]', '[[0.40,1000]]'))
    with sqlite3.connect(tmp_path / "stage41-events.sqlite3") as markets:
        markets.execute("CREATE TABLE markets(inst TEXT, series TEXT, exp_ms INTEGER, strike REAL, state TEXT, disputed INTEGER, settle REAL)")
        markets.execute("INSERT INTO markets VALUES('BTC-TEST','BTC-UPDOWN-5MIN',?,100,'live',0,NULL)", (START + 60000,))
    monkeypatch.setattr(ec43agent, "index_feats_live", lambda *_: (101, .000001, {}))

    chosen = exp.market_candidate(tmp_path, START + 1)
    assert chosen["side"] == "UP" and chosen["expiry_ms"] == START + 60000
    assert chosen["index_price"] == 101 and chosen["index_variance"] == .000001
    assert exp.market_candidate(tmp_path, START + 16000) is None
