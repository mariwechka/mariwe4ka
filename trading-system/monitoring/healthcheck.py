"""Container health checks: python -m monitoring.healthcheck {api|worker}
Exit 0 = healthy. The worker is healthy only if its heartbeat in the DB is fresh."""
from __future__ import annotations

import asyncio
import sys
import time
import urllib.request


def api() -> bool:
    with urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=5) as r:
        return r.status == 200


async def worker(max_age_s: float = 90) -> bool:
    from core.config import get_settings
    from database.session import Database
    db = Database(get_settings().database_url)
    try:
        ws = await db.kv_get("worker_status", {})
    finally:
        await db.close()
    return bool(ws) and (time.time() * 1000 - ws.get("heartbeat_ms", 0)) / 1000 < max_age_s


if __name__ == "__main__":
    try:
        ok = api() if sys.argv[1] == "api" else asyncio.run(worker())
    except Exception as e:
        print(e)
        ok = False
    sys.exit(0 if ok else 1)
