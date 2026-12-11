from types import SimpleNamespace

from sqlalchemy import select

from database.models import ResearchHypothesis, VirtualAccount
from paper_trading.experimental_control import start_run
from research import prospective
from research.agent import ResearchDB, research_cycle
from research.virtual import now_ms
from tests.test_api_bot import settings


def observation(anchor, move, regime="trend_up", cost=0.001, market="spot"):
    return SimpleNamespace(direction=1, observed_ms=anchor - 60_000, detail={
        "regime": regime,
        "intelligence": {"market": market, "anchor_ms": anchor, "cost_estimate": cost,
                         "results": {"60": {"move": move, "settled_ms": anchor + prospective.HOUR}}},
    })


def test_prospective_uses_non_overlapping_fully_settled_observations():
    h = prospective.HOUR
    rows = [observation(h, 0.01), observation(2 * h, 0.01), observation(2 * h + 60_000, 0.02),
            observation(3 * h, 0.03, cost=None), observation(4 * h, 0.04, market="swap"), observation(5 * h, 0.05)]
    selected = prospective._samples(rows, h, 5 * h)
    assert selected == [(2 * h, "trend_up", 0.01, 0.001)]


def test_regime_screen_uses_train_only_and_saves_negative_outcomes():
    h = prospective.HOUR
    start = prospective.DAY * 14 + h
    train = [(i * h, "up" if i % 2 else "down", 0.01 if i % 2 else -0.012, 0.001) for i in range(180)]
    holdout = [(start + i * h, "up" if i % 2 else "down",
                (-1 if (i // 2) % 5 == 0 else 1) * 0.01 if i % 2 else -0.012, 0.001) for i in range(240)]
    result = prospective._evaluate(train, holdout, start, start + 14 * prospective.DAY)
    assert result["verdict"] == "needs_full_validation"
    assert result["models"]["regime"]["selected"] == 120
    assert result["models"]["pooled"]["selected"] == 0
    reverse = [(t, r, -m, c) for t, r, m, c in holdout]
    failed = prospective._evaluate(train, reverse, start, start + 14 * prospective.DAY)
    assert failed["parameters"] == result["parameters"]
    assert failed["verdict"] == "rejected" and failed["models"]["regime"]["modeled_net_return"] < 0


async def test_preregistration_survives_restart_without_creating_accounts(db):
    run = await start_run(db, settings())
    start = now_ms()
    wrapper = ResearchDB(db)
    await research_cycle(wrapper)
    before = await db.kv_get(prospective.STATUS_KEY)
    assert before["study"]["state"] == "collecting"
    assert before["study"]["training_samples"] == 0
    assert before["next_report_ms"] > start
    await research_cycle(wrapper)
    after = await db.kv_get(prospective.STATUS_KEY)
    assert after["study"]["version"] == before["study"]["version"]
    async with db.session() as s:
        account = await s.get(VirtualAccount, before["study"]["account"])
        assert len((await s.scalars(select(VirtualAccount))).all()) == 5
        assert not (await s.scalars(select(ResearchHypothesis))).all()
    end = before["study"]["next_eligible_ms"]
    rejected = await prospective._study(wrapper, account, [], end)
    assert rejected["state"] == "insufficient" and rejected["version"] == before["study"]["version"]
    assert await prospective._study(wrapper, account, [], end + prospective.WEEK) == rejected
    async with db.session() as s:
        records = (await s.scalars(select(ResearchHypothesis))).all()
        assert len(records) == 1 and records[0].hash == rejected["version"]
        assert [x.id for x in (await s.scalars(select(VirtualAccount).order_by(VirtualAccount.id))).all()] == run["account_ids"]
