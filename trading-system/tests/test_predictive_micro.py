import pytest

from research.predictive import micro


def test_book_row_microprice_and_imbalance():
    b = micro.book_row([["100", "3"], ["99", "1"]], [["101", "1"], ["102", "1"]])
    assert b["microprice"] == pytest.approx((100 * 1 + 101 * 3) / 4)  # leans to the side with less size
    assert b["imb1"] == pytest.approx(.5)
    assert b["spread_bp"] == pytest.approx(1 / 100.5 * 1e4)
    assert b["imb5"] == pytest.approx((399 - 203) / (399 + 203))


def test_collector_aggregates_seconds_drops_duplicates_and_late_books(tmp_path):
    db = micro.open_db(tmp_path)
    c = micro.Collector(db)
    t = 1_790_000_000_000
    book = lambda ts: {"arg": {"channel": "books5", "instId": "BTC-USDT"},
                       "data": [{"ts": str(ts), "bids": [["100", "1"]], "asks": [["101", "1"]]}]}
    trade = lambda tid, ts, side: {"arg": {"channel": "trades", "instId": "BTC-USDT"},
                                   "data": [{"tradeId": tid, "ts": str(ts), "px": "100.5", "sz": "2", "side": side}]}
    c.on_message(book(t + 100), t + 150)
    c.on_message(book(t + 50), t + 160)           # older than the last book: dropped
    c.on_message(trade("1", t + 200, "buy"), t + 250)
    c.on_message(trade("1", t + 200, "buy"), t + 260)  # duplicate id
    c.on_message(trade("2", t + 300, "sell"), t + 320)
    c.on_message(trade("3", t + 1500, "buy"), t + 1520)  # next second
    c.flush(t + 3500)                              # only the first second is old enough
    rows = db.execute("SELECT sec, bid, buy_vol, sell_vol, trades, book_updates, book_lag_ms FROM seconds").fetchall()
    assert rows == [(t // 1000, 100., 2., 2., 2, 1, 50)]
    assert c.quality["out_of_order"] == 1 and c.quality["duplicates"] == 1
    c.flush(t + 10_000)
    assert db.execute("SELECT COUNT(*), SUM(bid IS NULL) FROM seconds").fetchone() == (2, 1)  # no book in second 2
