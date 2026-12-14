"""Isolated autonomous shadow cycle: decisions every minute, settled on real OKX trades. No wallet, no orders.

Own database (predictive.sqlite3) and public REST polling; never touches fixed_time.sqlite3 or PostgreSQL.
Entry and settlement follow the laboratory rules on an OKX-calibrated clock: the first OKX trade 100-1800 ms after
the decision, at most 15 bp from the reference; the first trade in [expiry, expiry + 2000 ms]; FLAT and VOID
return the stake. Two tracks run side by side: `control` (frozen stage 38 RF, 6 minutes) and `adaptive` (RF for all
expiries, the engine picks the expiry). Each track feeds virtual growth ledgers, one per stake policy and risk
level: the proposed stake is written before the contract is entered and applied only after it settles.
"""
import asyncio
import json
import logging
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from research.predictive.bundle import Predictor
from research.predictive.clock import OKXClock
from research.predictive.decision import decide
from research.predictive.features import MINUTE, build
from research.predictive.snapshots import snapshot
from research.predictive.stake import POLICIES, propose
from research.predictive.forward40 import forward_skips
from research.predictive.void40 import EXEC_RECAL, execution_probability, recent_rate

SYMBOLS = ("BTC-USDT", "ETH-USDT", "SOL-USDT")
ENTRY_WINDOW = (100, 1800)
SETTLE_WINDOW = 2000
MAX_SLIP_BP = 15
BUFFER = 1600
OOD_MAX = 6  # more features outside the training 1-99% range than this means an untested market state
LEDGER_RISKS = ("R1", "R2", "R3")
LOG = logging.getLogger("predictive")
TASKS = set()  # keeps entry tasks referenced until they finish
DDL = """
CREATE TABLE IF NOT EXISTS decisions(
  id INTEGER PRIMARY KEY, bar_ms INTEGER NOT NULL, decision_ms INTEGER NOT NULL, action TEXT NOT NULL, model TEXT,
  symbol TEXT, horizon INTEGER, p_up REAL, p_flat REAL, ev REAL, reference REAL, detail TEXT NOT NULL,
  state TEXT NOT NULL, entry_ms INTEGER, entry REAL, expires_ms INTEGER, exit_ms INTEGER, exit REAL,
  outcome TEXT, result REAL, void_reason TEXT, track TEXT NOT NULL DEFAULT 'control', UNIQUE(bar_ms, track));
CREATE INDEX IF NOT EXISTS decisions_open ON decisions(state);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ledgers(name TEXT PRIMARY KEY, track TEXT NOT NULL, policy TEXT NOT NULL, risk TEXT NOT NULL,
  capital REAL NOT NULL, peak REAL NOT NULL, started_ms INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS stakes(decision_id INTEGER NOT NULL, ledger TEXT NOT NULL, capital_before REAL NOT NULL,
  proposed REAL NOT NULL, executed REAL NOT NULL, fraction REAL, reasons TEXT NOT NULL, applied INTEGER NOT NULL DEFAULT 0,
  delta REAL, capital_after REAL, PRIMARY KEY(decision_id, ledger));
"""


def migrate(db):
    """Stage 38 table had UNIQUE(bar_ms) and no track: copy every row into the stage 39 layout as `control`."""
    cols = [r[1] for r in db.execute("PRAGMA table_info(decisions)")]
    if cols and "track" not in cols:
        db.execute("ALTER TABLE decisions RENAME TO decisions_v38")
        db.executescript(DDL)
        db.execute(f"INSERT INTO decisions({', '.join(cols)}, track) SELECT {', '.join(cols)}, 'control' FROM decisions_v38")
        db.execute("DROP TABLE decisions_v38")
        db.commit()


def open_db(root):
    db = sqlite3.connect(Path(root) / "predictive.sqlite3", timeout=10)
    db.execute("PRAGMA journal_mode=WAL")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='decisions'").fetchone():
        migrate(db)
    db.executescript(DDL)
    return db


def set_meta(db, key, value):
    db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value, default=float)))


def first_trade(trades, lo, hi):
    """Earliest trade with lo <= ts <= hi; trades are OKX rows (newest first)."""
    inside = [(int(t["ts"]), float(t["px"])) for t in trades if lo <= int(t["ts"]) <= hi]
    return min(inside) if inside else None


def outcome(direction, entry, exit_price):
    if exit_price == entry:
        return "FLAT", 0.
    won = (exit_price > entry) == (direction == "UP")
    return ("WIN", .85) if won else ("LOSS", -1.)


class Feed:
    def __init__(self, client):
        self.client = client
        self.okx = {s: pd.DataFrame() for s in SYMBOLS}
        self.binance = {s: pd.DataFrame() for s in SYMBOLS}

    async def _okx(self, symbol, path, after=None, limit=100):
        params = {"instId": symbol, "bar": "1m", "limit": limit}
        if after:
            params["after"] = after
        r = await self.client.get(f"https://www.okx.com/api/v5/market/{path}", params=params)
        r.raise_for_status()
        rows = [x for x in r.json()["data"] if x[8] == "1"]  # confirmed bars only
        return pd.DataFrame([[int(x[0]), *map(float, (x[1], x[2], x[3], x[4], x[5], x[7]))] for x in rows],
                            columns=["ts", "open", "high", "low", "close", "volume", "quote_volume"])

    async def _binance(self, symbol, now_ms, start=None, limit=1000):
        params = {"symbol": symbol.replace("-", ""), "interval": "1m", "limit": limit}
        if start:
            params["startTime"] = start
        r = await self.client.get("https://data-api.binance.vision/api/v3/klines", params=params)
        r.raise_for_status()
        f = pd.DataFrame(r.json(), columns=["ts", "open", "high", "low", "close", "volume", "close_time", "quote_volume",
                                            "trades", "taker_buy_base", "taker_buy_quote", "ignore"])
        f = f[f.close_time < now_ms]  # closed bars only
        f = f[["ts", "open", "high", "low", "close", "volume", "quote_volume", "trades", "taker_buy_base"]].astype(float)
        return f.astype({"ts": "int64", "trades": "int64"})

    async def warm(self, now_ms):
        for s in SYMBOLS:
            parts, after = [], None
            while sum(map(len, parts)) < BUFFER:
                page = await self._okx(s, "history-candles", after)
                if page.empty:
                    break
                parts.append(page)
                after = int(page.ts.min())
                await asyncio.sleep(.25)
            self.okx[s] = pd.concat(parts).drop_duplicates("ts").sort_values("ts").tail(BUFFER)
            start = int(self.okx[s].ts.min())
            b1 = await self._binance(s, now_ms, start)
            b2 = await self._binance(s, now_ms, int(b1.ts.max()) + MINUTE) if len(b1) else b1
            self.binance[s] = pd.concat([b1, b2]).drop_duplicates("ts").sort_values("ts").tail(BUFFER)

    async def refresh(self, now_ms):
        got = await asyncio.gather(*[self._okx(s, "candles", limit=5) for s in SYMBOLS],
                                   *[self._binance(s, now_ms, limit=5) for s in SYMBOLS])  # parallel: the decision waits on this
        for s, new, newb in zip(SYMBOLS, got[:3], got[3:]):
            self.okx[s] = pd.concat([self.okx[s], new]).drop_duplicates("ts", keep="last").sort_values("ts").tail(BUFFER)
            self.binance[s] = pd.concat([self.binance[s], newb]).drop_duplicates("ts", keep="last").sort_values("ts").tail(BUFFER)

    def rows(self, bar_ts):
        """Feature row of the bar that closed at the decision; None if that bar is missing (stale data)."""
        feats = build(self.okx, self.binance)
        return {s: (f.loc[bar_ts].to_dict() if bar_ts in f.index else None) for s, f in feats.items()}

    async def trades(self, symbol):
        r = await self.client.get("https://www.okx.com/api/v5/market/trades", params={"instId": symbol, "limit": 500})
        r.raise_for_status()
        return r.json()["data"]


async def enter(db, feed, clock, rowid, symbol, decision_ms, reference):
    await asyncio.sleep(max(0, decision_ms + ENTRY_WINDOW[1] + 700 - clock.now()) / 1000)
    try:
        hit = first_trade(await feed.trades(symbol), decision_ms + ENTRY_WINDOW[0], decision_ms + ENTRY_WINDOW[1])
    except (httpx.HTTPError, KeyError, ValueError):
        hit, failed = None, True
    else:
        failed = False
    if hit is None:
        db.execute("UPDATE decisions SET state='closed', outcome='VOID', result=0, void_reason=? WHERE id=?",
                   ("entry_fetch_failed" if failed else "no_entry_tick", rowid))
    elif abs(hit[1] / reference - 1) * 1e4 > MAX_SLIP_BP:
        db.execute("UPDATE decisions SET state='closed', outcome='VOID', result=0, entry_ms=?, entry=?, "
                   "void_reason='entry_slippage' WHERE id=?", (*hit, rowid))
    else:
        h = db.execute("SELECT horizon FROM decisions WHERE id=?", (rowid,)).fetchone()[0]
        db.execute("UPDATE decisions SET state='open', entry_ms=?, entry=?, expires_ms=? WHERE id=?",
                   (hit[0], hit[1], hit[0] + h * MINUTE, rowid))
    db.commit()


async def settle_due(db, feed, now):
    due = db.execute("SELECT id, symbol, action, entry, expires_ms FROM decisions WHERE state='open' AND expires_ms + ? < ?",
                     (SETTLE_WINDOW + 500, now)).fetchall()
    for rowid, symbol, direction, entry, expires in due:
        trades = await feed.trades(symbol)
        hit = first_trade(trades, expires, expires + SETTLE_WINDOW)
        oldest = min(int(t["ts"]) for t in trades) if trades else now
        reason = "settlement_ticks_out_of_reach" if hit is None and oldest > expires else "no_settlement_tick"
        if hit is None:  # never re-priced from candles
            db.execute("UPDATE decisions SET state='closed', outcome='VOID', result=0, void_reason=? WHERE id=?", (reason, rowid))
        else:
            name, result = outcome(direction, entry, hit[1])
            db.execute("UPDATE decisions SET state='closed', exit_ms=?, exit=?, outcome=?, result=? WHERE id=?",
                       (*hit, name, result, rowid))
    db.commit()


def apply_settled(db):
    """Book settled contracts into the growth ledgers, once."""
    rows = db.execute("SELECT s.decision_id, s.ledger, s.proposed, d.outcome FROM stakes s JOIN decisions d ON d.id=s.decision_id "
                      "WHERE s.applied=0 AND d.state='closed' ORDER BY s.decision_id").fetchall()
    for did, ledger, stake, out in rows:
        delta = stake * .85 if out == "WIN" else -stake if out == "LOSS" else 0.
        cap, peak = db.execute("SELECT capital, peak FROM ledgers WHERE name=?", (ledger,)).fetchone()
        cap += delta
        db.execute("UPDATE ledgers SET capital=?, peak=? WHERE name=?", (cap, max(peak, cap), ledger))
        db.execute("UPDATE stakes SET applied=1, delta=?, capital_after=? WHERE decision_id=? AND ledger=?", (delta, cap, did, ledger))
    db.commit()


def ensure_ledgers(db, track, now):
    for policy in POLICIES:
        for risk in LEDGER_RISKS:
            db.execute("INSERT OR IGNORE INTO ledgers VALUES(?,?,?,?,10,10,?)", (f"{track}|{policy}|{risk}", track, policy, risk, now))


def record_stakes(db, decision_id, track, best, n_eff):
    p = max(best["p_up"], 1 - best["p_up"])
    for name, policy, risk, cap, peak in db.execute("SELECT name, policy, risk, capital, peak FROM ledgers WHERE track=?", (track,)).fetchall():
        prop = propose(policy, cap, peak, p, n_eff, payout=.85, p_flat=best["p_flat"], risk=risk, admitted=False)
        if prop["proposed"] >= 1 and len(prop["reasons"]) == 1:  # only "not admitted": the shadow ledger takes it
            db.execute("INSERT OR IGNORE INTO stakes VALUES(?,?,?,?,?,?,?,0,NULL,NULL)",
                       (decision_id, name, cap, prop["proposed"], prop["stake"], prop["fraction"], json.dumps(prop["reasons"])))


def monitor(db, track, bundle):
    """Rolling quality of settled shadow contracts; a model that falls below break-even is demoted to HOLD."""
    rows = db.execute("SELECT outcome, result FROM decisions WHERE state='closed' AND track=? AND model=? ORDER BY id DESC LIMIT 200",
                      (track, bundle["version"])).fetchall()
    decisive = [r for o, r in rows if o in ("WIN", "LOSS")]
    wins = sum(r > 0 for r in decisive)
    degraded = len(decisive) >= 100 and wins / len(decisive) < 1 / 1.85
    return {"settled": len(rows), "decisive": len(decisive), "wins": wins,
            "accuracy": wins / len(decisive) if decisive else None,
            "net_units": float(sum(r for _, r in rows)), "status": "degraded" if degraded else bundle.get("status", "shadow")}


def execution_quality(root, symbols, now_ms):
    """Stage 40 execution-quality predictor per symbol, recorded with every decision; it never gates a frozen track."""
    path = Path(root) / "micro.sqlite3"
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)) as micro:
            out = {}
            for s in symbols:
                rate = recent_rate(micro, s, now_ms // 1000)
                out[s] = {"rate": rate, "p_raw": execution_probability(rate),
                          "p": execution_probability(rate, *EXEC_RECAL)}
            return out
    except sqlite3.Error:
        return None


def out_of_range(row, ranges):
    if not row or not ranges:
        return []
    return [f for f, (lo, hi) in ranges.items() if row.get(f) is not None and row[f] == row[f] and not lo <= row[f] <= hi]


class MetaFilter:
    """E2 second stage: keeps a first-stage prediction only if P(first stage is right) >= threshold."""

    def __init__(self, doc):
        import lightgbm
        self.doc, self.booster = doc, lightgbm.Booster(model_str=doc["lightgbm"])
        self.bundle = {"version": doc["version"], "status": doc["status"], "evidence": doc.get("evidence", {})}

    def apply(self, preds, row):
        out, meta = {}, {}
        for h, p in preds.items():
            if p is None or h not in self.doc["horizons"]:
                continue
            x = [row.get(f, np.nan) for f in self.doc["features"][:-3]] + [p["p_up"], abs(p["p_up"] - .5), h]
            raw = min(max(float(self.booster.predict(np.array([x], dtype=np.float64))[0]), 1e-6), 1 - 1e-6)
            a, b = self.doc["platt"]
            meta[h] = float(1 / (1 + np.exp(-(a * np.log(raw / (1 - raw)) + b))))
            if meta[h] >= self.doc["threshold"]:
                out[h] = p
        return out, meta


def best_rejected_probability(preds, meta_probs):
    """Return the best scored probability only when every candidate was rejected."""
    if any(preds.values()):
        return None
    return max((p for scores in meta_probs.values() for p in scores.values()), default=None)


def load_tracks():
    """track -> (predictor, meta filter or None, bundle used for the model column and monitoring)."""
    tracks = {}
    for track, env in (("control", "PREDICTIVE_BUNDLE"), ("adaptive", "PREDICTIVE_ADAPTIVE_BUNDLE")):
        path = os.environ.get(env)
        if path and Path(path).is_file():
            p = Predictor.load(path)
            tracks[track] = (p, None, p.bundle)
    meta = os.environ.get("PREDICTIVE_META_BUNDLE")
    if meta and Path(meta).is_file() and "adaptive" in tracks:
        f = MetaFilter(json.loads(Path(meta).read_text(encoding="utf-8")))
        tracks["meta"] = (tracks["adaptive"][0], f, f.bundle)
    return tracks


async def snapshot_loop(root, out):
    """Daily SQLite copies; a failure is logged and retried next day, never stops the shadow cycle."""
    while True:
        try:
            LOG.info("sqlite snapshots: %s", await asyncio.to_thread(snapshot, root, out))
        except (OSError, sqlite3.Error) as exc:
            LOG.warning("sqlite snapshot failed: %s", exc)
        await asyncio.sleep(86_400)


async def run(root):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request would flood the container log
    db = open_db(root)
    tracks = load_tracks()
    ranges_path = os.environ.get("PREDICTIVE_RANGES")
    ranges = json.loads(Path(ranges_path).read_text()) if ranges_path and Path(ranges_path).is_file() else {}
    clock = OKXClock()
    # A restart loses the in-memory entry task; such contracts are void, never re-priced.
    db.execute("UPDATE decisions SET state='closed', outcome='VOID', result=0, void_reason='process_gap' WHERE state='queued'")
    async with httpx.AsyncClient(timeout=10) as client:
        await clock.calibrate(client)
        for track in tracks:
            ensure_ledgers(db, track, clock.now())
        set_meta(db, "service", {"started_ms": clock.now(), "tracks": {t: {"model": b["version"], "status": b.get("status"),
                                 "horizons": f.doc["horizons"] if f else sorted(p.models), "evidence": b.get("evidence", {})}
                                 for t, (p, f, b) in tracks.items()},
                                 "model": tracks["control"][2]["version"] if "control" in tracks else None,
                                 "status": tracks["control"][2].get("status") if "control" in tracks else "absent"})
        db.commit()
        backups = os.environ.get("SQLITE_BACKUP_DIR")
        if backups:
            task = asyncio.create_task(snapshot_loop(root, backups))
            TASKS.add(task)
        feed = Feed(client)
        await feed.warm(clock.now())
        LOG.info("warm: %s, clock %s", {s: len(f) for s, f in feed.okx.items()}, clock.state())
        while True:
            bar_end = (clock.now() // MINUTE + 1) * MINUTE
            await asyncio.sleep(max(0, bar_end + 1200 - clock.now()) / 1000)  # OKX confirms the bar ~1 s late
            try:
                if clock.now() - clock.checked_ms > 600_000:
                    try:
                        await clock.calibrate(client)
                    except (httpx.HTTPError, KeyError, ValueError) as exc:
                        LOG.warning("clock calibration failed: %s", exc)
                await feed.refresh(clock.now())
                t_data = clock.now()
                await settle_due(db, feed, clock.now())
                apply_settled(db)
                rows = feed.rows(bar_end - MINUTE)
                t_features = clock.now()
                stale = [s for s, r in rows.items() if r is None]
                execution = execution_quality(root, rows, clock.now())
                latest = {}
                cache = {}
                for track, (predictor, meta_filter, bundle) in tracks.items():
                    ood = {s: out_of_range(r, ranges) for s, r in rows.items()}
                    preds = {s: cache.setdefault((id(predictor), s), predictor.predict(r, s))
                             for s, r in rows.items() if r and len(ood[s]) <= OOD_MAX}
                    meta_probs = {}
                    if meta_filter:
                        for s in list(preds):
                            preds[s], meta_probs[s] = meta_filter.apply(preds[s], rows[s])
                    quality = monitor(db, track, bundle)
                    busy = db.execute("SELECT 1 FROM decisions WHERE track=? AND state IN ('queued','open')", (track,)).fetchone() is not None
                    d = decide(preds, {s: r or {} for s, r in rows.items()}, quality["status"], busy)
                    top = best_rejected_probability(preds, meta_probs)
                    if top is not None:
                        d["reasons"] = [f"meta filter: no {'/'.join(map(str, meta_filter.doc['horizons']))}-min candidate reaches "
                                        f"P(right) {meta_filter.doc['threshold']:.2%} (best {top:.2%})"] + \
                            [x for x in d["reasons"] if not x.startswith("no complete feature row")]
                    if stale:
                        d["reasons"].append(f"no fresh closed bar for {', '.join(stale)}")
                    for s, bad in ood.items():
                        if len(bad) > OOD_MAX:
                            d["reasons"].append(f"{s}: {len(bad)} features outside the tested range ({', '.join(bad[:4])}...)")
                    decision_ms = clock.now()
                    lag = decision_ms - bar_end
                    if lag > 15_000:
                        d["reasons"].append(f"decision ready {lag} ms after the bar closed: stale")
                        d["action"] = "HOLD"
                    b = d["best"] or {}
                    reference = float(feed.okx[b["symbol"]].close.iloc[-1]) if b else None
                    state = "queued" if d["action"] != "HOLD" else "hold"
                    timings = {"bar_close": bar_end, "data": t_data - bar_end, "features": t_features - bar_end,
                               "decision": lag, "clock_offset": clock.offset_ms}
                    cur = db.execute("INSERT OR IGNORE INTO decisions(bar_ms, decision_ms, action, model, symbol, horizon, p_up, p_flat, ev, "
                                     "reference, detail, state, track) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                     (bar_end, decision_ms, d["action"], bundle["version"], b.get("symbol"), b.get("horizon"),
                                      b.get("p_up"), b.get("p_flat"), b.get("ev"), reference,
                                      json.dumps({k: d[k] for k in ("reasons", "candidates", "paper_allowed")} |
                                                 {"explanation": b.get("explanation"), "timings": timings, "meta": meta_probs or None,
                                                  "execution": execution,
                                                  "filters": forward_skips(rows.get(b["symbol"]), b["horizon"]) if b else None,
                                                  "row": {k: (rows.get(b["symbol"]) or {}).get(k) for k in
                                                          ("regime", "breakout", "false_breakout", "divergence", "momentum_fade",
                                                           "roc5", "delta5", "roc60", "volume_ratio")} if b else None},
                                                 default=float), state, track))
                    if state == "queued" and cur.rowcount:
                        record_stakes(db, cur.lastrowid, track, b, n_eff=bundle.get("evidence", {}).get("n_eff", 1000))
                        task = asyncio.create_task(enter(db, feed, clock, cur.lastrowid, b["symbol"], decision_ms, reference))
                        TASKS.add(task)
                        task.add_done_callback(TASKS.discard)
                    latest[track] = {"bar_ms": bar_end, "decision_ms": decision_ms, "lag_ms": lag, "timings": timings,
                                     "quality": quality, "execution": execution,
                                     "regimes": {k: (v or {}).get("regime") for k, v in rows.items()}, **d}
                set_meta(db, "latest", latest.get("control") or next(iter(latest.values()), {}))
                set_meta(db, "latest_tracks", latest)
                set_meta(db, "clock", clock.state())
                set_meta(db, "heartbeat_ms", clock.now())
                db.commit()
            except (httpx.HTTPError, KeyError, ValueError, sqlite3.Error) as exc:
                LOG.warning("minute %s skipped: %s", bar_end, exc)
                set_meta(db, "last_error", {"ms": clock.now(), "bar_ms": bar_end, "error": str(exc)[:300]})
                db.commit()


if __name__ == "__main__":
    asyncio.run(run(os.environ.get("ATS_DATA_DIR", "/app/data")))
