import numpy as np
import pandas as pd

from research.predictive import ai41, sens41, void41


def test_sim_one_contract_and_index_tie_rule():
    ts = np.arange(20) * 60_000
    p = np.full((20, 3, 11), .5)
    p[0, 0, 5] = .8  # one strong UP forecast at 6 min
    y = np.full((20, 3, 11), 1.)
    flat = np.zeros((20, 3, 11), bool)
    flat[0, 0, 5] = True
    pf = np.zeros((1, 3, 11))
    plain = ai41.sim(ts, p, y, flat, pf, list(range(11)))
    assert len(plain) == 1 and plain[0][2] == 6 and plain[0][4] == 0.  # FLAT returns the stake
    tie = ai41.sim(ts, p, y, flat, pf, list(range(11)), tie_up=True)
    assert tie[0][4] == ai41.R.PAYOUT  # documented index rule: settlement >= strike resolves Up
    p[1, 1, 0] = .9  # a later signal while the first contract is open is ignored
    assert len(ai41.sim(ts, p, y, flat, pf, list(range(11)))) == 1


def test_sim_per_minute_prefers_shorter_contract_with_similar_ev():
    ts = np.arange(30) * 60_000
    p = np.full((30, 3, 11), .5)
    p[0, 0, 0] = .62  # 1 min
    p[0, 0, 10] = .63  # 15 min
    y = np.ones((30, 3, 11))
    flat = np.zeros((30, 3, 11), bool)
    pf = np.zeros((1, 3, 11))
    assert ai41.sim(ts, p, y, flat, pf, list(range(11)))[0][2] == 15
    assert ai41.sim(ts, p, y, flat, pf, list(range(11)), per_minute=True)[0][2] == 1


def test_sequence_inputs_never_cross_symbols_or_look_ahead():
    n = 70
    panel = pd.DataFrame({c: np.r_[np.arange(n), 1000 + np.arange(n)].astype(float) for c in ai41.CHANNELS})
    for c in ai41.ALL_FEATURES:
        panel[c] = 0.
    starts = np.r_[np.zeros(n, int), np.full(n, n)]
    inp = ai41.Inputs(panel, starts, np.arange(2 * n), ["lag0"], ai41.ALL_FEATURES)
    xs, _ = inp.get(np.array([n + 5, 65]))
    raw = lambda v: v * inp.ch_sd[0] + inp.ch_mu[0]
    assert np.allclose(raw(xs[0, -6:, 0]), 1000 + np.arange(6))  # only the second symbol's own past
    assert np.allclose(xs[0, :-6, 0], 0)  # padded, not borrowed from the first symbol
    assert np.isclose(raw(xs[1, -1, 0]), 65) and np.isclose(raw(xs[1, 0, 0]), 6)  # ends at the decision minute


def test_void_audit_counts_only_fills_inside_the_window(monkeypatch):
    monkeypatch.setattr(void41, "fills_before", lambda c, s, before: [before - 1 - 500, 900])
    assert void41.first_fill(None, "BTC-USDT", 1000, 2000) == 1500
    monkeypatch.setattr(void41, "fills_before", lambda c, s, before: [999, 10])
    assert void41.first_fill(None, "BTC-USDT", 1000, 2000) is None


def test_sensitivity_grid_is_the_registered_one():
    keys = [k for k, _ in sens41.jobs()]
    s = sens41.S
    assert len(keys) == len(set(keys)) == (len(s["policies"]) * len(s["accuracy"]) * len(s["void"]) * len(s["payout"])
                                           * len(s["signals_per_hour"]) * len(s["expiry_min"]))


def test_event_contract_pnl_pays_one_per_share_net_of_taker_fee():
    from research.predictive.ecsim41 import ec_pnl
    shares = 1 / (.5 * (1 + .045 * .5))
    assert abs(ec_pnl(True, .5) - (shares - 1)) < 1e-12
    assert ec_pnl(False, .5) == -1
    assert ec_pnl(True, .5, .02) < ec_pnl(True, .5)


def test_event_contract_entry_uses_only_real_trades_of_that_side():
    import sqlite3
    from research.predictive.ec41 import DDL
    from research.predictive.ecsim41 import entry_prices
    db = sqlite3.connect(":memory:")
    db.executescript(DDL)
    db.executemany("INSERT INTO trades VALUES('X',?,?,?,?,?)", [(1, 1_000, .40, 10, "buy"), (2, 2_000, .60, 30, "buy"),
                                                               (3, 70_000, .90, 5, "sell")])  # after the first minute
    p = entry_prices(db, "X", 0)
    assert abs(p["UP"][0] - .55) < 1e-12 and "DOWN" not in p


def test_event_contract_markets_keep_rows_without_inst_id():
    import sqlite3
    from research.predictive.ec41 import DDL, upsert_markets
    db = sqlite3.connect(":memory:")
    db.executescript(DDL)
    upsert_markets(db, [{"instId": "", "eventId": "SOL-UPDOWN-15MIN-261205-0645-0700", "seriesId": "SOL-UPDOWN-15MIN",
                         "listTime": "", "expTime": "1796425200000", "fixTime": "1796424301033", "floorStrike": "60.17",
                         "settleValue": "56.4317", "outcome": "2", "state": "expired", "disputed": False}])
    assert db.execute("SELECT inst, strike, outcome FROM markets").fetchone() == ("SOL-UPDOWN-15MIN-261205-0645-0700", 60.17, "2")
