"""Causal multihorizon scoring and non-executing shadow observations."""
import asyncio
import math
from collections import defaultdict

from sqlalchemy import select

from database.models import ExperimentalAssessment, VirtualAccount
from research.virtual import now_ms

MINUTE = 60_000
HORIZONS = (1, 5, 15, 30, 60, 240)
FLAT_BAND = 0.001
MIN_SAMPLE = 30


def outcome_class(value: float) -> str:
    return "up" if value > FLAT_BAND else "down" if value < -FLAT_BAND else "flat"


def distribution(values: list[float]) -> dict:
    n = len(values)
    if n < MIN_SAMPLE:
        return {"sample": n, "status": "uncertain", "probabilities": None, "expected_move": None, "uncertainty": None}
    counts = {key: 1 for key in ("up", "down", "flat")}
    for value in values:
        counts[outcome_class(value)] += 1
    p = {key: count / (n + 3) for key, count in counts.items()}
    return {"sample": n, "status": "estimated", "probabilities": p, "expected_move": sum(values) / n,
            "uncertainty": -sum(v * math.log(v) for v in p.values()) / math.log(3)}


async def forecast(db, account_id: int, side: int, issued: int, market: str, cost: float | None) -> dict:
    async with db.session() as session:
        rows = (await session.scalars(select(ExperimentalAssessment.detail).where(
            ExperimentalAssessment.account_id == account_id, ExperimentalAssessment.direction == side,
            ExperimentalAssessment.observed_ms < issued,
        ).order_by(ExperimentalAssessment.observed_ms.desc()).limit(500))).all()
    samples = defaultdict(list)
    for row in rows:
        past = row.get("intelligence") or {}
        for horizon, result in (past.get("results") or {}).items():
            if result and result["settled_ms"] <= issued:
                samples[horizon].append(result["move"])
    forecasts = {}
    for horizon in HORIZONS:
        output = distribution(samples[str(horizon)])
        move = output["expected_move"]
        output["expected_net"] = side * move - cost if move is not None and cost is not None else None
        forecasts[str(horizon)] = output
    return {"issued_ms": issued, "anchor_ms": (issued // MINUTE + 1) * MINUTE, "market": market,
            "model": "dirichlet_forward_three_class_v1", "flat_band": FLAT_BAND,
            "cost_estimate": cost, "forecasts": forecasts, "results": {}}


def realized_path(frame, anchor: int, horizon: int, side: int, cost: float | None) -> dict | None:
    end = anchor + horizon * MINUTE
    path = frame.loc[(frame["ts"] >= anchor) & (frame["ts"] < end)].sort_values("ts")
    if len(path) != horizon or any(ts != anchor + index * MINUTE for index, ts in enumerate(path["ts"])):
        return None
    opened, closed = float(path["open"].iat[0]), float(path["close"].iat[-1])
    high, low = float(path["high"].max()), float(path["low"].min())
    if not all(math.isfinite(v) and v > 0 for v in (opened, closed, high, low)) or not low <= opened <= high or not low <= closed <= high:
        return None
    gross = closed / opened - 1
    return {"settled_ms": end, "entry": opened, "exit": closed, "move": gross, "class": outcome_class(gross),
            "mfe": max(0, high / opened - 1 if side > 0 else 1 - low / opened),
            "mae": min(0, low / opened - 1 if side > 0 else 1 - high / opened),
            "net": side * gross - cost if cost is not None else None}


async def score_recent(db, market, as_of: int | None = None) -> None:
    as_of = now_ms() if as_of is None else as_of
    async with db.session() as session:
        rows = (await session.scalars(select(ExperimentalAssessment)
            .join(VirtualAccount, VirtualAccount.id == ExperimentalAssessment.account_id)
            .where(VirtualAccount.kind == "experimental", ExperimentalAssessment.direction != 0,
                   ExperimentalAssessment.observed_ms.between(as_of - 5 * 60 * MINUTE, as_of - MINUTE),
                   ExperimentalAssessment.due_ms.is_not(None)))).all()
    groups = defaultdict(list)
    for row in rows:
        issued = row.detail.get("intelligence")
        if issued and any(str(h) not in issued["results"] and issued["anchor_ms"] + h * MINUTE <= as_of for h in HORIZONS):
            groups[row.symbol, issued["market"]].append(row)
    for (symbol, kind), pending in groups.items():
        try:
            frame = await asyncio.wait_for(market.outcome_candles(symbol, kind), timeout=6)
        except (TimeoutError, RuntimeError, ValueError):
            continue
        for row in pending:
            key = (row.account_id, row.symbol, row.bar_ms)
            async with db.session() as session, session.begin():
                current = await session.get(ExperimentalAssessment, key, with_for_update=True)
                if not current or not (record := current.detail.get("intelligence")):
                    continue
                results = dict(record["results"])
                for horizon in HORIZONS:
                    if str(horizon) not in results and record["anchor_ms"] + horizon * MINUTE <= as_of:
                        result = realized_path(frame, record["anchor_ms"], horizon, row.direction, record["cost_estimate"])
                        if result is not None:
                            results[str(horizon)] = result
                if results != record["results"]:
                    current.detail = {**current.detail, "intelligence": {**record, "results": results}}


def summarize_rows(rows: list[ExperimentalAssessment], through_ms: int | None = None,
                   since_ms: int | None = None) -> dict:
    totals = {str(h): {"resolved": 0, "scored": 0, "brier_sum": 0.0, "shadow": 0,
                       "shadow_costed": 0, "shadow_net_sum": 0.0} for h in HORIZONS}
    for row in rows:
        if not (intelligence := row.detail.get("intelligence")):
            continue
        for horizon, result in intelligence["results"].items():
            settled = result["settled_ms"]
            if (through_ms is not None and settled > through_ms) or (since_ms is not None and settled < since_ms):
                continue
            scores = totals[horizon]
            scores["resolved"] += 1
            p = intelligence["forecasts"][horizon]["probabilities"]
            if p is not None:
                scores["scored"] += 1
                scores["brier_sum"] += sum((value - (key == result["class"])) ** 2 for key, value in p.items())
            if row.disposition != "open":
                scores["shadow"] += 1
                if result["net"] is not None:
                    scores["shadow_costed"] += 1
                    scores["shadow_net_sum"] += result["net"]
    return {key: {**s, "brier": s["brier_sum"] / s["scored"] if s["scored"] else None,
                  "mean_shadow_net": s["shadow_net_sum"] / s["shadow_costed"] if s["shadow_costed"] else None}
            for key, s in totals.items()}
