"""Stage 42: Event Contracts probability study, simulator statuses, stake 2.0, archivers."""
import math
import sqlite3

import numpy as np
import pytest

pytest.importorskip("scipy")

from research.predictive import ec42, ecsim42 as S  # noqa: E402
from research.predictive.ec42ws import Store  # noqa: E402
from research.predictive.protocol42 import PROTOCOL, VERSION, digest  # noqa: E402

BOOK = {"recv_ms": 1000, "asks": [["0.50", "1"], ["0.60", "10"]], "bids": [["0.40", "5"]]}


def test_protocol_registered():
    assert VERSION == "ec42-v2" and digest() == "d4cbb997538bb3f9"
    assert set(S.STATUSES) == {"HOLD", "SIGNAL", "ORDER_NOT_FILLED", "PARTIALLY_FILLED", "FILLED", "WIN", "LOSS",
                               "CANCELLED", "DATA_UNAVAILABLE"}


def test_kind_does_not_confuse_15min_with_5min():
    assert ec42.kind("BTC-UPDOWN-15MIN") == "15MIN" and ec42.kind("ETH-UPDOWN-5MIN") == "5MIN"
    assert ec42.W("SOL-UPDOWN-15MIN") == 60 and ec42.W("SOL-UPDOWN-5MIN") == 30


def test_fee_and_down_side_mapping():
    assert S.fee_per_share(.5) == pytest.approx(.01125)  # OKX notice: 1.125 USDT for 100 shares at 0.50
    assert S.side_levels(BOOK, "DOWN") == [(pytest.approx(.6), 5.)]


def test_execution_statuses():
    assert S.execute(BOOK, "UP", 1., 7000, True)["status"] == "DATA_UNAVAILABLE"  # quote older than 5 s
    assert S.execute(BOOK, "UP", 1., 900, True)["status"] == "DATA_UNAVAILABLE"  # quote from the future
    assert S.execute({**BOOK, "asks": []}, "UP", 1., 2000, True)["status"] == "ORDER_NOT_FILLED"
    thin = {**BOOK, "asks": [["0.50", "1"]]}
    r = S.execute(thin, "UP", 5., 2000, False)
    assert r["status"] == "LOSS" and r["fill"] == "PARTIALLY_FILLED" and r["net"] == pytest.approx(-r["spent"])
    assert S.execute(BOOK, "UP", 1., 2000, None)["status"] == "FILLED"  # outcome pending: open, not a win
    w = S.execute(BOOK, "UP", 1., 2000, True)
    assert w["status"] == "WIN" and w["net"] == pytest.approx(w["shares"] - 1.)
    assert S.execute(BOOK, "UP", 1., 2000, True, "settlement_2pct")["net"] < w["net"]


def test_websocket_book_stays_current_within_its_session():
    sessions = [(500, 20_000)]
    assert S.ws_current(sessions, 1000, 20_000) and not S.ws_current(sessions, 1000, 30_000)
    assert not S.ws_current(sessions, 400, 2000)  # received before this session: unknown state
    assert not S.ws_current(sessions, 3000, 2000)  # from the future
    assert S.execute({**BOOK, "current": True}, "UP", 1., 60_000, True)["status"] == "WIN"


def test_stake2_holds_instead_of_rounding_up():
    deep = [(.40, 1000.)]
    stake, why = S.stake2(10., 10., .45, deep)  # small edge: half Kelly on 10 USDT is below 1 USDT
    assert stake == 0. and "not rounded up" in why[0]
    stake, _ = S.stake2(10., 10., .80, deep)
    assert 1. <= stake <= 1.  # R1 caps at 10% of 10 USDT
    assert S.stake2(7.9, 10., .9, deep)[0] == 0.  # drawdown stop of R1 (20%)
    assert S.stake2(100., 100., .9, deep, same_symbol_open=1)[0] == 0.
    assert S.stake2(100., 100., .9, [(.40, 2.)])[0] == 0.  # half of a 0.8 USDT book is below 1 USDT


def test_settlement_variance_and_bootstrap():
    assert ec42.var_units(1, 1) == 1 and ec42.var_units(11, 1) == 11
    w = 30
    v = ec42.var_units(1, w)  # mean of R_1..R_30 for unit steps: (w+1)(2w+1)/(6w)
    assert v == pytest.approx(sum(min(i, j) for i in range(1, w + 1) for j in range(1, w + 1)) / w ** 2)
    zeros = np.zeros(3600)
    assert ec42.p_boot(zeros, 1e-4, 100, 30, paths=200) == 1. and ec42.p_boot(zeros, -1e-4, 100, 30, paths=200) == 0.
    r = np.random.default_rng(0).normal(0, 1e-4, 3600)
    assert .45 < ec42.p_boot(r - r.mean(), 0., 200, 60, paths=4000) < .55
    # as registered, F3 keeps the last hour's mean drift: its sign moves the probability
    assert (ec42.p_boot(r, 0., 200, 60, paths=4000) - .5) * r.mean() > 0


def test_index_rule_and_causality():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE index_1s(symbol TEXT, ts INTEGER, c REAL)")
    t0 = 1_000_000
    px = 100 + np.cumsum(np.random.default_rng(1).normal(0, .01, 6000))
    db.executemany("INSERT INTO index_1s VALUES('BTC-USDT', ?, ?)", [((t0 + i) * 1000, float(p)) for i, p in enumerate(px)])
    idx = ec42.Index(db, "BTC-USDT")
    start, exp = t0 + 5000, t0 + 5300
    settle = float(px[exp - 30 - t0:exp - t0].mean())
    m = {"sym": "BTC", "series": "BTC-UPDOWN-5MIN", "start": start, "exp": exp, "strike": float(px[start - t0]), "settle": settle}
    rc = ec42.rule_check([m], {"BTC": idx})
    assert rc["settle_A_match"] == 1 and rc["strike_match"] == 1
    f = ec42.fair(idx, start, exp, 30, 60, 6., m["strike"])
    db.execute("DELETE FROM index_1s WHERE ts >= ?", ((start + 60) * 1000,))  # seconds after the decision do not exist yet
    cut = ec42.Index(db, "BTC-USDT")
    g = ec42.fair(cut, start, exp, 30, 60, 6., m["strike"])
    assert g["F1"] == pytest.approx(f["F1"]) and g["F2"] == pytest.approx(f["F2"])


def test_holm_and_block_bootstrap():
    assert ec42.holm([.01, .04, .03]) == pytest.approx([.03, .06, .06])
    a, b = np.ones(400) * .3, np.ones(400) * .2
    res = ec42.block_boot_diff(a, b, np.repeat(np.arange(40), 10), 200)
    assert res["mean_diff"] == pytest.approx(.1)


def test_ws_store_flags_duplicates_and_disorder():
    st = Store(":memory:")
    assert st.check("X", 10, 5) and not st.check("X", 11, 5)
    st.check("X", 9, 4)
    assert st.q["duplicates"] == 1 and st.q["out_of_order"] == 1
    st.handle({"arg": {"channel": "books5", "instId": "I"}, "data": [{"ts": "1", "seqId": 1, "bids": [["0.4", "2", "0", "1"]],
                                                                      "asks": []}]}, 5)
    assert st.db.execute("SELECT bid, ask FROM books").fetchone() == (.4, None)
    assert math.isclose(PROTOCOL["fees"]["primary"]["taker_k1"], .045)
