"""Stage 42 infrastructure diagnostics that outlive the containers they describe.

Read-only Docker API (GET requests only) over the socket: events, health-check history, restart counts, exit codes,
CPU/RAM per container, autoheal log lines, disk use and Event Contracts feed delays. Daily JSONL files, gzip after a
day, deleted after 30 days. Never stores container environment, command lines or labels (they may hold secrets).

  python -m research.predictive.diag42 OUT_DIR WS_DB
"""
import gzip
import json
import os
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone

import httpx

KEEP_DAYS = 30
EVENT_ACTIONS = {"die", "kill", "oom", "restart", "start", "stop", "health_status: unhealthy", "health_status: healthy"}


def client():
    return httpx.Client(transport=httpx.HTTPTransport(uds="/var/run/docker.sock"), base_url="http://docker", timeout=30)


class Log:
    def __init__(self, out):
        self.out, self.lock = out, threading.Lock()
        os.makedirs(out, exist_ok=True)

    def write(self, kind, rec):
        day = datetime.now(timezone.utc).strftime("%Y%m%d")
        line = json.dumps({"ts": int(time.time() * 1000), "kind": kind, **rec}, default=str)
        with self.lock, open(os.path.join(self.out, f"diag-{day}.jsonl"), "a") as f:
            f.write(line + "\n")

    def rotate(self):
        today = datetime.now(timezone.utc).strftime("%Y%m%d")
        for name in os.listdir(self.out):
            path = os.path.join(self.out, name)
            if name.endswith(".jsonl") and today not in name:
                with open(path, "rb") as a, gzip.open(path + ".gz", "wb") as b:
                    shutil.copyfileobj(a, b)
                os.remove(path)
            elif name.endswith(".gz") and time.time() - os.path.getmtime(path) > KEEP_DAYS * 86400:
                os.remove(path)


def events(log):
    """Stream container events; reconnects forever."""
    while True:
        try:
            with client().stream("GET", "/events", params={"filters": json.dumps({"type": ["container"]})},
                                 timeout=None) as r:
                for line in r.iter_lines():
                    e = json.loads(line)
                    if e.get("Action") in EVENT_ACTIONS or e.get("Action", "").startswith("health_status"):
                        a = e.get("Actor", {}).get("Attributes", {})
                        log.write("event", {"container": a.get("name"), "action": e.get("Action"),
                                            "exit_code": a.get("exitCode"), "time_nano": e.get("timeNano")})
        except Exception as exc:  # docker restarted: keep trying
            log.write("error", {"where": "events", "error": repr(exc)[:200]})
            time.sleep(10)


def snapshot(c, log, ws_db, autoheal_since):
    images = c.get("/images/json").raise_for_status().json()
    by_id = {image["Id"]: image for image in images}
    by_tag = {tag: image["Id"] for image in images for tag in image.get("RepoTags") or []}
    for x in c.get("/containers/json").raise_for_status().json():
        name = x["Names"][0].lstrip("/")
        info = c.get(f"/containers/{x['Id']}/json").json()
        image_id = info.get("Image")
        image = by_id.get(image_id) or {}
        tag = info.get("Config", {}).get("Image") or ""
        last_part = tag.rsplit("/", 1)[-1]
        tagged_id = by_tag.get(tag if ":" in last_part else tag + ":latest")
        st = info.get("State", {})
        health = st.get("Health") or {}
        stats = c.get(f"/containers/{x['Id']}/stats", params={"stream": "false", "one-shot": "true"}).json()
        cpu = stats.get("cpu_stats", {})
        pre = stats.get("precpu_stats", {})
        dt = cpu.get("cpu_usage", {}).get("total_usage", 0) - pre.get("cpu_usage", {}).get("total_usage", 0)
        ds = cpu.get("system_cpu_usage", 0) - pre.get("system_cpu_usage", 0)
        mem = stats.get("memory_stats", {})
        log.write("container", {"container": name, "status": st.get("Status"), "health": health.get("Status"),
                                "failing_streak": health.get("FailingStreak"), "restart_count": info.get("RestartCount"),
                                "started_at": st.get("StartedAt"), "exit_code": st.get("ExitCode"), "oom": st.get("OOMKilled"),
                                "image": tag, "image_id": image_id, "image_created": image.get("Created"),
                                "git_revision": (image.get("Labels") or {}).get("org.opencontainers.image.revision"),
                                "image_mismatch": bool(tagged_id and tagged_id != image_id),
                                "cpu_pct": round(100 * dt / ds * cpu.get("online_cpus", 1), 2) if ds > 0 else None,
                                "mem_mb": round(mem.get("usage", 0) / 2 ** 20, 1),
                                "last_health": [{"start": h.get("Start"), "exit": h.get("ExitCode"),
                                                 "out": (h.get("Output") or "")[:160]} for h in health.get("Log", [])[-2:]]})
    du = shutil.disk_usage("/out")
    log.write("disk", {"total_gb": round(du.total / 2 ** 30, 1), "free_gb": round(du.free / 2 ** 30, 1),
                       "load": open("/proc/loadavg").read().split()[:3]})
    try:
        ws = sqlite3.connect(f"file:{ws_db}?mode=ro", uri=True, timeout=5)
        t = int(time.time() * 1000)
        lag = ws.execute("SELECT AVG(recv_ms-ts), MAX(recv_ms-ts), MAX(recv_ms) FROM index_ticks WHERE recv_ms>?",
                         (t - 60_000,)).fetchone()
        blag = ws.execute("SELECT AVG(recv_ms-ts), MAX(recv_ms) FROM books WHERE recv_ms>?", (t - 60_000,)).fetchone()
        log.write("feed", {"index_lag_ms_avg": lag[0], "index_lag_ms_max": lag[1],
                           "index_silence_ms": t - lag[2] if lag[2] else None,
                           "book_lag_ms_avg": blag[0], "book_silence_ms": t - blag[1] if blag[1] else None})
        ws.close()
    except sqlite3.Error as exc:
        log.write("error", {"where": "feed", "error": repr(exc)[:200]})
    for x in c.get("/containers/json", params={"filters": json.dumps({"name": ["autoheal"]})}).json():
        raw = c.get(f"/containers/{x['Id']}/logs", params={"stdout": 1, "stderr": 1, "since": autoheal_since}).content
        for line in raw.decode("utf-8", "replace").splitlines():
            line = "".join(ch for ch in line if ch.isprintable()).strip()
            if line:
                log.write("autoheal", {"line": line[-300:]})


def main(out, ws_db):
    log = Log(out)
    threading.Thread(target=events, args=(log,), daemon=True).start()
    if os.environ.get("HEALTH45_PANEL"):  # stage 45: System Health & Research Progress for the panel
        from research.predictive import health45
        threading.Thread(target=health45.loop, daemon=True, args=(
            out, os.environ.get("HEALTH45_DATA", "/data"), os.environ["HEALTH45_PANEL"], os.environ.get("HEALTH45_SRC", "/src"),
            lambda e: log.write("error", {"where": "health45", "error": e}))).start()
    c, since = client(), int(time.time()) - 3600
    while True:
        t = int(time.time())
        try:
            snapshot(c, log, ws_db, since)
            since = t
            log.rotate()
        except Exception as exc:
            log.write("error", {"where": "snapshot", "error": repr(exc)[:200]})
            c = client()
        time.sleep(max(5, 60 - (time.time() - t)))


if __name__ == "__main__":
    main(*sys.argv[1:3])
