from contextlib import closing
import json
import sqlite3

import pandas as pd
import pytest

from research.deriv_demo import demo_url
from research.fixed_adaptive import closed_context, decide, horizons, neutral_rsi
from research.fixed_adaptive_eval import evaluate as evaluate_adaptive
from research.fixed_adaptive_paper import ACCOUNTS, active_decisions
from research.fixed_lab import DELAY, SHADOW, Laboratory, cancel_queued, initialize_lab, match_tick, move_to_shadow, sweep
from research.fixed_lab_chart import COLUMNS, Chart
from research.fixed_lab_models import DAY_MS, embargoed
from research.fixed_lab_ops import backup, reports, summary_lab
from research.fixed_lab_signals import HORIZONS_MIN, expected_value, select_candidate, signal_factors
from research.fixed_lab_shadow import BookWindow, evaluate, hypotheses
from research.fixed_time import START, initialize, open_db


def snapshot(symbol_price=100.0):
    micro = {"spread": .00002, "depth_quote": 200_000, "trades_15s": 20, "realized_vol": .0005,
             "imbalance": .8, "flow": .4, "peer_return": .0006}
    technical = {"adx": 30, "ema_trend": .003, "atr_pct": .001, "volume_ratio": 1.4}
    regime, signals = signal_factors(technical, micro, {"5": .0005, "30": .0004}, symbol_price)
    return {"issued_ms": 100_000, "price": symbol_price, "micro": micro, "technical": technical,
            "regime": regime, "signals": signals}


def test_adaptive_whole_minute_selection_uses_context_and_no_fake_probabilities():
    good = snapshot()
    bad = snapshot(200)
    bad["micro"]["spread"] = .05
    chosen, rejected = select_candidate("adaptive", {"BTC-USDT": good, "ETH-USDT": bad}, {}, 85)
    assert chosen["minutes"] == 8 and chosen["symbol"] == "BTC-USDT" and chosen["direction"] == "UP"
    assert chosen["regime"] == "strong_up" and chosen["probabilities"] is None
    assert "ETH-USDT" in rejected["rejected"]
    assert select_candidate("logistic", {"BTC-USDT": good}, {}, 85)[0] is None
    assert select_candidate("adaptive", {"BTC-USDT": good}, {}, 85, 15)[0]["minutes"] == 15
    assert len(HORIZONS_MIN) == 11 and 4 in HORIZONS_MIN and 9 in HORIZONS_MIN
    assert expected_value({"UP": .60, "DOWN": .35, "FLAT": .05}, "UP", 85) == pytest.approx(.16)


def test_lab_first_subsequent_tick_fixed_expiry_and_independent_wallets(tmp_path):
    with closing(open_db(tmp_path)) as db:
        initialize(db)
        initialize_lab(db)
        lab = Laboratory(db, {}, {})
        instant = 100_000
        lab.decide({"BTC-USDT": snapshot()}, instant)
        row = db.execute("SELECT * FROM lab_bets WHERE account='book'").fetchone()
        assert row["state"] == "queued"
        match_tick(db, "ETH-USDT", instant + DELAY, 999, 40, instant + DELAY)
        match_tick(db, "BTC-USDT", instant + DELAY - 1, 100, 10, instant + DELAY - 1)
        assert db.execute("SELECT state FROM lab_bets WHERE id=?", (row["id"],)).fetchone()[0] == "queued"
        start = instant + DELAY + 15
        match_tick(db, "BTC-USDT", start, 100.01, 20, start)
        open_row = db.execute("SELECT * FROM lab_bets WHERE id=?", (row["id"],)).fetchone()
        assert open_row["entry"] == 100.01 and open_row["expires_ms"] == start + 60_000
        expiry = open_row["expires_ms"]
        match_tick(db, "BTC-USDT", expiry - 1, 500, 10, expiry - 1)
        match_tick(db, "BTC-USDT", expiry + 100, 100.02, 30, expiry + 100)
        match_tick(db, "BTC-USDT", expiry + 100, 1, 30, expiry + 100)
        result = db.execute("SELECT outcome,pnl,balance_after FROM lab_bets WHERE id=?", (row["id"],)).fetchone()
        assert tuple(result) == ("UP", 85000, START + 85000)
        cancel_queued(db, "test_reconnect")
        assert db.execute("SELECT count(*) FROM accounts WHERE balance=?", (START,)).fetchone()[0] == 6
        assert db.execute("SELECT count(*) FROM lab_bets WHERE state='queued'").fetchone()[0] == 0
        registered = int(db.execute("SELECT value FROM metadata WHERE key='lab_registered_ms'").fetchone()[0])
    reports(tmp_path, registered + DAY_MS - 1)
    assert {r["kind"] for r in summary_lab(tmp_path, "BTC-USDT")["reports"]} == {"15min", "hour"}
    reports(tmp_path, registered + DAY_MS)
    snap = summary_lab(tmp_path, "BTC-USDT")
    assert len(snap["accounts"]) == 23 and len(snap["reports"]) == 3
    assert next(a for a in snap["accounts"] if a["id"] == "book")["net"] == 85_000


def test_shadow_accounts_finish_open_bets_keep_balance_and_keep_observing(tmp_path):
    with closing(open_db(tmp_path)) as db:
        initialize(db)
        initialize_lab(db)
        lab = Laboratory(db, {}, {})
        instant = 100_000
        lab.decide({"BTC-USDT": snapshot()}, instant)
        start = instant + DELAY + 15
        match_tick(db, "BTC-USDT", start, 100.01, 20, start)
        assert move_to_shadow(db, ["book"], "owner", instant) == []  # open bet: not yet
        expiry = db.execute("SELECT expires_ms FROM lab_bets WHERE account='book'").fetchone()[0]
        match_tick(db, "BTC-USDT", expiry + 100, 99.0, 30, expiry + 100)  # settles by the normal rule
        balance = db.execute("SELECT balance FROM lab_accounts WHERE id='book'").fetchone()[0]
        assert balance == START - 100_000
        assert move_to_shadow(db, ["book"], "owner", expiry)[0]["balance"] == balance
        assert db.execute("SELECT stopped FROM lab_accounts WHERE id='book'").fetchone()[0] == SHADOW
        later = expiry + 20_000
        lab.decide({"BTC-USDT": snapshot()}, later)
        assert db.execute("SELECT count(*) FROM lab_bets WHERE account='book'").fetchone()[0] == 1
        shadow = db.execute("SELECT * FROM lab_shadow_bets WHERE account='book'").fetchone()
        assert shadow["state"] == "queued"
        match_tick(db, "BTC-USDT", later + DELAY + 5, 100.0, 10, later + DELAY + 5)
        end = db.execute("SELECT expires_ms FROM lab_shadow_bets WHERE id=?", (shadow["id"],)).fetchone()[0]
        match_tick(db, "BTC-USDT", end + 50, 101.0, 10, end + 50)
        assert tuple(db.execute("SELECT state,outcome FROM lab_shadow_bets WHERE id=?", (shadow["id"],)).fetchone()) == ("closed", "UP")
        assert db.execute("SELECT balance FROM lab_accounts WHERE id='book'").fetchone()[0] == balance
        log = json.loads(db.execute("SELECT value FROM metadata WHERE key='lab_shadow_accounts'").fetchone()[0])
        assert log[0]["reason"] == "owner"


def test_lab_preserves_expiries_across_reconnect_and_labels_missing_coverage(tmp_path):
    with closing(open_db(tmp_path)) as db:
        initialize(db)
        initialize_lab(db)
        instant = 100_000
        Laboratory(db, {}, {}).decide({"BTC-USDT": snapshot()}, instant)
        start = instant + DELAY + 15
        match_tick(db, "BTC-USDT", start, 100, 10, start)
        cancel_queued(db, "feed_interrupted")
        assert db.execute("SELECT count(*) FROM lab_bets WHERE state='open'").fetchone()[0] > 1
        lab = Laboratory(db, {}, {})
        gaps = {"BTC-USDT": "websocket_gap"}
        expiry = start + 60_000
        # The recovery tick crosses the book's expiry. A longer contract has
        # a known stream before expiry and can still complete on a later tick.
        lab.on_tick("BTC-USDT", expiry + 100, 101, 1, 50, expiry + 150, expiry + 150, {}, None, gaps)
        book = db.execute("SELECT * FROM lab_bets WHERE account='book'").fetchone()
        assert (book["outcome"], book["void_reason"], book["pnl"], book["balance_after"]) == (
            "VOID", "websocket_gap", 0, START)
        assert "BTC-USDT" not in gaps
        longer = db.execute("SELECT * FROM lab_bets WHERE state='open' ORDER BY minutes LIMIT 1").fetchone()
        assert lab.watch["BTC-USDT"] == longer["expires_ms"]
        later = longer["expires_ms"]
        sweep(db, later + 2100, {})
        price = longer["entry"] * (1.01 if longer["direction"] == "UP" else .99)
        match_tick(db, "BTC-USDT", later + 1900, price, 400, later + 2300)
        resolved = db.execute("SELECT outcome,void_reason,pnl FROM lab_bets WHERE id=?", (longer["id"],)).fetchone()
        assert tuple(resolved) == (longer["direction"], None, longer["stake"] * longer["payout"] // 100)
        latest = db.execute("SELECT max(expires_ms) FROM lab_bets WHERE state='open'").fetchone()[0]
        assert latest is not None
        sweep(db, latest + 3501, {})
        assert db.execute("SELECT count(*) FROM lab_bets WHERE void_reason='no_tick_in_window'").fetchone()[0]


def test_completed_context_never_reads_future_candles():
    past = [(i * 60000, 100 + i * .01, 101 + i * .01, 99, 100.2 + i * .01, 10) for i in range(70)]
    chart = Chart()
    chart.seed(pd.DataFrame(past, columns=COLUMNS))
    as_of = 70 * 60_000
    first, bars = chart.chart_at(as_of)
    chart.seed(pd.DataFrame([(as_of, 9999, 9999, 9999, 9999, 9999)], columns=COLUMNS))
    second, same_bars = chart.chart_at(as_of)
    assert first == second and bars == same_bars and bars[-1]["close"] < 110
    assert first["rsi"] is not None and first["sma20"] is not None


def test_adaptive_neutral_rsi_and_complete_only_context():
    assert pd.isna(neutral_rsi(pd.Series([100.] * 14)).iloc[-1])
    assert neutral_rsi(pd.Series([100.] * 20)).iloc[-1] == 50
    assert neutral_rsi(pd.Series(range(1, 21))).iloc[-1] == 100
    assert neutral_rsi(pd.Series(range(21, 1, -1))).iloc[-1] == 0
    chart = Chart()
    rows = [(i * 60_000, 100, 101, 99, 100, 10) for i in range(61)]
    rows.append((61 * 60_000, 100, 1000, 99, 999, 100))
    chart.seed(pd.DataFrame(rows, columns=COLUMNS))
    context = closed_context(chart, 61 * 60_000 + 30_000)
    assert context["closed_minutes"] == 61
    assert context["rsi"] == 50 and context["bar_5m"] == context["bar_15m"] == 0
    del chart.minutes[30 * 60_000]
    assert closed_context(chart, 62 * 60_000) is None


def test_adaptive_v2_records_horizon_alternatives_and_one_open_shadow_per_policy():
    snap = snapshot()
    snap.update(roc={"5": .0002}, observed_tick_ms=120_000)
    snap["technical"].update(ema_slope=.002, sma20=99, macd=.08, boll_width=.001, support=95, resistance=110,
        retest=False, obv_change=1, breakout=0, false_breakout=0, divergence=0, candle_patterns=[],
        higher_high=True, higher_low=True, lower_high=False, lower_low=False, mean_distance=.002, ema_trend=.003,
        vwap=99)
    snap["micro"].update(quote_lag_ms=100, cvd_window=20)
    snap["price"] = 100
    context = dict(bar_1m=.001, bar_5m=.003, bar_15m=.004, rsi=70, vwap_full_session=False)
    book = {"imbalance_1": .8, "imbalance_3": .8, "mean_imbalance_5": .8}
    decision = decide(snap, context, book, [(55_000, 99, 1, "buy")], {})
    chosen = decision["policies"]["C"]
    assert chosen["direction"] == "UP" and chosen["method"] == "trend"
    assert chosen["minutes"] == 8 and set(chosen["horizons"]) == set(HORIZONS_MIN)
    assert chosen["alternatives"]["ev"] is None and decision["evidence"]["vwap"] is None
    decision.update(anchor=True, chosen=["C"])
    labels = dict.fromkeys(map(str, HORIZONS_MIN), "UP")
    result = evaluate_adaptive([(100_000, "BTC-USDT", decision, labels),
                                (100_000, "ETH-USDT", {**decision, "anchor": False, "chosen": []}, labels),
                                (160_000, "SOL-USDT", decision, labels)])
    assert result["common"] == 2 and result["metrics"]["C"]["wins"] == 1 and result["metrics"]["C"]["busy"] == 1
    assert result["metrics"]["ev"]["unavailable"] == 2
    assert result["paired"]["book"]["60m"][0]["adjusted_p"] is None


def test_adaptive_v2_distinguishes_ev_horizon_objectives_and_incomplete_calibration():
    snap = snapshot()
    calibrated = {
        ("strong_up", "chart", "UP", h): {"probabilities": {"UP": .50, "DOWN": .49, "FLAT": .01},
                                         "margin_ev": .15} for h in HORIZONS_MIN
    }
    calibrated["strong_up", "chart", "UP", 1] = {
        "probabilities": {"UP": .65, "DOWN": .32, "FLAT": .03}, "margin_ev": .07}
    calibrated["strong_up", "chart", "UP", 8] = {
        "probabilities": {"UP": .85, "DOWN": .10, "FLAT": .05}, "margin_ev": .60}
    chosen, ranks, variants, _, _, rule = horizons("strong_up", "chart", .8, snap, calibrated)
    assert rule == "ev_sqrt" and chosen == 1
    assert variants["ev"] == 8 and variants["conservative"] == variants["capital_time"] == 1
    assert ranks[8]["ev"] > ranks[1]["ev"] and ranks[8]["ev_sqrt"] < ranks[1]["ev_sqrt"]
    del calibrated["strong_up", "chart", "UP", 15]
    chosen, ranks, variants, _, _, rule = horizons("strong_up", "chart", .8, snap, calibrated)
    assert rule == "persistence_rank" and chosen == 8
    assert variants["ev"] is None and ranks[15]["probabilities"] is None


def test_active_abc_executes_frozen_signals_and_preserves_ledgers(tmp_path):
    from research.fixed_execution_report import execution_report

    with closing(open_db(tmp_path)) as db:
        initialize(db)
        initialize_lab(db)
        old = [tuple(r) for r in db.execute("SELECT * FROM lab_accounts ORDER BY id")]
        initialize_lab(db, active_execution=True)
        bins = {h: {"persistence_rank": 1 / (1 + abs(h - 2)), "probabilities": None, "ev": None}
                for h in HORIZONS_MIN}
        choice = dict(minutes=2, direction="UP", horizons=bins, method="flow", reason="fixture threshold passed",
                      rank_method="persistence_rank", persistence_minutes=2, score=.71, supports=["flow"], opposes=[])
        stamp = 200_000
        snap = {"observed_tick_ms": stamp - 50, "adaptive_research": {
            "chosen": ["C"], "policies": {"C": choice}, "version": "fixed-adaptive-v2",
            "reference_price": 100., "regime": "impulse", "scores": {"flow": .71}, "evidence": {"lag_ms": 50}}}
        with db:
            assert active_decisions(db, {"BTC-USDT": snap}, stamp)["adaptive_paper_C"]["state"] == "queued"
            assert active_decisions(db, {"BTC-USDT": snap}, stamp + 10_000)["adaptive_paper_C"]["state"] == "busy"
        assert db.execute("SELECT count(*) FROM lab_bets").fetchone()[0] == 1
        match_tick(db, "BTC-USDT", stamp + DELAY - 1, 99.99, 100, stamp + DELAY - 1)
        assert db.execute("SELECT state FROM lab_bets").fetchone()[0] == "queued"
        fill = stamp + 250
        match_tick(db, "BTC-USDT", fill, 100.01, 50, fill + 50)
        expiry = fill + 120_000
        with closing(open_db(tmp_path)) as recovered:
            initialize_lab(recovered, active_execution=True)
            assert Laboratory(recovered, {}, {}).watch["BTC-USDT"] == expiry - 2000
            assert active_decisions(recovered, {"BTC-USDT": snap}, stamp + 11_000)["adaptive_paper_C"]["state"] == "busy"
            recovered.commit()
            match_tick(recovered, "BTC-USDT", expiry - 100, 99.9, 50, expiry - 50)
            match_tick(recovered, "BTC-USDT", expiry + 100, 100.05, 50, expiry + 150)
            match_tick(recovered, "BTC-USDT", expiry + 100, 90, 50, expiry + 150)
        initialize_lab(db, active_execution=True)
        assert tuple(db.execute("SELECT reference,entry,expires_ms,exit,pnl FROM lab_bets").fetchone()) == (
            100., 100.01, expiry, 100.05, 85000)
        assert tuple(db.execute("SELECT outcome,pnl FROM lab_execution_control").fetchone()) == ("DOWN", -100000)
        assert db.execute("SELECT balance FROM lab_accounts WHERE id='adaptive_paper_C'").fetchone()[0] == START + 85000
        assert [tuple(r) for r in db.execute("SELECT * FROM lab_accounts ORDER BY id") if r["id"] not in ACCOUNTS] == old
        assert [r[0] for r in db.execute("SELECT DISTINCT balance FROM accounts")] == [START]
        report = execution_report(db)["adaptive_paper_C"]
        assert report["settlement_control"]["different_outcome"] == 1 and report["accuracy"] == 1
    panel = summary_lab(tmp_path, "BTC-USDT")
    assert len(panel["accounts"]) == 23 and len(panel["active_execution"]["accounts"]) == 3
    assert panel["active_execution"]["bets"][0]["decision_to_entry_ms"] == 250


def test_shadow_uses_observed_depth_and_pairs_same_complete_opportunities():
    book = BookWindow()
    bids = [(100, 20), (99, 3), (98, 5)]
    asks = [(101, 2), (102, 2), (103, 2)]
    for ts in (0, 1000, 2000, 8000):
        book.record(ts, bids, asks)
    observed = book.at(2000)
    assert observed["at_ms"] == 2000 and observed["samples"] == 3
    assert observed["imbalance_1"] > observed["imbalance_3"] > 0
    snap = snapshot()
    snap["micro"].update(cvd_window=10, microprice=100.75)
    snap["technical"].update(support=90, resistance=110)
    snap["roc"] = {"5": .0004, "60": .002, "900": .005}
    result = hypotheses(snap, observed)
    assert result["directions"]["combined"] == "UP"
    assert result["minutes"] == 8 and set(result["ranks"]) == set(HORIZONS_MIN)
    assert result["probabilities"] is None and hypotheses(snap, book.at(9000)) is None

    def row(labels):
        return {"issued_ms": 100_000, "decision": json.dumps(result), "labels": json.dumps(labels)}

    labels = dict.fromkeys(HORIZONS_MIN, "UP")
    labels[1] = "DOWN"
    labels[5] = "VOID"
    report = evaluate([row(labels), row({1: "UP"})])
    assert report["opportunities"] == 1
    assert report["metrics"]["adaptive"]["net"] == .85
    assert report["metrics"]["fixed_1"]["net"] == -1
    assert report["metrics"]["fixed_5"]["void"] == 1
    assert report["paired"]["fixed_1"]["adjusted_sign_p"] is None


def test_temporal_embargo_rejects_overlaps_and_cross_boundary():
    cut = 5 * DAY_MS
    edge = cut - DAY_MS
    rows = [{"issued_ms": edge - 100_000, "exit_ms": edge - 40_000},
            {"issued_ms": edge + 1000, "exit_ms": edge + 61000},
            {"issued_ms": edge + 2000, "exit_ms": edge + 62000}]
    train, cal, test = embargoed(rows, cut, 1)
    assert not train and not cal and test == rows[1:2]


def test_sqlite_backup_integrity_and_demo_endpoint_guard(tmp_path):
    root = tmp_path / "volume"
    root.mkdir()
    with closing(open_db(root)) as db:
        initialize(db)
        initialize_lab(db)
        with db:
            db.execute("UPDATE lab_accounts SET balance=? WHERE id='book'", (START - 100000,))
    target = tmp_path / "restored.sqlite3"
    assert backup(root, target)["integrity"] == "ok"
    assert not target.with_name(target.name + "-wal").exists()  # self-contained copy
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT balance FROM lab_accounts WHERE id='book'").fetchone()[0] == START - 100000
        assert db.execute("SELECT count(*) FROM accounts WHERE balance=?", (START,)).fetchone()[0] == 6
    exact = "wss://api.derivws.com/trading/v1/options/ws/demo?otp=fixture"
    assert demo_url(exact) == exact
    for bad in (exact.replace("/demo", "/real"), exact.replace("derivws.com", "example.com"), exact.replace("wss://", "ws://")):
        with pytest.raises(ValueError):
            demo_url(bad)


def test_cohort_reads_group_in_index_order_without_temp_sort(tmp_path):
    """Stage 45: the cohort query once sorted ~0.5-1 GB in temp files every 2 min on the HDD."""
    with closing(open_db(tmp_path)) as db:
        initialize(db)
        initialize_lab(db)
        plan = db.execute("""EXPLAIN QUERY PLAN SELECT s.issued_ms,s.symbol,json_group_object(f.minutes,f.outcome)
                             FROM lab_scans s JOIN lab_forecasts f USING (symbol,issued_ms)
                             WHERE s.issued_ms>=? AND s.issued_ms<? GROUP BY s.issued_ms,s.symbol
                             ORDER BY s.issued_ms,s.symbol""", (0, 1)).fetchall()
    assert not any("TEMP B-TREE" in row[-1] for row in plan), plan
