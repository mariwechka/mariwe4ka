"""Prospective capital feasibility observation, with an immutable R1 HOLD gate."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time

from research.predictive.ecsim42 import FEES, R1
from research.predictive.protocol39 import PROTOCOL as GROWTH
from research.predictive.stake import MIN_STAKE, propose

HOUR = 3_600_000
PERIOD = 180_000
CHECKPOINTS = (1, 3, 6, 12, 24, 48, 72)
FX = Decimal("1.70")
BASE = Decimal(10) / FX
TRACKS = {"control": "RF", "adaptive": "Adaptive", "meta": "E2"}
FILTERS = {"E2+H5": "H5_abnormal_volatility", "E2+H6": "H6_liquidity_drop"}
D = Decimal(str(R1["max_stake"]))
BAKU = timezone(timedelta(hours=4))


def when(ms):
    return datetime.fromtimestamp(ms / 1000, BAKU).isoformat(timespec="seconds")


def rules():
    if GROWTH["risk_levels"]["R1"] != R1 or BASE * D >= Decimal(str(MIN_STAKE)):
        raise RuntimeError("the pre-registered no-entry invariant does not hold")
    return {
        "version": "10azn-v1", "virtual_only": True, "risk": "R1", "max_fraction": float(D),
        "drawdown_stop": R1["dd_stop"], "minimum_usdt": MIN_STAKE, "minimum_capital_usdt": float(Decimal(str(MIN_STAKE)) / D),
        "initial_azn": 10, "initial_usdt": float(BASE), "azn_per_usd": float(FX), "reference_usd_per_usdt": 1,
        "assumed_conversion_fee": 0, "conversion_examples": [
            {"fee_fraction": fee, "usd_per_usdt": peg, "initial_usdt": float(BASE) * (1 - fee) / peg}
            for fee, peg in ((0, 1), (.005, 1), (.01, 1), (.005, .995), (.005, 1.005))],
        "sample_period_ms": PERIOD, "run_hours": 72, "checkpoint_hours": list(CHECKPOINTS),
        "fixed_time_profit_payout": .85, "event_fee_scenarios": list(FEES),
        "execution": "R1 cap first; below minimum HOLD. No orders, no fills, no positions. Fixed Time and Events are separate signal lanes.",
        "selection": ("For each Fixed Time track use its existing best candidate across supported assets, with the stored "
                      "E2 filters as separate lenses. For ec42 and ec43 show their own best visible quote using each "
                      "native score. No cross-market selector. ec44 is read only for position-management context."),
        "timing": ("Use only available prospective snapshots. Report source timestamps and ignore stale or missing "
                   "feeds. Missed ticks remain missing. Stop before the 72 h boundary."),
    }


def db_path(panel):
    return panel / "experiment46_1.sqlite3"


def now_ms():
    return time.time_ns() // 1_000_000


def start(panel, stamp):
    control = rules()
    with closing(sqlite3.connect(db_path(panel))) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS run(id INTEGER PRIMARY KEY CHECK(id=1), start_ms INTEGER NOT NULL, rules TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS observations(slot INTEGER PRIMARY KEY, observed_ms INTEGER NOT NULL, snapshot TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS reports(hour INTEGER PRIMARY KEY, snapshot TEXT NOT NULL);
        """)
        db.execute("INSERT OR IGNORE INTO run VALUES(1, ?, ?)", (stamp, json.dumps(control)))


def load(panel, name):
    try:
        return json.loads((panel / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def fresh(stamp, now, age):
    return isinstance(stamp, (int, float)) and 0 <= now - stamp <= age


def finite(value):
    return value if isinstance(value, (int, float)) and math.isfinite(value) else None


def fixed_observation(panel, now, start_ms, cap):
    observations = []
    try:
        path = panel / "predictive.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            meta = {k: json.loads(v) for k, v in db.execute(
                "SELECT key,value FROM meta WHERE key IN ('latest_tracks','service')")}
            latest = meta.get("latest_tracks") or {}
            models = (meta.get("service") or {}).get("tracks") or {}
            e2 = latest.get("meta") or {}
            row = db.execute("SELECT detail FROM decisions WHERE bar_ms=? AND track='meta'", (e2.get("bar_ms"),)).fetchone()
            filters = (json.loads(row[0]).get("filters") or {}) if row else {}
    except (sqlite3.Error, ValueError):
        latest, models, filters = {}, {}, {}
    for track, name in TRACKS.items():
        item = latest.get(track) or {}
        stamp = item.get("decision_ms")
        available = fresh(stamp, now, 110_000) and stamp >= start_ms
        best = item.get("best") if available else None
        if best and (not finite(best.get("horizon")) or now >= stamp + 60_000 * best["horizon"]):
            best, available = None, False
        row = {"lane": "Fixed Time", "model": name, "available": available, "source_ms": stamp,
               "reason": "capital_cap_below_minimum" if available else "data_unavailable", "action": "HOLD"}
        if best:
            keys = ("symbol", "direction", "horizon", "p_up", "p_down", "p_flat", "ev", "ev_conservative", "uncertainty", "regime")
            row.update({k: finite(best.get(k)) if k not in ("symbol", "direction", "regime") else best.get(k) for k in keys})
            evidence = (models.get(track) or {}).get("evidence") or {}
            p = row["p_up"] if row["direction"] == "UP" else row["p_down"]
            stake = propose("drawdown_limited", cap, cap, p, evidence.get("n_eff", 1000), payout=.85,
                            p_flat=row["p_flat"] or 0)
            row.update(probability=p, model_version=(models.get(track) or {}).get("model"),
                       model_action=item.get("action"), suggested_usdt=stake["proposed"],
                       other_reasons=(item.get("reasons") or [])[:8])
        observations.append(row)
        if track == "meta":
            for variant, key in FILTERS.items():
                # The source logs H5/H6 only for its own selected candidate.
                flag = filters.get(key) if best else None
                eligible = available and flag is False
                observations.append({**row, "model": variant, "available": eligible,
                                     "reason": ("capital_cap_below_minimum" if eligible else
                                                "registered_filter_excludes" if flag is True else "data_unavailable")})
    return observations


def event_observation(panel, now, start_ms):
    observations = []
    for name, file, score, probability in (
        ("Event Contracts Intelligence", "stage42_ec_status.json", "ev", "p_model"),
        ("Intelligent Entry", "stage43_status.json", "ev_cons_worst", "p_up"),
    ):
        status = load(panel, file)
        stamp = status.get("generated_ms")
        visible = fresh(stamp, now, 60_000) and stamp >= start_ms

        def candidates():
            for row in status.get("latest", []):
                remaining = finite(row.get("remaining_s"))
                if remaining is None or now >= stamp + remaining * 1000:
                    continue
                seen = row.get("ts")
                if seen is None and isinstance(row.get("d"), int):
                    series = row.get("series", "")
                    duration = 900 if series.endswith("15MIN") else 300 if series.endswith("5MIN") else None
                    if duration is not None:
                        seen = stamp - 1000 * max(0, duration - row["remaining_s"] - row["d"])
                if (fresh(seen, now, 120_000) and seen >= start_ms and finite(row.get(score)) is not None
                        and row.get("side") in ("UP", "DOWN") and finite(row.get(probability)) is not None):
                    yield row, seen

        chosen = max(candidates(), key=lambda candidate: candidate[0][score], default=None) if visible else None
        row = {"lane": "Event Contracts", "model": name, "available": chosen is not None, "source_ms": stamp,
               "action": "HOLD", "reason": "capital_cap_below_minimum" if chosen else "data_unavailable"}
        if chosen:
            candidate, seen = chosen
            p_up = candidate[probability]
            row.update(symbol=candidate.get("inst"), direction=candidate["side"], series=candidate.get("series"),
                       remaining_s=finite(candidate.get("remaining_s", candidate.get("tau_s"))), source_ms=seen,
                       probability=p_up if candidate["side"] == "UP" else 1 - p_up, ev=candidate[score],
                       estimate_kind="best published native edge", cost=finite(candidate.get("cost")),
                       up_bid=finite(candidate.get("up_bid")), up_ask=finite(candidate.get("up_ask")),
                       depth_usdt=finite(candidate.get("depth_usdt")), quoted_fee=finite(candidate.get("fee")),
                       model_action=candidate.get("action", candidate.get("status")),
                       other_reasons=(candidate.get("reasons") or [])[:8])
        observations.append(row)
    pm = load(panel, "stage44_status.json")
    pm_at = pm.get("generated_ms")
    available = fresh(pm_at, now, 60_000) and pm_at >= start_ms
    observations.append({"lane": "Event Contracts", "model": "Position Management Intelligence",
                         "source_ms": pm_at, "available": available, "action": "HOLD",
                         "reason": "no_experiment_position" if available else "data_unavailable"})
    return observations


def summary(db, began, cutoff, control):
    holds, last, reasons = 0, [], Counter()
    for (snapshot,) in db.execute("SELECT snapshot FROM observations WHERE observed_ms<? ORDER BY slot", (cutoff,)):
        holds += 1
        last = json.loads(snapshot)
        reasons.update(row["reason"] for row in last)
    amount = control["initial_usdt"]
    return dict(balance_usdt=amount, balance_azn=control["initial_azn"], net_usdt=0, net_return=0,
                trades=0, independent_events=0, wins=0, losses=0, win_rate=None, profit_factor=None,
                max_drawdown=0, fees_usdt=0, open_positions=0, holds=holds, refusal_reasons=dict(reasons),
                latest=last, observed_slots=holds, expected_slots=max(0, (cutoff - began + PERIOD - 1) // PERIOD),
                targets=[({"azn": x, "reached_at": when(began), "trades": 0, "wins": 0, "losses": 0,
                           "max_drawdown": 0, "net_usdt": 0, "fees_usdt": 0, "strategy": "starting capital"}
                          if x == 10 else {"azn": x, "reached_at": None}) for x in (10, 15, 20, 30, 50, 100)],
                history=[{"at_ms": began, "azn": control["initial_azn"]}, {"at_ms": cutoff, "azn": control["initial_azn"]}],
                conclusion="No growth under the registered R1 cap and 1 USDT minimum; no trade sample to validate an edge.")


def publish(panel, payload):
    name = panel / "experiment46_1_status.json"
    tmp = name.with_name(f"{name.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
    os.replace(tmp, name)


def step(panel, stamp):
    if not db_path(panel).exists():
        return None
    with closing(sqlite3.connect(db_path(panel), timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        began, raw = db.execute("SELECT start_ms,rules FROM run WHERE id=1").fetchone()
        control = json.loads(raw)
        if control != rules():
            raise RuntimeError("experiment rules differ from the registered run")
        end = began + control["run_hours"] * HOUR
        slot = (stamp - began) // PERIOD
        if began <= stamp < end and not db.execute("SELECT 1 FROM observations WHERE slot=?", (slot,)).fetchone():
            cap = control["initial_usdt"]
            observations = fixed_observation(panel, stamp, began, cap) + event_observation(panel, stamp, began)
            for row in observations:
                row.update(observed_at=when(stamp), stake_usdt=0, entry_price=None, settlement_price=None,
                           net_usdt=0, fees_usdt=0, balance_before_usdt=cap, balance_after_usdt=cap, loss_reason=None)
            db.execute("INSERT INTO observations VALUES(?,?,?)", (slot, stamp, json.dumps(observations, allow_nan=False)))
        for hour in CHECKPOINTS:
            cutoff = began + hour * HOUR
            if stamp >= cutoff and not db.execute("SELECT 1 FROM reports WHERE hour=?", (hour,)).fetchone():
                report = {"hour": hour, "cutoff": when(cutoff), "recorded_at": when(stamp),
                          "initial_usdt": control["initial_usdt"], "initial_azn": control["initial_azn"],
                          "minimum_capital_usdt": control["minimum_capital_usdt"],
                          **summary(db, began, cutoff, control)}
                db.execute("INSERT INTO reports VALUES(?,?)", (hour, json.dumps(report)))
        payload = {"rules": control, "started_at": when(began), "ends_at": when(end), "observed_at": when(stamp),
                   "active": stamp < end, "max_stake_usdt": control["initial_usdt"] * control["max_fraction"],
                   **summary(db, began, min(stamp + 1, end), control),
                   "checkpoints": [json.loads(raw) for (raw,) in db.execute("SELECT snapshot FROM reports ORDER BY hour")]}
    publish(panel, payload)
    return payload


if __name__ == "__main__":
    panel = Path(os.environ.get("ATS_EXPERIMENT_DIR", "/app/data")).resolve()
    stamp = now_ms()
    if sys.argv[1:] == ["start"]:
        start(panel, stamp)
    state = step(panel, stamp)
    if state is not None:
        print(json.dumps(state, allow_nan=False))
