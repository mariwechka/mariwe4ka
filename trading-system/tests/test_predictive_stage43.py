"""Stage 43: Intelligent Entry Engine, Dynamic Stake 3.0, causal features, E3/E4 pipeline guards."""
import math
import sqlite3

import numpy as np
import pytest

from research.predictive import e34, ec43, protocol42, protocol43
from research.predictive import ec43entry as E
from research.predictive import micro_models as MM


def test_protocols_frozen():
    assert protocol42.VERSION == "ec42-v2" and protocol42.digest() == "d4cbb997538bb3f9"
    assert protocol43.VERSION == "ec43-v1" and protocol43.digest() == "8aebee3f761b09cf"
    d = protocol43.PROTOCOL["data"]
    # stage 43 never touches the ec42 confirmation window
    assert d["exploration_end_ms"] == protocol42.PROTOCOL["data"]["quote_split"]["confirmation_start_ms"]
    assert d["confirmation_start_ms"] - d["exploration_end_ms"] == 3 * 86_400_000


def test_high_probability_is_not_a_good_trade():
    dear = {"recv_ms": 0, "asks": [["0.97", "100"]], "bids": [["0.95", "100"]]}
    r = E.evaluate(.97, dear, 60, 10., 10.)
    assert r["action"] == "HOLD" and r["best"]["worst_ev_conservative"] < 0
    cheap = {"recv_ms": 0, "asks": [["0.40", "100"]], "bids": [["0.30", "100"]]}
    r = E.evaluate(.70, cheap, 60, 10., 10.)
    assert r["action"] == "ENTER" and r["side"] == "UP" and r["stake"] == 1.0  # R1: 10 % of 10 USDT


def test_every_fee_scenario_must_clear_the_edge():
    # p_low = 0.5307; primary all-in 0.5 + 0.01125 leaves 0.019 < 0.02 -> HOLD even though EV > 0
    book = {"recv_ms": 0, "asks": [["0.50", "100"]], "bids": [["0.10", "100"]]}
    r = E.evaluate(.58, book, 60, 100., 100.)
    assert r["action"] == "HOLD" and r["best"]["scenarios"]["primary"]["ev_share"] > 0


def test_stake3_rules():
    lv = [(.40, 100.)]
    s, why = E.stake3(10., 10., .57, lv)
    assert s == 0 and "below the 1 USDT minimum" in why[0]  # never rounded up
    s_full, _ = E.stake3(100., 100., .75, lv)
    s_dd, _ = E.stake3(90., 100., .75, lv)
    assert 0 < s_dd < s_full * .9 and s_full <= 10.  # drawdown shrinks the stake; R1 cap
    assert E.stake3(79., 100., .9, lv)[0] == 0  # 21 % drawdown: stop
    assert E.stake3(100., 100., .9, lv, same_symbol_open=1)[0] == 0
    cap = E.max_price(.6)
    assert E.stake3(100., 100., .6, [(cap + .01, 100.)])[0] == 0  # book above the edge price is not taken


def test_bands_and_timing():
    assert [E.band(x) for x in (.01, .1, .55, .9, .99)] == ["0.01-0.10", "0.10-0.20", "0.50-0.60", "0.90-0.99", "0.90-0.99"]
    assert E.timing_class(0, 100) == "start" and E.timing_class(30, 100) == "after_first_move"
    assert E.timing_class(99, 100) == "near_expiry" and E.timing_class(100, 100) == "near_expiry"


def test_growth_projection_only_with_positive_lower_bound():
    assert "no confirmed edge" in E.growth_eval([.2, -1., .2, .2], 10, 10., [])["status"]
    g = E.growth_eval([.05] * 50 + [.04] * 50, 10, 10., [(1, 21.)])
    assert g["status"].startswith("hypothetical") and g["hours_to_target_at_mean"] > 0 and g["milestones"] == {20: 1}


class _Idx:
    def __init__(self, c):
        self.c = np.asarray(c, float)
        self.r = np.concatenate([[0.], np.diff(np.log(self.c))])
        self.t0 = 0


def test_index_features_are_causal():
    rng = np.random.default_rng(1)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 1e-4, 2000)))
    a = ec43.index_feats(_Idx(c), 1500, 100., math.log(c[1500] / 100), 1e-4)
    c2 = c.copy()
    c2[1501:] *= 1.05  # the future changes
    assert a == ec43.index_feats(_Idx(c2), 1500, 100., math.log(c2[1500] / 100), 1e-4)


def _micro_db(path, n=120, t0=1_000_000):
    db = sqlite3.connect(path)
    db.executescript(MM.__dict__.get("DDL", "") or """CREATE TABLE seconds(symbol TEXT, sec INTEGER, bid REAL, ask REAL,
      bid_sz REAL, ask_sz REAL, microprice REAL, spread_bp REAL, imb1 REAL, imb5 REAL, depth_bid5 REAL, depth_ask5 REAL,
      book_updates INTEGER, buy_vol REAL, sell_vol REAL, trades INTEGER, last_px REAL, book_lag_ms INTEGER,
      trade_lag_ms INTEGER, PRIMARY KEY(symbol, sec)); CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);""")
    for i in range(n):
        db.execute("INSERT INTO seconds VALUES('BTC-USDT',?,100,100.02,1,1,100.01,2,0,.1,50,50,3,1,1,2,100.01,100,100)",
                   (t0 + i,))
    db.commit()
    return db


def test_micro_features_use_only_delivered_seconds(tmp_path):
    p = str(tmp_path / "m.sqlite3")
    db = _micro_db(p)
    m = ec43.Micro(sqlite3.connect(p))
    t = 1_000_000 + 60
    a = m.feats("BTC-USDT", t, 1.)
    db.execute("UPDATE seconds SET imb5=.9, buy_vol=50 WHERE sec>=?", (t - 1,))  # second t-1 is not delivered at t
    db.commit()
    assert ec43.Micro(sqlite3.connect(p)).feats("BTC-USDT", t, 1.) == a


def test_books_lookup_respects_receive_time_and_age():
    ev = sqlite3.connect(":memory:")
    ev.executescript("CREATE TABLE books(inst TEXT, recv_ms INTEGER, levels TEXT);")
    ev.execute("INSERT INTO books VALUES('X', 1000, '{\"bids\": [[\"0.4\", \"1\"]], \"asks\": [[\"0.6\", \"1\"]]}')")
    ev.execute("INSERT INTO books VALUES('X', 9000, '{\"bids\": [[\"0.1\", \"1\"]], \"asks\": [[\"0.2\", \"1\"]]}')")
    b = ec43.Books(ev, None)
    assert b.at("X", 4000)["asks"][0][0] == "0.6"
    assert b.at("X", 7000) is None  # REST snapshot older than 5 s
    assert b.at("X", 500) is None  # nothing received yet


def test_e34_splits_and_readiness_gate(tmp_path):
    t = np.arange(0, 3000) * 60_000
    tr, ca, te = e34.splits(t)
    gap = (e34.SPLIT["horizon"] + e34.SPLIT["embargo_minutes"]) * 60_000
    assert t[tr].max() + gap < t[ca].min() and t[ca].max() + gap < t[te].min()
    p = str(tmp_path / "micro.sqlite3")
    _micro_db(p, 600).execute("SELECT 1")
    with pytest.raises(MM.NotReady):
        e34.train({}, p, 1_000_600)
    assert e34.status(p, 1_000_600)["train_allowed"] is False


def test_reason_keys_group_numbers():
    assert E.reason_key("conservative EV -0.2 per share") == E.reason_key("conservative EV +0.01 per share")
