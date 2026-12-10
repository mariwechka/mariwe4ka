"""Host resource monitoring from /proc (Linux) and the stdlib; no extra dependency."""
from __future__ import annotations

import os
import shutil


def resources(path: str = "/") -> dict:
    out: dict = {}
    try:
        out["load_avg"] = os.getloadavg()
    except OSError:
        pass
    try:
        with open("/proc/meminfo") as f:
            mem = {l.split(":")[0]: int(l.split()[1]) for l in f}
        out["mem_total_mb"] = mem["MemTotal"] // 1024
        out["mem_used_pct"] = round(100 * (1 - mem["MemAvailable"] / mem["MemTotal"]), 1)
    except (OSError, KeyError):
        pass
    du = shutil.disk_usage(path)
    out["disk_used_pct"] = round(100 * du.used / du.total, 1)
    out["cpu_count"] = os.cpu_count()
    return out


def alerts(r: dict, mem_pct: float = 90, disk_pct: float = 90) -> list[str]:
    a = []
    if r.get("mem_used_pct", 0) > mem_pct:
        a.append(f"memory {r['mem_used_pct']}% used")
    if r.get("disk_used_pct", 0) > disk_pct:
        a.append(f"disk {r['disk_used_pct']}% used")
    if r.get("load_avg") and r.get("cpu_count") and r["load_avg"][0] > 2 * r["cpu_count"]:
        a.append(f"load {r['load_avg'][0]:.1f}")
    return a
