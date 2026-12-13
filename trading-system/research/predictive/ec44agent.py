"""Stage 44 shadow Position Manager (protocol ec44-v1): hosted by the ec43 agent's loop, no container of its own.

Every 10 s checkpoint of every live Up/Down contract it
  * opens virtual 1 USDT positions for the registered cohorts (C1 engine, C2 favourite, C3 F1 first) at the asks;
  * runs every exit policy on every open position against the actual bids and logs each CLOSE / PARTIAL_CLOSE with
    its reason before the outcome is known;
  * places a virtual limit buy for C1/C3 signals and resolves it from the trades of the next 60 s (A: traded through;
    B: hypothetical queue model);
  * logs the contract-price rows for CP1.
At expiry it settles every policy in the three fee scenarios. From 19.12 it runs the registered confirmation once.
Its own SQLite file only; it reads the WebSocket and events archives read-only; no account, no order, no risk limit.
"""
import json
import math
import os
import sqlite3
import time

import numpy as np
from scipy.stats import norm

from research.predictive import ec42, ec43
from research.predictive import ec43entry as E
from research.predictive import ec44pm as PM
from research.predictive import ecsim42 as S
from research.predictive.protocol44 import PROTOCOL, VERSION, digest

D = PROTOCOL["data"]
COHORTS = ("C1_engine", "C2_favourite", "C3_f1_first")
DDL = """
CREATE TABLE IF NOT EXISTS positions(pid TEXT PRIMARY KEY, inst TEXT NOT NULL, cohort TEXT NOT NULL, side TEXT NOT NULL,
  d INTEGER NOT NULL, ts INTEGER NOT NULL, exp_ms INTEGER NOT NULL, series TEXT, p REAL, entry TEXT NOT NULL,
  state TEXT NOT NULL, last TEXT, outcome_win INTEGER, nets TEXT, hold_s TEXT, settled_ms INTEGER);
CREATE TABLE IF NOT EXISTS actions(pid TEXT NOT NULL, policy TEXT NOT NULL, d INTEGER NOT NULL, ts INTEGER NOT NULL,
  action TEXT NOT NULL, frac REAL, sale_share REAL, hold_value REAL, reason TEXT, PRIMARY KEY(pid, policy, d));
CREATE TABLE IF NOT EXISTS maker(pid TEXT PRIMARY KEY, inst TEXT NOT NULL, side TEXT NOT NULL, ts INTEGER NOT NULL,
  px REAL NOT NULL, queue REAL NOT NULL, fill_a INTEGER, fill_b INTEGER, resolved INTEGER DEFAULT 0, outcome_win INTEGER,
  nets TEXT);
CREATE TABLE IF NOT EXISTS prices(inst TEXT NOT NULL, d INTEGER NOT NULL, ts INTEGER NOT NULL, row TEXT NOT NULL,
  PRIMARY KEY(inst, d));
"""


def now_ms():
    return int(time.time() * 1000)


class PositionManager:
    def __init__(self, ws_p, ev_p, db_p, vol, out):
        self.ws_p, self.ev_p, self.vol, self.out = ws_p, ev_p, vol, out
        self.db = sqlite3.connect(db_p, timeout=30)
        self.db.executescript(DDL)
        self.db.commit()
        self.done, self.errors, self.validation = set(), [], "COLLECTING"
        self.models = _json(os.path.join(out, "stage44-models.json")) or _json("/src/research/predictive/stage44_models.json")
        self.last_status = 0.

    def ro(self, p):
        return sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=10)

    # ---------- every loop ----------
    def tick(self, live):
        ws, ev = self.ro(self.ws_p), self.ro(self.ev_p)
        try:
            t = now_ms()
            sessions = ws.execute("SELECT connect_ms, alive_ms FROM sessions").fetchall()
            for inst, m in live.items():
                k = ec42.kind(m["series"])
                w = ec42.W(m["series"])
                dur = 300 if k == "5MIN" else 900
                usable = dur - w - 5
                start = m["exp"] - dur * 1000
                d = (t - start) // 1000 // 10 * 10
                if d < 10 or d > usable or t - (start + d * 1000) > 5000 or (inst, d) in self.done or not m["strike"]:
                    continue
                self.done.add((inst, d))
                li = _index(ws, m["sym"], t, m["strike"])
                b = ws.execute("SELECT recv_ms, bids, asks FROM books WHERE inst=? AND recv_ms<=? ORDER BY recv_ms DESC "
                               "LIMIT 1", (inst, t)).fetchone()
                book = {"recv_ms": b[0], "bids": json.loads(b[1]), "asks": json.loads(b[2]),
                        "current": S.ws_current(sessions, b[0], t)} if b else None
                if li is None or book is None or not (book["current"] or t - book["recv_ms"] <= S.QUOTE_MAX_AGE_MS):
                    continue
                px, v, feats = li
                a = (m["exp"] // 1000 - w) - (t // 1000 - 1)
                p_up = float(norm.cdf(math.log(px / m["strike"]) / math.sqrt(v * ec42.var_units(a, w))))
                upd = ws.execute("SELECT COUNT(*) FROM books WHERE inst=? AND recv_ms>? AND recv_ms<=?",
                                 (inst, t - 30_000, t)).fetchone()[0] + ev.execute(
                    "SELECT COUNT(*) FROM books WHERE inst=? AND recv_ms>? AND recv_ms<=?", (inst, t - 30_000, t)).fetchone()[0]
                self.check(inst, m, d, t, p_up, book, feats or {}, usable, upd)
            self.resolve_maker(ws)
        finally:
            ws.close()
            ev.close()
        self.settle()
        if time.time() - self.last_status > 20:
            self.last_status = time.time()
            self.validation = self.confirm()
            self.write_status()

    def check(self, inst, m, d, t, p_up, book, f, usable, upd=0):
        bid = float(book["bids"][0][0]) if book["bids"] else None
        ask = float(book["asks"][0][0]) if book["asks"] else None
        if bid is not None and ask is not None:
            s = 1. if p_up >= .5 else -1.
            bs = sum(float(x[1]) for x in book["bids"][:5])
            as_ = sum(float(x[1]) for x in book["asks"][:5])
            row = {"p_up": p_up, "mid": (bid + ask) / 2, "spread": ask - bid, "tau": (m["exp"] - t) / 1000,
                   "volr": f.get("volr"), "dx30": s * f["o_mom30"] if "o_mom30" in f else None,
                   "imb": (bs - as_) / (bs + as_) if bs + as_ > 0 else 0., "upd": float(upd),
                   "book": {"bids": book["bids"][:10], "asks": book["asks"][:10]}}
            self.db.execute("INSERT OR IGNORE INTO prices VALUES(?,?,?,?)", (inst, d, t, json.dumps(row)))
        # cohort entries (one per cohort and contract), the same rules as the study
        have = {c for (c,) in self.db.execute("SELECT cohort FROM positions WHERE inst=?", (inst,))}
        want = {}
        if "C3_f1_first" not in have:
            want["C3_f1_first"] = "UP" if p_up >= .5 else "DOWN"
        if "C2_favourite" not in have and max(p_up, 1 - p_up) >= .85:
            want["C2_favourite"] = "UP" if p_up >= .5 else "DOWN"
        if "C1_engine" not in have:
            ev = E.evaluate(p_up, book, (m["exp"] - t) / 1000, 1e6, 1e6)
            best = ev.get("best")
            if best and best["worst_ev_conservative"] >= E.EDGE:
                want["C1_engine"] = ev["side"]
        for c, side in want.items():
            pos = PM.entry(book, side)
            if pos is None:
                continue
            pos["side"] = side
            pid = f"{inst}|{c}"
            self.db.execute("INSERT OR IGNORE INTO positions(pid, inst, cohort, side, d, ts, exp_ms, series, p, entry, "
                            "state) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (pid, inst, c, side, d, t, m["exp"], m["series"], p_up if side == "UP" else 1 - p_up,
                             json.dumps(pos), json.dumps(PM.new_state(pos))))
            if c in ("C1_engine", "C3_f1_first"):
                lim = PM.maker_limit(book, side)
                if lim:
                    self.db.execute("INSERT OR IGNORE INTO maker(pid, inst, side, ts, px, queue) VALUES(?,?,?,?,?,?)",
                                    (pid, inst, side, t, lim["px"], lim["queue"]))
        # manage open positions entered at an earlier checkpoint
        for pid, side, d0, entry, state in self.db.execute(
                "SELECT pid, side, d, entry, state FROM positions WHERE inst=? AND outcome_win IS NULL AND d<?",
                (inst, d)).fetchall():
            pos, st = json.loads(entry), json.loads(state)
            p = p_up if side == "UP" else 1 - p_up
            ctx = {"p": p, "volr": f.get("volr"), "cross60": f.get("cross60"), "can_exit": d <= usable}
            lv = PM.sell_levels(book, side)
            for k, a, frac, why in PM.step(st, pos, book, ctx, d):
                got, sold = PM.sale_value(lv, pos["primary"]["shares"])
                self.db.execute("INSERT OR IGNORE INTO actions VALUES(?,?,?,?,?,?,?,?,?)",
                                (pid, k, d, t, a, frac, got / sold if sold else None, p, why))
            got, sold = PM.sale_value(lv, pos["primary"]["shares"])
            last = {"d": d, "ts": t, "p": p, "sale_position": got if sold >= pos["primary"]["shares"] - 1e-9 else None,
                    "best_bid": lv[0][0] if lv else None, "hold_value": p * pos["primary"]["shares"]}
            self.db.execute("UPDATE positions SET state=?, last=? WHERE pid=?", (json.dumps(st), json.dumps(last), pid))
        self.db.commit()

    def resolve_maker(self, ws):
        t = now_ms()
        life = PROTOCOL["maker_fees"]["order_life_s"] * 1000
        for pid, inst, side, ts, px, queue in self.db.execute(
                "SELECT pid, inst, side, ts, px, queue FROM maker WHERE resolved=0 AND ts<?", (t - life - 5000,)).fetchall():
            tr = ws.execute("SELECT ts, px, sz FROM trades WHERE inst=? AND ts>? AND ts<=?", (inst, ts, ts + life)).fetchall()
            f = PM.maker_fill({"px": px, "queue": queue}, side, sorted(tr), ts)
            self.db.execute("UPDATE maker SET fill_a=?, fill_b=?, resolved=1 WHERE pid=?", (f["A"], f["B"], pid))
        self.db.commit()

    def settle(self):
        ev = self.ro(self.ev_p)
        try:
            for pid, inst, side, entry, state, d0, exp, series in self.db.execute(
                    "SELECT pid, inst, side, entry, state, d, exp_ms, series FROM positions WHERE outcome_win IS NULL "
                    "AND exp_ms<?", (now_ms(),)).fetchall():
                o = ev.execute("SELECT outcome FROM markets WHERE inst=? AND state='expired'", (inst,)).fetchone()
                if not o or o[0] not in ("1", "2"):
                    if exp < now_ms() - 21_600_000:
                        self.db.execute("UPDATE positions SET outcome_win=-1, settled_ms=? WHERE pid=?", (now_ms(), pid))
                    continue
                win = int((o[0] == "1") == (side == "UP"))
                pos, st = json.loads(entry), json.loads(state)
                dur = 300 if ec42.kind(series) == "5MIN" else 900
                nets = {k: PM.settle(s, pos, win) for k, s in st.items()}
                hold = {k: ((s["closed_d"] if s["closed_d"] is not None else dur) - d0) for k, s in st.items()}
                self.db.execute("UPDATE positions SET outcome_win=?, nets=?, hold_s=?, settled_ms=? WHERE pid=?",
                                (win, json.dumps(nets), json.dumps(hold), now_ms(), pid))
                mk = self.db.execute("SELECT px, fill_a, fill_b FROM maker WHERE pid=? AND resolved=1", (pid,)).fetchone()
                if mk:
                    mn = {f: {sc: (PM.maker_net(mk[0], win, sc) if mk[i + 1] else 0.) for sc in PM.MAKER_SCENARIOS}
                          for i, f in enumerate(("A", "B"))}
                    self.db.execute("UPDATE maker SET outcome_win=?, nets=? WHERE pid=?", (win, json.dumps(mn), pid))
            self.db.commit()
        finally:
            ev.close()

    # ---------- results ----------
    def results(self, since_ms=0):
        out = {}
        for c in COHORTS:
            rows = self.db.execute("SELECT ts, nets, hold_s, outcome_win FROM positions WHERE cohort=? AND nets IS NOT NULL "
                                   "AND ts>=? ORDER BY ts", (c, since_ms)).fetchall()
            items = [(ts // 3_600_000, ts, {"net": json.loads(n), "hold_s": json.loads(h), "actions": [], "win": w,
                                            "cost": 0.}) for ts, n, h, w in rows]
            s = _summarise(items)
            for k, n in self.db.execute("SELECT a.policy, COUNT(*) FROM actions a JOIN positions p USING(pid) WHERE "
                                        "p.cohort=? AND p.ts>=? GROUP BY a.policy", (c, since_ms)):
                s.setdefault("policies", {}).setdefault(k, {})["exit_actions"] = n
            out[c] = s
        mk = {}
        for c in ("C1_engine", "C3_f1_first"):
            rows = self.db.execute("SELECT m.ts, m.nets, m.fill_a, m.fill_b, m.outcome_win FROM maker m JOIN positions p "
                                   "USING(pid) WHERE p.cohort=? AND m.nets IS NOT NULL AND m.ts>=?", (c, since_ms)).fetchall()
            hours = [r[0] // 3_600_000 for r in rows]
            mk[c] = {"signals": len(rows), "fill_rate_A": float(np.mean([r[2] is not None for r in rows])) if rows else None,
                     "fill_rate_B": float(np.mean([r[3] is not None for r in rows])) if rows else None,
                     "win_rate_filled_A": float(np.mean([r[4] for r in rows if r[2] is not None]))
                     if any(r[2] is not None for r in rows) else None,
                     "win_rate_all": float(np.mean([r[4] for r in rows])) if rows else None,
                     **{f"{f}_{sc}": ec43.boot_mean([json.loads(r[1])[f][sc] for r in rows], hours)
                        for f in ("A", "B") for sc in PM.MAKER_SCENARIOS}}
        out["maker"] = mk
        return out

    def cp1_confirm(self, since_ms):
        from research.predictive import ec44
        model = (self.models or {}).get("CP1")
        if not model:
            return {"status": "no frozen CP1 model"}
        rows = []
        by = {}
        for inst, d, ts, r in self.db.execute("SELECT inst, d, ts, row FROM prices WHERE ts>=?", (since_ms,)):
            by[(inst, d)] = (ts, json.loads(r))
        outcomes = {}
        ev = self.ro(self.ev_p)
        for (inst, d), (ts, r) in by.items():
            nxt, prv = by.get((inst, d + 30)), by.get((inst, d - 30))
            if not nxt or r.get("volr") is None or r.get("dx30") is None:
                continue
            if inst not in outcomes:
                o = ev.execute("SELECT outcome FROM markets WHERE inst=? AND state='expired'", (inst,)).fetchone()
                outcomes[inst] = int(o[0] == "1") if o and o[0] in ("1", "2") else None
            if outcomes[inst] is None:
                continue
            legs = ec44.legs(r["book"], nxt[1]["book"])
            rows.append({"dx30": r["dx30"], "z": float(np.clip(norm.ppf(min(max(r["p_up"], 1e-4), 1 - 1e-4)), -4, 4)),
                         "tau": r["tau"], "volr": r["volr"], "spread": r["spread"], "imb": r["imb"], "upd": r["upd"],
                         "gap": r["mid"] - r["p_up"], "dmid30": r["mid"] - prv[1]["mid"] if prv else 0.,
                         "target": nxt[1]["mid"] - r["mid"], "t": ts // 1000, "hour": ts // 3_600_000,
                         "y": outcomes[inst], "p_up": r["p_up"], "mid": r["mid"], "legs": legs})
        ev.close()
        res, _ = ec44.cp1(rows, model)
        return res

    def confirm(self):
        """From 19.12: once the minimums are met (or on 19.01.2027) the registered tests, written once."""
        marker = os.path.join(self.out, "stage44-confirm.json")
        t = now_ms()
        if os.path.exists(marker):
            return "DONE"
        if t < D["confirmation_start_ms"]:
            return "EXPLORATION (confirmation window opens 19.12.2026 00:00 UTC)"
        need = D["confirmation_min"]
        n = {c: self.db.execute("SELECT COUNT(*) FROM positions WHERE cohort=? AND nets IS NOT NULL AND ts>=?",
                                (c, D["confirmation_start_ms"])).fetchone()[0] for c in COHORTS}
        nm = self.db.execute("SELECT COUNT(*) FROM maker WHERE nets IS NOT NULL AND ts>=?",
                             (D["confirmation_start_ms"],)).fetchone()[0]
        self.progress = {"positions": n, "required_positions_per_cohort": need["positions_per_cohort"],
                         "maker_signals": nm, "required_maker_signals": need["maker_signals"]}
        if (n["C3_f1_first"] < need["positions_per_cohort"] or nm < need["maker_signals"]) and t < D["confirmation_max_end_ms"]:
            return "COLLECTING"
        res = {"protocol": VERSION, "digest": digest(), "mode": "confirmatory", "generated_ms": t,
               "progress": self.progress, **self.results(D["confirmation_start_ms"]),
               "contract_price": self.cp1_confirm(D["confirmation_start_ms"])}
        if n["C3_f1_first"] < need["positions_per_cohort"]:
            res["status"] = "INSUFFICIENT: the minimum number of positions was not reached by 19.01.2027"
        ex = res["C3_f1_first"].get("policies") or {}
        res["EX1"] = {k: all((ex[k].get(sc, {}).get("vs_hold") or {}).get("p_holm", 1) < .05 and
                             (ex[k][sc]["vs_hold"]["mean"] > 0) for sc in PM.SCENARIOS) for k in PM.POLICIES[1:] if k in ex}
        with open(marker, "w") as f:
            json.dump(res, f, default=float)
        with open(os.path.join(self.vol, "stage44_summary.json"), "w") as f:
            json.dump(res, f, default=float)
        return "DONE"

    def write_status(self):
        t = now_ms()
        cols = [c[1] for c in self.db.execute("PRAGMA table_info(positions)")]
        open_ = []
        for r in self.db.execute("SELECT * FROM positions WHERE outcome_win IS NULL ORDER BY ts DESC LIMIT 30"):
            x = dict(zip(cols, r))
            pos, st, last = json.loads(x["entry"]), json.loads(x["state"]), json.loads(x["last"] or "{}")
            acts = self.db.execute("SELECT policy, action, reason, d FROM actions WHERE pid=? ORDER BY d",
                                   (x["pid"],)).fetchall()
            fee = S.FEES["primary"]["taker_k1"]
            open_.append({"inst": x["inst"], "cohort": x["cohort"], "side": x["side"], "entry_cost": pos["primary"]["cost"],
                          "shares": pos["primary"]["shares"], "spent": 1.0, "p_now": last.get("p"),
                          "best_bid_now": last.get("best_bid"), "sale_value_now": last.get("sale_position"),
                          "net_if_sold_now": (last["sale_position"] - 1.) if last.get("sale_position") is not None else None,
                          "expected_hold_payout": last.get("hold_value"),
                          "remaining_s": max(0, (x["exp_ms"] - t) / 1000),
                          "held_by_policy": {k: v["held"] for k, v in st.items()},
                          "exit_actions": [{"policy": a, "action": b, "reason": c, "d": d} for a, b, c, d in acts],
                          "taker_fee_k1": fee})
        st = {"protocol": VERSION, "digest": digest(), "generated_ms": t, "mode": "shadow", "live_trading": False,
              "labels": {"market": "OKX order book (fact)", "virtual": "shadow positions (virtual, no orders)",
                         "hypothetical": "maker fills B and CP1 round trips (model)"},
              "open_positions": open_, "results_all": self.results(0), "validation": self.validation,
              "confirmation_progress": getattr(self, "progress", None),
              "counts": {"positions": self.db.execute("SELECT COUNT(*) FROM positions").fetchone()[0],
                         "settled": self.db.execute("SELECT COUNT(*) FROM positions WHERE nets IS NOT NULL").fetchone()[0],
                         "exit_actions": self.db.execute("SELECT COUNT(*) FROM actions").fetchone()[0],
                         "price_rows": self.db.execute("SELECT COUNT(*) FROM prices").fetchone()[0]},
              "errors": self.errors[-5:]}
        p = os.path.join(self.vol, "stage44_status.json")
        with open(p + ".tmp", "w") as f:
            json.dump(st, f, default=float)
        os.replace(p + ".tmp", p)


def _summarise(items):
    from research.predictive import ec44
    return ec44.summarise_exits(items)


def _index(ws, sym, t, strike):
    from research.predictive import ec43agent
    return ec43agent.index_feats_live(ws, sym, t, strike)


def _json(p):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return None
