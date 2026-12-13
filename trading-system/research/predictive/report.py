"""Read-only view of the predictive research and its shadow service for the dashboard."""
import json
import math
import os
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from research.predictive.growth import roadmap

HERE = Path(__file__).parent
RESEARCH = HERE / "results.json"
GROWTH = HERE / "growth_summary.json"
STAGE40 = HERE / "stage40_summary.json"  # historical (development folds) and hypothetical (Monte Carlo) results
STAGE41 = HERE / "stage41_summary.json"  # stage 41 study: development, replication, execution, VOID, sensitivity
STAGE42 = HERE / "stage42_summary.json"  # stage 42 Event Contracts study (exploratory until the confirmation sample exists)
EC_STATUS = "stage42_ec_status.json"  # written into the data volume by the ec42 shadow agent every few seconds
STAGE43 = HERE / "stage43_summary.json"  # stage 43 study (exploratory until its own confirmation from 19.12)
EC43_STATUS = "stage43_status.json"  # written into the data volume by the ec43 shadow agent every second
STAGE44 = HERE / "stage44_summary.json"  # stage 44 study (exploratory until its own confirmation from 19.12)
EC44_STATUS = "stage44_status.json"  # written into the data volume by the ec44 position manager (hosted by the ec43 agent)
BREAK_EVEN = 1 / 1.85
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


def admission(db, track, since_ms, extra=""):
    """growth-v1 gate progress on shadow data only: decisive contracts, one-sided 95 % lower bound, net."""
    w, l, net = db.execute("SELECT SUM(outcome='WIN'), SUM(outcome='LOSS'), COALESCE(SUM(result),0) FROM decisions "
                           f"WHERE track=? AND bar_ms>=? {extra}", (track, since_ms)).fetchone()
    w, l = w or 0, l or 0
    n = w + l
    lower = (w / n - 1.645 * math.sqrt(w / n * (1 - w / n) / n)) if n else None
    return {"decisive": n, "required": 300, "wins": w, "accuracy": w / n if n else None, "lower_bound": lower,
            "break_even": BREAK_EVEN, "net_units": net,
            "met": bool(n >= 300 and lower is not None and lower > BREAK_EVEN and net > 0)}


def comparable(db):
    """RF control and E2 on the same closed bars."""
    rows = db.execute("""SELECT c.action, m.action, c.outcome, m.outcome, c.symbol=m.symbol FROM decisions c
        JOIN decisions m ON m.bar_ms=c.bar_ms AND m.track='meta' WHERE c.track='control'""").fetchall()
    both = [r for r in rows if r[0] != "HOLD" and r[1] != "HOLD"]
    return {"bars": len(rows), "rf_signals": sum(r[0] != "HOLD" for r in rows), "e2_signals": sum(r[1] != "HOLD" for r in rows),
            "both_signal": len(both), "same_symbol": sum(bool(r[4]) for r in both),
            "rf_wins": sum(r[2] == "WIN" for r in rows), "rf_losses": sum(r[2] == "LOSS" for r in rows),
            "e2_wins": sum(r[3] == "WIN" for r in rows), "e2_losses": sum(r[3] == "LOSS" for r in rows)}


def resources(root):
    """Load and memory of the Docker VM as the containers see it (shared kernel)."""
    out = {"cpus": os.cpu_count()}
    try:
        out["load"] = [float(x) for x in Path("/proc/loadavg").read_text().split()[:3]]
        mem = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        out["mem_total_mb"] = int(mem["MemTotal"].split()[0]) // 1024
        out["mem_available_mb"] = int(mem["MemAvailable"].split()[0]) // 1024
    except (OSError, KeyError, ValueError):
        pass
    disk = shutil.disk_usage(root)
    out["disk_free_gb"] = round(disk.free / 2 ** 30, 1)
    out["overloaded"] = bool(out.get("load") and out["load"][0] > .75 * (out["cpus"] or 12))
    return out


def lab_shadow(root):
    path = Path(root) / "fixed_time.sqlite3"
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as db:
        row = db.execute("SELECT value FROM metadata WHERE key='lab_shadow_accounts'").fetchone()
        moved = json.loads(row[0]) if row else []
        if moved and db.execute("SELECT 1 FROM sqlite_master WHERE name='lab_shadow_bets'").fetchone():
            stats_ = {a: (n, w, l, v) for a, n, w, l, v in db.execute(
                """SELECT account,count(*),sum(outcome=direction),sum(outcome IN ('UP','DOWN') AND outcome<>direction),
                   sum(outcome='VOID') FROM lab_shadow_bets GROUP BY account""")}
            for m in moved:
                n, w, l, v = stats_.get(m["id"], (0, 0, 0, 0))
                m.update(decisions=n, wins=w or 0, losses=l or 0, voids=v or 0)
        for m in moved:
            m["balance_now"] = db.execute("SELECT balance FROM lab_accounts WHERE id=?", (m["id"],)).fetchone()[0]
    return moved


def intelligence(root, db, now, meta):
    from research.predictive.protocol39 import NEW_DATA_FROM_MS
    voids = [dict(zip(("track", "symbol", "signals", "voids", "decisive"), r)) for r in db.execute(
        """SELECT track, symbol, COUNT(*), SUM(outcome='VOID'), SUM(outcome IN ('WIN','LOSS')) FROM decisions
           WHERE action!='HOLD' AND state='closed' GROUP BY track, symbol""")]
    holds = [dict(zip(("track", "decisions", "holds"), r)) for r in db.execute(
        "SELECT track, COUNT(*), SUM(action='HOLD') FROM decisions WHERE bar_ms>=? GROUP BY track", (now - 86_400_000,))]
    gate = {t: admission(db, t, NEW_DATA_FROM_MS) for t in ("control", "meta", "adaptive")}
    for name in ("H5_abnormal_volatility", "H6_liquidity_drop"):  # nominated filters: forward test on E2's own decisions
        gate[f"meta+{name[:2]}"] = admission(db, "meta", NEW_DATA_FROM_MS, f"AND json_extract(detail,'$.filters.{name}')=0")
    micro_state = None
    micro = Path(root) / "micro.sqlite3"
    if micro.is_file():
        from research.predictive.micro_models import readiness
        micro_state = readiness(micro, now // 1000)
    res = resources(root)
    tracks = meta.get("latest_tracks") or {}
    alerts = []
    for t, g in gate.items():
        if g["met"]:
            alerts.append(f"{t}: growth-v1 admission criteria met; Paper still needs the owner's confirmation")
    for t, v in tracks.items():
        if (v.get("quality") or {}).get("status") == "degraded":
            alerts.append(f"{t}: model degraded (rolling accuracy below break-even), track on HOLD")
    if res.get("overloaded"):
        alerts.append(f"computer overloaded: load {res['load'][0]:.1f} on {res['cpus']} CPUs")
    day = db.execute("SELECT COUNT(*), SUM(outcome='VOID') FROM decisions WHERE action!='HOLD' AND state='closed' "
                     "AND bar_ms>=?", (now - 86_400_000,)).fetchone()
    if day[0] and (day[1] or 0) / day[0] > .5:
        alerts.append(f"execution: {day[1]} of {day[0]} shadow contracts VOID in 24 h")
    return {"admission": gate, "comparable": comparable(db), "voids": voids, "holds_24h": holds,
            "micro_readiness": micro_state, "resources": res, "lab_shadow_accounts": lab_shadow(root),
            "execution": (tracks.get("control") or next(iter(tracks.values()), {})).get("execution"),
            "alerts": alerts}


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
                  "ledgers": ledgers(db, now) if has_ledgers else [],
                  "intelligence": intelligence(root, db, now, meta) if has_ledgers else None}
    micro = Path(root) / "micro.sqlite3"
    if micro.is_file():
        with closing(sqlite3.connect(f"file:{micro}?mode=ro", uri=True, timeout=5)) as db:
            q = db.execute("SELECT value FROM meta WHERE key='quality'").fetchone()
            span = db.execute("SELECT COUNT(*), MIN(sec), MAX(sec) FROM seconds").fetchone()
        result["microstructure"] = {"quality": json.loads(q[0]) if q else None, "rows": span[0], "first_sec": span[1],
                                    "last_sec": span[2], "bytes": micro.stat().st_size}
    return result
