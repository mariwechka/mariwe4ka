"""Read-only data quality and research checks used by the existing diagnostics agent."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

MICRO_WINDOWS = {"15m": 900, "1h": 3600, "6h": 21600, "24h": 86400}
SYMBOLS = ("BTC-USDT", "ETH-USDT", "SOL-USDT")
MINUTE = 60_000
RESEARCH = {
    "ats-research-ec41": ("stage41-events.sqlite3", "SELECT MAX(recv_ms) FROM books", None, 900),
    "ats-research-ec42ws": ("stage42-ws.sqlite3", "SELECT alive_ms FROM sessions ORDER BY connect_ms DESC LIMIT 1", None, 180),
    "ats-research-ec42agent": ("stage42-shadow.sqlite3", "SELECT 1 FROM decisions LIMIT 1", "stage42_ec_status.json", 360),
    "ats-research-ec43agent": ("stage43-shadow.sqlite3", "SELECT 1 FROM checks LIMIT 1", "stage43_status.json", 360),
    "ats-diag42": (None, None, "health45_status.json", 360),
}


def connect(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)


def micro_coverage(path, now_ms):
    """Measure complete seconds, with a 15 s allowance for the collector's flush."""
    end = now_ms // 1000 - 15
    params = [end - window for window in MICRO_WINDOWS.values() for _ in range(3)]
    columns = ", ".join(
        "COUNT(*) FILTER (WHERE sec>=?), COUNT(bid) FILTER (WHERE sec>=?), "
        "COUNT(*) FILTER (WHERE sec>=? AND book_lag_ms>5000)" for _ in MICRO_WINDOWS)
    with closing(connect(path)) as db:
        query = f"SELECT {columns} FROM seconds WHERE symbol=? AND sec>=? AND sec<?"
        counts = {symbol: db.execute(query, (*params, symbol, end - max(MICRO_WINDOWS.values()), end)).fetchone()
                  for symbol in SYMBOLS}
        quality = db.execute("SELECT value FROM meta WHERE key='quality'").fetchone()
    result = {}
    for symbol in SYMBOLS:
        values = counts[symbol]
        result[symbol] = {}
        for i, (name, expected) in enumerate(MICRO_WINDOWS.items()):
            recorded, books, stale = values[3*i:3*i+3]
            result[symbol][name] = {"expected": expected, "recorded": recorded, "books": books, "stale_books": stale,
                                    "coverage": round(recorded / expected, 4), "book_coverage": round(books / expected, 4)}
    return {"window_end_s": end, "symbols": result, "stream": json.loads(quality[0]) if quality else {}}


def accumulated_micro_coverage(path, now_ms):
    with closing(connect(path)) as db:
        rows = {symbol: db.execute("""SELECT MIN(sec), MAX(sec), COUNT(*), COUNT(bid)
                                     FROM seconds WHERE symbol=?""", (symbol,)).fetchone() for symbol in SYMBOLS}
    result = {}
    for symbol, (first, last, recorded, books) in rows.items():
        span = last - first + 1 if first is not None else 0
        result[symbol] = {"expected": span, "recorded": recorded, "books": books,
                          "coverage": round(recorded / span, 4) if span else None,
                          "book_coverage": round(books / span, 4) if span else None}
    return {"observed_ms": now_ms, "symbols": result}


def predictive_gaps(path, now_ms):
    end = (now_ms - 20_000) // MINUTE * MINUTE
    with closing(connect(path)) as db:
        meta = {key: json.loads(value) for key, value in db.execute(
            """SELECT key,value FROM meta WHERE key IN ('service','last_error','clock','heartbeat_ms')""")}
        service = meta.get("service") or {}
        last_before_start = (service.get("started_ms") or end) // MINUTE * MINUTE
        start = max(end - 60 * MINUTE, last_before_start)
        counts = dict(db.execute("SELECT track, COUNT(DISTINCT bar_ms) FROM decisions "
                                 "WHERE bar_ms>? AND bar_ms<=? GROUP BY track", (start, end)))
    expected = max(0, (end - start) // MINUTE)
    return {"tracks": {track: {"expected": expected, "recorded": counts.get(track, 0),
                               "missing": max(0, expected - counts.get(track, 0))}
                       for track in service.get("tracks", {})},
            "clock": meta.get("clock"), "last_error": meta.get("last_error"), "heartbeat_ms": meta.get("heartbeat_ms")}


def research_check(name, data, panel, now_ms):
    db_file, query, status_file, limit_s = RESEARCH[name]
    base = {"db_ok": None, "last_ok_age_s": None}
    try:
        if db_file:
            with closing(connect(Path(data) / db_file)) as db:
                row = db.execute(query).fetchone()
                base["db_ok"] = True
        if name == "ats-research-ec41" and (not row or not row[0] or now_ms - row[0] > limit_s * 1000):
            with closing(connect(Path(data) / db_file)) as db:
                active = db.execute("SELECT 1 FROM markets WHERE list_ms<=? AND exp_ms>? LIMIT 1",
                                    (now_ms, now_ms)).fetchone()
            if active is None:
                return base | {"state": "ok", "reason": "no listed active market"}
        if status_file:
            status_path = Path(panel) / status_file
            with status_path.open(encoding="utf-8") as stream:
                status = json.load(stream)
            if not isinstance(status, dict) or not status:
                raise ValueError("empty status")
            stamp = status.get("generated_ms") or status_path.stat().st_mtime * 1000
            recent_errors = [e for e in status.get("errors", []) if now_ms - e.get("ms", 0) <= 360_000]
            if len(recent_errors) >= 3:
                return base | {"state": "degraded", "reason": f"{len(recent_errors)} recent processing errors"}
            if name == "ats-research-ec43agent":
                pm = Path(panel) / "stage44_status.json"
                stamp = min(stamp, pm.stat().st_mtime * 1000)
        else:
            stamp = row[0] if row else None
        age = (now_ms - stamp) / 1000 if stamp else None
        base["last_ok_age_s"] = round(age, 1) if age is not None else None
        if age is None or not -10 <= age <= limit_s:
            return base | {"state": "degraded", "reason": "last successful operation is stale or missing"}
        return base | {"state": "ok"}
    except (OSError, sqlite3.Error, ValueError) as exc:
        return base | {"state": "degraded", "reason": f"{type(exc).__name__}: {exc}"[:160]}


if __name__ == "__main__":
    import sys
    import time

    result = research_check(sys.argv[1], "/data", "/app/data", int(time.time() * 1000))
    print(json.dumps(result))
    raise SystemExit(0 if result["state"] == "ok" else 1)
