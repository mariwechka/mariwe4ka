"""Stage 41 VOID audit: did OKX record a fill inside the windows the laboratory found empty?

Reads a copy of the laboratory database (read-only) and asks the public OKX REST endpoint
/api/v5/market/history-trades (every fill, newest first, paged by timestamp) for each window.
A fill the laboratory did not see is a data loss; no fill is a property of the tick rules.
"""
import json
import sqlite3
import sys
import time
from collections import Counter, defaultdict

import httpx

from research.fixed_lab import DEADLINE, DELAY
from research.fixed_time import SETTLE_WINDOW_MS

URL = "https://www.okx.com/api/v5/market/history-trades"


def fills_before(client, symbol, before_ms):
    """Up to 100 fills with ts < before_ms, newest first."""
    for attempt in range(5):
        r = client.get(URL, params={"instId": symbol, "type": 2, "after": before_ms, "limit": 100})
        if r.status_code == 429:
            time.sleep(1 + attempt)
            continue
        r.raise_for_status()
        return [int(x["ts"]) for x in r.json()["data"]]
    raise RuntimeError("rate limited")


def first_fill(client, symbol, lo, hi):
    """Earliest fill in [lo, hi] or None. One request covers the window when < 100 fills fall in it."""
    ts = [t for t in fills_before(client, symbol, hi + 1) if t >= lo]
    return min(ts) if ts else None


def windows(db, since_ms, until_ms):
    """Entry windows of skipped/timeout bets, settlement windows of VOID bets, and executed controls."""
    rows = db.execute("""SELECT id, symbol, decision_ms, state, outcome, void_reason, entry_ms, expires_ms
        FROM lab_bets WHERE decision_ms BETWEEN ? AND ?""", (since_ms, until_ms)).fetchall()
    out = []
    for r in rows:
        if r["outcome"] == "entry_timeout":
            out.append(("entry_timeout", r["id"], r["symbol"], r["decision_ms"] + DELAY, r["decision_ms"] + DEADLINE))
        elif r["outcome"] == "VOID" and r["expires_ms"]:
            out.append((f"void:{r['void_reason']}", r["id"], r["symbol"], r["expires_ms"],
                        r["expires_ms"] + SETTLE_WINDOW_MS))
        elif r["state"] == "closed" and r["entry_ms"] and r["outcome"] in ("UP", "DOWN", "FLAT"):
            out.append(("executed_control", r["id"], r["symbol"], r["decision_ms"] + DELAY, r["decision_ms"] + DEADLINE))
    return out


def main(path, out, hours=6, until_ms=None, control_every=5):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    until_ms = until_ms or db.execute("SELECT max(decision_ms) FROM lab_bets").fetchone()[0] - 30 * 60_000
    since_ms = until_ms - hours * 3_600_000
    todo = windows(db, since_ms, until_ms)
    controls = [w for w in todo if w[0] == "executed_control"][::control_every]
    todo = [w for w in todo if w[0] != "executed_control"] + controls
    stats = defaultdict(Counter)
    lags = defaultdict(list)
    with httpx.Client(timeout=15, headers={"User-Agent": "ats-research/41"}) as client:
        for kind, _, symbol, lo, hi in todo:
            f = first_fill(client, symbol, lo, hi)
            key = f"{kind}|{symbol}"
            stats[key]["windows"] += 1
            stats[key]["okx_fill_in_window"] += f is not None
            if f is not None:
                lags[key].append(f - lo)
            time.sleep(.12)  # 20 requests / 2 s limit
    result = {"since_ms": since_ms, "until_ms": until_ms, "hours": hours,
              "rules": {"entry_window_ms": [DELAY, DEADLINE], "settle_window_ms": SETTLE_WINDOW_MS},
              "by_kind": {k: {**v, "share_with_fill": round(v["okx_fill_in_window"] / v["windows"], 4),
                              "median_first_fill_ms": sorted(lags[k])[len(lags[k]) // 2] if lags[k] else None}
                          for k, v in sorted(stats.items())},
              "note": "executed_control validates the method: those windows had a laboratory tick, so OKX must "
                      "show a fill there"}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=1)
    return result


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1], sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 6), indent=1))
