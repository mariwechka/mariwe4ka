"""E3/E4 preparation (protocol40 MICRO_REQUIREMENTS): data readiness gate and minute microstructure features.

Training is refused until readiness() reports every symbol ready; the walk-forward for E3/E4 is defined once
14 days exist (the stage 38 windows of 60/10/10 days do not fit a 14-day sample).
"""
import json
import sqlite3

import numpy as np
import pandas as pd

from research.predictive.protocol40 import MICRO_REQUIREMENTS as REQ

DAY_S = 86_400
SYMBOLS = ("BTC-USDT", "ETH-USDT", "SOL-USDT")


class NotReady(RuntimeError):
    pass


def readiness(path, now_s):
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        out = {}
        for s in SYMBOLS:
            first, last, rows, books, stale, first_book, last_book = db.execute("""
                SELECT MIN(sec), MAX(sec), COUNT(*), COUNT(bid),
                       COUNT(*) FILTER (WHERE bid IS NOT NULL AND book_lag_ms>5000),
                       MIN(sec) FILTER (WHERE bid IS NOT NULL), MAX(sec) FILTER (WHERE bid IS NOT NULL)
                FROM seconds WHERE symbol=?""", (s,)).fetchone()
            if not rows:
                out[s] = {"ready": False, "days": 0, "rows": 0, "book_rows": 0}
                continue
            intervals = list(db.execute("""SELECT previous+1, sec-1 FROM (
                SELECT sec, LAG(sec) OVER (ORDER BY sec) AS previous
                FROM seconds WHERE symbol=? AND bid IS NOT NULL
                ) WHERE sec-previous>60""", (s,)))
            for lo, hi in ((first, (first_book if books else last + 1) - 1),
                           ((last_book if books else last) + 1, last)):
                if hi - lo + 1 >= 60:
                    intervals.append((lo, hi))
            gap_days = {day for lo, hi in intervals for day in range(lo // DAY_S, hi // DAY_S + 1)}
            span = last - first + 1
            days = span / DAY_S
            coverage = books / span
            stale_share = stale / books if books else None
            out[s] = {"days": round(days, 2), "rows": rows, "book_rows": books, "coverage": round(coverage, 4),
                      "recorded_coverage": round(rows / span, 4),
                      "stale_share": round(stale_share, 4) if stale_share is not None else None,
                      "days_with_long_gaps": len(gap_days), "progress": round(min(days / REQ["days"], 1), 3),
                      "ready": days >= REQ["days"] and coverage >= .95 and stale_share <= .01 and len(gap_days) <= 3,
                      "fresh": last_book is not None and now_s - last_book < 120}
            lags = [r[0] for r in db.execute("SELECT trade_lag_ms FROM seconds WHERE symbol=? AND trades>0 "
                                              "AND trade_lag_ms IS NOT NULL", (s,))]
            if lags:  # delivery delay of trades (receive time minus exchange time), monitored, not a readiness rule
                lags.sort()
                out[s]["trade_lag_ms_p50"] = lags[len(lags) // 2]
                out[s]["trade_lag_ms_p99"] = lags[int(len(lags) * .99)]
                out[s]["trade_lag_over_1500_share"] = round(sum(x > 1500 for x in lags) / len(lags), 4)
        quality = db.execute("SELECT value FROM meta WHERE key='quality'").fetchone()
    return {"symbols": out, "ready": all(v["ready"] for v in out.values()), "required_days": REQ["days"],
            "stream_quality": json.loads(quality[0]) if quality else None}


def minute_features(path, symbol, start_s=None, end_s=None):
    """One row per closed minute, every value from that minute's seconds only (no look-ahead)."""
    q = "SELECT * FROM seconds WHERE symbol=?" + (" AND sec>=?" if start_s else "") + (" AND sec<?" if end_s else "")
    args = [symbol] + [x for x in (start_s, end_s) if x]
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        sec = pd.read_sql_query(q, db, params=args)
    if sec.empty:
        return pd.DataFrame()
    sec["minute"] = sec.sec // 60 * 60
    mid = (sec.bid + sec.ask) / 2
    sec["micro_gap_bp"] = (sec.microprice / mid - 1) * 1e4
    sec["ret"] = np.log(mid).groupby(sec.minute).diff()
    sec["depth"] = sec.depth_bid5 + sec.depth_ask5
    g = sec.groupby("minute")
    buy, sell = g.buy_vol.sum(), g.sell_vol.sum()
    first, last = g.first(), g.last()
    out = pd.DataFrame({
        "obi1": g.imb1.mean(), "obi5": g.imb5.mean(), "microprice_gap": g.micro_gap_bp.mean(),
        "trade_imbalance": (buy - sell) / (buy + sell).replace(0, np.nan), "order_flow": buy - sell,
        "spread": g.spread_bp.mean(), "depth_change": np.log(last.depth / first.depth),
        "aggressive_buy": buy, "aggressive_sell": sell,
        "bid_change": (last.bid / first.bid - 1) * 1e4, "ask_change": (last.ask / first.ask - 1) * 1e4,
        "price_velocity": (last.last_px / first.last_px - 1) * 1e4, "realized_vol": g.ret.std() * np.sqrt(60),
        "seconds": g.size()})
    out = out[out.seconds >= 50]  # a minute with fewer than 50 recorded seconds is incomplete
    assert list(out.columns[:-1]) == REQ["features"]
    return out


def train(path, now_s):
    state = readiness(path, now_s)
    if not state["ready"]:
        raise NotReady(f"E3/E4 need {REQ['days']} days of order-book data: " +
                       ", ".join(f"{s} {v['days']} d" for s, v in state["symbols"].items()))
    # shortcut: the model fit itself is written once 14 days exist, with a walk-forward sized to that sample
    raise NotImplementedError("E3/E4 walk-forward is defined after the data requirement is met")
