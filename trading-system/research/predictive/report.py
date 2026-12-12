"""Read-only view of the predictive research and its shadow service for the dashboard."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

RESEARCH = Path(__file__).with_name("results.json")


def summary(root):
    research = json.loads(RESEARCH.read_text(encoding="utf-8")) if RESEARCH.is_file() else None
    path = Path(root) / "predictive.sqlite3"
    if not path.is_file():
        return {"enabled": False, "research": research}
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as db:
        meta = {k: json.loads(v) for k, v in db.execute("SELECT key, value FROM meta")}
        cols = ["id", "decision_ms", "action", "model", "symbol", "horizon", "p_up", "p_flat", "ev", "state",
                "entry", "exit", "outcome", "result", "void_reason", "detail"]
        recent = [dict(zip(cols, r)) for r in db.execute(
            f"SELECT {', '.join(cols)} FROM decisions WHERE action != 'HOLD' ORDER BY id DESC LIMIT 30")]
        for r in recent:
            r["explanation"] = json.loads(r.pop("detail")).get("explanation")
        totals = db.execute("SELECT COUNT(*), SUM(action='HOLD'), SUM(action!='HOLD'), SUM(outcome='WIN'), "
                            "SUM(outcome='LOSS'), SUM(outcome='FLAT'), SUM(outcome='VOID'), COALESCE(SUM(result), 0) "
                            "FROM decisions").fetchone()
    keys = ["decisions", "holds", "signals", "wins", "losses", "flats", "voids", "net_units"]
    stats = dict(zip(keys, [t or 0 for t in totals]))
    decisive = stats["wins"] + stats["losses"]
    stats["accuracy"] = stats["wins"] / decisive if decisive else None
    return {"enabled": True, "research": research, "latest": meta.get("latest"), "service": meta.get("service"),
            "heartbeat_ms": meta.get("heartbeat_ms"), "last_error": meta.get("last_error"),
            "shadow": stats, "recent": recent}
