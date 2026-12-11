"""Durable, forward-only diagnostics for Experimental Paper Trading."""
from collections import Counter, defaultdict
from datetime import timezone

from sqlalchemy import case, func, select

from database.models import ExperimentalAssessment as Assessment, KV, VirtualAccount, VirtualEvent, VirtualTrade
from research.virtual import now_ms

MIN_RESOLVED = 30
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
MILESTONES = (1, 3, 7, 14, 30)


def estimate(outcomes: list[float]) -> dict:
    """Beta(1,1) posterior mean of directional success and empirical signed return."""
    n = len(outcomes)
    return {"model": "empirical_direction_v1", "sample": n,
            "probability": (sum(x > 0 for x in outcomes) + 1) / (n + 2) if n >= MIN_RESOLVED else None,
            "expected_move_pct": sum(outcomes) / n if n >= MIN_RESOLVED else None}


async def settle_and_estimate(db, account_id, symbol, candles, close_ms, direction) -> dict:
    async with db.session() as session, session.begin():
        pending = (await session.scalars(select(Assessment).where(
            Assessment.account_id == account_id, Assessment.symbol == symbol,
            Assessment.outcome.is_(None), Assessment.due_ms <= close_ms))).all()
        for row in pending:
            if (price := candles.get(row.due_ms)) is not None:
                row.outcome = row.direction * (price / row.reference - 1)
        if not direction:
            return estimate([])
        await session.flush()
        previous = (await session.scalars(select(Assessment.outcome).where(
            Assessment.account_id == account_id, Assessment.direction == direction,
            Assessment.due_ms <= close_ms, Assessment.outcome.is_not(None))
            .order_by(Assessment.due_ms.desc()).limit(500))).all()
        return estimate(list(previous))


async def pending_spot(db, account_id: int, now: int) -> list[str]:
    async with db.session() as session:
        # The current candles endpoint holds up to 300 periods. Older missing outcomes are left unknown.
        rows = await session.scalars(select(Assessment.symbol).where(
            Assessment.account_id == account_id, Assessment.outcome.is_(None),
            Assessment.due_ms.between(now - 299 * 900_000, now)).distinct())
        return list(rows)


async def record(db, account_id, symbol, bar_ms, direction, signal, detail, *, due_ms=None, reference=None,
                 observed_ms=None) -> None:
    async with db.session() as session, session.begin():
        if direction:
            earlier = await session.get(Assessment, (account_id, symbol, bar_ms), with_for_update=True)
            if earlier and "intelligence" in earlier.detail:
                detail = {**detail, "intelligence": earlier.detail["intelligence"]}
        row = db._insert()(Assessment).values(
            account_id=account_id, symbol=symbol, bar_ms=bar_ms, observed_ms=now_ms() if observed_ms is None else observed_ms,
            direction=direction,
            disposition=signal["category"], reason=signal["reason"], detail=detail, due_ms=due_ms, reference=reference,
        )
        await session.execute(row.on_conflict_do_update(
            index_elements=["account_id", "symbol", "bar_ms"],
            set_={
                **{key: getattr(row.excluded, key) for key in ("disposition", "reason", "detail")},
                "direction": case((Assessment.due_ms.is_(None), row.excluded.direction), else_=Assessment.direction),
                "due_ms": func.coalesce(Assessment.due_ms, row.excluded.due_ms),
                "reference": case((Assessment.due_ms.is_(None), row.excluded.reference), else_=Assessment.reference),
                "observed_ms": case(
                    (Assessment.reference.is_(None) & row.excluded.reference.is_not(None), row.excluded.observed_ms),
                    else_=Assessment.observed_ms),
            },
            where=(Assessment.disposition != "open") & ((row.excluded.reference.is_not(None)) | (Assessment.reference.is_(None))),
        ))


async def recent_signals(db, run: int) -> list[dict]:
    async with db.session() as session:
        rows = (await session.execute(select(Assessment, VirtualAccount.name)
            .join(VirtualAccount, VirtualAccount.id == Assessment.account_id)
            .where(VirtualAccount.kind == "experimental", VirtualAccount.run == run, Assessment.direction != 0)
            .order_by(Assessment.observed_ms.desc()).limit(40))).all()
    return [{**row.detail, "account": name, "symbol": row.symbol, "observed_ms": row.observed_ms,
             "direction": row.direction, "disposition": row.disposition, "reason": row.reason,
             "due_ms": row.due_ms, "outcome": row.outcome} for row, name in rows]


async def intelligence_summary(db, run: int) -> dict:
    from paper_trading.entry import STAGES
    from paper_trading.intelligence import summarize_rows

    async with db.session() as session:
        rows = (await session.execute(select(Assessment, VirtualAccount.name)
            .join(VirtualAccount, VirtualAccount.id == Assessment.account_id)
            .where(VirtualAccount.kind == "experimental", VirtualAccount.run == run,
                   Assessment.observed_ms >= now_ms() - DAY_MS))).all()
    by_account = {}
    for row, name in rows:
        out = by_account.setdefault(name, {"evaluations": 0, "raw_triggers": 0, "raw_directional_targets": 0, "transitions": 0,
                                           "passed": dict.fromkeys(STAGES, 0), "costs": [], "planned_moves": [],
                                           "forecast_net": [], "cost_headroom": [], "size_headroom": [], "trigger_headroom": {}})
        out["evaluations"] += 1
        out["raw_directional_targets"] += int(bool(row.detail.get("raw_target")))
        trigger = row.detail.get("trigger_inputs") or {}
        out["raw_triggers"] += int(bool(trigger.get("raw")))
        for key, val in trigger.items():
            if key != "raw":
                out["trigger_headroom"].setdefault(key, []).append(val)
        out["transitions"] += int(bool(row.direction))
        stage = row.detail.get("stage")
        if row.direction:
            checks = row.detail.get("checks") or {}
            for key, value in (("costs", row.detail.get("cost_pct")), ("planned_moves", row.detail.get("planned_move_pct")),
                               ("forecast_net", row.detail.get("expected_net_pct")),
                               ("cost_headroom", checks.get("cost_headroom")), ("size_headroom", checks.get("size_headroom"))):
                if value is not None:
                    out[key].append(value)
        if not row.direction or stage not in STAGES:
            continue
        passed = STAGES.index(stage) + int(row.disposition == "open")
        for item in STAGES[:passed]:
            out["passed"][item] += 1
    def quantiles(values):
        values = sorted(values)
        return {name: values[int((len(values) - 1) * q)] for name, q in
                (("p10", 0.1), ("p50", 0.5), ("p90", 0.9))} if values else None

    for out in by_account.values():
        for key in ("costs", "planned_moves", "forecast_net", "cost_headroom", "size_headroom"):
            out[key] = quantiles(out[key])
        out["trigger_headroom"] = {key: quantiles(values) for key, values in out["trigger_headroom"].items()}
    return {"window_hours": 24, "accounts": by_account, "quality": summarize_rows([row for row, _ in rows])}


async def activity(db, run: int, *, lower_ms: int | None = None, upper_ms: int | None = None) -> dict:
    cutoff = now_ms() - HOUR_MS if lower_ms is None else lower_ms
    filters = [VirtualAccount.kind == "experimental", VirtualAccount.run == run]
    assessment = [Assessment.observed_ms >= cutoff]
    if upper_ms is not None:
        assessment.append(Assessment.observed_ms < upper_ms)
    trade_time = func.coalesce(VirtualTrade.exit_ts, VirtualTrade.entry_ts)
    async with db.session() as session:
        grouped = (await session.execute(select(
            VirtualAccount.name, Assessment.disposition, Assessment.reason, Assessment.direction, func.count())
            .join(VirtualAccount, VirtualAccount.id == Assessment.account_id).where(*filters, *assessment)
            .group_by(VirtualAccount.name, Assessment.disposition, Assessment.reason, Assessment.direction))).all()
        symbols = await session.scalar(select(func.count(func.distinct(Assessment.symbol)))
            .join(VirtualAccount, VirtualAccount.id == Assessment.account_id).where(*filters, *assessment))
        latest = await session.scalar(select(VirtualTrade)
            .join(VirtualAccount, VirtualAccount.id == VirtualTrade.account_id).where(*filters)
            .where(*([trade_time < upper_ms] if upper_ms is not None else []))
            .order_by(trade_time.desc()).limit(1))
        legacy = (await session.execute(select(VirtualEvent.detail)
            .join(VirtualAccount, VirtualAccount.id == VirtualEvent.account_id)
            .where(*filters, VirtualEvent.kind == "error", VirtualEvent.ts >= cutoff,
                   *([VirtualEvent.ts < upper_ms] if upper_ms is not None else [])))).scalars()
        reasons = Counter()
        by_account = defaultdict(Counter)
        signals = accepted = executed = rejected = assessed = 0
        for account, disposition, reason, direction, count in grouped:
            assessed += count
            if direction:
                signals += count
                accepted += count if disposition in ("open", "execution") else 0
                executed += count if disposition == "open" else 0
                rejected += count if disposition != "open" else 0
            if disposition != "open":
                reasons[reason] += count
                by_account[account][reason] += count
        for row in legacy:
            reasons[row.get("reason", "cycle error")] += 1
        return {"since_ms": cutoff, "assessed": assessed, "instruments": symbols, "signals": signals,
                "accepted": accepted, "executed": executed, "rejected": rejected, "reasons": reasons.most_common(),
                "by_account": {account: counts.most_common() for account, counts in by_account.items()},
                "last_trade": None if latest is None else {
                    "symbol": latest.symbol, "id": latest.id, "entry_ts": latest.entry_ts,
                    "exit_ts": latest.exit_ts, "pnl": latest.pnl, "fees": latest.fees},
                }


def report_prefix(run: int) -> str:
    return f"experimental_daily.{run}."


async def build_daily_reports(db, run: int, as_of: int | None = None) -> None:
    """Produce immutable daily summaries from event time, including after a restart."""
    as_of = now_ms() if as_of is None else as_of
    prefix = report_prefix(run)
    async with db.session() as session:
        accounts = (await session.scalars(select(VirtualAccount).where(
            VirtualAccount.kind == "experimental", VirtualAccount.run == run).order_by(VirtualAccount.id))).all()
        existing = set((await session.scalars(select(KV.key).where(KV.key.startswith(prefix)))).all())
    if not accounts:
        return
    started = min(int(a.started_at.replace(tzinfo=a.started_at.tzinfo or timezone.utc).timestamp() * 1000)
                  for a in accounts)
    for day in range(1, min(30, (as_of - started) // DAY_MS) + 1):
        key = f"{prefix}{day:02d}"
        if key in existing:
            continue
        cutoff = started + day * DAY_MS
        scores = await activity(db, run, lower_ms=started, upper_ms=cutoff)
        async with db.session() as session, session.begin():
            summary = []
            for account in accounts:
                equity = await session.scalar(select(VirtualEvent.detail).where(
                    VirtualEvent.account_id == account.id, VirtualEvent.kind == "equity", VirtualEvent.ts <= cutoff)
                    .order_by(VirtualEvent.ts.desc()).limit(1))
                closed = (await session.execute(select(func.count(), func.coalesce(func.sum(VirtualTrade.pnl), 0.0),
                    func.coalesce(func.sum(VirtualTrade.fees), 0.0)).where(
                    VirtualTrade.account_id == account.id, VirtualTrade.exit_ts < cutoff))).one()
                summary.append({"name": account.name, "equity": equity.get("equity") if equity else None,
                                "closed": closed[0], "net": closed[1], "closed_fees": closed[2]})
            row = db._insert()(KV).values(key=key, value={"run": run, "day": day, "through_ms": cutoff,
                "milestone": day in MILESTONES, "activity": scores, "accounts": summary})
            await session.execute(row.on_conflict_do_nothing(index_elements=["key"]))
