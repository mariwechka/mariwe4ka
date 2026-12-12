"""Read-only view of the predictive research and its shadow service for the dashboard."""
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from research.predictive.growth import roadmap

HERE = Path(__file__).parent
RESEARCH = HERE / "results.json"
GROWTH = HERE / "growth_summary.json"
WINDOWS = {"15m": 15, "1h": 60, "3h": 180, "6h": 360, "12h": 720, "24h": 1440, "48h": 2880, "7d": 10080, "30d": 43200}


def _json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def stats(db, where, args=()):
    keys = ["decisions", "holds", "signals", "wins", "losses", "flats", "voids", "net_units"]
    row = db.execute("SELECT COUNT(*), SUM(action='HOLD'), SUM(action!='HOLD'), SUM(outcome='WIN'), SUM(outcome='LOSS'), "
                     f"SUM(outcome='FLAT'), SUM(outcome='VOID'), COALESCE(SUM(result), 0) FROM decisions WHERE {where}", args).fetchone()
    s = dict(zip(keys, [v or 0 for v in row]))
    decisive = s["wins"] + s["losses"]
    s["accuracy"] = s["wins"] / decisive if decisive else None
    return s


def windows(db, now):
    """Reports for fixed look-back windows; a window that began before the track existed is marked incomplete."""
    first = dict(db.execute("SELECT track, MIN(bar_ms) FROM decisions GROUP BY track"))
    out = {}
    for name, minutes in WINDOWS.items():
        lo = now - minutes * 60_000
        out[name] = {t: dict(stats(db, "track=? AND bar_ms>=?", (t, lo)), complete=t in first and first[t] <= lo)
                     for t in ("control", "adaptive", "meta")}
    return out


def ledgers(db, now):
    out = []
    for name, track, policy, risk, capital, peak, started in db.execute(
            "SELECT name, track, policy, risk, capital, peak, started_ms FROM ledgers ORDER BY track, policy, risk"):
        hist = [{"ts": d, "stake": s, "result": o, "capital_after": c} for d, s, o, c in db.execute(
            "SELECT d.exit_ms, s.proposed, d.outcome, s.capital_after FROM stakes s JOIN decisions d ON d.id=s.decision_id "
            "WHERE s.ledger=? AND s.applied=1 ORDER BY s.decision_id", (name,))]
        pending = db.execute("SELECT COUNT(*) FROM stakes WHERE ledger=? AND applied=0", (name,)).fetchone()[0]
        out.append({"name": name, "track": track, "policy": policy, "risk": risk, "capital": capital, "peak": peak,
                    "pending": pending, "roadmap": roadmap(hist, started, now)})
    return out


def summary(root):
    research = _json(RESEARCH)
    path = Path(root) / "predictive.sqlite3"
    if not path.is_file():
        return {"enabled": False, "research": research}
    now = int(time.time() * 1000)
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as db:
        meta = {k: json.loads(v) for k, v in db.execute("SELECT key, value FROM meta")}
        has_ledgers = db.execute("SELECT 1 FROM sqlite_master WHERE name='ledgers'").fetchone() is not None
        cols = ["id", "track", "decision_ms", "action", "model", "symbol", "horizon", "p_up", "p_flat", "ev", "state",
                "entry", "exit", "outcome", "result", "void_reason", "detail"]
        recent = [dict(zip(cols, r)) for r in db.execute(
            f"SELECT {', '.join(cols)} FROM decisions WHERE action != 'HOLD' ORDER BY id DESC LIMIT 30")] if has_ledgers else []
        for r in recent:
            d = json.loads(r.pop("detail"))
            r["explanation"], r["timings"] = d.get("explanation"), d.get("timings")
            r["stakes"] = [dict(zip(("ledger", "proposed", "capital_before", "applied", "delta"), s)) for s in db.execute(
                "SELECT ledger, proposed, capital_before, applied, delta FROM stakes WHERE decision_id=? ORDER BY ledger", (r["id"],))]
        history = [dict(zip(("bar_ms", "action", "p_up", "ev", "horizon", "symbol"), r)) for r in db.execute(
            "SELECT bar_ms, action, p_up, ev, horizon, symbol FROM decisions WHERE track='adaptive' ORDER BY bar_ms DESC LIMIT 240")][::-1] \
            if has_ledgers else []
        result = {"enabled": True, "research": research, "latest": meta.get("latest"),
                  "latest_tracks": meta.get("latest_tracks"), "service": meta.get("service"), "clock": meta.get("clock"),
                  "heartbeat_ms": meta.get("heartbeat_ms"), "last_error": meta.get("last_error"),
                  "shadow": stats(db, "track='control'") if has_ledgers else stats(db, "1"),
                  "adaptive": stats(db, "track='adaptive'") if has_ledgers else None,
                  "meta": stats(db, "track='meta'") if has_ledgers else None,
                  "recent": recent, "history": history,
                  "windows": windows(db, now) if has_ledgers else {},
                  "ledgers": ledgers(db, now) if has_ledgers else []}
    micro = Path(root) / "micro.sqlite3"
    if micro.is_file():
        with closing(sqlite3.connect(f"file:{micro}?mode=ro", uri=True, timeout=5)) as db:
            q = db.execute("SELECT value FROM meta WHERE key='quality'").fetchone()
            span = db.execute("SELECT COUNT(*), MIN(sec), MAX(sec) FROM seconds").fetchone()
        result["microstructure"] = {"quality": json.loads(q[0]) if q else None, "rows": span[0], "first_sec": span[1],
                                    "last_sec": span[2], "bytes": micro.stat().st_size}
    return result
