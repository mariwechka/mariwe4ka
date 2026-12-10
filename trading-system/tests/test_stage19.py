"""Stage 19: realistic virtual execution, forward tests, challenge profiles, forecast tracking, registry, agent guard."""
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from database.models import Prediction, ResearchExperiment, VirtualAccount, VirtualTrade
from research import challenge, forward, predictions, registry
from research.agent import ResearchDB
from research.market import Instrument, execute
from research.small_capital import reachability, wilson
from research.strategies import SPECS
from research.virtual import close_position, open_position
from risk_management.engine import RiskLimits
from tests.conftest import synthetic

ETH = Instrument("ETH/USDT", "swap", "ETH-USDT-SWAP", min_qty=0.001, qty_step=0.001, ct_val=0.1, tick=0.01, live=True, shorts=True)


def book(bid=100.0, ask=100.1, size=1.0, age_ms=10, levels=3):
    now = time.time() * 1000
    return {"bids": [[bid - i * 0.1, size] for i in range(levels)], "asks": [[ask + i * 0.1, size] for i in range(levels)],
            "ts": now - age_ms, "recv_ms": now}


# --- execution ---------------------------------------------------------------------------------------

def test_execute_walks_book_rounds_lot_and_charges_taker():
    f = execute(book(size=0.5), ETH, +1, 0.8004, max_slip_bps=50, decided_ms=time.time() * 1000 - 100)
    assert f.ok and f.qty == pytest.approx(0.8)                       # lot rounding
    assert f.avg == pytest.approx((0.5 * 100.1 + 0.3 * 100.2) / 0.8)   # two levels, never a better price than quoted
    assert f.fee == pytest.approx(f.qty * f.avg * 0.0005) and f.latency_ms >= 99 and not f.partial


def test_execute_ioc_band_gives_partial_fill_and_rejects_bad_cases():
    f = execute(book(size=0.5), ETH, +1, 2.0, max_slip_bps=5, decided_ms=0)    # only the touch is inside 5 bps
    assert f.ok and f.partial and f.qty == pytest.approx(0.5)
    assert not execute(book(age_ms=10_000), ETH, +1, 0.1, 50, 0).ok             # stale book
    assert "minimum" in execute(book(), ETH, +1, 0.0004, 50, 0).reason          # below exchange minimum
    dead = Instrument(**{**ETH.__dict__, "live": False})
    assert not execute(book(), dead, +1, 0.1, 50, 0).ok
    assert "liquidity" in execute(book(size=0.0005), ETH, -1, 0.1, 1, 0).reason


class FakeMkt:
    def __init__(self, b):
        self.b = b
        self.dl = SimpleNamespace(_get=self._get)

    async def _get(self, path, params):
        return [{"fundingTime": str(8 * 3600_000 * (int(time.time() * 1000) // (8 * 3600_000))), "fundingRate": "0.0001"}]

    async def instrument(self, symbol, market):
        return ETH

    async def book(self, symbol, market, depth=50):
        now = time.time() * 1000
        return {**self.b, "ts": now, "recv_ms": now}


async def _acc(db, cash=100.0, kind="forward"):
    a = VirtualAccount(kind=kind, name="t", config={}, config_hash="h", version="v", start_balance=cash, cash=cash, position={}, state={})
    async with db.session() as s, s.begin():
        s.add(a)
        await s.flush()
    return a


async def test_virtual_round_trip_books_fees_and_no_leverage(db):
    a = await _acc(db)
    mkt = FakeMkt(book(bid=100.0, ask=100.1, size=10))
    ok, _ = await open_position(db, mkt, a, symbol="ETH/USDT", market="swap", direction=1, qty=2.0, stop_d=1.0, tp_d=None,
                                reason="test", max_slip_bps=50, decided_ms=0)
    assert not ok                                                       # 200 USDT notional > 100 equity: no leverage
    ok, _ = await open_position(db, mkt, a, symbol="ETH/USDT", market="swap", direction=1, qty=0.5, stop_d=1.0, tp_d=None,
                                reason="test", max_slip_bps=50, decided_ms=0)
    assert ok and a.position["entry"] == 100.1
    mkt.b = book(bid=102.0, ask=102.1, size=10)
    assert await close_position(db, mkt, a, "done")
    async with db.session() as s:
        t = (await s.get(VirtualTrade, 1))
    gross = 0.5 * (102.0 - 100.1)
    assert t.pnl == pytest.approx(gross - t.fees - t.detail["funding"]) and a.cash == pytest.approx(100 + t.pnl)
    assert t.fees == pytest.approx(0.5 * (100.1 + 102.0) * 0.0005)


# --- forecasts -----------------------------------------------------------------------------------------

def test_prob_table_uses_only_history_before_start():
    df = synthetic(600, tf_min=60).reset_index(drop=True)
    sig = np.zeros(len(df), int)
    sig[100::50] = 1
    one = pd.DataFrame(columns=["ts", "close"])
    start = int(df["ts"].iat[300])
    t = predictions.prob_table(df, "1h", sig, one, start)
    assert t["1h"]["n"] == len([i for i in range(100, 600, 50) if df["ts"].iat[i] + 2 * 3600_000 < start])
    assert t["1m"]["n"] == 0 and t["1m"]["p"] == 0.5                  # no 1m data: no fake estimate


def test_forecast_summary_brier_and_net():
    rows = [Prediction(ts=0, source="s", symbol="X", direction=1, price=1, prob={"1h": 0.6}, traded=True, cost_rt=0.001,
                       realized={"1h": r}) for r in (0.01, -0.01, 0.02, 0.01, -0.03)]
    q = [x for x in predictions.summarize(rows) if x["horizon"] == "1h"][0]
    assert q["accuracy"] == pytest.approx(0.6) and q["brier"] == pytest.approx(np.mean([(0.6 - y) ** 2 for y in (1, 0, 1, 1, 0)]))
    assert q["mean_net"] == pytest.approx(np.mean([0.01, -0.01, 0.02, 0.01, -0.03]) - 0.001)   # accuracy 60 %, still a loss


# --- forward tests -------------------------------------------------------------------------------------

def test_forward_verdict_needs_100_trades_and_ci():
    v = forward.verdict(np.full(40, 0.01), np.full(40, 0.001), np.zeros(40))
    assert any("40 / 100" in r for r in v["reasons"])
    rng = np.random.default_rng(0)
    r = rng.normal(0.004, 0.01, 150)
    v = forward.verdict(r, np.full(150, 0.001), np.zeros(150))
    assert v["reasons"] == [] or all("Monte Carlo" in x for x in v["reasons"])


async def test_forward_stops_when_frozen_config_is_edited(db):
    a = await _acc(db)
    a.config = {"strategy": "volatility_breakout", "tf": "30m"}
    a.config_hash, a.version = "not-the-hash", forward.strategy_version("volatility_breakout")
    await forward.step(db, None, a, "./data")
    assert a.status == "stopped"


def test_candidate_rule():
    mk = lambda **k: ResearchExperiment(**{"strategy": "volatility_breakout", "stage": "independent", "reasons": ["dsr"],
                                           "result": {"validation": {"total_return": 0.1}, "holdout": {"total_return": 0.1}}, **k})
    assert forward.is_candidate(mk())
    assert not forward.is_candidate(mk(stage="validation"))
    assert not forward.is_candidate(mk(result={"validation": {"total_return": 0.1}, "holdout": {"total_return": -0.1}}))
    assert not forward.is_candidate(mk(strategy="ensemble"))


# --- challenge -----------------------------------------------------------------------------------------

def test_profile_limits_only_tighten():
    user = RiskLimits(max_risk_per_trade=0.01, max_drawdown=0.15, max_position_pct=0.25)
    agg = challenge.effective_limits(user, challenge.PROFILES["aggressive"], hard_max_risk=0.02)
    assert agg.max_risk_per_trade == 0.01 and agg.max_drawdown == 0.15 and agg.max_leverage == 1.0 and agg.max_position_pct == 0.25
    con = challenge.effective_limits(user, challenge.PROFILES["conservative"], hard_max_risk=0.02)
    assert con.max_risk_per_trade == 0.0025 and con.max_drawdown == 0.10


async def test_challenge_holds_without_validated_strategy(db):
    ids = await challenge.start_run(db, SimpleNamespace(hard_max_risk_per_trade=0.02), 1)
    assert len(ids) == 4
    from research.virtual import accounts
    for a in await accounts(db, "challenge"):
        await challenge.step(db, None, a, "./data", SimpleNamespace(hard_max_risk_per_trade=0.02))
        assert a.cash == 10.0 and not a.position
    from sqlalchemy import select
    from database.models import VirtualEvent
    async with db.session() as s:
        holds = (await s.execute(select(VirtualEvent).where(VirtualEvent.kind == "hold"))).scalars().all()
    assert len(holds) == 3 and all("no statistically supported edge" in h.detail["reason"] for h in holds)


# --- reachability --------------------------------------------------------------------------------------

def test_reachability_zero_hits_reports_upper_bound_not_zero_proof():
    r = reachability(np.array([0.001, -0.001] * 50), 1.0, 0.25, 7, 0.35, 1.0)
    assert r["reach"]["100"]["hits"] == 0 and r["reach"]["100"]["upper95_if_zero"] == pytest.approx(3 / 10000)
    assert r["paths"] == 10000
    lo, hi = wilson(0, 10000)
    assert lo == 0 and 0 < hi < 0.001


def test_reachability_thresholds_monotone_and_min_notional():
    r = reachability(np.array([0.05, -0.02]), 4.0, 1.0, 30, 0.9, 0.5)
    ps = [r["reach"][k]["p"] for k in ("15", "25", "50", "75", "100")]
    assert ps == sorted(ps, reverse=True)
    assert reachability(np.array([0.01]), 1.0, 0.05, 7, 0.35, 1.46)["p_cannot_trade"] == 1.0   # $0.50 < $1.46 minimum


# --- registry and agent guard --------------------------------------------------------------------------

async def test_registry_never_repeats(db, tmp_path):
    root = tmp_path
    (root / "history" / "okx").mkdir(parents=True)
    synthetic(100, tf_min=60).reset_index(drop=True).to_parquet(root / "history" / "okx" / "ETH-USDT_1h.parquet")
    n1 = await registry.sync(db, str(root), ["ETH/USDT"], ["1h"])
    n2 = await registry.sync(db, str(root), ["ETH/USDT"], ["1h"])
    assert n1 == len(SPECS) and n2 == 0
    batch = await registry.next_batch(db, 50)
    assert batch[0].name in {"lead_lag", "residual_reversion", "vol_squeeze", "session"}   # untested families first
    await registry.mark(db, [batch[0].hash], "done")
    assert batch[0].hash not in {h.hash for h in await registry.next_batch(db, 50)}


async def test_agent_cannot_write_trading_keys(db):
    g = ResearchDB(db)
    await g.kv_set("research_x", 1)
    for k in ("risk_limits", "live_permission", "control", "decision_config"):
        with pytest.raises(PermissionError):
            await g.kv_set(k, {})


def test_research_code_does_not_touch_trading_controls():
    src = "\n".join(p.read_text() for p in Path("research").glob("*.py"))
    for forbidden in ("update_limits", "LIVE_PERMISSION", "RISK_CONFIRMED", "kv_set(st", "create_order", "build_adapter", "api_key"):
        assert forbidden not in src, forbidden


async def test_challenge_api(db):
    from tests.test_api_bot import PW, settings
    import httpx
    from backend.app import create_app
    from core.events import EventBus
    app = create_app(settings(), db, EventBus())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        c.headers["Authorization"] = "Bearer " + (await c.post("/api/auth/login", json={"username": "admin", "password": PW})).json()["token"]
        import uuid
        k = lambda: {"Idempotency-Key": uuid.uuid4().hex}
        assert (await c.post("/api/challenge/start", json={"password": "wrong"}, headers=k())).status_code == 403
        r = await c.post("/api/challenge/start", json={"password": PW}, headers=k())
        assert r.status_code == 200 and len(r.json()["accounts"]) == 4
        o = (await c.get("/api/challenge")).json()
        assert o["run"] == 1 and {p["profile"] for p in o["profiles"]} == set(challenge.PROFILES)
        d = (await c.get(f"/api/virtual/{o['profiles'][0]['id']}")).json()
        assert d["start_balance"] == 10.0 and d["events"][0]["kind"] == "start"
