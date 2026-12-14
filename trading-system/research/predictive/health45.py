"""Stage 45 System Health & Research Progress, computed inside the diag42 container (no extra container).

Every minute: one sample (VM load, IO/memory pressure, Windows disk busy/queue/latency and free space from the
watchdog's host-metrics.json, container CPU/RAM/health from diag42's own records, market-data silence, backup ages,
research-job state) -> history JSONL and health45_status.json (panel). Every hour: health45_reports.json for 1 h, 24 h,
3 d, 7 d, 14 d and 30 d. A window is marked incomplete when samples cover less than 95 % of it, and the windows with
virtual results say so: virtual shadow figures, never profit.

Read-only towards every trading and research store (SQLite mode=ro). Alerts are descriptive; the only automatic
action belongs to research-job.ps1 (it defers or pauses research), never to trading or collectors.
"""
import json
import os
import sqlite3
import time
from datetime import datetime, timezone

from research.predictive import health46

DAY = 86_400_000
WINDOWS = {"1h": 3_600_000, "24h": DAY, "3d": 3 * DAY, "7d": 7 * DAY, "14d": 14 * DAY, "30d": 30 * DAY}
# Documented thresholds (OPERATIONS_RUNBOOK, stage 45). Measured on 13.12.2026: D: busy 84-94 % and VM IO pressure
# full avg300 ~37 % before the lab-backup fix.
TH = {"free_d_warn_gb": 100, "free_d_crit_gb": 50, "lab_backup_max_age_h": 2.5, "pg_backup_max_age_h": 30,
      "feed_silence_s": 120, "io_full_avg300_pct": 40, "disk_busy_pct": 90, "load": 8}
CHECKPOINTS = [
    ("2026-12-16T01:00:00Z", "ec43 frozen models (RV1/MS1/MS2); ec42 confirmation sample starts 16.12"),
    ("2026-12-18T00:00:00Z", "ec42 confirmation, approx. (needs >= 1500 5MIN and >= 600 15MIN contracts)"),
    ("2026-12-19T00:00:00Z", "ec43 and ec44 confirmation windows open"),
    ("2026-12-26T00:00:00Z", "E3/E4 earliest readiness (14 days of order-book data; the data decides, not the date)"),
    ("2027-01-19T00:00:00Z", "ec43/ec44 deadline: INSUFFICIENT if the sample is short"),
]


def now_ms():
    return int(time.time() * 1000)


def read_json(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def tail_jsonl(path, max_bytes=400_000):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - max_bytes))
            lines = f.read().splitlines()[1:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def ro(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)


def psi(kind):
    try:
        line = open(f"/proc/pressure/{kind}").read().splitlines()[-1]  # the "full" line
        return {k: float(v) for k, v in (x.split("=") for x in line.split()[1:4])}
    except (OSError, ValueError, IndexError):
        return None


def age_h(ms, t):
    return round((t - ms) / 3_600_000, 2) if ms else None


def backups(src, panel, t):
    root = os.path.join(src, "deployment", "backups")
    out = {"same_disk_warning": "copies live on the same D: HDD as the data: no protection against that disk failing"}
    try:
        pg = sorted(f for f in os.listdir(root) if f.startswith("ats-") and f.endswith(".sql.gz"))
        if pg:
            p = os.path.join(root, pg[-1])
            out["postgres"] = {"file": pg[-1], "bytes": os.path.getsize(p), "age_h": age_h(os.path.getmtime(p) * 1000, t),
                               "count": len(pg)}
        sq = sorted(name for name in os.listdir(os.path.join(root, "sqlite"))
                    if name.startswith("predictive-") and name.endswith(".sqlite3"))
        if sq:
            p = os.path.join(root, "sqlite", sq[-1])
            out["predictive_sqlite"] = {"file": sq[-1], "age_h": age_h(os.path.getmtime(p) * 1000, t), "count": len(sq)}
    except OSError as exc:
        out["error"] = repr(exc)[:120]
    try:
        with ro(os.path.join(panel, "fixed_time.sqlite3")) as db:
            row = db.execute("SELECT value FROM metadata WHERE key='lab_backup'").fetchone()
        lab = json.loads(row[0]) if row else {}
        out["lab_sqlite"] = {"bytes": lab.get("bytes"), "integrity": lab.get("integrity"), "age_h": age_h(lab.get("at_ms"), t)}
    except (sqlite3.Error, ValueError) as exc:
        out["lab_sqlite"] = {"error": repr(exc)[:120]}
    return out


def freshness(data, panel, t):
    """Seconds since the newest row of each collector store (the collectors' own write time)."""
    checks = {"ec41_events_books": (os.path.join(data, "stage41-events.sqlite3"), "SELECT MAX(recv_ms) FROM books"),
              "ec42_ws_books": (os.path.join(data, "stage42-ws.sqlite3"), "SELECT MAX(recv_ms) FROM books"),
              "ec42_index_ticks": (os.path.join(data, "stage42-ws.sqlite3"), "SELECT MAX(recv_ms) FROM index_ticks"),
              **{f"e34_micro_{s}": (os.path.join(panel, "micro.sqlite3"),
                                    f"SELECT MAX(sec)*1000 FROM seconds WHERE symbol='{s}' AND bid IS NOT NULL") for s in health46.SYMBOLS}}
    out = {}
    for name, (path, q) in checks.items():
        try:
            with ro(path) as db:
                v = db.execute(q).fetchone()[0]
            out[name] = round((t - v) / 1000, 1) if v else None
        except sqlite3.Error as exc:
            out[name] = f"error: {exc!r}"[:80]
    return out


def containers(diag_records):
    latest = {}
    for r in diag_records:
        if r.get("kind") == "container":
            latest[r["container"]] = r
        elif r.get("kind") == "event" and r.get("action") in ("die", "stop"):
            latest.pop(r.get("container"), None)
    return {k: {"status": v.get("status"), "health": v.get("health"), "restarts": v.get("restart_count"),
                "cpu_pct": v.get("cpu_pct"), "mem_mb": v.get("mem_mb"), "started_at": v.get("started_at"),
                "image": v.get("image"), "image_id": v.get("image_id"), "image_created": v.get("image_created"),
                "git_revision": v.get("git_revision"), "image_mismatch": v.get("image_mismatch")}
            for k, v in sorted(latest.items()) if k.startswith("ats-") and not k.endswith("-oldD")}


def incidents(diag_records, since):
    keep = []
    for r in diag_records:
        if r.get("ts", 0) < since:
            continue
        if r.get("kind") == "event" and r.get("action") in ("die", "oom", "kill", "restart", "health_status: unhealthy"):
            keep.append({"ts": r["ts"], "what": f"{r.get('container')}: {r.get('action')}", "exit_code": r.get("exit_code")})
        elif r.get("kind") == "autoheal" and "unhealthy" in r.get("line", ""):
            keep.append({"ts": r["ts"], "what": "autoheal: " + r["line"][-140:]})
        elif r.get("kind") == "error":
            keep.append({"ts": r["ts"], "what": f"diag error in {r.get('where')}: {r.get('error', '')[:100]}"})
    return keep[-30:]


def forecast(history, free_now, t):
    """Linear D: free-space trend over the last 3 days (needs >= 6 h of samples); GB left after each horizon."""
    pts = [(h["ts"], h["free_d_gb"]) for h in history if h.get("free_d_gb") is not None and h["ts"] >= t - 3 * DAY]
    if free_now is None or len(pts) < 2 or pts[-1][0] - pts[0][0] < 6 * 3_600_000:
        return {"status": "collecting", "note": "needs >= 6 h of free-space samples", "free_now_gb": free_now}
    n = len(pts)
    mx = sum(p[0] for p in pts) / n
    my = sum(p[1] for p in pts) / n
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    slope_day = (sum((p[0] - mx) * (p[1] - my) for p in pts) / sxx) * DAY if sxx else 0.0
    growth = max(0.0, -slope_day)  # GB/day consumed; a shrinking footprint is not extrapolated as "more free"
    horizons = {k: round(free_now - growth * d, 1) for k, d in (("24h", 1), ("3d", 3), ("7d", 7), ("14d", 14), ("30d", 30))}
    days_to_crit = round((free_now - TH["free_d_crit_gb"]) / growth, 1) if growth > 0 else None
    return {"status": "ok", "growth_gb_per_day": round(growth, 3), "free_now_gb": free_now, "free_after_gb": horizons,
            "days_until_critical": days_to_crit, "samples": n}


def research(panel):
    s42, s43, s44 = (read_json(os.path.join(panel, f)) or {} for f in
                     ("stage42_ec_status.json", "stage43_status.json", "stage44_status.json"))
    e34 = s43.get("e34") or {}
    return {"ec42": {"validation": s42.get("validation"), "counts": s42.get("counts"),
                     "progress": {k: v for k, v in (s42.get("progress") or {}).items() if k in ("5MIN", "15MIN", "ready")}},
            "ec43": {"validation": s43.get("validation"), "counts": s43.get("counts")},
            "ec44": {"validation": s44.get("validation"), "counts": s44.get("counts")},
            "e34": {"ready": e34.get("ready"), "train_allowed": e34.get("train_allowed"), "days_left": e34.get("days_left"),
                    "required_days": e34.get("required_days"), "leakage_probe_ok": e34.get("leakage_probe_ok"),
                    "symbols": {k: {x: v.get(x) for x in ("days", "coverage", "stale_share", "days_with_long_gaps", "fresh")}
                                for k, v in (e34.get("symbols") or {}).items()}}}


def alerts(st):
    a = []
    free = st["host"].get("free_d_gb")
    if free is not None and free < TH["free_d_crit_gb"]:
        a.append(("critical", f"D: free {free} GB < {TH['free_d_crit_gb']} GB: research jobs are deferred"))
    elif free is not None and free < TH["free_d_warn_gb"]:
        a.append(("warning", f"D: free {free} GB < {TH['free_d_warn_gb']} GB"))
    fc = st.get("disk_forecast", {})
    if fc.get("days_until_critical") is not None and fc["days_until_critical"] < 30:
        a.append(("warning", f"D: reaches {TH['free_d_crit_gb']} GB in {fc['days_until_critical']} days at the current rate"))
    b = st["backups"]
    lab = b.get("lab_sqlite", {})
    if lab.get("error") or lab.get("integrity") not in (None, "ok"):
        a.append(("critical", f"lab backup: {lab.get('error') or lab.get('integrity')}"))
    elif lab.get("age_h") is None:
        a.append(("warning", "lab backup has no successful timestamp"))
    elif lab["age_h"] > TH["lab_backup_max_age_h"]:
        a.append(("warning", f"lab backup is {lab['age_h']} h old (> {TH['lab_backup_max_age_h']} h)"))
    pg = b.get("postgres", {})
    if pg.get("age_h") is None:
        a.append(("warning", "PostgreSQL dump has no successful timestamp"))
    elif pg["age_h"] > TH["pg_backup_max_age_h"]:
        a.append(("warning", f"PostgreSQL dump is {pg['age_h']} h old (> {TH['pg_backup_max_age_h']} h)"))
    for k, v in st["freshness"].items():
        if isinstance(v, str) or v is None or v > TH["feed_silence_s"]:
            a.append(("warning", f"{k}: no new data for {v} s"))
    for k, v in st["containers"].items():
        if v.get("status") != "running" or v.get("health") not in (None, "healthy"):
            a.append(("warning", f"container {k}: {v.get('status')} / {v.get('health')}"))
    io = st["vm"].get("io_full") or {}
    if io.get("avg300", 0) > TH["io_full_avg300_pct"]:
        a.append(("warning", f"VM IO pressure: all tasks stalled {io['avg300']} % of the last 5 min"))
    for d in st["host"].get("disks") or []:
        if d.get("name", "").endswith("D:") and (d.get("busy_pct") or 0) > TH["disk_busy_pct"]:
            a.append(("info", f"D: busy {d['busy_pct']} % (queue {d.get('queue')})"))
    if (st["host"].get("age_s") or 0) > 900:
        a.append(("warning", "host metrics older than 15 min: the watchdog task may not be running"))
    for name, values in (st.get("data_quality", {}).get("micro", {}).get("symbols") or {}).items():
        latest = values["15m"]
        if latest["book_coverage"] < .95:
            a.append(("warning", f"E3/E4 {name}: 15 min book coverage {latest['book_coverage']:.1%} (<95%)"))
    for name, values in (st.get("data_quality", {}).get("predictive", {}).get("tracks") or {}).items():
        if values["missing"] >= 2:
            a.append(("warning", f"Predictive {name}: {values['missing']} missing decisions of {values['expected']}"))
    for name, v in st.get("data_quality", {}).get("research_checks", {}).items():
        if v.get("state") != "ok":
            a.append(("warning", f"{name}: {v.get('reason')}"))
    for name, v in st["containers"].items():
        if v.get("image_mismatch"):
            a.append(("warning", f"{name}: running image differs from the current tag {v['image']}"))
    for source in ("predictive", "micro"):
        data = st.get("data_quality", {}).get(source, {})
        clock = data.get("clock") or data.get("stream", {}).get("clock") or {}
        if data.get("error"):
            a.append(("warning", f"{source} data quality unavailable: {data['error']}"))
        if abs(clock.get("offset_ms") or 0) > 1000:
            a.append(("warning", f"{source}: OKX clock offset {clock['offset_ms']} ms"))
        if clock.get("checked_ms") and st["generated_ms"] - clock["checked_ms"] > 1_200_000:
            a.append(("warning", f"{source}: OKX clock calibration older than 20 min"))
    stream = st.get("data_quality", {}).get("micro", {}).get("stream") or {}
    if stream.get("paused"):
        a.append(("critical", f"E3/E4 collector: {stream['paused']}"))
    if stream.get("last_write_error_ms") and st["generated_ms"] - stream["last_write_error_ms"] <= 900_000:
        a.append(("warning", "E3/E4 collector encountered a SQLite write error in the last 15 min"))
    problems = ((st.get("watchdog") or {}).get("problems") or "").split(",")
    if "backup_last_attempt_failed" in problems:
        a.append(("critical", "Watchdog detected a failed PostgreSQL backup"))
    if any(code in problems for code in ("windows_time_source", "windows_time_unsynchronized", "windows_okx_time_offset")):
        a.append(("warning", "Watchdog detected a Windows time synchronization issue"))
    if (b.get("predictive_sqlite", {}).get("age_h") or 0) > 30 or not b.get("predictive_sqlite"):
        a.append(("warning", "Predictive SQLite backup missing or older than 30 h"))
    return [{"level": lv, "text": tx} for lv, tx in a]


def status(out, data, panel, src, t):
    wd = os.path.join(src, "deployment", "backups", "watchdog")
    host = read_json(os.path.join(wd, "host-metrics.json")) or {}
    try:
        host_age = (t - datetime.fromisoformat(host["utc"].replace("Z", "+00:00")).timestamp() * 1000) / 1000
    except (KeyError, ValueError):
        host_age = None
    vol = {v.get("drive"): v for v in host.get("volumes") or []}
    try:
        s = os.statvfs(src)  # the repository is a bind mount of D:
        free_d = round(s.f_bavail * s.f_frsize / 2 ** 30, 1)
    except OSError:
        free_d = (vol.get("D") or {}).get("free_gb")
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    recs = tail_jsonl(os.path.join(out, f"diag-{day}.jsonl"))
    cont = containers(recs)
    mem = dict(line.split(":")[0:2] for line in open("/proc/meminfo").read().splitlines()[:5])
    st = {"generated_ms": t, "thresholds": TH,
          "vm": {"load": [float(x) for x in open("/proc/loadavg").read().split()[:3]], "io_full": psi("io"),
                 "memory_full": psi("memory"),
                 "mem_total_mb": int(mem["MemTotal"].split()[0]) // 1024, "mem_available_mb": int(mem["MemAvailable"].split()[0]) // 1024},
          "host": {"age_s": round(host_age) if host_age is not None else None, "boot_utc": host.get("boot_utc"),
                   "ram_total_gb": host.get("ram_total_gb"), "ram_free_gb": host.get("ram_free_gb"),
                   "disks": host.get("disks"), "free_d_gb": free_d, "free_c_gb": (vol.get("C") or {}).get("free_gb")},
          "containers": cont,
          "totals": {"cpu_pct": round(sum(v.get("cpu_pct") or 0 for v in cont.values()), 1),
                     "mem_mb": round(sum(v.get("mem_mb") or 0 for v in cont.values()))},
          "freshness": freshness(data, panel, t), "backups": backups(src, panel, t),
          "watchdog": read_json(os.path.join(wd, "ats-stage20.json")),
          "research_job": read_json(os.path.join(wd, "research-job.json")),
          "autorun": read_json(os.path.join(wd, "research-autorun.json")),
          "incidents_24h": incidents(recs, t - DAY), "research": research(panel),
          "checkpoints": [{"at": a, "what": w, "days_left": round((datetime.fromisoformat(a.replace("Z", "+00:00")).timestamp() * 1000 - t) / DAY, 1)}
                          for a, w in CHECKPOINTS]}
    quality = {"research_checks": {name: health46.research_check(name, data, panel, t)
                                  for name in health46.RESEARCH}}
    for label, fn, filename in (("predictive", health46.predictive_gaps, "predictive.sqlite3"),
                                ("micro", health46.micro_coverage, "micro.sqlite3")):
        try:
            quality[label] = fn(os.path.join(panel, filename), t)
        except (sqlite3.Error, OSError, ValueError) as exc:
            quality[label] = {"error": type(exc).__name__}
    previous = read_json(os.path.join(panel, "health45_status.json")) or {}
    accumulated = (previous.get("data_quality") or {}).get("accumulated_micro") or {}
    if not accumulated or t - accumulated["observed_ms"] >= 3_600_000:
        try:
            accumulated = health46.accumulated_micro_coverage(os.path.join(panel, "micro.sqlite3"), t)
        except (sqlite3.Error, OSError, ValueError):
            pass  # preserve the last measurement; retry in the next sample
    quality["accumulated_micro"] = accumulated or None
    st["data_quality"] = quality
    st["windows_diagnostics"] = read_json(os.path.join(wd, "windows-diagnostics.json"))
    st["experiment46_1"] = read_json(os.path.join(panel, "experiment46_1_status.json"))
    return st


def sample_of(st):
    d = next((x for x in st["host"].get("disks") or [] if x.get("name", "").endswith("D:")), {})
    fresh = st["freshness"]
    return {"ts": st["generated_ms"], "load1": st["vm"]["load"][0], "io_full10": (st["vm"]["io_full"] or {}).get("avg10"),
            "cpu_pct": st["totals"]["cpu_pct"], "mem_mb": st["totals"]["mem_mb"], "free_d_gb": st["host"]["free_d_gb"],
            "d_busy": d.get("busy_pct"), "d_queue": d.get("queue"), "d_read_ms": d.get("read_ms"), "d_write_ms": d.get("write_ms"),
            "ws_silence_s": fresh.get("ec42_ws_books") if not isinstance(fresh.get("ec42_ws_books"), str) else None,
            "unhealthy": sum(1 for v in st["containers"].values() if v.get("health") not in (None, "healthy")),
            "alerts": len(st["alerts"])}


def history(panel, t, keep_days=31):
    path = os.path.join(panel, "health45-history.jsonl")  # not in diag42 /out: diag42 gzips every other file there
    rows = tail_jsonl(path, max_bytes=40_000_000)
    return path, [r for r in rows if r.get("ts", 0) >= t - keep_days * DAY]


def lab_window(panel, a, b):
    """Fixed-time laboratory (26 virtual accounts) over [a, b): virtual results only."""
    try:
        with ro(os.path.join(panel, "fixed_time.sqlite3")) as db:
            rows = db.execute("""SELECT pnl, outcome, state, void_reason FROM lab_bets
                                 WHERE decision_ms>=? AND decision_ms<? ORDER BY coalesce(exit_ms, decision_ms)""", (a, b)).fetchall()
    except sqlite3.Error as exc:
        return {"error": repr(exc)[:120]}
    closed = [r for r in rows if r[2] == "closed"]
    pnl = [r[0] or 0 for r in closed]
    wins, losses = sum(p > 0 for p in pnl), sum(p < 0 for p in pnl)
    gw, gl = sum(p for p in pnl if p > 0), -sum(p for p in pnl if p < 0)
    peak = dd = cum = 0
    for p in pnl:
        cum += p
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    reasons = {}
    for r in rows:
        if r[1] == "VOID" or r[2] == "skipped":
            k = r[3] or r[1] or "skipped"
            reasons[k] = reasons.get(k, 0) + 1
    return {"decisions": len(rows), "decisive": wins + losses, "wins": wins, "losses": losses,
            "accuracy": round(wins / (wins + losses), 4) if wins + losses else None,
            "void": sum(r[1] == "VOID" for r in rows), "skipped": sum(r[2] == "skipped" for r in rows),
            "net_virtual_usdt": round(sum(pnl) / 1e6, 3), "max_drawdown_virtual_usdt": round(dd / 1e6, 3),
            "profit_factor": round(gw / gl, 3) if gl else None, "refusal_reasons": dict(sorted(reasons.items(), key=lambda x: -x[1])[:8])}


def shadow_window(panel, a, b):
    """Predictive shadow tracks (RF control, adaptive, E2 meta): decisions, HOLD, unique bars, outcomes."""
    try:
        with ro(os.path.join(panel, "predictive.sqlite3")) as db:
            rows = db.execute("""SELECT track, count(*), sum(action='HOLD'), count(DISTINCT bar_ms), sum(outcome='WIN'),
                                 sum(outcome='LOSS'), sum(outcome='VOID') FROM decisions
                                 WHERE decision_ms>=? AND decision_ms<? GROUP BY track""", (a, b)).fetchall()
    except sqlite3.Error as exc:
        return {"error": repr(exc)[:120]}
    return {r[0]: {"decisions": r[1], "hold": r[2], "unique_bars": r[3], "wins": r[4], "losses": r[5], "void": r[6],
                   "accuracy": round(r[4] / (r[4] + r[5]), 4) if (r[4] or 0) + (r[5] or 0) else None} for r in rows}


def reports(rows, st, panel, t):
    out = {"generated_ms": t, "label": "virtual shadow results; not real profit", "windows": {}}
    for name, span in WINDOWS.items():
        a = t - span
        w = [r for r in rows if r["ts"] >= a]
        covered = min(1.0, len(w) * 60_000 / span)

        def stat(k, fn):
            v = [r[k] for r in w if r.get(k) is not None]
            return round(fn(v), 2) if v else None
        out["windows"][name] = {
            "from_ms": a, "to_ms": t, "coverage": round(covered, 3),
            "complete": covered >= .95, "note": None if covered >= .95 else "incomplete: monitoring history is shorter than the window",
            "infra": {"load1_avg": stat("load1", lambda v: sum(v) / len(v)), "load1_max": stat("load1", max),
                      "io_full10_avg": stat("io_full10", lambda v: sum(v) / len(v)),
                      "cpu_pct_avg": stat("cpu_pct", lambda v: sum(v) / len(v)), "mem_mb_avg": stat("mem_mb", lambda v: sum(v) / len(v)),
                      "d_busy_avg": stat("d_busy", lambda v: sum(v) / len(v)), "d_queue_avg": stat("d_queue", lambda v: sum(v) / len(v)),
                      "d_read_ms_avg": stat("d_read_ms", lambda v: sum(v) / len(v)), "d_write_ms_avg": stat("d_write_ms", lambda v: sum(v) / len(v)),
                      "ws_silence_s_max": stat("ws_silence_s", max), "minutes_with_unhealthy": sum(1 for r in w if r.get("unhealthy")),
                      "free_d_gb_last": w[-1].get("free_d_gb") if w else None},
            "lab": lab_window(panel, a, t), "shadow_tracks": shadow_window(panel, a, t)}
    out["research_progress"] = st["research"]
    out["backups"] = st["backups"]
    return out


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, default=str)
    os.replace(tmp, path)


def loop(out, data, panel, src, log_error=print):
    last_report = 0
    while True:
        t = now_ms()
        try:
            st = status(out, data, panel, src, t)
            path, rows = history(panel, t)
            st["disk_forecast"] = forecast(rows, st["host"]["free_d_gb"], t)
            st["alerts"] = alerts(st)
            write_json(os.path.join(panel, "health45_status.json"), st)
            with open(path, "a") as f:
                f.write(json.dumps(sample_of(st)) + "\n")
            if t - last_report >= 3_600_000:
                rows.append(sample_of(st))
                write_json(os.path.join(panel, "health45_reports.json"), reports(rows, st, panel, t))
                last_report = t
                if os.path.getsize(path) > 30_000_000:  # bounded: keep 31 days, gzip the rest away is not needed at ~150 B/row
                    with open(path + ".tmp", "w") as f:
                        f.writelines(json.dumps(r) + "\n" for r in rows)
                    os.replace(path + ".tmp", path)
        except Exception as exc:  # monitoring never stops diag42
            log_error(repr(exc)[:300])
        time.sleep(max(5, 60 - (now_ms() - t) / 1000))


def _selfcheck():
    t = 30 * DAY
    hist = [{"ts": t - DAY + i * 3_600_000, "free_d_gb": 600 - i * .1} for i in range(24)]
    f = forecast(hist, 597.6, t)
    assert f["status"] == "ok" and abs(f["growth_gb_per_day"] - 2.4) < .01 and f["free_after_gb"]["30d"] < 597.6 - 70
    assert forecast(hist[:3], 600, t)["status"] == "collecting"
    st = {"host": {"free_d_gb": 40, "disks": [], "age_s": 10}, "disk_forecast": {}, "backups": {"lab_sqlite": {"age_h": 3, "integrity": "ok"},
          "postgres": {"age_h": 1}}, "freshness": {"x": 5.0}, "containers": {}, "vm": {"io_full": {"avg300": 1}}}
    levels = [a["level"] for a in alerts(st)]
    assert levels.count("critical") == 1 and "warning" in levels
    return True


if __name__ == "__main__":
    print(_selfcheck())
