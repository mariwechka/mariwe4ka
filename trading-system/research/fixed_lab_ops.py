"""Read-only lab reporting and checked online backups outside the data volume."""
import asyncio
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

from research.fixed_time import open_db, set_meta
from research.fixed_lab_models import DAY_MS, fit_day
from research.fixed_lab_shadow import audit as audit_shadow
from research.fixed_adaptive_eval import DAY, MATURE, calibrate, evaluate, read_cohort
from research.fixed_adaptive_paper import STRATEGY as EXECUTION
from research.fixed_execution_report import calibration_eta, execution_report

LOG = logging.getLogger(__name__)
PERIODS = {"15min": 900_000, "hour": 3_600_000, "daily": DAY_MS}


def _rows(db, query, args=()):
    return [dict(row) for row in db.execute(query, args)]


def scoreboard(db, *, active=False):
    return _rows(db, """
        WITH stats AS (
          SELECT account,count(*) FILTER(WHERE state='closed') AS closed,
           count(*) FILTER(WHERE pnl>0) AS wins, count(*) FILTER(WHERE pnl<0) AS losses,
           count(*) FILTER(WHERE outcome='FLAT') AS flats,count(*) FILTER(WHERE outcome='VOID') AS voids,
           coalesce(sum(pnl),0) AS net,
           coalesce(sum(pnl) FILTER(WHERE pnl>0),0) AS gross_win,
           coalesce(-sum(pnl) FILTER(WHERE pnl<0),0) AS gross_loss,
           avg(minutes) FILTER(WHERE state='closed') AS average_minutes,
           coalesce(sum(stake) FILTER(WHERE state='open'),0) AS reserved,
           count(*) FILTER(WHERE state='skipped') AS skipped
          FROM lab_bets GROUP BY account
        )
        SELECT a.id,a.strategy,a.balance,a.stake,a.payout,a.max_dd,a.stopped,
         coalesce(s.closed,0) AS closed,coalesce(s.wins,0) AS wins,coalesce(s.losses,0) AS losses,
         coalesce(s.flats,0) AS flats,coalesce(s.voids,0) AS voids,coalesce(s.net,0) AS net,
         coalesce(s.reserved,0) AS reserved,coalesce(s.skipped,0) AS skipped,s.average_minutes,
         CASE WHEN s.wins+s.losses>=20 AND s.gross_loss>0 THEN 1.0*s.gross_win/s.gross_loss END AS profit_factor
        FROM lab_accounts a LEFT JOIN stats s ON s.account=a.id WHERE (a.strategy=?)=? ORDER BY a.id
    """, (EXECUTION, int(active)))


def _meta(db, key, fallback=None):
    row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else fallback


def breakdown(db):
    return _rows(db, """SELECT symbol,minutes,regime,count(*) AS bets,
                       count(*) FILTER(WHERE pnl<0) AS losses,coalesce(sum(pnl),0) AS pnl
                       FROM lab_bets WHERE state='closed' AND account NOT IN (
                           SELECT id FROM lab_accounts WHERE strategy=?)
                       GROUP BY symbol,minutes,regime
                       ORDER BY bets DESC LIMIT 100""", (EXECUTION,))


def summary_lab(root, symbol):
    with closing(open_db(root, readonly=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lab_accounts'").fetchone():
            return {"enabled": False}
        current = _meta(db, "lab_latest", {})
        wagers = _rows(db, """SELECT id,account,symbol,decision_ms,minutes,direction,stake,payout,model,regime,
            state,entry_ms,entry,expires_ms,exit_ms,exit,outcome,pnl,balance_after,evidence,void_reason
            FROM lab_bets WHERE account NOT IN (SELECT id FROM lab_accounts WHERE strategy=?)
              AND state IN ('open','closed','skipped') ORDER BY id DESC LIMIT 80""", (EXECUTION,))
        for row in wagers:
            evidence = json.loads(row.pop("evidence"))
            row["explanation"] = {key: evidence[key] for key in (
                "basis", "signal", "expected_value", "uncertainty", "probabilities", "supporting",
                "opposing", "lower_rank", "rejected")}
        ranges = _rows(db, """SELECT minutes,count(*) AS forecasts,
              count(*) FILTER(WHERE outcome IN ('UP','DOWN','FLAT') AND direction IN ('UP','DOWN')) AS scored,
              count(*) FILTER(WHERE outcome=direction AND direction IN ('UP','DOWN')) AS correct,
              count(*) FILTER(WHERE outcome='VOID') AS voids
              FROM lab_forecasts WHERE symbol=? GROUP BY minutes ORDER BY minutes""", (symbol,))
        reports = _rows(db, "SELECT kind,max(bucket) AS latest FROM lab_reports GROUP BY kind")
        void_reasons = _rows(db, """SELECT coalesce(void_reason,'legacy_unclassified') AS reason,count(*) AS count
                                    FROM lab_bets WHERE outcome='VOID'
                                      AND account NOT IN (SELECT id FROM lab_accounts WHERE strategy=?)
                                    GROUP BY 1 ORDER BY 2 DESC""", (EXECUTION,))
        shadow = db.execute("""SELECT issued_ms,json_extract(data,'$.shadow') AS decision
                               FROM lab_scans WHERE symbol=? AND issued_ms>?
                               AND json_extract(data,'$.shadow') IS NOT NULL
                               ORDER BY issued_ms DESC LIMIT 1""",
                            (symbol, (current.get("at_ms") or 0) - 120_000)).fetchone()
        adaptive = db.execute("""SELECT issued_ms,json_extract(data,'$.adaptive_research') AS decision
                                 FROM lab_scans WHERE symbol=? AND issued_ms>?
                                 AND json_extract(data,'$.adaptive_research') IS NOT NULL
                                 ORDER BY issued_ms DESC LIMIT 1""",
                              (symbol, (current.get("at_ms") or 0) - 120_000)).fetchone()
        active = execution_summary(db, current)
        observed = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='lab_shadow_bets'").fetchone():
            observed = {r["account"]: r for r in _rows(db, """SELECT account,count(*) AS decisions,
                count(*) FILTER(WHERE outcome=direction) AS wins,
                count(*) FILTER(WHERE outcome IN ('UP','DOWN') AND outcome<>direction) AS losses,
                count(*) FILTER(WHERE outcome='FLAT') AS flats,count(*) FILTER(WHERE outcome='VOID') AS voids,
                count(*) FILTER(WHERE state='skipped') AS skipped,
                coalesce(sum(CASE WHEN outcome=direction THEN payout/100.0
                                  WHEN outcome IN ('UP','DOWN') THEN -1 END),0) AS net_units
                FROM lab_shadow_bets GROUP BY account""")}
        moved = [{**m, **observed.get(m["id"], {})} for m in _meta(db, "lab_shadow_accounts", [])]
        return {"shadow_accounts": moved, "enabled": True, "chart": current.get("charts", {}).get(symbol), "at_ms": current.get("at_ms"),
                "decisions": current.get("decisions", {}), "accounts": scoreboard(db), "bets": wagers,
                "horizons": ranges, "models": _meta(db, "lab_model_status", {}),
                "breakdown": breakdown(db), "reports": reports, "backup": _meta(db, "lab_backup"),
                "void_reasons": void_reasons, "shadow": _meta(db, "lab_shadow_evaluation"),
                "last_shadow": {**json.loads(shadow["decision"]), "issued_ms": shadow["issued_ms"]} if shadow else None,
                "adaptive_research": _meta(db, "lab_adaptive_evaluation"),
                "last_adaptive": {**json.loads(adaptive["decision"]), "issued_ms": adaptive["issued_ms"]}
                                 if adaptive else None,
                "active_execution": active}


def execution_summary(db, current):
    accounts = scoreboard(db, active=True)
    if not accounts:
        return None
    bets = _rows(db, """SELECT b.id,b.account,b.symbol,b.reference,b.decision_ms,b.entry_ms,b.entry_lag,
                           b.entry,b.direction,b.minutes,b.expires_ms,b.exit_ms,b.exit,b.state,b.outcome,b.pnl,
                           b.balance_after,b.void_reason,b.model,b.evidence,b.regime,
                           b.entry_ms-b.decision_ms AS decision_to_entry_ms,
                           (b.entry/b.reference-1)*10000 AS entry_move_bps,
                           c.outcome AS control_outcome,c.price AS control_price,c.tick_ms AS control_ms,
                           c.pnl AS control_pnl,f.outcome AS shadow_outcome,f.exit AS shadow_exit
                       FROM lab_bets b JOIN lab_accounts a ON a.id=b.account
                       LEFT JOIN lab_execution_control c ON c.bet_id=b.id
                       LEFT JOIN lab_forecasts f ON (f.symbol,f.issued_ms,f.minutes)=(b.symbol,b.decision_ms,b.minutes)
                       WHERE a.strategy=?
                       ORDER BY (b.state IN ('open','queued')) DESC,b.id DESC LIMIT 120""", (EXECUTION,))
    for row in bets:
        row["explanation"] = json.loads(row.pop("evidence"))
    return {"accounts": accounts, "bets": bets, "latest": current.get("active_execution", {}),
            "analysis": _meta(db, "lab_execution_analysis"), "calibration_eta": _meta(db, "lab_execution_eta"),
            "calibrated_keys": (_meta(db, "lab_adaptive_calibration", {}) or {}).get("eligible", 0)}


def reports(root, stamp):
    with closing(open_db(root)) as db:
        launched = _meta(db, "lab_registered_ms")
        for kind, period in PERIODS.items():
            bucket = launched + (stamp - launched) // period * period
            if bucket <= launched:
                continue
            if db.execute("SELECT 1 FROM lab_reports WHERE kind=? AND bucket=?", (kind, bucket)).fetchone():
                continue
            activity = _rows(db, """SELECT count(*) AS forecasts,count(DISTINCT symbol) AS instruments,
                                       count(*) FILTER(WHERE outcome='VOID') AS voids
                                    FROM lab_forecasts WHERE issued_ms>=? AND issued_ms<?""", (bucket - period, bucket))
            out = {"activity": activity[0], "captured_ms": stamp, "accounts": scoreboard(db), "breakdown": breakdown(db),
                   "models": _meta(db, "lab_model_status", {}).get("through_ms"),
                   "active_execution": {"accounts": scoreboard(db, active=True),
                                        "analysis": _meta(db, "lab_execution_analysis")}}
            with db:
                db.execute("INSERT OR IGNORE INTO lab_reports VALUES(?,?,?)", (kind, bucket, json.dumps(out)))


def backup(root, target):
    target = Path(target)
    if target.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError("lab backup must be outside the data volume")
    temp = target.with_suffix(".sqlite3.tmp")
    # Stage 45: snapshot and check on the container's own disk, then one sequential copy to the backup mount.
    # Random page writes and the integrity check over the Windows file share (9p, D: HDD) took over 10 min.
    with tempfile.TemporaryDirectory(dir=os.environ.get("FIXED_LAB_BACKUP_WORK")) as work:
        local = Path(work) / "snapshot.sqlite3"
        with closing(open_db(root, readonly=True)) as source, closing(sqlite3.connect(local)) as copy:
            # One SQLite step takes a coherent read snapshot while the WAL writer
            # runs. Small steps can restart indefinitely under continuous writes.
            source.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")  # a single self-contained file, no -wal/-shm beside it
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("fixed-time snapshot failed integrity check")
        shutil.copyfile(local, temp)
        with open(temp, "rb+") as fh:
            os.fsync(fh.fileno())
    os.replace(temp, target)
    return {"at_ms": int(time.time() * 1000), "bytes": target.stat().st_size, "integrity": "ok"}


async def maintain(root, models):
    fit_cut = None
    while True:
        stamp = int(time.time() * 1000)
        try:
            await asyncio.to_thread(reports, root, stamp)
            completed_day = stamp // DAY_MS * DAY_MS
            if fit_cut != completed_day:
                result, audit = await asyncio.to_thread(fit_day, root, completed_day)
                with closing(open_db(root)) as db:
                    set_meta(db, "lab_model_status", {"through_ms": completed_day, "active": len(result),
                                                      "ready": sum(v["state"] == "reviewed" for v in audit.values())})
                    set_meta(db, f"lab_model_version.{completed_day}", audit)
                models.clear()
                models.update(result)
                fit_cut = completed_day
        except Exception:
            LOG.exception("Fixed Time lab maintenance failed")
        await asyncio.sleep(60)


async def maintain_shadow(root):
    while True:
        stamp = int(time.time() * 1000)
        try:
            summary = await asyncio.to_thread(audit_shadow, root, stamp)
            with closing(open_db(root)) as db:
                set_meta(db, "lab_shadow_evaluation", {**summary, "at_ms": stamp})
        except Exception:
            LOG.exception("Fixed Time shadow evaluation failed")
        await asyncio.sleep(120)


async def maintain_adaptive(root, models):
    fit_cut = None
    while True:
        stamp = int(time.time() * 1000)
        try:
            cut = stamp // DAY * DAY
            if cut != fit_cut:
                trained, details = await asyncio.to_thread(calibrate, root, cut)
                with closing(open_db(root)) as db:
                    set_meta(db, "lab_adaptive_calibration", {"cut": cut, "eligible": len(trained), "keys": details})
                models.clear()
                models.update(trained)
                fit_cut = cut
            def snapshot():
                current = evaluate(read_cohort(root, stamp - DAY, stamp - MATURE))
                if current["common"] < 20:
                    return current
                earlier = evaluate(read_cohort(root, stamp - 2 * DAY, stamp - DAY))
                # A descriptive drift flag. Never changes weights or a live gate.
                now = current["metrics"].get("3m_chart", {})
                old = earlier["metrics"].get("3m_chart", {})
                enough = all(row.get("wins", 0) + row.get("losses", 0) >= 40 for row in (now, old))
                current["deterioration"] = (now["per_decisive"] < old["per_decisive"] - .15) if enough else None
                return current
            summary = await asyncio.to_thread(snapshot)
            with closing(open_db(root)) as db:
                set_meta(db, "lab_adaptive_evaluation", {**summary, "at_ms": stamp, "calibrated_keys": len(models)})
        except Exception:
            LOG.exception("Fixed Time adaptive research failed")
        await asyncio.sleep(120)


async def maintain_execution(root):
    from contextlib import closing
    last_eta = 0
    while True:
        stamp = int(time.time() * 1000)
        try:
            def snapshot():
                with closing(open_db(root, readonly=True)) as db:
                    return execution_report(db)
            result = await asyncio.to_thread(snapshot)
            with closing(open_db(root)) as db:
                set_meta(db, "lab_execution_analysis", result)
            if stamp - last_eta >= 600_000:
                eta = await asyncio.to_thread(calibration_eta, root, stamp)
                with closing(open_db(root)) as db:
                    set_meta(db, "lab_execution_eta", eta)
                last_eta = stamp
        except Exception:
            LOG.exception("Fixed Time execution reporting failed")
        await asyncio.sleep(60)


async def maintain_backups(root):
    target = os.environ.get("FIXED_LAB_BACKUP")
    if not target:
        return
    while True:
        try:
            snapshot = await asyncio.to_thread(backup, root, target)
        except Exception:
            LOG.exception("Fixed Time lab backup failed")
            await asyncio.sleep(60)
        else:
            try:  # stage 45: a busy metadata write no longer repeats a finished 0.5 GB copy one minute later
                with closing(open_db(root)) as db:
                    set_meta(db, "lab_backup", snapshot)
            except Exception:
                LOG.exception("Fixed Time lab backup written, recording it failed")
            # Stage 45: hourly (was 15 min). Each snapshot rewrites ~0.5 GB on the D: HDD; the live file keeps WAL + fsync.
            await asyncio.sleep(PERIODS["hour"] / 1000)
