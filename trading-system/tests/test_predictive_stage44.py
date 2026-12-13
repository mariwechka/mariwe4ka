"""Stage 44: adaptive position management, early exit, maker entry, stake 4.0 and the shadow manager."""
import json
import sqlite3

import pytest

from research.predictive import ec44, ec44pm as PM, protocol42, protocol43, protocol44
from research.predictive.ec44agent import PositionManager


def test_protocols_frozen_and_separate():
    assert protocol42.digest() == "d4cbb997538bb3f9" and protocol43.digest() == "8aebee3f761b09cf"
    assert protocol44.VERSION == "ec44-v1" and protocol44.digest() == "b2b3183bdfcb5c66"
    d, d43 = protocol44.PROTOCOL["data"], protocol43.PROTOCOL["data"]
    assert d["exploration_end_ms"] == d43["exploration_end_ms"]  # never reads the ec42 confirmation window
    assert d["confirmation_start_ms"] == d43["confirmation_start_ms"]
    assert set(protocol44.PROTOCOL["exit"]["policies"]) == set(PM.POLICIES)


def test_selfcheck():
    assert PM._selfcheck()


def test_sale_uses_bid_not_mid_and_fee_is_deducted():
    book = {"asks": [["0.70", "100"]], "bids": [["0.30", "100"]]}
    got, sold = PM.sale_value(PM.sell_levels(book, "UP"), 10)
    assert sold == 10 and got == pytest.approx(10 * (.30 - .045 * .3 * .7))
    got, _ = PM.sale_value(PM.sell_levels(book, "DOWN"), 10)  # a Down holder sells at 1 - Up ask
    assert got == pytest.approx(10 * (.30 - .045 * .3 * .7))


def test_unrealised_gain_is_not_profit():
    pos = dict(PM.entry({"asks": [["0.50", "100"]], "bids": [["0.48", "100"]]}, "UP"), side="UP")
    st = PM.new_state(pos)
    # the mid rose to 0.75 but the bid is 0.50: the hold reference still loses everything on a losing expiry
    PM.step(st, pos, {"asks": [["0.99", "100"]], "bids": [["0.51", "100"]]}, {"p": .9, "volr": 1., "cross60": 0,
                                                                              "can_exit": True}, 20)
    assert PM.settle(st["P0_hold"], pos, 0)["primary"] == -1.


def test_wait_for_expiry_after_cutoff_and_partial_close_once():
    pos = dict(PM.entry({"asks": [["0.50", "100"]], "bids": [["0.48", "100"]]}, "UP"), side="UP")
    st = PM.new_state(pos)
    a = PM.decide("P5_adaptive", st["P5_adaptive"], {"p": .6, "sale_share": .6, "sale_pos": .7, "spent": 1.,
                                                     "can_exit": False})
    assert a[0] == "WAIT_FOR_EXPIRY"
    book = {"asks": [["0.80", "100"]], "bids": [["0.78", "100"]]}
    ctx = {"p": .76, "volr": 1., "cross60": 0, "can_exit": True}  # sale 0.772 net: between hold 0.76 and high 0.81
    acts = dict((k, a) for k, a, *_ in PM.step(st, pos, book, ctx, 30))
    assert acts.get("P5_adaptive") == "PARTIAL_CLOSE" and st["P5_adaptive"]["held"] == pytest.approx(.5)
    acts = dict((k, a) for k, a, *_ in PM.step(st, pos, book, ctx, 40))
    assert "P5_adaptive" not in acts  # half is taken only once while the sale stays inside the band


def test_maker_touch_is_not_fill_and_queue_matters():
    lim = {"px": .50, "queue": 50.}
    assert PM.maker_fill(lim, "UP", [(2000, .50, 10.)], 1000) == {"A": None, "B": None}
    assert PM.maker_fill(lim, "UP", [(2000, .50, 60.)], 1000)["B"] == 2000  # 60 >= 50 ahead + 2 ours
    assert PM.maker_fill(lim, "UP", [(70_000, .40, 60.)], 1000)["A"] is None  # after the 60 s life
    assert PM.maker_fill(lim, "DOWN", [(2000, .51, 1.)], 1000)["A"] == 2000  # Down at 0.50 = Up traded above 0.50


def test_stake4_never_rounds_up_or_raises_limits():
    assert PM.stake4(10, 10, .5, .25, 1000)[0] == 1.0  # f capped by R1 10 %
    assert PM.stake4(10, 10, .01, .5, 1000)[0] == 0
    assert PM.stake4(10, 12.6, .5, .25, 1000)[0] == 0  # drawdown >= 20 %: stop


def test_cohort_entries_and_manage_are_causal():
    rows = [{"fresh": True, "p_up": .6, "d": 10, "qualifies": False},
            {"fresh": True, "p_up": .9, "d": 20, "qualifies": True, "eng_side": "UP"}]
    e = ec44.cohort_entries(rows)
    assert e == {"C3_f1_first": (0, "UP"), "C2_favourite": (1, "UP"), "C1_engine": (1, "UP")}
    book = {"asks": [["0.60", "100"]], "bids": [["0.58", "100"]]}
    rich = {"asks": [["0.99", "100"]], "bids": [["0.98", "100"]]}
    rows = [{"fresh": True, "p_up": .6, "d": 10}, {"fresh": True, "p_up": .7, "d": 20}]
    r = ec44.manage(rows, [book, rich], 0, "UP", 0, 300)
    assert r["net"]["P1_take_profit"]["primary"] > 0 > r["net"]["P0_hold"]["primary"]
    assert r["hold_s"]["P1_take_profit"] == 10 and r["hold_s"]["P0_hold"] == 290


def test_shadow_manager_records_before_outcome(tmp_path):
    ws, ev = tmp_path / "ws.sqlite3", tmp_path / "ev.sqlite3"
    w = sqlite3.connect(ws)
    w.executescript("CREATE TABLE sessions(connect_ms INTEGER, alive_ms INTEGER); CREATE TABLE books(inst TEXT, ts INTEGER,"
                    " recv_ms INTEGER, bids TEXT, asks TEXT); CREATE TABLE trades(inst TEXT, ts INTEGER, px REAL, sz REAL);")
    w.commit()
    e = sqlite3.connect(ev)
    e.executescript("CREATE TABLE markets(inst TEXT, state TEXT, outcome TEXT); CREATE TABLE books(inst TEXT, recv_ms INTEGER);")
    e.commit()
    pm = PositionManager(str(ws), str(ev), str(tmp_path / "s44.sqlite3"), str(tmp_path), str(tmp_path))
    m = {"series": "BTC-UPDOWN-5MIN", "exp": 10_000_000, "strike": 100., "sym": "BTC"}
    book = {"asks": [["0.60", "100"]], "bids": [["0.58", "100"]]}
    pm.check("I1", m, 10, 9_710_000, .7, book, {"volr": 1., "cross60": 0, "o_mom30": .1}, 260)
    rich = {"asks": [["0.99", "100"]], "bids": [["0.97", "100"]]}
    pm.check("I1", m, 20, 9_720_000, .7, rich, {"volr": 1., "cross60": 0, "o_mom30": .1}, 260)
    acts = pm.db.execute("SELECT policy, action FROM actions").fetchall()
    assert ("P1_take_profit", "CLOSE_POSITION") in acts
    assert {c for (c,) in pm.db.execute("SELECT cohort FROM positions")} == {"C1_engine", "C3_f1_first"}  # p 0.7 < 0.85
    e.execute("INSERT INTO markets VALUES('I1','expired','2')")
    e.commit()
    pm.settle()
    nets = json.loads(pm.db.execute("SELECT nets FROM positions WHERE cohort='C3_f1_first'").fetchone()[0])
    assert nets["P0_hold"]["primary"] == -1. and nets["P1_take_profit"]["primary"] > 0
    pm.write_status()
    st = json.load(open(tmp_path / "stage44_status.json"))
    assert st["live_trading"] is False and st["counts"]["settled"] == 2
