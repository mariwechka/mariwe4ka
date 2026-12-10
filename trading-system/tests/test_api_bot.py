import json
import uuid

import httpx
import pytest
from pydantic import SecretStr

from backend import state as st
from backend.app import create_app
from backend.auth import hash_password, verify_password
from core.config import Settings
from core.events import EventBus
from telegram_bot.bot import TelegramBot

PW = "correct horse battery staple"
HASH = hash_password(PW)


def settings(**kw):
    base = dict(admin_password_hash=HASH, jwt_secret=SecretStr("x" * 40), database_url="sqlite+aiosqlite://",
                exchange_api_key=SecretStr("LIVEKEY-abcdef123456"), exchange_api_secret=SecretStr("LIVESECRET-zzzz9999"),
                telegram_bot_token=SecretStr("123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"), telegram_allowed_ids="42",
                rate_limit_per_minute=1000)
    base.update(kw)
    return Settings(_env_file=None, **base)


@pytest.fixture
async def api(db):
    s = settings()
    app = create_app(s, db, EventBus())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/auth/login", json={"username": "admin", "password": PW})
        c.headers["Authorization"] = f"Bearer {r.json()['token']}"
        yield c, db, s


def idem():
    return {"Idempotency-Key": uuid.uuid4().hex}


def test_password_hash():
    assert verify_password(PW, HASH) and not verify_password("nope", HASH) and not verify_password(PW, None)


async def test_login_disabled_without_hash(db):
    app = create_app(settings(admin_password_hash=None), db, EventBus())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.post("/api/auth/login", json={"username": "admin", "password": ""})).status_code == 401


async def test_auth_required_and_health_public(api):
    c, *_ = api
    async with httpx.AsyncClient(transport=c._transport, base_url="http://t") as anon:
        assert (await anon.get("/api/dashboard")).status_code == 401
        assert (await anon.get("/api/health")).status_code == 200
        assert (await anon.get("/api/dashboard", headers={"Authorization": "Bearer forged"})).status_code == 401


async def test_login_rate_limited(db):
    app = create_app(settings(), db, EventBus())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        codes = [(await c.post("/api/auth/login", json={"username": "a", "password": "b"})).status_code for _ in range(12)]
    assert 429 in codes


async def test_idempotency_required_and_replayed(api):
    c, db, _ = api
    assert (await c.post("/api/control/pause")).status_code == 400
    h = idem()
    r1 = await c.post("/api/control/pause", headers=h)
    await st.update_control(db, paused=False)
    r2 = await c.post("/api/control/pause", headers=h)
    assert r1.status_code == r2.status_code == 200 and r2.headers.get("Idempotent-Replay") == "true"
    assert (await st.get_control(db))["paused"] is False      # replay did not execute again


async def test_kill_switch_needs_no_password_reset_does(api):
    c, db, _ = api
    assert (await c.post("/api/risk/kill", json={"reason": "test"}, headers=idem())).status_code == 200
    ctl = await st.get_control(db)
    assert ctl["kill"]["requested"] and ctl["paused"]
    assert (await c.post("/api/risk/reset", json={"password": "wrong"}, headers=idem())).status_code == 403
    assert (await c.post("/api/risk/reset", json={"password": PW}, headers=idem())).status_code == 200


async def test_loosening_limits_requires_confirmation(api):
    c, db, _ = api
    lim = (await c.get("/api/risk")).json()["limits"]
    tighter = {**lim, "max_open_positions": 1}
    assert (await c.put("/api/risk/limits", json={"limits": tighter}, headers=idem())).status_code == 200
    looser = {**tighter, "max_open_positions": 5}
    assert (await c.put("/api/risk/limits", json={"limits": looser}, headers=idem())).status_code == 409
    assert (await c.put("/api/risk/limits", json={"limits": looser, "confirm_loosen": True, "password": "x"}, headers=idem())).status_code == 403
    r = await c.put("/api/risk/limits", json={"limits": looser, "confirm_loosen": True, "password": PW}, headers=idem())
    assert r.status_code == 200 and r.json()["loosened"] == ["max_open_positions"]
    lev = {**looser, "max_leverage": 5}
    assert (await c.put("/api/risk/limits", json={"limits": lev, "confirm_loosen": True, "password": PW}, headers=idem())).status_code == 400


async def test_live_mode_refused_by_preflight(api):
    c, db, _ = api
    r = await c.post("/api/mode", json={"mode": "live", "password": PW, "confirmation": "yes"}, headers=idem())
    assert r.status_code == 400                       # wrong phrase
    from backend.live_gate import CONFIRM_PHRASE
    r = await c.post("/api/mode", json={"mode": "live", "password": PW, "confirmation": CONFIRM_PHRASE}, headers=idem())
    assert r.status_code == 409
    failed = [x["check"] for x in json.loads(r.json()["detail"])["checks"] if not x["ok"]]
    assert any("LIVE_TRADING_ALLOWED" in f for f in failed)
    assert (await st.get_control(db))["desired_mode"] == "paper"
    assert (await db.kv_get(st.LIVE_PERMISSION))["revoked"] is True


async def test_settings_never_leak_secrets(api):
    c, _, s = api
    body = (await c.get("/api/settings")).text
    for secret in s.secret_values():
        assert secret not in body
    assert '"configured":true' in body.replace(" ", "")


async def test_model_approval_refused_when_not_passing(api):
    from database.models import ModelRow
    c, db, _ = api
    async with db.session() as ses, ses.begin():
        ses.add(ModelRow(symbol="BTC/USDT", timeframe="15m", path="/nope", metrics={"passes": False}))
    r = await c.post("/api/ml/models/1/approve", json={"password": PW}, headers=idem())
    assert r.status_code == 409


async def test_audit_trail(api):
    c, *_ = api
    await c.post("/api/control/pause", headers=idem())
    actions = [a["action"] for a in (await c.get("/api/audit")).json()]
    assert "trading_pause" in actions and "login_ok" in actions


# --- telegram ---------------------------------------------------------------------------
@pytest.fixture
async def bot(db):
    sent = []

    def handler(req: httpx.Request):
        sent.append(json.loads(req.content or b"{}"))
        return httpx.Response(200, json={"ok": True, "result": []})

    b = TelegramBot(settings(), db, EventBus(), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return b, sent, db


async def test_bot_ignores_strangers(bot):
    b, sent, db = bot
    assert await b.handle(999, 999, "/stop") is None and sent == []
    assert (await st.get_control(db)).get("kill") is None


async def test_bot_stop_requires_confirmation(bot):
    b, _, db = bot
    first = await b.handle(42, 42, "/stop")
    assert "again" in first and not (await st.get_control(db)).get("kill")
    await b.handle(42, 42, "/stop")
    assert (await st.get_control(db))["kill"]["requested"]


async def test_bot_resume_cannot_clear_risk_halt(bot):
    b, _, db = bot
    await db.kv_set(st.RISK_STATE, {"breaker": True, "breaker_reason": "daily loss"})
    reply = await b.handle(42, 42, "/resume")
    assert "HALTED" in reply
    assert (await db.kv_get(st.RISK_STATE))["breaker"] is True


async def test_bot_commands_answer_without_secrets(bot):
    b, sent, _ = bot
    for cmd in ("/status", "/balance", "/positions", "/profit", "/signals", "/history", "/report", "/risk", "/pause", "/resume", "/help"):
        assert await b.handle(42, 42, cmd)
    blob = json.dumps(sent)
    for secret in settings().secret_values():
        assert secret not in blob


async def test_research_lab_endpoints_and_approval_gate(api):
    api, db, _ = api
    from database.models import ResearchExperiment
    async with db.session() as s, s.begin():
        s.add(ResearchExperiment(strategy="breakout", symbol="BTC/USDT", timeframe="1h", market="swap", status="rejected",
                                 stage="validation", n_trials=10, params={"n": 20}, reasons=["validation return after costs -3%"],
                                 result={"dev": {"total_return": 0.1}, "validation": {"total_return": -0.03}}))
        s.add(ResearchExperiment(strategy="momentum", symbol="BTC/USDT", timeframe="1h", market="swap", status="passed",
                                 stage="independent", n_trials=10, params={"n": 20}, reasons=[],
                                 result={"checks": {"regimes": {"allowed": ["trend_up"]}}}))
    summ = (await api.get("/api/research/summary")).json()
    assert summ["summary"]["experiments"] == 2 and summ["criteria"]["MIN_OOS_TRADES"] == 100
    rows = (await api.get("/api/research/experiments")).json()
    assert {r["status"] for r in rows} == {"passed", "rejected"}
    assert (await api.post("/api/research/experiments/1/approve", json={"password": PW}, headers=idem())).status_code == 409
    assert (await api.post("/api/research/experiments/2/approve", json={"password": "wrong"}, headers=idem())).status_code == 403
    assert (await api.post("/api/research/experiments/2/approve", json={"password": PW}, headers=idem())).status_code == 200
    async with db.session() as s:
        r = await s.get(ResearchExperiment, 2)
    assert r.approval == "approved" and r.approved_regimes == ["trend_up"]
    assert (await api.get("/api/research/experiments/2")).json()["trials"] == []
