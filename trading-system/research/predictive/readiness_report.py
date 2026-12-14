"""Small daily readiness snapshot. The registered runners decide when to evaluate."""
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

from research.predictive.protocol39 import NEW_DATA_FROM_MS

PANEL = Path("/app/data")
CANDIDATES = (
    ("RF_6min", "control", None),
    ("Adaptive", "adaptive", None),
    ("E2", "meta", None),
    ("E2+H5", "meta", "h5"),
    ("E2+H6", "meta", "h6"),
)


def read_status(name, now_ms, max_age_ms=300_000):
    try:
        data = json.loads((PANEL / name).read_text(encoding="utf-8"))
        if abs(now_ms - data["generated_ms"]) <= max_age_ms:
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def shadow_progress():
    db_file = PANEL / "predictive.sqlite3"
    with closing(sqlite3.connect(db_file.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        rows = db.execute("""SELECT track, model, outcome, result,
                                    json_extract(detail, '$.filters.H5_abnormal_volatility'),
                                    json_extract(detail, '$.filters.H6_liquidity_drop')
                             FROM decisions WHERE state='closed' AND bar_ms>=?""", (NEW_DATA_FROM_MS,)).fetchall()
        service = db.execute("SELECT value FROM meta WHERE key='service'").fetchone()
    active = (json.loads(service[0]).get("tracks") or {}) if service else {}
    by_track = defaultdict(list)
    for track, model, outcome, result, h5, h6 in rows:
        by_track[track].append((model, outcome, result, {"h5": h5, "h6": h6}))
    out = {}
    for name, track, filter_key in CANDIDATES:
        groups = {}
        version = (active.get(track) or {}).get("model")
        if version:
            groups[version] = empty_counts()
        for model, outcome, result, flags in by_track[track]:
            if filter_key is not None and flags[filter_key] != 0:
                continue
            counts = groups.setdefault(model or "unidentified", empty_counts())
            if outcome in ("WIN", "LOSS"):
                counts["decisive"] += 1
                counts["wins"] += outcome == "WIN"
            counts["void"] += outcome == "VOID"
            counts["net_units"] += result or 0
        for counts in groups.values():
            counts["net_units"] = round(counts["net_units"], 6)
        out[name] = {"active_model": version, "versions": groups}
    return out


def empty_counts():
    return {"decisive": 0, "wins": 0, "void": 0, "net_units": 0.0}


def snapshot(now_ms):
    health = read_status("health45_status.json", now_ms)
    ec43 = read_status("stage43_status.json", now_ms)
    ec44 = read_status("stage44_status.json", now_ms)
    return {
        "observed_ms": now_ms,
        "shadow_from_ms": NEW_DATA_FROM_MS,
        "shadow": shadow_progress(),
        "registered": health.get("research"),
        "accumulated_books": (health.get("data_quality") or {}).get("accumulated_micro"),
        "ec43_progress": ec43.get("confirmation_progress"),
        "ec44_progress": ec44.get("confirmation_progress"),
    }


if __name__ == "__main__":
    print(json.dumps(snapshot(int(time.time() * 1000)), allow_nan=False))
