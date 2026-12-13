"""Stage 43 autonomous research agent: Intelligent Entry for OKX Event Contracts (shadow only: no keys, no orders).

Every 10 s of every live Up/Down contract: F1 probability, both sides priced from the WebSocket book in all three fee
scenarios, Profit-to-Risk numbers and the ec43-v1 ENTER/HOLD verdict with its reasons, recorded before the outcome.
ENTER decisions go to a separate virtual 10 USDT ledger (Dynamic Stake 3.0). Every 10 minutes: model monitoring
(RF, E2, E2+H5, E2+H6, adaptive, F1, R1, EC43), E3/E4 readiness, infrastructure checks, the ec42 check status.
On 16.12 it freezes the RV1/MS1/MS2 models from exploration; from 19.12 it runs the registered confirmation once.
It cannot change risk limits, admission criteria, the ec42 protocol or Live: it has no access to any of them.

  python -m research.predictive.ec43agent WS_DB EVENTS_DB INDEX_DB SHADOW43_DB VOLUME_DIR OUT_DIR
"""
import glob
import hashlib
import json
import math
import os
import shutil
import sqlite3
import sys
import time
import traceback

import httpx
import numpy as np
from scipy.stats import norm

from research.predictive import ec42, ec43, ec42agent
from research.predictive import ec43entry as E
from research.predictive import ecsim42 as S
from research.predictive.ec41 import SERIES
from research.predictive.protocol43 import PROTOCOL, VERSION, digest

D = PROTOCOL["data"]
DDL = """
CREATE TABLE IF NOT EXISTS checks(inst TEXT NOT NULL, d INTEGER NOT NULL, ts INTEGER NOT NULL, series TEXT, cls TEXT,
  tau_s REAL, index_px REAL, strike REAL, p_up REAL, up_bid REAL, up_ask REAL, side TEXT, cost REAL, band TEXT,
  ev_share REAL, ev_cons_worst REAL, roi REAL, profit_to_risk REAL, ev_per_min REAL, action TEXT NOT NULL,
  reasons TEXT, PRIMARY KEY(inst, d));
CREATE TABLE IF NOT EXISTS decisions(inst TEXT PRIMARY KEY, d INTEGER NOT NULL, dec_ms INTEGER NOT NULL, series TEXT,
  cls TEXT, band TEXT, side TEXT NOT NULL, p REAL, p_low REAL, cost REAL, stake REAL NOT NULL, shares REAL, spent REAL,
  nets TEXT NOT NULL, max_loss REAL, dd_if_lost REAL, action TEXT NOT NULL, status TEXT NOT NULL, outcome_win INTEGER,
  net REAL, settled_ms INTEGER);
CREATE TABLE IF NOT EXISTS ledger(ts INTEGER NOT NULL, capital REAL NOT NULL, peak REAL NOT NULL, note TEXT);
"""
START = 10.


def now_ms():
    return int(time.time() * 1000)


def _json(p):
    try:
        with open(p) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def index_feats_live(ws, sym, t_ms, strike):
    """Per-second index from WebSocket ticks (receive time <= t) for the last 61 min: F1 inputs and reversal features."""
    rows = np.array(ws.execute("SELECT recv_ms, px FROM index_ticks WHERE symbol=? AND recv_ms BETWEEN ? AND ? ORDER BY recv_ms",
                               (ec42.SYMBOLS[sym], t_ms - 3_660_000, t_ms)).fetchall())
    if len(rows) < 100 or t_ms - rows[-1, 0] > 5000:
        return None
    grid = np.arange(t_ms - 3_600_000, t_ms + 1, 1000)
    i = np.searchsorted(rows[:, 0], grid, side="right") - 1
    if i[0] < 0:
        return None
    px = rows[i, 1]
    r = np.diff(np.log(px))
    v = np.mean(r[:300] ** 2)
    for x in r:
        v = ec42agent.LAM * v + (1 - ec42agent.LAM) * x * x

    class Idx:  # the study's feature code on the live grid
        pass
    idx = Idx()
    idx.c, idx.r, idx.t0 = px, np.concatenate([[0.], r]), 0
    sd1 = math.sqrt(v)
    f = ec43.index_feats(idx, len(px) - 1, strike, math.log(px[-1] / strike), sd1) if strike else None
    return px[-1], v, f


class Agent:
    def __init__(self, ws, ev, idx, shadow, vol, out):
        self.ws_p, self.ev_p, self.idx_p, self.vol, self.out = ws, ev, idx, vol, out
        self.status_p = os.path.join(vol, "stage43_status.json")
        self.db = sqlite3.connect(shadow, timeout=30)
        self.db.executescript(DDL)
        if not self.db.execute("SELECT 1 FROM ledger").fetchone():
            self.db.execute("INSERT INTO ledger VALUES(?,?,?,?)", (now_ms(), START, START,
                                                                    "EC43 shadow ledger, virtual 10 USDT, R1, stake 3.0"))
        self.db.commit()
        self.http = httpx.Client(timeout=10, headers={"User-Agent": "ats-research/43"})
        self.live, self.last_markets, self.last_slow = {}, 0., 0.
        self.errors, self.slow, self.rv, self.micro_now = [], {}, None, {}
        self.validation = "COLLECTING"

    def ro(self, p):
        return sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=10)

    def refresh_markets(self):
        live = {}
        for s in SERIES:
            for m in self.http.get("https://www.okx.com/api/v5/public/event-contract/markets",
                                   params={"seriesId": s}).json().get("data") or []:
                if m.get("instId") and m["state"] == "live":
                    live[m["instId"]] = {"series": s, "exp": int(m["expTime"]), "strike": ec42agent.strike_of(m),
                                         "sym": s.split("-")[0]}
            time.sleep(.2)
        self.live, self.last_markets = live, time.time()

    def ledger(self):
        return self.db.execute("SELECT capital, peak FROM ledger ORDER BY rowid DESC LIMIT 1").fetchone()

    def decide(self):
        ws = self.ro(self.ws_p)
        t = now_ms()
        cap, peak = self.ledger()
        opened = self.db.execute("SELECT series, spent FROM decisions WHERE outcome_win IS NULL AND status IN "
                                 "('FILLED','PARTIALLY_FILLED')").fetchall()
        exposure = sum(r[1] or 0 for r in opened)
        sessions = ws.execute("SELECT connect_ms, alive_ms FROM sessions").fetchall()
        for inst, m in self.live.items():
            k = ec42.kind(m["series"])
            w = ec42.W(m["series"])
            dur = 300 if k == "5MIN" else 900
            usable = dur - w - 5
            start = m["exp"] - dur * 1000
            d = (t - start) // 1000 // 10 * 10
            if d < 10 or d > usable or t - (start + d * 1000) > 5000:
                continue
            if self.db.execute("SELECT 1 FROM checks WHERE inst=? AND d=?", (inst, d)).fetchone():
                continue
            row = {"inst": inst, "d": d, "ts": t, "series": m["series"], "cls": E.timing_class(d, usable),
                   "tau_s": (m["exp"] - t) / 1000, "strike": m["strike"], "reasons": []}
            if self.db.execute("SELECT 1 FROM decisions WHERE inst=?", (inst,)).fetchone():
                row.update(action="HOLD", reasons=["already entered this contract (one entry per contract)"])
                self.save_check(row)
                continue
            li = index_feats_live(ws, m["sym"], t, m["strike"]) if m["strike"] else None
            b = ws.execute("SELECT recv_ms, bids, asks FROM books WHERE inst=? AND recv_ms<=? ORDER BY recv_ms DESC LIMIT 1",
                           (inst, t)).fetchone()
            book = {"recv_ms": b[0], "bids": json.loads(b[1]), "asks": json.loads(b[2]),
                    "current": S.ws_current(sessions, b[0], t)} if b else None
            if li is None or book is None or not (book["current"] or t - book["recv_ms"] <= S.QUOTE_MAX_AGE_MS):
                row.update(action="DATA_UNAVAILABLE",
                           reasons=["no strike yet" if not m["strike"] else "no fresh index" if li is None else "no current book"])
                self.save_check(row)
                continue
            px, v, feats = li
            a = (m["exp"] // 1000 - w) - (t // 1000 - 1)
            p = float(norm.cdf(math.log(px / m["strike"]) / math.sqrt(v * ec42.var_units(a, w))))
            same = sum(1 for r in opened if r[0].split("-")[0] == m["sym"])
            res = E.evaluate(p, book, row["tau_s"], cap, peak, exposure, same)
            bid = float(book["bids"][0][0]) if book["bids"] else None
            ask = float(book["asks"][0][0]) if book["asks"] else None
            row.update(index_px=px, p_up=p, up_bid=bid, up_ask=ask, side=res["side"], reasons=res["reasons"],
                       action=res["action"])
            best = res.get("best")
            if best:
                pr = best["scenarios"]["primary"]
                row.update(cost=pr["cost"], band=E.band(pr["cost"]), ev_share=pr["ev_share"],
                           ev_cons_worst=best["worst_ev_conservative"], roi=pr["roi"], profit_to_risk=pr["profit_to_risk"],
                           ev_per_min=pr["ev_per_minute"])
            if feats and self.rv:
                row["reversal_prob"] = self.reversal(p, feats)
            self.save_check(row)
            if res["action"] != "ENTER":
                continue
            lv = [(px_, sz) for px_, sz in S.side_levels(book, res["side"]) if px_ <= E.max_price(best["p_low"])]
            nets = {}
            for sc in E.SCENARIOS:
                sh, sp, _ = S.walk(lv, res["stake"], sc)
                nets[sc] = [S.payoff(sh, sp, True, sc), S.payoff(sh, sp, False, sc)]
            fill = S.execute({**book, "asks": book["asks"], "bids": book["bids"], "current": True}, res["side"],
                             res["stake"], t, None, "primary", E.max_price(best["p_low"]))
            self.db.execute("INSERT OR IGNORE INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (inst, d, t, m["series"], row["cls"], row.get("band"), res["side"], best["p"], best["p_low"],
                             best["worst_cost"], res["stake"], fill["shares"], fill["spent"], json.dumps(nets),
                             res["max_loss"], res["drawdown_if_lost"], "ENTER", fill["status"], None, None, None))
            self.db.commit()
            exposure += fill["spent"]
            opened.append((m["series"], fill["spent"]))
        ws.close()

    def pm_tick(self):
        """Stage 44 shadow position manager (ec44-v1) hosted here; isolated: its failure never touches ec43 decisions."""
        try:
            if getattr(self, "pm", None) is None:
                from research.predictive.ec44agent import PositionManager
                self.pm = PositionManager(self.ws_p, self.ev_p, os.path.join(self.out, "stage44-shadow.sqlite3"),
                                          self.vol, self.out)
            self.pm.tick(self.live)
        except Exception as exc:
            if getattr(self, "pm", None) is not None:
                self.pm.errors.append({"ms": now_ms(), "error": repr(exc)[:300]})
            traceback.print_exc()

    def reversal(self, p_up, f):
        """Exploratory RV1 (stage43-explore candidate, not frozen): probability that the side ahead now loses."""
        x = np.array([ec43.lg(max(p_up, 1 - p_up))] + [f[c] for c in ec43.RV])
        mu, sd, coef = (np.array(self.rv[k]) for k in ("mu", "sd", "coef"))
        return float(1 - 1 / (1 + math.exp(-(((x - mu) / sd) @ coef + self.rv["intercept"]))))

    def save_check(self, r):
        keys = ("inst", "d", "ts", "series", "cls", "tau_s", "index_px", "strike", "p_up", "up_bid", "up_ask", "side",
                "cost", "band", "ev_share", "ev_cons_worst", "roi", "profit_to_risk", "ev_per_min", "action")
        self.db.execute(f"INSERT OR IGNORE INTO checks VALUES({','.join('?' * (len(keys) + 1))})",
                        tuple(r.get(k) for k in keys) + (json.dumps({"reasons": r["reasons"],
                                                                      "reversal_prob": r.get("reversal_prob")}),))
        self.db.commit()

    def settle(self):
        ev = self.ro(self.ev_p)
        cap, peak = self.ledger()
        for inst, side, shares, spent, dec in self.db.execute(
                "SELECT inst, side, shares, spent, dec_ms FROM decisions WHERE outcome_win IS NULL AND status!='CANCELLED'").fetchall():
            o = ev.execute("SELECT outcome FROM markets WHERE inst=? AND state='expired'", (inst,)).fetchone()
            if not o or o[0] not in ("1", "2"):
                if dec < now_ms() - 21_600_000:
                    self.db.execute("UPDATE decisions SET status='CANCELLED', outcome_win=-1, net=0 WHERE inst=?", (inst,))
                continue
            win = (o[0] == "1") == (side == "UP")
            net = S.payoff(shares, spent, win) if shares else 0.
            if shares:
                cap += net
                peak = max(peak, cap)
                self.db.execute("INSERT INTO ledger VALUES(?,?,?,?)", (now_ms(), cap, peak, f"{inst} {side} {net:+.4f}"))
            self.db.execute("UPDATE decisions SET status=?, outcome_win=?, net=?, settled_ms=? WHERE inst=?",
                            (("WIN" if win else "LOSS") if shares else "ORDER_NOT_FILLED", int(win), net, now_ms(), inst))
        self.db.commit()
        ev.close()

    # ---------- slow work, every 10 minutes ----------
    def models(self):
        """Independent results per model; never pooled."""
        out = {}
        p = os.path.join(self.vol, "predictive.sqlite3")
        if os.path.exists(p):
            db = self.ro(p)
            from research.predictive.protocol39 import NEW_DATA_FROM_MS
            tracks = [("RF (control)", "control", ""), ("Adaptive", "adaptive", ""), ("E2 (meta)", "meta", ""),
                      ("E2 + H5", "meta", "AND json_extract(detail,'$.filters.H5_abnormal_volatility')=0"),
                      ("E2 + H6", "meta", "AND json_extract(detail,'$.filters.H6_liquidity_drop')=0")]
            for name, tr, extra in tracks:
                rows = db.execute(f"SELECT action, outcome, COALESCE(result,0) FROM decisions WHERE track=? AND bar_ms>=? "
                                  f"{extra} ORDER BY bar_ms", (tr, NEW_DATA_FROM_MS)).fetchall()
                res = [r[2] for r in rows if r[1] in ("WIN", "LOSS")]
                eq = np.cumsum(res) if res else np.array([0.])
                out[name] = {"decisions": len(rows), "hold": sum(r[0] == "HOLD" for r in rows),
                             "unique_events": len(res), "wins": sum(r[1] == "WIN" for r in rows),
                             "accuracy": (sum(r[1] == "WIN" for r in rows) / len(res)) if res else None,
                             "net_units": float(sum(res)), "max_drawdown_units": float(np.max(np.maximum.accumulate(
                                 np.concatenate([[0.], eq])) - np.concatenate([[0.], eq]))),
                             "void": sum(r[1] == "VOID" for r in rows), "unit": "units of stake, 1.85 payout model",
                             "required_for_paper": 300}
            db.close()
        p42 = os.path.join(self.out, "stage42-shadow.sqlite3")
        if os.path.exists(p42):
            db = self.ro(p42)
            st = dict(db.execute("SELECT status, COUNT(*) FROM decisions GROUP BY status").fetchall())
            nets = [r[0] for r in db.execute("SELECT net FROM decisions WHERE net IS NOT NULL AND status IN ('WIN','LOSS')")]
            q = db.execute("SELECT p_model, outcome FROM decisions WHERE outcome IN (0,1) AND p_model IS NOT NULL").fetchall()
            out["EC Fair Probability F1 (ec42)"] = {
                "decisions": sum(st.values()), "hold": st.get("HOLD", 0), "unique_events": len(nets),
                "wins": st.get("WIN", 0), "accuracy": st.get("WIN", 0) / len(nets) if nets else None,
                "net_usdt": float(sum(nets)), "data_unavailable": st.get("DATA_UNAVAILABLE", 0),
                "brier_all_checkpoints": float(np.mean([(p - y) ** 2 for p, y in q])) if q else None,
                "unit": "USDT, virtual ec42 ledger"}
            db.close()
        s42 = _json(os.path.join(self.vol, "stage42_summary.json")) or {}
        r1 = s42.get("residual") or {}
        out["Residual R1 (ec42, offline)"] = {"unique_events": r1.get("test"), "brier_R1": (r1.get("R1") or {}).get("brier"),
                                              "brier_market": (r1.get("market") or {}).get("brier"),
                                              "note": "offline exploration only; no live decisions"}
        st = dict(self.db.execute("SELECT status, COUNT(*) FROM decisions GROUP BY status").fetchall())
        nets = [r[0] for r in self.db.execute("SELECT net FROM decisions WHERE status IN ('WIN','LOSS')")]
        caps = [c for c, in self.db.execute("SELECT capital FROM ledger ORDER BY rowid")]
        pk = np.maximum.accumulate(caps)
        out["EC43 Intelligent Entry"] = {"decisions": self.db.execute("SELECT COUNT(*) FROM checks").fetchone()[0],
                                         "hold": self.db.execute("SELECT COUNT(*) FROM checks WHERE action='HOLD'").fetchone()[0],
                                         "unique_events": len(nets), "wins": st.get("WIN", 0),
                                         "accuracy": st.get("WIN", 0) / len(nets) if nets else None,
                                         "net_usdt": float(sum(nets)),
                                         "max_drawdown": float(np.max((pk - caps) / pk)) if caps else 0.,
                                         "fill_statuses": st, "unit": "USDT, virtual ec43 ledger"}
        return out

    def growth(self):
        rows = self.db.execute("SELECT dec_ms, stake, net FROM decisions WHERE status IN ('WIN','LOSS') ORDER BY dec_ms").fetchall()
        first = self.db.execute("SELECT MIN(ts) FROM checks").fetchone()[0] or now_ms()
        hours = max((now_ms() - first) / 3_600_000, 1e-9)
        path = [(r[0], c) for r, (c,) in zip(rows, self.db.execute("SELECT capital FROM ledger ORDER BY rowid").fetchall()[1:])]
        return E.growth_eval([r[2] / r[1] for r in rows], hours, self.ledger()[0], path)

    def infra(self):
        out = {"disk_free_gb": round(shutil.disk_usage(self.out).free / 2 ** 30, 1)}
        bk = sorted(glob.glob("/src/deployment/backups/ats-*.sql.gz"), key=os.path.getmtime)
        out["postgres_backup_age_h"] = round((time.time() - os.path.getmtime(bk[-1])) / 3600, 1) if bk else None
        wd = _json("/src/deployment/backups/watchdog/ats-stage20.json")
        out["watchdog"] = {"last_run_utc": wd.get("utc"), "problems": wd.get("problems"),
                           "age_min": round((time.time() - os.path.getmtime(
                               "/src/deployment/backups/watchdog/ats-stage20.json")) / 60, 1)} if wd else None
        ws = self.ro(self.ws_p)
        q = ws.execute("SELECT value FROM meta WHERE key='quality'").fetchone()
        last = ws.execute("SELECT MAX(recv_ms) FROM books").fetchone()[0]
        lag = ws.execute("SELECT AVG(recv_ms - ts) FROM (SELECT recv_ms, ts FROM index_ticks ORDER BY rowid DESC LIMIT 300)").fetchone()[0]
        ws.close()
        out["websocket"] = {"quality": json.loads(q[0]) if q else None, "last_book_age_s": (now_ms() - last) / 1000 if last else None,
                            "index_delivery_lag_ms_mean_300": lag}
        try:
            t0 = now_ms()
            srv = int(self.http.get("https://www.okx.com/api/v5/public/time").json()["data"][0]["ts"])
            out["clock_offset_ms"] = srv - (t0 + now_ms()) // 2
        except Exception as exc:  # shown, not fatal
            out["clock_offset_ms"] = f"unavailable: {exc!r}"[:80]
        out["load"] = ec42agent.load_avg()
        return out

    def micro_snapshot(self):
        p = os.path.join(self.vol, "micro.sqlite3")
        if not os.path.exists(p):
            return {}
        db = self.ro(p)
        mi = ec43.Micro(None)
        out = {}
        for sym, full in ec42.SYMBOLS.items():
            rows = np.array(db.execute("SELECT sec, imb5, microprice, bid, ask, buy_vol, sell_vol, spread_bp, book_updates "
                                       "FROM seconds WHERE symbol=? ORDER BY sec DESC LIMIT 40", (full,)).fetchall(), float)
            if len(rows) < 20:
                continue
            rows = rows[::-1]
            t0 = int(rows[0, 0])
            arr = np.full((int(rows[-1, 0]) - t0 + 1, 8), np.nan)
            arr[rows[:, 0].astype(int) - t0] = rows[:, 1:]
            mi.a[full] = (t0, arr)
            f = mi.feats(full, int(rows[-1, 0]) + 2, 1.)
            if f:
                out[sym] = {"imb5": f["o_imb5"], "microprice_gap_bp": f["o_micro_gap"], "trade_imbalance": f["o_trade_imb"],
                            "cvd_z": f["o_cvd_z"], "spread_bp": f["spot_spread"], "book_updates_30s": f["spot_updates"],
                            "age_s": time.time() - rows[-1, 0]}
        db.close()
        return out

    def e34(self):
        p = os.path.join(self.vol, "micro.sqlite3")
        if not os.path.exists(p):
            return {"status": "no microstructure database"}
        from research.predictive import e34
        return e34.status(p, int(time.time()))

    def freeze_and_confirm(self):
        """16.12: fit RV1/MS1/MS2 once on all exploration data and freeze them. From 19.12: confirmation once."""
        t = now_ms()
        models_p = os.path.join(self.out, "stage43-models.json")
        marker = os.path.join(self.out, "stage43-confirm.json")
        if os.path.exists(marker):
            return "DONE"
        if t < D["exploration_end_ms"] + 3_600_000:
            return "EXPLORATION (models freeze after 16.12 01:00 UTC)"
        if ec42agent.load_avg() > 4:
            return "WAITING_FOR_LOW_LOAD"
        if not os.path.exists(models_p):
            res = ec43.run(self.ev_p, self.idx_p, self.ws_p, os.path.join(self.vol, "micro.sqlite3"),
                           os.path.join(self.out, "stage43-explore-final.json"))
            frozen = res.get("frozen_candidate_models") or {}
            with open(models_p, "w") as f:
                json.dump({**frozen, "_hash": hashlib.sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest()[:16],
                           "_frozen_ms": t, "_protocol": VERSION}, f)
            return "MODELS_FROZEN"
        if t < D["confirmation_start_ms"]:
            return "WAITING_FOR_CONFIRMATION_WINDOW (19.12)"
        trades = self.db.execute("SELECT COUNT(*) FROM decisions WHERE status IN ('WIN','LOSS') AND dec_ms>=?",
                                 (D["confirmation_start_ms"],)).fetchone()[0]
        ev = self.ro(self.ev_p)
        quoted = ev.execute("SELECT COUNT(*) FROM markets WHERE state='expired' AND series LIKE '%UPDOWN%' AND exp_ms>=?",
                            (D["confirmation_start_ms"],)).fetchone()[0]
        ev.close()
        need = D["confirmation_min"]
        self.slow["confirmation_progress"] = {"engine_trades": trades, "required_trades": need["engine_trades_primary"],
                                              "contracts": quoted, "required_contracts": need["contracts_with_quotes"]}
        if (trades < need["engine_trades_primary"] or quoted < need["contracts_with_quotes"]) and t < D["confirmation_max_end_ms"]:
            return "COLLECTING"
        res = ec43.run(self.ev_p, self.idx_p, self.ws_p, os.path.join(self.vol, "micro.sqlite3"), marker, True,
                       self.db_path, models_p)
        if trades < need["engine_trades_primary"]:
            res["status"] = "INSUFFICIENT: the minimum number of engine trades was not reached by 19.01.2027"
            with open(marker, "w") as f:
                json.dump(res, f, default=float)
        with open(os.path.join(self.vol, "stage43_summary.json"), "w") as f:
            json.dump(res, f, default=float)  # the dashboard shows the confirmatory result in place of the exploratory one
        return "DONE"

    def slow_tick(self):
        if self.rv is None:
            ex = _json(os.path.join(self.out, "stage43-explore.json")) or {}
            self.rv = (ex.get("frozen_candidate_models") or {}).get("RV1") or False
        self.slow.update(models=self.models(), growth=self.growth(), infra=self.infra(), e34=self.e34(),
                         micro=self.micro_snapshot(), ec42=(_json(os.path.join(self.vol, "stage42_ec_status.json")) or {})
                         .get("progress"), ec42_validation=(_json(os.path.join(self.vol, "stage42_ec_status.json")) or {})
                         .get("validation"))
        self.validation = self.freeze_and_confirm()

    def write_status(self):
        t = now_ms()
        latest = []
        for inst in sorted(self.live):
            r = self.db.execute("SELECT * FROM checks WHERE inst=? ORDER BY d DESC LIMIT 1", (inst,)).fetchone()
            if not r:
                continue
            cols = [c[1] for c in self.db.execute("PRAGMA table_info(checks)")]
            item = dict(zip(cols, r))
            extra = json.loads(item.pop("reasons") or "{}")
            item.update(extra, remaining_s=max(0, (self.live[inst]["exp"] - t) / 1000))
            latest.append(item)
        reasons = {}
        for (txt,) in self.db.execute("SELECT reasons FROM checks WHERE action='HOLD' AND ts>=?", (t - 86_400_000,)):
            for x in json.loads(txt)["reasons"]:
                key = E.reason_key(x)
                reasons[key] = reasons.get(key, 0) + 1
        timing = {c: dict(zip(("checks", "enter", "mean_ev_cons"), self.db.execute(
            "SELECT COUNT(*), SUM(action='ENTER'), AVG(ev_cons_worst) FROM checks WHERE cls=? AND action!='DATA_UNAVAILABLE'",
            (c,)).fetchone())) for c in E.CLASSES}
        bands = {b: dict(zip(("checks", "mean_cost", "mean_ev_cons", "enter"), r)) for b, *r in self.db.execute(
            "SELECT band, COUNT(*), AVG(cost), AVG(ev_cons_worst), SUM(action='ENTER') FROM checks WHERE band IS NOT NULL "
            "GROUP BY band")}
        dec = [dict(zip([c[1] for c in self.db.execute("PRAGMA table_info(decisions)")], r)) for r in self.db.execute(
            "SELECT * FROM decisions ORDER BY dec_ms DESC LIMIT 20")]
        cap, peak = self.ledger()
        st = {"protocol": VERSION, "digest": digest(), "generated_ms": t, "mode": "shadow", "live_trading": False,
              "latest": latest, "hold_reasons_24h": reasons, "timing": timing, "bands": bands, "decisions": dec,
              "counts": dict(self.db.execute("SELECT action, COUNT(*) FROM checks GROUP BY action").fetchall()),
              "ledger": {"capital": cap, "peak": peak, "start": START,
                         "milestones": E.milestones([(a, b) for a, b in self.db.execute("SELECT ts, capital FROM ledger")]),
                         "note": "virtual shadow ledger, not an account; no confirmed profit"},
              "validation": self.validation, **self.slow, "errors": self.errors[-5:]}
        tmp = self.status_p + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f, default=float)
        os.replace(tmp, self.status_p)

    def run(self):
        while True:
            try:
                no_strike = any(m["strike"] is None and m["exp"] - (300_000 if ec42.kind(m["series"]) == "5MIN" else 900_000)
                                <= now_ms() for m in self.live.values())
                if time.time() - self.last_markets > (3 if no_strike else 15):
                    self.refresh_markets()
                self.decide()
                self.settle()
                self.pm_tick()
                if time.time() - self.last_slow > 600:
                    self.last_slow = time.time()
                    self.slow_tick()
                self.write_status()
            except Exception as exc:  # keep running; the error is shown on the dashboard
                self.errors.append({"ms": now_ms(), "error": repr(exc)[:300]})
                traceback.print_exc()
                time.sleep(5)
            time.sleep(1)


if __name__ == "__main__":
    a = Agent(*sys.argv[1:7])
    a.db_path = sys.argv[4]
    a.run()
