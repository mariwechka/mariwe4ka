"""Pre-registered research on new forward evidence. Writes research reports only."""
import asyncio
from collections import Counter, defaultdict
from datetime import timezone
import math

import numpy as np
from sqlalchemy import select

from database.models import ExperimentalAssessment, ResearchHypothesis, VirtualAccount, VirtualTrade
from paper_trading import activity, incidents, intelligence
from research import stats
from research.registry import hyp_hash

HOUR = activity.HOUR_MS
DAY = activity.DAY_MS
WEEK = 7 * DAY
SETTLEMENT_GRACE = 2 * HOUR
STATUS_KEY = "research_prospective"
KIND = "prospective_model"
POLICY = {"hypothesis": "Regime-conditioned returns can improve after-cost selection",
          "horizon_min": 60, "train_days": 14, "holdout_days": 14, "embargo_hours": 1,
          "min_train": 100, "min_holdout": 100, "min_regime": 30, "allocation": 0.25,
          "confidence_block_days": 3, "source": "OKX settled forward spot observations"}


def _samples(rows, lo, hi):
    """One non-overlapping observation at a time across all correlated spot pairs."""
    samples = []
    next_anchor = lo
    for row in rows:
        record = row.detail.get("intelligence") or {}
        anchor = record.get("anchor_ms", 0)
        result = (record.get("results") or {}).get("60") or {}
        move, cost = result.get("move"), record.get("cost_estimate")
        if (row.direction != 1 or record.get("market") != "spot" or row.observed_ms < lo
                or not row.observed_ms <= anchor or anchor < next_anchor or anchor + HOUR > hi
                or result.get("settled_ms") != anchor + HOUR or move is None or cost is None
                or not (math.isfinite(move) and math.isfinite(cost) and 0 <= cost and move > -1)):
            continue
        samples.append((anchor, row.detail.get("regime", "unknown"), move, cost))
        next_anchor = anchor + HOUR
    return samples


def _fit(train):
    regimes = defaultdict(list)
    for _, regime, move, _ in train:
        if regime != "unknown":
            regimes[regime].append(move)
    pooled = intelligence.distribution([move for _, _, move, _ in train])
    conditional = {regime: intelligence.distribution(moves) for regime, moves in regimes.items()
                   if len(moves) >= POLICY["min_regime"]}
    return pooled, conditional


def _evaluate(train, test, lo, hi):
    pooled, conditional = _fit(train)
    days = (hi - lo) // DAY
    scores = {}
    returns = {}
    for name, models in (("pooled", {}), ("regime", conditional)):
        daily = np.zeros(days)
        trades = []
        brier = correct = 0.0
        equity = [1.0]
        for anchor, regime, move, cost in test:
            model = models.get(regime, pooled)
            probabilities = model["probabilities"]
            label = intelligence.outcome_class(move)
            correct += max(probabilities, key=probabilities.get) == label
            brier += sum((value - (key == label)) ** 2 for key, value in probabilities.items())
            if model["expected_move"] > cost:
                ret = move - cost
                trades.append(ret)
                daily[(anchor - lo) // DAY] += ret
                equity.append(equity[-1] * (1 + POLICY["allocation"] * ret))
        losses = -sum(r for r in trades if r < 0)
        scores[name] = {"observations": len(test), "brier": brier / len(test), "accuracy": correct / len(test),
                        "selected": len(trades), "modeled_net_return": equity[-1] - 1,
                        "profit_factor": sum(r for r in trades if r > 0) / losses if losses else None,
                        "max_drawdown": float(stats.max_dd(np.asarray(equity))),
                        "daily_net_ci": stats.bootstrap_mean(daily, block=POLICY["confidence_block_days"])}
        returns[name] = daily
    delta = stats.bootstrap_mean(returns["regime"] - returns["pooled"], block=POLICY["confidence_block_days"])
    alternative = scores["regime"]
    # Screening is separate from the immutable deployment criteria in research.engine.
    from research import engine

    checks = {"selected_sample": alternative["selected"] >= engine.MIN_OOS_TRADES,
              "profit_factor": alternative["profit_factor"] is not None and alternative["profit_factor"] >= engine.MIN_PF,
              "net_ci_positive": alternative["daily_net_ci"]["lo"] > 0,
              "incremental_ci_positive": delta["lo"] > 0,
              "better_brier": alternative["brier"] < scores["pooled"]["brier"]}
    return {"models": scores, "incremental_daily_net_ci": delta, "checks": checks,
            "parameters": {"pooled": pooled, "regime": conditional},
            "verdict": "needs_full_validation" if all(checks.values()) else "rejected",
            "reason": "Full production protocol required" if all(checks.values()) else
            ", ".join(name for name, passed in checks.items() if not passed)}


async def _study(db, account, rows, as_of):
    registration_key = f"research_prospective_start.{account.id}"
    start = await db.kv_get(registration_key)
    if start is None:
        start = as_of
        await db.kv_set(registration_key, start)
    train_end = start + POLICY["train_days"] * DAY
    test_start = train_end + POLICY["embargo_hours"] * HOUR
    end = test_start + POLICY["holdout_days"] * DAY
    spec = {"protocol": "regime_vs_pooled_v1", "account": account.id, "frozen_config": account.config_hash,
            "source": POLICY["source"], "training": [start, train_end], "holdout": [test_start, end],
            "preregistered_ms": start, "policy": POLICY}
    version = hyp_hash(spec)
    async with db.session() as session:
        previous = await session.get(ResearchHypothesis, version)
    state = {"version": version, **spec}
    if previous:
        return {**state, "state": previous.spec["result"]["verdict"], "result": previous.spec["result"]}
    # Do not inspect holdout labels or change the protocol while observations are accumulating.
    train = _samples(rows, start, min(train_end, as_of))
    if as_of < end + SETTLEMENT_GRACE:
        held_observations = sum(bool((row.detail.get("intelligence") or {}).get("anchor_ms", 0) >= test_start)
                                for row in rows if row.observed_ms >= test_start)
        return {**state, "state": "collecting", "training_samples": len(train),
                "holdout_issued": held_observations, "next_eligible_ms": end + SETTLEMENT_GRACE}
    test = _samples(rows, test_start, end)
    sample = {"training_samples": len(train), "holdout_samples": len(test)}
    if len(train) < POLICY["min_train"] or len(test) < POLICY["min_holdout"]:
        result = {**sample, "verdict": "insufficient", "reason": "fewer than 100 settled non-overlapping observations in either window"}
    else:
        result = {**sample, **(await asyncio.to_thread(_evaluate, train, test, test_start, end))}
    result["completed_ms"] = as_of
    async with db.session() as session, session.begin():
        insert = db._insert()(ResearchHypothesis).values(hash=version, kind=KIND, name="regime_vs_pooled",
                   spec={**spec, "result": result}, status="done", attempts=1, note=result["reason"])
        await session.execute(insert.on_conflict_do_nothing(index_elements=["hash"]))
    return {**state, "state": result["verdict"], "result": result}


async def review(db, as_of: int) -> dict:
    """Hourly quality, daily financial evidence, weekly comparison and sample-gated research."""
    async with db.session() as session:
        run = await session.scalar(select(VirtualAccount.run).where(VirtualAccount.kind == "experimental")
                                   .order_by(VirtualAccount.run.desc()).limit(1))
        if run is None:
            return {"state": "waiting_for_run", "checked_ms": as_of}
        accounts = (await session.scalars(select(VirtualAccount).where(
            VirtualAccount.kind == "experimental", VirtualAccount.run == run).order_by(VirtualAccount.id))).all()
        start = min(int(a.started_at.replace(tzinfo=a.started_at.tzinfo or timezone.utc).timestamp() * 1000)
                    for a in accounts)
        ids = [a.id for a in accounts]
        hour = (await session.scalars(select(ExperimentalAssessment).where(
            ExperimentalAssessment.account_id.in_(ids),
            ExperimentalAssessment.observed_ms.between(as_of - HOUR, as_of)))).all()
        resolved = (await session.scalars(select(ExperimentalAssessment).where(
            ExperimentalAssessment.account_id.in_(ids), ExperimentalAssessment.direction != 0,
            ExperimentalAssessment.observed_ms.between(as_of - 5 * HOUR - intelligence.MINUTE, as_of)))).all()
        trades = (await session.scalars(select(VirtualTrade).where(
            VirtualTrade.account_id.in_(ids), VirtualTrade.entry_ts <= as_of))).all()
    findings = {**await activity.activity(db, run, lower_ms=as_of - HOUR, upper_ms=as_of),
                "regimes": dict(Counter(r.detail.get("regime", "unknown") for r in hour)),
                "missing_cost_on_directional": sum(r.direction != 0 and r.detail.get("cost_pct") is None for r in hour),
                "estimated_cost_mean": _mean_cost(hour),
                "forecast_quality": intelligence.summarize_rows(resolved, through_ms=as_of, since_ms=as_of - HOUR)}
    daily = await db.kv_prefix(activity.report_prefix(run))
    feed = await db.kv_get("experimental_status", {})
    findings["feed"] = {"state": feed.get("feed"), "quote_ms": feed.get("quote_ms"),
                        "clock": (feed.get("clock") or {}).get("state")}
    last_day = max((d["day"] for d in daily.values()), default=0)
    previous = await db.kv_get(STATUS_KEY, {})
    same_run = previous.get("run") == run
    prior_regimes = (previous.get("hourly") or {}).get("regimes", {}) if same_run else {}
    if prior_regimes and findings["regimes"]:
        findings["dominant_regime_changed"] = max(prior_regimes, key=prior_regimes.get) != max(
            findings["regimes"], key=findings["regimes"].get)
    day = max(0, (as_of - start) // DAY)
    week = day // 7
    study = previous.get("study") if same_run else None
    spot = next((a for a in accounts if a.config.get("market") == "spot" and a.config.get("symbol") is None), None)
    first = study is None
    due = first or week > (previous.get("week", -1) if same_run else -1)
    daily_due = first or day > (previous.get("day", -1) if same_run else -1)
    sealed = not first and as_of >= study.get("next_eligible_ms", as_of + 1)
    if spot and (due or daily_due or sealed):
        async with db.session() as session:
            rows = (await session.scalars(select(ExperimentalAssessment).where(
                ExperimentalAssessment.account_id == spot.id, ExperimentalAssessment.direction == 1,
                ExperimentalAssessment.observed_ms <= as_of)
                .order_by(ExperimentalAssessment.observed_ms, ExperimentalAssessment.symbol,
                          ExperimentalAssessment.bar_ms))).all()
        if study is None or "result" not in study:
            study = await _study(db, spot, rows, as_of)
    review_by_account = previous.get("weekly") if same_run else None
    if week > 0 and due:
        cutoff = start + week * WEEK
        snapshot = daily.get(f"{week * 7:02d}")
        # Run the comparison again next hour if the report worker has not reached the same cutoff.
        if snapshot and snapshot["through_ms"] == cutoff:
            review_by_account = snapshot
        else:
            week = previous.get("week", 0) if same_run else 0
    return {"state": "monitoring", "run": run, "checked_ms": as_of, "day": day, "week": week,
            "hourly": findings, "financial": incidents.trade_results(trades, as_of),
            "loss_causes": dict(Counter(t.reason_close for t in trades if t.exit_ts is not None and (t.pnl or 0) < 0)),
            "last_report_day": last_day, "next_report_ms": start + (last_day + 1) * DAY if last_day < 30 else None,
            "weekly": review_by_account, "study": study}


def _mean_cost(rows):
    costs = [r.detail["cost_pct"] for r in rows if r.direction and r.detail.get("cost_pct") is not None]
    return sum(costs) / len(costs) if costs else None
