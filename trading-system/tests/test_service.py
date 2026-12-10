"""Worker integration with a scripted exchange (no network)."""
import asyncio
import pytest
from pydantic import SecretStr

from backend import state as st
from backend.live_gate import preflight
from backend.service import TradingService
from core.config import Settings
from core.events import EventBus
from core.logging import MaskingFilter
from core.types import Action, Decision, Mode
from paper_trading.simulator import PaperExchange
from risk_management.engine import RiskVerdict
from tests.conftest import FakeExchange


@pytest.fixture
def svc_factory(db, monkeypatch):
    fake = FakeExchange(price=100)

    def build(s, mode, paper_leverage=1.0):
        return PaperExchange(fake, 10_000)

    monkeypatch.setattr("backend.service.build_adapter", build)
    s = Settings(_env_file=None, symbols="BTC/USDT", timeframes="15m,1h", decision_timeframe="15m", loop_interval_s=0.05)
    return lambda: TradingService(s, db, EventBus()), fake


async def test_worker_cycle_persists_decision_and_status(svc_factory, db):
    make, _ = svc_factory
    svc = make()
    await svc.start()
    try:
        await svc.cycle()
        # the background trade loop may be evaluating the same bar concurrently: wait for it
        for _ in range(100):
            if svc.status["symbols"]:
                break
            await asyncio.sleep(0.05)
        await svc._persist()
        ws = await db.kv_get(st.WORKER_STATUS)
        assert ws["mode"] == "paper" and ws["paper"] is True and "BTC/USDT" in ws["symbols"]
        assert ws["symbols"]["BTC/USDT"]["decision"]["action"] in ("LONG", "SHORT", "HOLD", "CLOSE")
    finally:
        await svc.stop()


async def test_kill_switch_closes_positions_and_survives_restart(svc_factory, db):
    make, fake = svc_factory
    svc = make()
    await svc.start()
    info = await svc.adapter.market_info("BTC/USDT")
    d = Decision(Action.LONG, "BTC/USDT", 0.9, ["test"], 100.05, 98, 106, ts=5)
    await svc.execution.open_position(d, RiskVerdict(True, 1.0), info, await svc.adapter.fetch_snapshot("BTC/USDT"))
    assert len(await svc.execution.open_positions()) == 1
    await st.update_control(db, kill={"requested": True, "reason": "test", "by": "me"})
    await svc.apply_control()
    assert await svc.execution.open_positions() == []
    await svc.stop()
    svc2 = make()
    await svc2.start()
    try:
        assert svc2.risk.state.kill_switch and not svc2.risk.can_open()[0]
    finally:
        await svc2.stop()


async def test_restart_never_resumes_live_without_preflight(svc_factory, db):
    make, _ = svc_factory
    await st.update_control(db, desired_mode="live")
    await db.kv_set(st.LIVE_PERMISSION, {"granted": True, "revoked": False})
    svc = make()
    await svc.start()
    try:
        assert svc.mode == Mode.PAPER
        assert (await st.get_control(db))["desired_mode"] == "paper"
    finally:
        await svc.stop()


async def test_preflight_lists_failures(db):
    pf = await preflight(db, Settings(_env_file=None), Mode.LIVE, check_exchange=False)
    assert not pf["ok"]
    names = " ".join(c["check"] for c in pf["checks"] if not c["ok"])
    assert "LIVE_TRADING_ALLOWED" in names and "risk limits" in names and "keys" in names


def test_log_masking():
    f = MaskingFilter(["SuperSecretValue123"])
    assert "SuperSecretValue123" not in f.mask("key=SuperSecretValue123")
    assert "abcdef" not in f.mask('{"apiKey": "abcdef1234"}')
    assert "AAAA" not in f.mask("https://api.telegram.org/bot123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAA/getUpdates")
