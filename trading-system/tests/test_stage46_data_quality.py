from contextlib import closing
import sqlite3

from research.predictive import health46, micro
from research.predictive.shadow import best_rejected_probability


def test_meta_filter_empty_scores_are_a_normal_hold():
    assert best_rejected_probability({"BTC-USDT": {}}, {"BTC-USDT": {}}) is None
    assert best_rejected_probability({"BTC-USDT": {}}, {"BTC-USDT": {10: .59, 15: .56}}) == .59
    assert best_rejected_probability({"BTC-USDT": {10: {"p_up": .7}}}, {"BTC-USDT": {10: .65}}) is None


def test_coverage_distinguishes_missing_seconds_from_trade_only_rows(tmp_path):
    with closing(micro.open_db(tmp_path)) as db, db:
        db.executemany("INSERT INTO seconds(symbol,sec,bid,book_lag_ms) VALUES(?,?,?,?)", [
            ("BTC-USDT", 1_000_000, 100, 5200),
            ("BTC-USDT", 1_000_001, None, None),
            ("BTC-USDT", 1_000_002, 100, 10),  # still inside flush allowance
        ])
    result = health46.micro_coverage(tmp_path / "micro.sqlite3", 1_000_017_000)
    windows = result["symbols"]["BTC-USDT"]
    assert list(windows) == ["15m", "1h", "6h", "24h"]
    assert windows["15m"] == {"expected": 900, "recorded": 2, "books": 1, "stale_books": 1,
                              "coverage": .0022, "book_coverage": .0011}
    assert result["symbols"]["SOL-USDT"]["15m"]["recorded"] == 0


def test_failed_write_retains_actual_seconds(tmp_path):
    with closing(micro.open_db(tmp_path)) as db:
        db.execute("PRAGMA busy_timeout=1")
        collector = micro.Collector(db)
        slot = collector.slot("BTC-USDT", 3000)
        slot.trades = 1
        with closing(sqlite3.connect(tmp_path / "micro.sqlite3")) as other:
            other.execute("BEGIN IMMEDIATE")
            collector.try_flush(10_000)
            assert collector.quality["write_errors"] == 1
            assert len(collector.open) == 1
            other.rollback()
        collector.flush(10_000)
        assert not collector.open
        assert db.execute("SELECT sec,trades FROM seconds").fetchall() == [(3, 1)]
