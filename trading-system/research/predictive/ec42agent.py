"""Stage 42 autonomous research agent for OKX Event Contracts (shadow only: no keys, no orders, no Paper account).

Every few seconds: virtual decisions at the registered offsets of every live Up/Down contract (F1 fair probability vs
the WebSocket book), settlement of earlier decisions from official outcomes, data-quality and degradation checks, and a
status file for the dashboard. Every 10 minutes: 1 s index archive. Once the registered confirmation sample exists, the
confirmatory study runs exactly once. The agent cannot change risk limits, admission criteria or Live: it has no access.

  python -m research.predictive.ec42agent WS_DB EVENTS_DB INDEX_DB SHADOW_DB STATUS_JSON OUT_DIR
"""
import json
import math
import os
import sqlite3
import sys
import time
import traceback

import httpx
import numpy as np
from scipy.stats import norm

from research.predictive import ec42, ec42idx
from research.predictive import ecsim42 as S
from research.predictive.ec41 import SERIES
from research.predictive.protocol42 import PROTOCOL, VERSION

LAM, SE, EDGE = .97, .03, .02  # EWMA decay, exploration error bar of F1, required edge after costs (protocol MI4)
START_CAPITAL = 10.
DDL = """
CREATE TABLE IF NOT EXISTS decisions(inst TEXT NOT NULL, d INTEGER NOT NULL, dec_ms INTEGER NOT NULL, series TEXT,
  index_px REAL, strike REAL, tau_s REAL, up_bid REAL, up_ask REAL, book_age_ms INTEGER, p_model REAL, p_market REAL,
  side TEXT, cost REAL, fee REAL, ev REAL, depth_usdt REAL, stake REAL, status TEXT NOT NULL, reasons TEXT,
  shares REAL, spent REAL, outcome INTEGER, net REAL, settled_ms INTEGER, PRIMARY KEY(inst, d));
CREATE TABLE IF NOT EXISTS ledger(ts INTEGER NOT NULL, capital REAL NOT NULL, peak REAL NOT NULL, note TEXT);
"""


def now_ms():
    return int(time.time() * 1000)


def strike_of(m):
    """Live markets carry the strike as floorStrike once fixTime is set (about 1 s after the window start)."""
    v = m.get("strike") or (m.get("floorStrike") if m.get("fixTime") else None)
    return float(v) if v and float(v) > 0 else None


def load_avg():
    try:
        return float(open("/proc/loadavg").read().split()[0])
    except OSError:
        return 0.


class Agent:
    def __init__(self, ws, ev, idx, shadow, status, out_dir):
        self.ws_p, self.ev_p, self.idx_p, self.status_p, self.out = ws, ev, idx, status, out_dir
        self.db = sqlite3.connect(shadow, timeout=30)
        self.db.executescript(DDL)
        if not self.db.execute("SELECT 1 FROM ledger").fetchone():
            self.db.execute("INSERT INTO ledger VALUES(?,?,?,?)", (now_ms(), START_CAPITAL, START_CAPITAL,
                                                                    "EC42 shadow ledger, virtual 10 USDT, R1"))
        self.db.commit()
        self.http = httpx.Client(timeout=10, headers={"User-Agent": "ats-research/42"})
        self.live, self.last_markets, self.last_idx, self.errors = {}, 0., 0., []

    def ro(self, p):
        return sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=10)

    def refresh_markets(self):
        live = {}
        for s in SERIES:
            for m in self.http.get("https://www.okx.com/api/v5/public/event-contract/markets",
                                   params={"seriesId": s}).json().get("data") or []:
                if m.get("instId") and m["state"] == "live":
                    live[m["instId"]] = {"series": s, "exp": int(m["expTime"]), "strike": strike_of(m),
                                         "sym": s.split("-")[0]}
            time.sleep(.2)
        self.live, self.last_markets = live, time.time()

    def index_series(self, ws, sym, t_ms):
        """Per-second last index price for the hour before t (receive time <= t), NaN-free by carrying the last tick."""
        rows = np.array(ws.execute("SELECT recv_ms, px FROM index_ticks WHERE symbol=? AND recv_ms BETWEEN ? AND ? "
                                   "ORDER BY recv_ms", (ec42.SYMBOLS[sym], t_ms - 3_660_000, t_ms)).fetchall())
        if len(rows) < 100 or t_ms - rows[-1, 0] > 5000:
            return None, None
        grid = np.arange(t_ms - 3_600_000, t_ms + 1, 1000)
        i = np.searchsorted(rows[:, 0], grid, side="right") - 1
        if i[0] < 0:
            return None, None
        px = rows[i, 1]
        r = np.diff(np.log(px))
        v = np.mean(r[:300] ** 2)
        for x in r:
            v = LAM * v + (1 - LAM) * x * x
        return px[-1], v

    def decide(self):
        ws = self.ro(self.ws_p)
        t = now_ms()
        cap, peak = self.db.execute("SELECT capital, peak FROM ledger ORDER BY rowid DESC LIMIT 1").fetchone()
        open_rows = self.db.execute("SELECT series, spent FROM decisions WHERE status IN ('WIN','LOSS','FILLED','PARTIALLY_FILLED') "
                                    "AND outcome IS NULL").fetchall()
        exposure = sum(r[1] or 0 for r in open_rows)
        for inst, m in self.live.items():
            k = ec42.kind(m["series"])
            dur, w = (300, 30) if k == "5MIN" else (900, 60)
            start = m["exp"] - dur * 1000
            for d in PROTOCOL["decision_points"][k]:
                dec = start + d * 1000
                if not (dec <= t < dec + 5000) or self.db.execute("SELECT 1 FROM decisions WHERE inst=? AND d=?", (inst, d)).fetchone():
                    continue
                row = {"inst": inst, "d": d, "dec_ms": t, "series": m["series"], "strike": m["strike"],
                       "tau_s": (m["exp"] - t) / 1000, "reasons": []}
                px, v = self.index_series(ws, m["sym"], t)
                b = ws.execute("SELECT recv_ms, bids, asks FROM books WHERE inst=? AND recv_ms<=? ORDER BY recv_ms DESC LIMIT 1",
                               (inst, t)).fetchone()
                sessions = ws.execute("SELECT connect_ms, alive_ms FROM sessions").fetchall()
                book = {"recv_ms": b[0], "bids": json.loads(b[1]), "asks": json.loads(b[2]),
                        "current": S.ws_current(sessions, b[0], t)} if b else None
                if px is None or m["strike"] is None or book is None or not book["current"]:
                    row.update(status="DATA_UNAVAILABLE", index_px=px,
                               reasons=["no fresh index" if px is None else "no strike" if m["strike"] is None else "no fresh book"])
                    self.save(row)
                    continue
                a = (m["exp"] // 1000 - w) - (t // 1000 - 1)
                sd = math.sqrt(v * ec42.var_units(a, w))
                p = float(norm.cdf(math.log(px / m["strike"]) / sd))
                bid = float(book["bids"][0][0]) if book["bids"] else None
                ask = float(book["asks"][0][0]) if book["asks"] else None
                row.update(index_px=px, up_bid=bid, up_ask=ask, book_age_ms=t - book["recv_ms"], p_model=p,
                           p_market=(bid + ask) / 2 if bid is not None and ask is not None else None)
                best = None
                for side, ps in (("UP", p), ("DOWN", 1 - p)):
                    lv = S.side_levels(book, side)
                    c = S.all_in_cost(lv, S.MIN_STAKE)
                    if c is not None and (best is None or ps - c > best[2]):
                        best = (side, lv, ps - c, c, ps)
                if best is None:
                    row.update(status="HOLD", reasons=["no side can fill 1 USDT"])
                    self.save(row)
                    continue
                side, lv, edge, c, ps = best
                row.update(side=side, cost=c, fee=S.fee_per_share(lv[0][0]), ev=edge, depth_usdt=sum(x * y for x, y in lv))
                same = sum(1 for r in open_rows if r[0].split("-")[0] == m["sym"])
                stake, why = S.stake2(cap, peak, ps - 1.645 * SE, lv, exposure, same)
                if stake <= 0 or edge - 1.645 * SE < EDGE:
                    row.update(status="HOLD", reasons=why or [f"edge {edge - 1.645 * SE:+.3f} below the required {EDGE}"])
                    self.save(row)
                    continue
                res = S.execute(book, side, stake, t, None)
                row.update(stake=stake, shares=res["shares"], spent=res["spent"], status=res["status"])
                self.save(row)
                exposure += res["spent"]
        ws.close()

    def save(self, r):
        self.db.execute("INSERT OR IGNORE INTO decisions(inst,d,dec_ms,series,index_px,strike,tau_s,up_bid,up_ask,book_age_ms,"
                        "p_model,p_market,side,cost,fee,ev,depth_usdt,stake,status,reasons,shares,spent) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        tuple(r.get(k) for k in ("inst", "d", "dec_ms", "series", "index_px", "strike", "tau_s", "up_bid",
                                                 "up_ask", "book_age_ms", "p_model", "p_market", "side", "cost", "fee", "ev",
                                                 "depth_usdt", "stake", "status")) + (json.dumps(r["reasons"]), r.get("shares"),
                                                                                       r.get("spent")))
        self.db.commit()

    def settle(self):
        ev = self.ro(self.ev_p)
        rows = self.db.execute("SELECT inst, d, side, shares, spent, p_model FROM decisions WHERE outcome IS NULL AND "
                               "dec_ms < ?", (now_ms() - 60_000,)).fetchall()
        cap, peak = self.db.execute("SELECT capital, peak FROM ledger ORDER BY rowid DESC LIMIT 1").fetchone()
        for inst, d, side, shares, spent, p in rows:
            o = ev.execute("SELECT outcome FROM markets WHERE inst=? AND state='expired'", (inst,)).fetchone()
            if not o or o[0] not in ("1", "2"):
                if shares and self.db.execute("SELECT dec_ms < ? FROM decisions WHERE inst=? AND d=?",
                                              (now_ms() - 21_600_000, inst, d)).fetchone()[0]:
                    self.db.execute("UPDATE decisions SET status='CANCELLED', outcome=-1, net=0 WHERE inst=? AND d=?", (inst, d))
                continue
            up = o[0] == "1"
            net = None
            if shares:
                win = up if side == "UP" else not up
                net = S.payoff(shares, spent, win)
                cap += net
                peak = max(peak, cap)
                self.db.execute("UPDATE decisions SET status=? WHERE inst=? AND d=?", ("WIN" if win else "LOSS", inst, d))
                self.db.execute("INSERT INTO ledger VALUES(?,?,?,?)", (now_ms(), cap, peak, f"{inst} {side} {net:+.4f}"))
            self.db.execute("UPDATE decisions SET outcome=?, net=?, settled_ms=? WHERE inst=? AND d=?",
                            (int(up), net, now_ms(), inst, d))
        self.db.commit()
        ev.close()

    def progress(self):
        split = PROTOCOL["data"]["quote_split"]
        ws = self.ro(self.ws_p)
        out = {}
        for k in ("5MIN", "15MIN"):
            n = self.db.execute("SELECT COUNT(DISTINCT inst) FROM decisions WHERE series LIKE ? AND dec_ms>=? AND outcome IS NOT NULL",
                                (f"%-{k}", split["confirmation_start_ms"])).fetchone()[0]
            tot, fresh = self.db.execute("SELECT COUNT(*), SUM(status!='DATA_UNAVAILABLE') FROM decisions WHERE series LIKE ? "
                                         "AND dec_ms>=?", (f"%-{k}", split["confirmation_start_ms"])).fetchone()
            out[k] = {"confirmation_contracts": n, "required": split["confirmation_min_contracts"][k],
                      "quote_coverage": (fresh or 0) / tot if tot else None}
        q = ws.execute("SELECT value FROM meta WHERE key='quality'").fetchone()
        ws.close()
        out["ready"] = all(out[k]["confirmation_contracts"] >= out[k]["required"] and
                           (out[k]["quote_coverage"] or 0) >= split["confirmation_min_quote_coverage"] for k in ("5MIN", "15MIN"))
        out["ws_quality"] = json.loads(q[0]) if q else None
        return out

    def maybe_confirm(self, prog):
        marker = os.path.join(self.out, "stage42-confirm.json")
        if os.path.exists(marker):
            return "DONE"
        if not prog["ready"]:
            return "COLLECTING"
        if load_avg() > 4:
            return "WAITING_FOR_LOW_LOAD"
        res = ec42.main(self.ev_p, self.idx_p, self.ws_p, marker, confirm=True)
        with open(os.path.join(os.path.dirname(self.status_p), "stage42_summary.json"), "w") as f:
            json.dump(res, f, default=float)  # the dashboard shows the confirmatory result in place of the exploratory one
        return "DONE"

    def degradation(self):
        rows = self.db.execute("SELECT p_model, p_market, outcome FROM decisions WHERE outcome IS NOT NULL AND p_market IS NOT NULL "
                               "ORDER BY dec_ms DESC LIMIT 300").fetchall()
        if len(rows) < 50:
            return {"n": len(rows), "status": "insufficient"}
        p, m, y = (np.array(c, float) for c in zip(*rows))
        bm, bp = float(np.mean((m - y) ** 2)), float(np.mean((p - y) ** 2))
        return {"n": len(rows), "brier_model": bp, "brier_market": bm,
                "status": "model worse than market" if bp > bm else "model not worse than market (exploratory)"}

    def write_status(self, prog, confirm):
        t = now_ms()
        latest = []
        for inst, m in sorted(self.live.items()):
            if m["exp"] - (300_000 if ec42.kind(m["series"]) == "5MIN" else 900_000) > t:
                continue  # listed, window not started yet
            r =self.db.execute("SELECT d, index_px, strike, up_bid, up_ask, p_model, p_market, side, cost, fee, ev, depth_usdt, "
                                "stake, status, reasons, book_age_ms FROM decisions WHERE inst=? ORDER BY d DESC LIMIT 1",
                                (inst,)).fetchone()
            keys = ("d", "index_px", "strike", "up_bid", "up_ask", "p_model", "p_market", "side", "cost", "fee", "ev",
                    "depth_usdt", "stake", "status", "reasons", "book_age_ms")
            item = {"inst": inst, "series": m["series"], "strike": m["strike"], "remaining_s": max(0, (m["exp"] - t) / 1000)}
            if r:
                item.update(dict(zip(keys, r)))
                item["reasons"] = json.loads(item["reasons"] or "[]")
                item["strike"] = m["strike"]
            latest.append(item)
        counts = dict(self.db.execute("SELECT status, COUNT(*) FROM decisions GROUP BY status").fetchall())
        cap, peak = self.db.execute("SELECT capital, peak FROM ledger ORDER BY rowid DESC LIMIT 1").fetchone()
        st = {"protocol": VERSION, "generated_ms": t, "mode": "shadow", "live_trading": False, "latest": latest,
              "counts": counts, "ledger": {"capital": cap, "peak": peak, "start": START_CAPITAL,
                                           "note": "virtual shadow ledger, not an account; no confirmed profit"},
              "progress": prog, "validation": confirm, "degradation": self.degradation(), "errors": self.errors[-5:]}
        tmp = self.status_p + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f, default=float)
        os.replace(tmp, self.status_p)

    def run(self):
        confirm = "COLLECTING"
        while True:
            try:
                started_without_strike = any(m["strike"] is None and m["exp"] - (300_000 if ec42.kind(m["series"]) == "5MIN"
                                                 else 900_000) <= now_ms() for m in self.live.values())
                if time.time() - self.last_markets > (3 if started_without_strike else 15):
                    self.refresh_markets()
                self.decide()
                self.settle()
                if time.time() - self.last_idx > 600:
                    self.last_idx = time.time()
                    idb = ec42idx.open_db(self.idx_p)
                    end = now_ms() - 120_000
                    for s in ec42idx.SYMBOLS:
                        ec42idx.sync(idb, self.http, s, end - 7_200_000, end)
                    idb.close()
                    prog = self.progress()
                    confirm = self.maybe_confirm(prog)
                    self.prog = prog
                self.write_status(getattr(self, "prog", {}), confirm)
            except Exception as exc:  # keep collecting; the error is shown on the dashboard
                self.errors.append({"ms": now_ms(), "error": repr(exc)[:300]})
                traceback.print_exc()
                time.sleep(5)
            time.sleep(1)


if __name__ == "__main__":
    Agent(*sys.argv[1:7]).run()
