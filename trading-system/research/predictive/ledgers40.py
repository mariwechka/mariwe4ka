"""Stage 40 audit of the virtual growth ledgers (read-only). Run: python -m research.predictive.ledgers40 PREDICTIVE.sqlite3 OUT.json"""
import json
import sqlite3
import sys

from research.predictive.protocol39 import PROTOCOL as P39


def audit(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    signals = {r["track"]: r["n"] for r in db.execute(
        "SELECT track,count(*) AS n FROM decisions WHERE action IN ('UP','DOWN') GROUP BY track")}
    decisive = {r["track"]: r["n"] for r in db.execute(
        "SELECT track,count(*) AS n FROM decisions WHERE outcome IN ('WIN','LOSS') GROUP BY track")}
    rows = []
    for led in db.execute("SELECT * FROM ledgers ORDER BY track,policy,risk"):
        st = db.execute("""SELECT count(*) AS stakes,sum(s.applied) AS settled,
                sum(d.outcome='WIN' AND s.applied=1) AS wins,sum(d.outcome='LOSS' AND s.applied=1) AS losses,
                sum(d.outcome='VOID' AND s.applied=1) AS voids,
                group_concat(s.decision_id) AS ids FROM stakes s JOIN decisions d ON d.id=s.decision_id WHERE s.ledger=?""",
                        (led["name"],)).fetchone()
        dd = 1 - led["capital"] / led["peak"]
        risk = P39["risk_levels"][led["risk"]]
        status = ("risk_stop" if dd >= risk["dd_stop"] else
                  "frozen_below_minimum" if led["capital"] * risk["max_stake"] < 1 else "active")
        rows.append({"name": led["name"], "track": led["track"], "policy": led["policy"], "risk": led["risk"],
                     "capital": round(led["capital"], 4), "peak": round(led["peak"], 4), "drawdown": round(dd, 4),
                     "stakes": st["stakes"], "settled": st["settled"] or 0, "wins": st["wins"] or 0,
                     "losses": st["losses"] or 0, "voids": st["voids"] or 0, "status": status,
                     "events": sorted(int(i) for i in (st["ids"] or "").split(",") if i)})
    # Ledgers of one track bet on the same decisions: they are policies over one event stream, not samples.
    groups = {}
    for r in rows:
        groups.setdefault((r["track"], tuple(r["events"])), []).append(r["name"])
    for r in rows:
        r.pop("events")
    best = sorted((r for r in rows if r["settled"]), key=lambda r: -r["capital"])[:5]
    return {"ledgers": len(rows), "tracks": sorted({r["track"] for r in rows}),
            "signals_per_track": signals, "decisive_per_track": decisive,
            "independent_event_streams": len(signals),
            "identical_event_sets": [g for g in groups.values() if len(g) > 1],
            "status_counts": {s: sum(r["status"] == s for r in rows) for s in ("active", "frozen_below_minimum", "risk_stop")},
            "best_by_capital": best, "rows": rows,
            "note": "no ledger ranking is statistically meaningful before each track has hundreds of decisive contracts"}


if __name__ == "__main__":
    doc = audit(sys.argv[1])
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
    print(json.dumps({k: doc[k] for k in ("ledgers", "signals_per_track", "decisive_per_track", "status_counts")}),
          len(doc["identical_event_sets"]))
