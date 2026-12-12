"""Container health checks: python -m monitoring.healthcheck {api|worker|research|experimental|telegram}
Exit 0 = healthy. The worker is healthy only if its heartbeat in the DB is fresh."""
from __future__ import annotations

import asyncio
import sys
import time
import urllib.request


def api() -> bool:
    with urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=5) as r:
        return r.status == 200


def fixed_time() -> bool:
    import json
    from contextlib import closing
    from pathlib import Path
    from core.config import get_settings
    from research.fixed_time import open_db

    with closing(open_db(Path(get_settings().data_dir).resolve(), readonly=True)) as db:
        row = db.execute("SELECT value FROM metadata WHERE key='feed'").fetchone()
    status = json.loads(row[0]) if row else {}
    return status.get("state") == "connected" and 0 <= time.time() * 1000 - status["heartbeat_ms"] <= 60_000


def microstructure() -> bool:
    import json
    import sqlite3
    from contextlib import closing
    from pathlib import Path
    from core.config import get_settings

    path = Path(get_settings().data_dir).resolve() / "micro.sqlite3"
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as db:
        row = db.execute("SELECT value FROM meta WHERE key='quality'").fetchone()
    return bool(row) and 0 <= time.time() * 1000 - json.loads(row[0])["heartbeat_ms"] <= 120_000


def predictive() -> bool:
    import json
    import sqlite3
    from contextlib import closing
    from pathlib import Path
    from core.config import get_settings

    path = Path(get_settings().data_dir).resolve() / "predictive.sqlite3"
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as db:
        row = db.execute("SELECT value FROM meta WHERE key='heartbeat_ms'").fetchone()
    return bool(row) and 0 <= time.time() * 1000 - json.loads(row[0]) <= 180_000


async def worker(max_age_s: float = 90, key: str = "worker_status") -> bool:
    from core.config import get_settings
    from database.session import Database
    db = Database(get_settings().database_url)
    try:
        ws = await db.kv_get(key, {})
    finally:
        await db.close()
    return bool(ws) and 0 <= (time.time() * 1000 - ws.get("heartbeat_ms", 0)) / 1000 < max_age_s


async def research(max_age_s: float = 3 * 3600) -> bool:
    from datetime import datetime
    from core.config import get_settings
    from database.session import Database
    db = Database(get_settings().database_url)
    try:
        st = await db.kv_get("research_status", {}) or {}
        live = await db.kv_get("research_live_status", {}) or {}
    finally:
        await db.close()
    age = lambda hb: time.time() - datetime.fromisoformat(hb).timestamp() if hb else float("inf")
    # research loop beats at least hourly; the forward/challenge loop every ~15 s
    return age(st.get("heartbeat")) < max_age_s and age(live.get("heartbeat")) < 300


if __name__ == "__main__":
    try:
        target = sys.argv[1]
        checks = {"api": api, "fixed-time": fixed_time, "predictive": predictive, "microstructure": microstructure, "research": lambda: asyncio.run(research()),
                  "worker": lambda: asyncio.run(worker()),
                  "experimental": lambda: asyncio.run(worker(60, "experimental_status")),
                  "telegram": lambda: asyncio.run(worker(90, "telegram_status"))}
        ok = checks[target]()
    except Exception as e:
        print(e)
        ok = False
    sys.exit(0 if ok else 1)
