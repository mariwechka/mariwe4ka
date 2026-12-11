"""Causal calibration of tape signals and research-only benchmark tooling."""
import asyncio
import hashlib
import json
import logging
from collections import defaultdict
from contextlib import closing

import numpy as np

from research.fixed_time import HORIZONS, SYMBOLS, open_db, set_meta

CLASSES = ("UP", "DOWN", "FLAT")
DAY = 86_400_000
LOG = logging.getLogger(__name__)


def hint(f):
    vote = sum((n > 0) - (n < 0) for n in (f[0], f[5], f[6]))
    return "UP" if vote > 0 else "DOWN" if vote < 0 else "HOLD"


def predict(features, model):
    direction = hint(features)
    cell = model["cells"].get(direction) if model else None
    return direction, cell["probabilities"] if cell else None, cell["lower"] if cell else None


def calibrate(rows, horizon, symbol=""):
    clean = []
    last = 0
    for row in rows:
        if row["issued_ms"] >= last:
            clean.append(row)
            last = row["exit_ms"]
    if len(clean) < 180:
        return None
    split = int(len(clean) * 0.65)
    train, hold = clean[:split], clean[split:]
    # Enforce an embargo even when previous expiration occurred exactly at the next issue.
    hold = [r for r in hold if r["issued_ms"] > train[-1]["exit_ms"] + horizon * 1000]
    if len(hold) < 45:
        return None
    cells = {}
    p0 = {k: (sum(r["outcome"] == k for r in train) + 1) / (len(train) + 3) for k in CLASSES}
    for direction in ("UP", "DOWN"):
        fit = [r for r in train if r["direction"] == direction]
        test = [r for r in hold if r["direction"] == direction]
        if len(fit) < 30 or len(test) < 20:
            continue
        phat = {k: (sum(r["outcome"] == k for r in fit) + 1) / (len(fit) + 3) for k in CLASSES}
        scores = lambda p: sum(sum((p[k] - (r["outcome"] == k)) ** 2 for k in CLASSES) for r in test) / len(test)
        brier, baseline = scores(phat), scores(p0)
        blocks = defaultdict(list)
        for row in test:
            if row["outcome"] != "FLAT":
                blocks[row["issued_ms"] // DAY].append(row["outcome"] == direction)
        wins = sum(sum(day) for day in blocks.values())
        count = sum(map(len, blocks.values()))
        ci = None
        if count >= 60 and len(blocks) >= 7 and max(blocks) - min(blocks) >= 6:
            # Paired day blocks preserve within-day dependence and weight by number of forecasts.
            daily = np.array([(sum(blocks[day]), len(blocks[day])) for day in sorted(blocks)])
            rng = np.random.default_rng(33)
            draws = rng.integers(0, len(daily), (3000, len(daily)))
            samples = daily[draws].sum(axis=1)
            ci = float(np.quantile(samples[:, 0] / samples[:, 1], 0.025 / (2 * len(SYMBOLS))))
        lower = min(ci, phat[direction] / (1 - phat["FLAT"])) if ci is not None and brier < baseline else None
        cells[direction] = {"probabilities": phat, "lower": lower, "fit": len(fit), "test": len(test),
                            "wins": wins, "decisive": count, "brier": brier, "baseline_brier": baseline}
    span = [train[0]["issued_ms"], train[-1]["exit_ms"], hold[0]["issued_ms"], hold[-1]["exit_ms"]]
    version = hashlib.sha256(json.dumps(["tape-v1", symbol, horizon, span, cells], sort_keys=True).encode()).hexdigest()[:16]
    return {"version": version, "span_ms": span, "cells": cells, "train": len(train), "holdout": len(hold)}


def _fit(root):
    models = {}
    with closing(open_db(root, readonly=True)) as db:
        for symbol in SYMBOLS:
            for horizon in HORIZONS:
                rows = db.execute("""SELECT issued_ms,exit_ms,outcome,direction FROM forecasts
                    WHERE id IN (SELECT min(id) FROM forecasts
                      WHERE symbol=? AND horizon=? AND outcome IN ('UP','DOWN','FLAT')
                      GROUP BY issued_ms / ? ORDER BY min(id) DESC LIMIT 4000)
                    ORDER BY issued_ms""", (symbol, horizon, horizon * 1000)).fetchall()
                if model := calibrate(rows, horizon, symbol):
                    models[symbol, horizon] = model
    return models


async def refresh(root, models):
    while True:
        try:
            update = await asyncio.to_thread(_fit, root)
            models.clear()
            models.update(update)
            with closing(open_db(root)) as db:
                set_meta(db, "models", {f"{symbol}.{horizon}": model for (symbol, horizon), model in update.items()})
                for (symbol, horizon), model in update.items():
                    set_meta(db, f"model_version.{symbol}.{horizon}.{model['version']}", model)
        except Exception:
            LOG.exception("fixed-time calibration review failed")
        await asyncio.sleep(3600)


def summary(root, symbol, horizon):
    with closing(open_db(root, readonly=True)) as db:
        selected = (symbol, horizon)
        query = """SELECT id,symbol,horizon,issued_ms,entry_ms,expires_ms,entry,direction,probabilities,model,
                    lag_ms,exit_ms,exit,outcome FROM forecasts WHERE symbol=? AND horizon=?"""
        rows = [dict(r) for r in db.execute(query + " ORDER BY id DESC LIMIT 100", selected)]
        for row in rows:
            row["probabilities"] = json.loads(row["probabilities"]) if row["probabilities"] else None
        figures = dict(db.execute("""SELECT count(*) AS issued,count(outcome) AS settled,
             count(*) FILTER (WHERE outcome IN ('UP','DOWN','FLAT') AND direction IN ('UP','DOWN')) AS scored,
             count(*) FILTER (WHERE outcome=direction AND direction IN ('UP','DOWN')) AS correct,
             count(*) FILTER (WHERE outcome='VOID') AS void
             FROM forecasts WHERE symbol=? AND horizon=?""", selected).fetchone())
        accounts = [dict(r) for r in db.execute("""SELECT a.payout,a.balance,
             coalesce(sum(w.pnl),0) AS pnl,count(w.result) AS settled,
             count(*) FILTER(WHERE w.result='win') AS wins,count(*) FILTER(WHERE w.result='loss') AS losses,
             coalesce(sum(w.stake) FILTER(WHERE w.result IS NULL),0) AS reserved
             FROM accounts a LEFT JOIN wagers w ON w.payout=a.payout GROUP BY a.payout ORDER BY a.payout""")]
        meta = {row["key"]: json.loads(row["value"]) for row in db.execute(
            "SELECT * FROM metadata WHERE key IN ('feed','models')")}
        ledger = [dict(r) for r in db.execute("""SELECT w.*,f.symbol,f.entry,f.exit,f.direction,f.expires_ms
            FROM wagers w JOIN forecasts f ON f.id=w.forecast_id ORDER BY w.forecast_id DESC LIMIT 100""")]
    return {"symbol": symbol, "horizon": horizon, "symbols": SYMBOLS, "horizons": HORIZONS,
            "figures": figures, "rows": rows, "accounts": accounts, "ledger": ledger,
            "feed": meta.get("feed"), "model": meta.get("models", {}).get(f"{symbol}.{horizon}")}
