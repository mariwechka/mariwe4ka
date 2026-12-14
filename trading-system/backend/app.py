"""FastAPI server for the trading panel.

Security: JWT auth on every /api route except /api/health and /api/auth/login; per-IP rate
limiting (stricter for login); Idempotency-Key required on every mutating request (replays
return the stored response); dangerous actions re-check the password; every mutation is
audited; errors never leak internals; secrets are never returned (only masked status).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select

from core.config import Settings, get_settings
from core.events import EventBus
from core.types import TF_SECONDS, TIMEFRAMES, Mode
from database.models import (AuditRow, BacktestRow, DecisionRow, EquityRow, IdempotencyRow, ModelRow, OrderRow, PositionRow,
                             Prediction, ResearchExperiment, ResearchTrial, VirtualAccount, VirtualEvent, VirtualTrade)
from database.session import Database
from decision_engine.engine import DecisionConfig
from exchange_adapters.base import ExchangeError, ExchangeUnavailable
from exchange_adapters.factory import build_adapter, data_adapter
from indicators import patterns, ta
from risk_management.engine import RiskLimits, loosened_fields
from strategies.library import ALL_STRATEGIES
from . import auth, state as st
from .live_gate import CONFIRM_PHRASE, preflight

log = logging.getLogger(__name__)


# --- helpers -------------------------------------------------------------------------
class RateLimiter:
    """Sliding window per key. shortcut: in-process; with several API replicas use Redis."""
    def __init__(self) -> None:
        self.hits: dict[str, deque] = defaultdict(deque)

    def allow(self, key: str, limit: int, window: float = 60.0) -> bool:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


def _ip(req: Request) -> str:
    return req.client.host if req.client else "?"


def mask(v) -> dict:
    if v is None:
        return {"configured": False}
    s = v.get_secret_value()
    return {"configured": True, "hint": f"…{s[-4:]}" if len(s) > 8 else "set"}


def _row(o) -> dict:
    return {c.name: (getattr(o, c.name).isoformat() if isinstance(getattr(o, c.name), datetime) else getattr(o, c.name))
            for c in o.__table__.columns}


class LoginIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


class PasswordIn(BaseModel):
    password: str = Field(max_length=256)


class ModeIn(BaseModel):
    mode: Mode
    password: str = ""
    confirmation: str = ""


class LimitsIn(BaseModel):
    limits: RiskLimits
    password: str = ""
    confirm_loosen: bool = False


class SettingsIn(BaseModel):
    exchange_id: str = Field(pattern=r"^[a-z0-9]{2,20}$")
    market_type: str = Field(pattern=r"^(spot|swap)$")
    symbols: list[str] = Field(min_length=1, max_length=20)
    timeframes: list[str] = Field(min_length=1)
    decision_timeframe: str


class StrategyIn(BaseModel):
    enabled: bool
    params: dict[str, float | int | bool] = {}


class BacktestIn(BaseModel):
    symbol: str = "BTC/USDT"
    timeframe: str = "15m"
    bars: int = Field(3000, ge=500, le=20000)
    initial_balance: float = Field(10_000, gt=0)
    fee: float = Field(0.001, ge=0, le=0.01)
    slippage_bps: float = Field(3, ge=0, le=100)
    allow_short: bool = False
    walk_forward: bool = False
    stress: bool = False


class TrainIn(BaseModel):
    symbol: str = "BTC/USDT"
    timeframe: str = "15m"
    horizon: int = Field(8, ge=1, le=96)
    bars: int = Field(5000, ge=1000, le=30000)


# --- app factory ---------------------------------------------------------------------------
def create_app(settings: Settings | None = None, db: Database | None = None, bus: EventBus | None = None) -> FastAPI:
    s = settings or get_settings()
    db = db or Database(s.database_url)
    bus = bus or EventBus(s.redis_url)
    limiter = RateLimiter()
    secret = s.jwt_secret.get_secret_value()
    if secret == "change-me" or len(secret) < 32:
        raise RuntimeError("JWT_SECRET must be a random string of 32+ characters (see .env.example)")
    bg: set[asyncio.Task] = set()

    app = FastAPI(title="Autonomous Trading System", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db, app.state.bus = db, bus
    if s.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins.split(","), allow_methods=["*"],
                           allow_headers=["Authorization", "Content-Type", "Idempotency-Key"])

    @app.on_event("startup")
    async def _startup() -> None:
        await db.create_all()
        if bus.redis is not None:
            t = asyncio.create_task(bus.listen())
            bg.add(t)
        bg.add(asyncio.create_task(prune_idempotency()))

    async def prune_idempotency() -> None:
        from sqlalchemy import delete
        while True:
            try:
                async with db.session() as ses, ses.begin():
                    await ses.execute(delete(IdempotencyRow).where(IdempotencyRow.created_at < datetime.now(timezone.utc) - timedelta(days=1)))
            except Exception:
                log.exception("idempotency prune failed")
            await asyncio.sleep(3600)

    @app.exception_handler(Exception)
    async def _err(request: Request, exc: Exception):
        eid = uuid.uuid4().hex[:8]
        log.exception("unhandled error %s on %s", eid, request.url.path)
        return JSONResponse({"error": "internal error", "id": eid}, status_code=500)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        ip = _ip(request)
        limit = 10 if path == "/api/auth/login" else s.rate_limit_per_minute
        if path.startswith("/api") and not limiter.allow(f"{ip}:{path == '/api/auth/login'}", limit):
            return JSONResponse({"error": "rate limit exceeded"}, status_code=429)
        idem_key = None
        if request.method in ("POST", "PUT", "DELETE") and path.startswith("/api") and path != "/api/auth/login":
            idem_key = request.headers.get("Idempotency-Key")
            if not idem_key or len(idem_key) > 100:
                return JSONResponse({"error": "Idempotency-Key header required"}, status_code=400)
            idem_key = f"{path}:{idem_key}"
            async with db.session() as ses:
                prev = await ses.get(IdempotencyRow, idem_key)
            if prev:
                return JSONResponse(prev.response, status_code=prev.status_code, headers={"Idempotent-Replay": "true"})
        resp = await call_next(request)
        if idem_key and resp.status_code < 500 and resp.status_code not in (401, 429):
            body = b"".join([c async for c in resp.body_iterator])
            try:
                async with db.session() as ses, ses.begin():
                    ses.add(IdempotencyRow(key=idem_key, status_code=resp.status_code, response=json.loads(body or b"null")))
            except Exception:   # concurrent duplicate: the first one wins
                pass
            resp = Response(body, status_code=resp.status_code, headers=dict(resp.headers), media_type=resp.media_type)
        resp.headers.update({"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                             "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
        return resp

    async def user(request: Request) -> str:
        h = request.headers.get("Authorization", "")
        u = auth.read_token(h[7:], secret) if h.startswith("Bearer ") else None
        if not u:
            raise HTTPException(401, "not authenticated")
        return u

    async def recheck(u: str, pw: str, request: Request) -> None:
        if not limiter.allow(f"{_ip(request)}:pw", 10) or not auth.verify_password(pw, s.admin_password_hash):
            await db.audit(u, "web", "password_recheck_failed", {}, _ip(request))
            raise HTTPException(403, "password confirmation failed")

    async def bump_config() -> None:
        c = await st.get_control(db)
        await st.update_control(db, config_version=c.get("config_version", 0) + 1)

    # --- public ------------------------------------------------------------------------------
    @app.get("/api/health")
    async def health():
        out: dict[str, Any] = {"api": "ok"}
        try:
            await db.ping()
            out["database"] = "ok"
        except Exception:
            out["database"] = "down"
        if bus.redis is not None:
            try:
                await bus.redis.ping()
                out["redis"] = "ok"
            except Exception:
                out["redis"] = "down"
        ws = await db.kv_get(st.WORKER_STATUS, {}) if out["database"] == "ok" else {}
        age = (time.time() * 1000 - ws.get("heartbeat_ms", 0)) / 1000 if ws else None
        out["worker"] = "ok" if age is not None and age < 30 else "stale"
        out["worker_heartbeat_age_s"] = age
        from paper_trading.experimental_control import STATUS_KEY
        experimental = await db.kv_get(STATUS_KEY, {}) if out["database"] == "ok" else {}
        research = await db.kv_get("research_prospective", {}) if out["database"] == "ok" else {}
        research_age = time.time() * 1000 - research.get("checked_ms", 0)
        out["research_review"] = "ok" if 0 <= research_age <= 75 * 60_000 else "stale"
        out["experimental"] = ("ok" if 0 <= time.time() * 1000 - experimental.get("heartbeat_ms", 0) < 60_000 else "stale")
        quote_age = time.time() * 1000 - experimental.get("quote_ms", 0)
        out["experimental_watch"] = {
            "feed": "ok" if 0 <= quote_age <= 15_000 else "stale",
            "clock": (experimental.get("clock") or {}).get("state", "unknown"),
            "protection": "unknown" if out["experimental"] != "ok" or "protection" not in experimental
            else "degraded" if experimental["protection"] else "ok",
            "daily_reports": experimental.get("daily_reports", "unknown"),
            "report_day": experimental.get("report_day"),
        }
        quotes = ws.get("protective_quotes") or {}
        out["paper_protection"] = (
            "unknown" if out["worker"] != "ok" or ws.get("mode") != "paper" or not quotes
            else "degraded" if any(q["issues"] for q in quotes.values())
            else "ok"
        )
        ok = out["database"] == "ok" and out.get("redis", "ok") == "ok"
        return JSONResponse(out, status_code=200 if ok else 503)

    @app.post("/api/auth/login")
    async def login(body: LoginIn, request: Request):
        ok = body.username == s.admin_username and auth.verify_password(body.password, s.admin_password_hash)
        await db.audit(body.username, "web", "login_ok" if ok else "login_failed", {}, _ip(request))
        if not ok:
            raise HTTPException(401, "invalid credentials")
        return {"token": auth.issue_token(body.username, secret, s.jwt_ttl_minutes), "expires_in": s.jwt_ttl_minutes * 60}

    # --- status / dashboard ------------------------------------------------------------------
    async def _status() -> dict:
        ws = await db.kv_get(st.WORKER_STATUS, {})
        age = (time.time() * 1000 - ws.get("heartbeat_ms", 0)) / 1000 if ws else None
        ctl = await st.get_control(db)
        rs = await db.kv_get(st.RISK_STATE, {})
        if rs.get("kill_switch"):
            bot = "stopped (kill switch)"
        elif rs.get("breaker"):
            bot = "halted (circuit breaker)"
        elif age is None or age > 30:
            bot = "offline"
        elif ctl.get("paused"):
            bot = "paused"
        else:
            bot = "running"
        return {"bot_state": bot, "mode": ws.get("mode", "paper"), "desired_mode": ctl.get("desired_mode"), "paper": ws.get("paper", True),
                "heartbeat_age_s": age, "market_data_age_s": ws.get("market_data_age_s"), "exchange": ws.get("exchange"),
                "market_type": ws.get("market_type"), "clock_offset_ms": ws.get("clock_offset_ms"), "resources": ws.get("resources"),
                "protective_quotes": ws.get("protective_quotes", {}),
                "risk_state": rs, "live_permission": await db.kv_get(st.LIVE_PERMISSION, {})}

    @app.get("/api/status")
    async def status(u: str = Depends(user)):
        return await _status()

    @app.get("/api/dashboard")
    async def dashboard(u: str = Depends(user), points: int = Query(500, le=5000)):
        stt = await _status()
        mode = stt["mode"]
        ws = await db.kv_get(st.WORKER_STATUS, {})
        day0 = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        async with db.session() as ses:
            closed = (await ses.execute(select(func.count(), func.coalesce(func.sum(PositionRow.pnl), 0.0), func.coalesce(func.sum(PositionRow.fees), 0.0))
                                        .where(PositionRow.mode == mode, PositionRow.status == "closed"))).one()
            today_pnls = (await ses.execute(select(PositionRow.pnl).where(PositionRow.mode == mode, PositionRow.status == "closed",
                                                                          PositionRow.closed_at >= day0))).scalars().all()
            open_rows = (await ses.execute(select(PositionRow).where(PositionRow.mode == mode, PositionRow.status == "open"))).scalars().all()
            eq = (await ses.execute(select(EquityRow).where(EquityRow.mode == mode).order_by(desc(EquityRow.ts)).limit(points))).scalars().all()
        syms = ws.get("symbols", {})
        positions = []
        unreal = 0.0
        for p in open_rows:
            px = (syms.get(p.symbol) or {}).get("price")
            u_pnl = ((px - p.entry_price) if p.direction == "long" else (p.entry_price - px)) * p.qty if px else None
            unreal += u_pnl or 0.0
            positions.append(_row(p) | {"mark_price": px, "unrealized_pnl": u_pnl})
        return {**stt, "equity": ws.get("equity"), "available": ws.get("free"), "exposure": ws.get("exposure"),
                "drawdown": ws.get("drawdown"), "realized_pnl": closed[1], "unrealized_pnl": unreal, "total_pnl": closed[1] + unreal,
                "fees_paid": closed[2], "closed_trades": closed[0],
                "today": {"trades": len(today_pnls), "pnl": sum(p or 0 for p in today_pnls), "wins": sum(1 for p in today_pnls if (p or 0) > 0),
                          "start_equity": stt["risk_state"].get("day_start_equity")},
                "positions": positions, "equity_curve": [{"t": r.ts.isoformat(), "v": r.equity} for r in reversed(eq)]}

    # --- history -----------------------------------------------------------------------------------
    @app.get("/api/trades")
    async def trades(u: str = Depends(user), mode: str | None = None, limit: int = Query(100, le=1000), offset: int = 0):
        mode = mode or (await _status())["mode"]
        async with db.session() as ses:
            rows = (await ses.execute(select(PositionRow).where(PositionRow.mode == mode).order_by(desc(PositionRow.opened_at))
                                      .limit(limit).offset(offset))).scalars().all()
        return [_row(r) for r in rows]

    @app.get("/api/orders")
    async def orders(u: str = Depends(user), limit: int = Query(100, le=1000)):
        async with db.session() as ses:
            rows = (await ses.execute(select(OrderRow).order_by(desc(OrderRow.id)).limit(limit))).scalars().all()
        return [_row(r) for r in rows]

    @app.get("/api/decisions")
    async def decisions(u: str = Depends(user), symbol: str | None = None, limit: int = Query(50, le=500)):
        q = select(DecisionRow).order_by(desc(DecisionRow.id)).limit(limit)
        if symbol:
            q = q.where(DecisionRow.symbol == symbol)
        async with db.session() as ses:
            return [_row(r) for r in (await ses.execute(q)).scalars().all()]

    @app.get("/api/audit")
    async def audit(u: str = Depends(user), limit: int = Query(100, le=1000)):
        async with db.session() as ses:
            return [_row(r) for r in (await ses.execute(select(AuditRow).order_by(desc(AuditRow.id)).limit(limit))).scalars().all()]

    # --- market analysis ------------------------------------------------------------------------
    @app.get("/api/market/candles")
    async def candles(u: str = Depends(user), symbol: str = "BTC/USDT", tf: str = "15m", limit: int = Query(300, le=1000)):
        if tf not in TIMEFRAMES:
            raise HTTPException(400, "bad timeframe")
        cfg = await st.get_settings(db, s)
        raw = await db.load_candles(cfg["exchange_id"], symbol, tf, max(limit, 250) + 200)
        if raw.empty:
            return {"symbol": symbol, "timeframe": tf, "candles": [], "note": "no stored data yet for this symbol/timeframe"}
        df = ta.compute_all(raw)
        tail = df.tail(limit)
        cols = ["open", "high", "low", "close", "volume", "ema21", "ema50", "bb_up", "bb_mid", "bb_lo", "vwap", "rsi", "macd", "macd_signal", "macd_hist", "atr", "adx", "stoch_k", "stoch_d", "obv"]
        rows = [{"t": int(ts_) // 1000, **{c: (None if v != v else round(float(v), 8)) for c, v in zip(cols, vals)}}
                for ts_, vals in zip(tail["ts"], tail[cols].to_numpy())]
        return {"symbol": symbol, "timeframe": tf, "candles": rows, "levels": ta.support_resistance(df.tail(200)),
                "volume_profile": ta.volume_profile(df.tail(200)), "patterns": patterns.summarize(df) if len(df) > 60 else {}}

    @app.get("/api/market/analysis")
    async def analysis(u: str = Depends(user)):
        ws = await db.kv_get(st.WORKER_STATUS, {})
        return {"symbols": ws.get("symbols", {}), "decision_timeframe": (await st.get_settings(db, s))["decision_timeframe"]}

    # --- strategies & backtests ------------------------------------------------------------------
    @app.get("/api/strategies")
    async def strategies(u: str = Depends(user)):
        cfg = await db.kv_get(st.STRATEGIES, {})
        out = []
        for name, cls in ALL_STRATEGIES.items():
            c = cfg.get(name, {})
            out.append({"name": name, "description": cls.description, "enabled": c.get("enabled", True),
                        "params": {**cls.default_params, **c.get("params", {})}, "default_params": cls.default_params,
                        "regime_fit": {str(k): v for k, v in cls.regime_fit.items()}})
        return {"strategies": out, "decision_config": {**st.decision_defaults(), **(await db.kv_get(st.DECISION, {}))}}

    @app.put("/api/strategies/{name}")
    async def set_strategy(name: str, body: StrategyIn, request: Request, u: str = Depends(user)):
        if name not in ALL_STRATEGIES:
            raise HTTPException(404, "unknown strategy")
        unknown = set(body.params) - set(ALL_STRATEGIES[name].default_params)
        if unknown:
            raise HTTPException(400, f"unknown params {sorted(unknown)}")
        cfg = await db.kv_get(st.STRATEGIES, {})
        cfg[name] = body.model_dump()
        await db.kv_set(st.STRATEGIES, cfg)
        await bump_config()
        await db.audit(u, "web", "strategy_updated", {"name": name, **body.model_dump()}, _ip(request))
        return {"ok": True}

    @app.put("/api/decision-config")
    async def set_decision(request: Request, body: dict = Body(...), u: str = Depends(user)):
        try:
            cfg = DecisionConfig(**{**st.decision_defaults(), **body})
        except TypeError as e:
            raise HTTPException(400, str(e))
        if cfg.min_agree < 1 or cfg.min_score <= 0:
            raise HTTPException(400, "min_agree >= 1 and min_score > 0 required")
        from dataclasses import asdict
        await db.kv_set(st.DECISION, asdict(cfg))
        await bump_config()
        await db.audit(u, "web", "decision_config_updated", asdict(cfg), _ip(request))
        return {"ok": True}

    async def _history(symbol: str, tf: str, bars: int):
        from backtesting.data import load_history
        cfg = await st.get_settings(db, s)
        ad = data_adapter(s.model_copy(update={"exchange_id": cfg["exchange_id"], "market_type": cfg["market_type"]}))
        try:
            return await load_history(ad, db, cfg["exchange_id"], symbol, tf, bars), cfg
        finally:
            await ad.close()

    @app.post("/api/backtests")
    async def start_backtest(body: BacktestIn, request: Request, u: str = Depends(user)):
        if body.timeframe not in TIMEFRAMES:
            raise HTTPException(400, "bad timeframe")
        async with db.session() as ses, ses.begin():
            row = BacktestRow(params=body.model_dump())
            ses.add(row)
            await ses.flush()
            bid = row.id

        async def job():
            from backtesting.engine import BacktestConfig, run_with_baselines, stress, walk_forward
            try:
                raw, _ = await _history(body.symbol, body.timeframe, body.bars)
                if len(raw) < 500:
                    raise ValueError(f"only {len(raw)} candles available")
                cfg = BacktestConfig(symbol=body.symbol, timeframe=body.timeframe, initial_balance=body.initial_balance, fee=body.fee,
                                     slippage_bps=body.slippage_bps, allow_short=body.allow_short,
                                     higher_timeframes=[t for t in ("1h", "4h", "1d") if TF_SECONDS[t] > TF_SECONDS[body.timeframe]][:2],
                                     strategies=await db.kv_get(st.STRATEGIES, {}),
                                     decision=await db.kv_get(st.DECISION, {}))
                res = await asyncio.to_thread(run_with_baselines, raw, cfg)
                if body.walk_forward:
                    res["walk_forward"] = await asyncio.to_thread(walk_forward, raw, cfg)
                if body.stress:
                    res["stress"] = await asyncio.to_thread(stress, raw, cfg)
                status, err = "done", None
            except Exception as e:
                log.exception("backtest %s failed", bid)
                res, status, err = None, "failed", str(e)[:500]
            async with db.session() as ses, ses.begin():
                r = await ses.get(BacktestRow, bid)
                r.status, r.result, r.error = status, json.loads(json.dumps(res, default=float)) if res else None, err
            await bus.publish("backtest_finished", {"id": bid, "status": status})

        t = asyncio.create_task(job())
        bg.add(t)
        t.add_done_callback(bg.discard)
        await db.audit(u, "web", "backtest_started", body.model_dump(), _ip(request))
        return {"id": bid, "status": "running"}

    @app.get("/api/backtests")
    async def list_backtests(u: str = Depends(user)):
        async with db.session() as ses:
            rows = (await ses.execute(select(BacktestRow).order_by(desc(BacktestRow.id)).limit(50))).scalars().all()
        return [{"id": r.id, "created_at": r.created_at.isoformat(), "params": r.params, "status": r.status, "error": r.error,
                 "metrics": (r.result or {}).get("metrics"), "beats_baselines": (r.result or {}).get("beats_baselines")} for r in rows]

    @app.get("/api/backtests/{bid}")
    async def get_backtest(bid: int, u: str = Depends(user)):
        async with db.session() as ses:
            r = await ses.get(BacktestRow, bid)
        if not r:
            raise HTTPException(404, "not found")
        return _row(r)

    # --- risk --------------------------------------------------------------------------------------
    @app.get("/api/risk")
    async def risk(u: str = Depends(user)):
        ws = await db.kv_get(st.WORKER_STATUS, {})
        limits = await st.get_limits(db)
        confirmed = await db.kv_get(st.RISK_CONFIRMED)
        rs = await db.kv_get(st.RISK_STATE, {})
        warnings = [e for e in rs.get("events", [])][-20:]
        eq = ws.get("equity") or 0
        return {"limits": limits.model_dump(), "hard_caps": {"max_leverage": s.hard_max_leverage, "max_risk_per_trade": s.hard_max_risk_per_trade},
                "confirmed": bool(confirmed and confirmed.get("limits") == limits.model_dump()), "confirmed_info": confirmed,
                "state": rs, "equity": eq, "drawdown": ws.get("drawdown"), "exposure": ws.get("exposure"),
                "exposure_pct": (ws.get("exposure") or 0) / eq if eq else None, "warnings": warnings}

    @app.put("/api/risk/limits")
    async def set_limits(body: LimitsIn, request: Request, u: str = Depends(user)):
        old = await st.get_limits(db)
        if body.limits.max_leverage > s.hard_max_leverage or body.limits.max_risk_per_trade > s.hard_max_risk_per_trade:
            raise HTTPException(400, "exceeds hard caps set in the server environment")
        loose = loosened_fields(old, body.limits)
        if loose:
            if not body.confirm_loosen:
                raise HTTPException(409, f"these changes increase risk: {loose}; resend with confirm_loosen and password")
            await recheck(u, body.password, request)
        await db.kv_set(st.RISK_LIMITS, body.limits.model_dump())
        await bump_config()
        await db.audit(u, "web", "risk_limits_updated", {"loosened": loose, "limits": body.limits.model_dump()}, _ip(request))
        await bus.publish("risk_limits_changed", {"by": u, "loosened": loose}, "warning" if loose else "info")
        return {"ok": True, "loosened": loose}

    @app.post("/api/risk/confirm")
    async def confirm_limits(body: PasswordIn, request: Request, u: str = Depends(user)):
        await recheck(u, body.password, request)
        limits = await st.get_limits(db)
        await db.kv_set(st.RISK_CONFIRMED, {"by": u, "at": datetime.now(timezone.utc).isoformat(), "limits": limits.model_dump()})
        await db.audit(u, "web", "risk_limits_confirmed", limits.model_dump(), _ip(request))
        return {"ok": True}

    @app.post("/api/risk/kill")
    async def kill(request: Request, body: dict = Body(default={}), u: str = Depends(user)):
        reason = str(body.get("reason") or "manual emergency stop")[:200]
        await st.update_control(db, kill={"requested": True, "reason": reason, "by": u}, paused=True)
        await db.audit(u, "web", "kill_switch_requested", {"reason": reason}, _ip(request))
        await bus.publish("kill_requested", {"by": u, "reason": reason}, "critical")
        return {"ok": True}

    @app.post("/api/risk/reset")
    async def reset(body: PasswordIn, request: Request, u: str = Depends(user)):
        await recheck(u, body.password, request)
        await st.update_control(db, reset={"requested": True, "by": u})
        await db.audit(u, "web", "risk_reset_requested", {}, _ip(request))
        return {"ok": True, "note": "worker applies the reset within a few seconds; trading stays paused until resumed"}

    @app.post("/api/control/{action}")
    async def control(action: str, request: Request, u: str = Depends(user)):
        if action not in ("pause", "resume"):
            raise HTTPException(404, "unknown action")
        await st.update_control(db, paused=action == "pause")
        await db.audit(u, "web", f"trading_{action}", {}, _ip(request))
        await bus.publish(f"trading_{action}d", {"by": u})
        return {"ok": True}

    @app.post("/api/positions/{pid}/close")
    async def close_position(pid: int, request: Request, u: str = Depends(user)):
        reqs = await db.kv_get("close_requests", [])
        await db.kv_set("close_requests", reqs + [{"id": pid, "by": u}])
        await db.audit(u, "web", "manual_close_requested", {"position": pid}, _ip(request))
        return {"ok": True}

    # --- modes ------------------------------------------------------------------------------------------
    @app.get("/api/mode/preflight")
    async def mode_preflight(mode: Mode, u: str = Depends(user)):
        return await preflight(db, s, mode)

    @app.post("/api/mode")
    async def set_mode(body: ModeIn, request: Request, u: str = Depends(user)):
        if body.mode == Mode.BACKTEST:
            raise HTTPException(400, "backtesting runs from the Strategies page")
        if body.mode == Mode.PAPER:
            await st.update_control(db, desired_mode="paper")
            await db.audit(u, "web", "mode_requested", {"mode": "paper"}, _ip(request))
            return {"ok": True}
        await recheck(u, body.password, request)
        if body.mode == Mode.LIVE:
            if body.confirmation.strip() != CONFIRM_PHRASE:
                raise HTTPException(400, f"type the confirmation phrase exactly: {CONFIRM_PHRASE}")
            await db.kv_set(st.LIVE_PERMISSION, {"granted": True, "by": u, "at": datetime.now(timezone.utc).isoformat(), "revoked": False})
        pf = await preflight(db, s, body.mode)
        if not pf["ok"]:
            if body.mode == Mode.LIVE:
                await db.kv_set(st.LIVE_PERMISSION, {"granted": False, "revoked": True, "revoked_reason": "pre-flight failed"})
            await db.audit(u, "web", "mode_refused", {"mode": str(body.mode), "preflight": pf}, _ip(request))
            raise HTTPException(409, json.dumps(pf))
        await st.update_control(db, desired_mode=str(body.mode))
        await db.audit(u, "web", "mode_requested", {"mode": str(body.mode)}, _ip(request))
        await bus.publish("mode_requested", {"mode": str(body.mode), "by": u}, "warning")
        return {"ok": True, "preflight": pf}

    @app.post("/api/mode/revoke-live")
    async def revoke_live(request: Request, u: str = Depends(user)):
        await db.kv_set(st.LIVE_PERMISSION, {"granted": False, "revoked": True, "revoked_reason": f"revoked by {u}"})
        await st.update_control(db, desired_mode="paper")
        await db.audit(u, "web", "live_revoked", {}, _ip(request))
        return {"ok": True}

    # --- settings ----------------------------------------------------------------------------------
    @app.get("/api/settings")
    async def get_settings_(u: str = Depends(user)):
        tg = await db.kv_get(st.TELEGRAM, {})
        return {"market": await st.get_settings(db, s), "available_timeframes": list(TIMEFRAMES),
                "supported_exchanges": ["okx", "binance", "bybit"],
                "keys": {"live": {"api_key": mask(s.exchange_api_key), "secret": mask(s.exchange_api_secret), "password": mask(s.exchange_api_password)},
                         "testnet": {"api_key": mask(s.testnet_api_key), "secret": mask(s.testnet_api_secret), "password": mask(s.testnet_api_password)}},
                "keys_note": "API keys are read only from the server .env file and are never sent to the browser or Telegram.",
                "telegram": {"bot_configured": s.telegram_bot_token is not None, "env_allowed_ids": sorted(s.telegram_ids),
                             "panel_allowed_ids": tg.get("allowed_ids", []), "notify": tg.get("notify", {"trades": True, "errors": True, "risk": True, "decisions": False})},
                "live_trading_allowed_env": s.live_trading_allowed}

    @app.put("/api/settings")
    async def put_settings(body: SettingsIn, request: Request, u: str = Depends(user)):
        bad_tf = [t for t in body.timeframes + [body.decision_timeframe] if t not in TIMEFRAMES]
        if bad_tf:
            raise HTTPException(400, f"unknown timeframes {bad_tf}")
        ad = data_adapter(s.model_copy(update={"exchange_id": body.exchange_id, "market_type": body.market_type}))
        try:
            for sym in body.symbols:
                await ad.market_info(sym)
        except (ExchangeError, ExchangeUnavailable, AttributeError) as e:
            raise HTTPException(400, f"validation against {body.exchange_id} failed: {e}")
        finally:
            await ad.close()
        await db.kv_set(st.SETTINGS, body.model_dump())
        await bump_config()
        await db.audit(u, "web", "settings_updated", body.model_dump(), _ip(request))
        return {"ok": True}

    @app.put("/api/settings/telegram")
    async def put_telegram(request: Request, body: dict = Body(...), u: str = Depends(user)):
        try:
            ids = sorted({int(x) for x in body.get("allowed_ids", [])})
        except (TypeError, ValueError):
            raise HTTPException(400, "allowed_ids must be numeric Telegram user ids")
        notify = {k: bool(v) for k, v in (body.get("notify") or {}).items() if k in ("trades", "errors", "risk", "decisions")}
        await db.kv_set(st.TELEGRAM, {"allowed_ids": ids, "notify": notify})
        await db.audit(u, "web", "telegram_updated", {"allowed_ids": ids, "notify": notify}, _ip(request))
        return {"ok": True}

    @app.post("/api/settings/keys/check")
    async def check_keys(request: Request, body: dict = Body(...), u: str = Depends(user)):
        mode = Mode(body.get("mode", "testnet"))
        if mode not in (Mode.TESTNET, Mode.LIVE):
            raise HTTPException(400, "mode must be testnet or live")
        try:
            ad = build_adapter(s, mode)
        except ExchangeError as e:
            return {"ok": False, "detail": str(e)}
        try:
            perm = await ad.check_key_permissions()
            bal = await ad.fetch_balance()
            res = {"ok": perm["can_withdraw"] is False, "permissions": perm, "assets": len(bal),
                   "detail": "OK: key cannot withdraw" if perm["can_withdraw"] is False else "REFUSED: key may withdraw funds or permission unknown"}
        except (ExchangeError, ExchangeUnavailable) as e:
            res = {"ok": False, "detail": str(e)[:300]}
        finally:
            await ad.close()
        await db.audit(u, "web", "keys_checked", {"mode": str(mode), "ok": res["ok"]}, _ip(request))
        return res

    # --- machine learning ----------------------------------------------------------------------------
    @app.get("/api/ml/models")
    async def models(u: str = Depends(user)):
        async with db.session() as ses:
            return [_row(r) for r in (await ses.execute(select(ModelRow).order_by(desc(ModelRow.id)).limit(50))).scalars().all()]

    @app.post("/api/ml/train")
    async def train_model(body: TrainIn, request: Request, u: str = Depends(user)):
        async def job():
            from machine_learning.model import train
            try:
                raw, _ = await _history(body.symbol, body.timeframe, body.bars)
                name = f"{body.symbol.replace('/', '')}_{body.timeframe}_h{body.horizon}_{int(time.time())}"
                res = await asyncio.to_thread(train, raw, body.horizon, f"{s.data_dir}/models", name)
                async with db.session() as ses, ses.begin():
                    ses.add(ModelRow(symbol=body.symbol, timeframe=body.timeframe, path=res.path, metrics=res.metrics))
                await bus.publish("model_trained", {"symbol": body.symbol, "passes": res.metrics["passes"], "verdict": res.metrics["verdict"]})
            except Exception as e:
                log.exception("training failed")
                await bus.publish("model_training_failed", {"error": str(e)[:300]}, "warning")
        t = asyncio.create_task(job())
        bg.add(t)
        t.add_done_callback(bg.discard)
        await db.audit(u, "web", "model_training_started", body.model_dump(), _ip(request))
        return {"ok": True, "note": "training runs in the background; the model is stored as a candidate"}

    @app.post("/api/ml/models/{mid}/{action}")
    async def model_action(mid: int, action: str, request: Request, body: PasswordIn | None = None, u: str = Depends(user)):
        if action not in ("approve", "reject", "retire"):
            raise HTTPException(404, "unknown action")
        async with db.session() as ses, ses.begin():
            m = await ses.get(ModelRow, mid)
            if not m:
                raise HTTPException(404, "not found")
            if action == "approve":
                if not m.metrics.get("passes"):
                    raise HTTPException(409, "model did not pass the independent test-set check; approval refused")
                await recheck(u, body.password if body else "", request)
                for other in (await ses.execute(select(ModelRow).where(ModelRow.symbol == m.symbol, ModelRow.timeframe == m.timeframe,
                                                                       ModelRow.status == "approved"))).scalars():
                    other.status = "retired"
                m.status, m.approved_by, m.approved_at = "approved", u, datetime.now(timezone.utc)
            else:
                m.status = "rejected" if action == "reject" else "retired"
        await db.audit(u, "web", f"model_{action}", {"model": mid}, _ip(request))
        return {"ok": True}

    # --- strategy research lab -------------------------------------------------------------------
    def _exp_brief(r: ResearchExperiment) -> dict:
        res = r.result or {}
        pick = lambda m: {k: (m or {}).get(k) for k in ("total_return", "profit_factor", "sharpe", "max_drawdown", "trades", "win_rate")} if m else None
        return {"id": r.id, "created_at": r.created_at.isoformat(), "strategy": r.strategy, "symbol": r.symbol, "timeframe": r.timeframe,
                "market": r.market, "status": r.status, "stage": r.stage, "n_trials": r.n_trials, "params": r.params,
                "dev": pick(res.get("dev")), "validation": pick(res.get("validation")), "holdout": pick(res.get("holdout")),
                "oos": pick(res.get("oos")), "reasons": r.reasons, "approval": r.approval,
                "regimes": ((res.get("checks") or {}).get("regimes") or {}).get("allowed", []), "duration_s": r.duration_s}

    @app.get("/api/research/summary")
    async def research_summary(u: str = Depends(user)):
        from research import engine as E
        from research.runner import STATUS_KEY, summary
        return {"summary": await summary(db), "status": await db.kv_get(STATUS_KEY, {}),
                "ml_study": await db.kv_get("research_ml_study"), "orderbook_study": await db.kv_get("research_orderbook_study"),
                "small_capital": await db.kv_get("research_small_capital"),
                "criteria": {k: getattr(E, k) for k in dir(E) if k.isupper() and isinstance(getattr(E, k), (int, float))}}

    @app.get("/api/fixed-time")
    async def fixed_time_status(symbol: str = "BTC-USDT", horizon: int = 60, u: str = Depends(user)):
        import sqlite3
        from pathlib import Path
        from research.fixed_time import HORIZONS, SYMBOLS, database_path
        from research.fixed_time_models import summary

        if symbol not in SYMBOLS or horizon not in HORIZONS:
            raise HTTPException(400, "Unsupported fixed-time instrument or horizon")
        root = Path(s.data_dir).resolve()
        if not database_path(root).is_file():
            return {"enabled": False, "symbols": SYMBOLS, "horizons": HORIZONS}
        try:
            return {"enabled": True, **await asyncio.to_thread(summary, root, symbol, horizon)}
        except sqlite3.OperationalError as exc:
            raise HTTPException(503, "Fixed-time data temporarily unavailable") from exc

    @app.get("/api/fixed-time/lab")
    async def fixed_time_lab(symbol: str = "BTC-USDT", u: str = Depends(user)):
        import sqlite3
        from pathlib import Path
        from research.fixed_time import SYMBOLS, database_path
        from research.fixed_lab_ops import summary_lab

        if symbol not in SYMBOLS:
            raise HTTPException(400, "Unsupported Fixed Time instrument")
        root = Path(s.data_dir).resolve()
        if not database_path(root).is_file():
            return {"enabled": False}
        try:
            return await asyncio.to_thread(summary_lab, root, symbol)
        except sqlite3.OperationalError as exc:
            raise HTTPException(503, "Fixed-time laboratory data temporarily unavailable") from exc

    @app.get("/api/fixed-time/predictive")
    async def fixed_time_predictive(u: str = Depends(user)):
        import sqlite3
        from pathlib import Path
        from research.predictive.report import summary

        try:
            return await asyncio.to_thread(summary, Path(s.data_dir).resolve())
        except sqlite3.OperationalError as exc:
            raise HTTPException(503, "Predictive shadow data temporarily unavailable") from exc

    @app.get("/api/fixed-time/predictive/growth")
    async def fixed_time_predictive_growth(u: str = Depends(user)):
        from research.predictive.report import GROWTH, STAGE40, STAGE41, _json

        # static Monte Carlo and stage 40 summaries: polled rarely, kept out of the 5-second payload
        return {**(_json(GROWTH) or {}), "stage40": _json(STAGE40), "stage41": _json(STAGE41)}

    @app.get("/api/fixed-time/event-contracts")
    async def fixed_time_event_contracts(u: str = Depends(user)):
        from research.predictive.report import EC43_STATUS, EC44_STATUS, EC_STATUS, STAGE42, STAGE43, STAGE44, _json

        # stage 42/43/44 shadow agents (live, virtual) and the study summaries; read-only
        data = Path(s.data_dir).resolve()
        return {"status": _json(data / EC_STATUS), "study": _json(data / STAGE42.name) or _json(STAGE42),
                "stage43": _json(data / EC43_STATUS), "study43": _json(data / STAGE43.name) or _json(STAGE43),
                "stage44": _json(data / EC44_STATUS), "study44": _json(data / STAGE44.name) or _json(STAGE44)}

    @app.get("/api/fixed-time/health")
    async def fixed_time_health(u: str = Depends(user)):
        from research.predictive.report import _json

        # stage 45 System Health & Research Progress, written by health45 inside diag42; read-only
        data = Path(s.data_dir).resolve()
        return {"status": _json(data / "health45_status.json"), "reports": _json(data / "health45_reports.json")}

    @app.get("/api/research/experiments")
    async def research_experiments(u: str = Depends(user), status: str | None = None, strategy: str | None = None,
                                   stage: str | None = None, limit: int = Query(200, le=2000), offset: int = 0):
        q = select(ResearchExperiment).order_by(desc(ResearchExperiment.id))
        if status:
            q = q.where(ResearchExperiment.status == status)
        if strategy:
            q = q.where(ResearchExperiment.strategy == strategy)
        if stage:
            q = q.where(ResearchExperiment.stage == stage)
        async with db.session() as ses:
            return [_exp_brief(r) for r in (await ses.execute(q.limit(limit).offset(offset))).scalars()]

    @app.get("/api/research/experiments/{eid}")
    async def research_experiment(eid: int, u: str = Depends(user)):
        async with db.session() as ses:
            r = await ses.get(ResearchExperiment, eid)
            if not r:
                raise HTTPException(404, "not found")
            trials = (await ses.execute(select(ResearchTrial).where(ResearchTrial.experiment_id == eid)
                                        .order_by(ResearchTrial.number))).scalars().all()
        return {**_exp_brief(r), "result": r.result,
                "trials": [{"number": t.number, "score": t.score, "params": t.params,
                            "dev_return": (t.dev or {}).get("total_return"), "dev_trades": (t.dev or {}).get("trades")} for t in trials]}

    @app.post("/api/research/experiments/{eid}/{action}")
    async def research_action(eid: int, action: str, request: Request, body: PasswordIn | None = None, u: str = Depends(user)):
        if action not in ("approve", "retire"):
            raise HTTPException(404, "unknown action")
        async with db.session() as ses, ses.begin():
            r = await ses.get(ResearchExperiment, eid)
            if not r:
                raise HTTPException(404, "not found")
            if action == "approve":
                if r.status != "passed":
                    raise HTTPException(409, "experiment did not pass independent validation; approval refused")
                await recheck(u, body.password if body else "", request)
                r.approval = "approved"
                r.approved_regimes = r.result["checks"]["regimes"]["allowed"]
            else:
                r.approval = "retired"
        await db.audit(u, "web", f"research_{action}", {"experiment": eid}, _ip(request))
        return {"ok": True}

    # --- forward tests & small capital challenge (isolated research paper accounts) ------------------
    @app.get("/api/experimental")
    async def experimental_overview(u: str = Depends(user)):
        from paper_trading.experimental_control import overview
        return await overview(db)

    @app.post("/api/experimental/start")
    async def experimental_start(request: Request, body: PasswordIn, u: str = Depends(user)):
        from paper_trading.experimental_control import start_run
        await recheck(u, body.password, request)
        try:
            result = await start_run(db, s)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        await db.audit(u, "web", "experimental_start", {"run": result["run"]}, _ip(request))
        return result

    @app.post("/api/experimental/{run}/control/{action}")
    async def experimental_control(run: int, action: str, request: Request, body: PasswordIn, u: str = Depends(user)):
        from paper_trading.experimental_control import request_control
        await recheck(u, body.password, request)
        try:
            result = await request_control(db, run, action)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        await db.audit(u, "web", "experimental_control", {"run": run, "action": action}, _ip(request))
        return result

    @app.get("/api/experimental/{run}/report")
    async def experimental_report(run: int, u: str = Depends(user)):
        from paper_trading.experimental_control import report
        result = await report(db, run)
        if not result["accounts"]:
            raise HTTPException(404, "experimental run not found")
        return JSONResponse(result, headers={"Content-Disposition": f'attachment; filename="experimental-{run}.json"'})

    @app.get("/api/experimental/{run}/activity")
    async def experimental_activity(run: int, u: str = Depends(user)):
        from paper_trading.activity import activity, intelligence_summary, recent_signals, report_prefix
        review = await db.kv_get("research_prospective", {})
        return {"run": run, **await activity(db, run), "recent_signals": await recent_signals(db, run),
                "intelligence": await intelligence_summary(db, run),
                "research": review if review.get("run") == run else None,
                "daily": sorted((await db.kv_prefix(report_prefix(run))).values(), key=lambda day: day["day"])}

    def _acc(a: VirtualAccount) -> dict:
        return {"id": a.id, "kind": a.kind, "name": a.name, "profile": a.profile, "run": a.run, "experiment_id": a.experiment_id,
                "status": a.status, "started_at": a.started_at.isoformat(), "start_balance": a.start_balance, "cash": a.cash,
                "position": a.position, "stats": a.stats, "config": a.config, "config_hash": a.config_hash, "version": a.version,
                "state": {k: v for k, v in (a.state or {}).items() if k != "risk"},
                "risk": {k: (a.state or {}).get("risk", {}).get(k) for k in ("breaker", "breaker_reason", "peak_equity")}}

    async def _accounts(kind: str) -> list[VirtualAccount]:
        async with db.session() as ses:
            return list((await ses.execute(select(VirtualAccount).where(VirtualAccount.kind == kind)
                                           .order_by(VirtualAccount.id))).scalars())

    @app.get("/api/challenge")
    async def challenge_overview(u: str = Depends(user)):
        accs = await _accounts("challenge")
        run = max((a.run for a in accs), default=0)
        cur = [a for a in accs if a.run == run]
        async with db.session() as ses:
            pred = (await ses.execute(select(Prediction).order_by(desc(Prediction.id)).limit(30))).scalars().all()
        return {"run": run, "profiles": [_acc(a) for a in cur], "forward": [_acc(a) for a in await _accounts("forward")],
                "predictions": [{"id": p.id, "ts": p.ts, "source": p.source, "symbol": p.symbol, "direction": p.direction, "price": p.price,
                                 "prob": p.prob, "traded": p.traded, "reason": p.reason, "realized": p.realized} for p in pred],
                "forecast_quality": await db.kv_get("research_predictions", []),
                "reachability": await db.kv_get("research_reachability", {}),
                "agent": {"status": await db.kv_get("research_status", {}), "live": await db.kv_get("research_live_status", {}),
                          "hypotheses": await db.kv_get("research_hypotheses", {}), "sources": await db.kv_get("research_alt_sources", []),
                          "alt_study": await db.kv_get("research_alt_study", {}), "data_quality": await db.kv_get("research_data_quality", {})}}

    @app.get("/api/virtual/{aid}")
    async def virtual_account(aid: int, u: str = Depends(user), events: int = Query(300, le=5000)):
        async with db.session() as ses:
            a = await ses.get(VirtualAccount, aid)
            if not a:
                raise HTTPException(404, "not found")
            trades = (await ses.execute(select(VirtualTrade).where(VirtualTrade.account_id == aid).order_by(desc(VirtualTrade.id)))).scalars().all()
            evs = (await ses.execute(select(VirtualEvent).where(VirtualEvent.account_id == aid, VirtualEvent.kind != "equity")
                                     .order_by(desc(VirtualEvent.id)).limit(events))).scalars().all()
            eq = (await ses.execute(select(VirtualEvent.ts, VirtualEvent.detail).where(VirtualEvent.account_id == aid, VirtualEvent.kind == "equity")
                                    .order_by(VirtualEvent.ts))).all()
        return {**_acc(a), "trades": [{"id": t.id, "symbol": t.symbol, "direction": t.direction, "qty": t.qty, "entry_ts": t.entry_ts,
                                       "entry_price": t.entry_price, "exit_ts": t.exit_ts, "exit_price": t.exit_price, "fees": t.fees,
                                       "slippage_cost": t.slippage_cost, "pnl": t.pnl, "reason_open": t.reason_open,
                                       "reason_close": t.reason_close, "detail": t.detail} for t in trades],
                "events": [{"ts": e.ts, "kind": e.kind, "detail": e.detail} for e in evs],
                "equity": [{"ts": ts, "equity": d.get("equity")} for ts, d in eq]}

    @app.post("/api/challenge/start")
    async def challenge_start(request: Request, body: PasswordIn, u: str = Depends(user)):
        """New $10 attempt for all profiles (no top-up of a running one: the old run is stopped, not refilled)."""
        await recheck(u, body.password, request)
        from research import challenge
        accs = await _accounts("challenge")
        async with db.session() as ses, ses.begin():
            for a in accs:
                if a.status == "running":
                    if a.position:
                        raise HTTPException(409, "existing validated challenge still has an open virtual position")
                    a.status = "stopped"
                    await ses.merge(a)
        ids = await challenge.start_run(db, get_settings(), max((a.run for a in accs), default=0) + 1)
        await db.audit(u, "web", "challenge_start", {"accounts": ids}, _ip(request))
        return {"ok": True, "accounts": ids}

    # --- websocket events --------------------------------------------------------------------------
    @app.websocket("/api/ws")
    async def ws(sock: WebSocket, token: str = ""):
        if not auth.read_token(token, secret):
            await sock.close(code=4401)
            return
        await sock.accept()
        q = bus.subscribe()
        try:
            while True:
                try:
                    evt = await asyncio.wait_for(q.get(), timeout=25)
                    await sock.send_json(evt)
                except asyncio.TimeoutError:
                    await sock.send_json({"kind": "ping"})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            bus.unsubscribe(q)

    @app.get("/api/metrics")
    async def metrics(u: str = Depends(user)):
        """Prometheus text format."""
        ws = await db.kv_get(st.WORKER_STATUS, {})
        rs = await db.kv_get(st.RISK_STATE, {})
        lines = [f"ats_equity {ws.get('equity') or 0}", f"ats_exposure {ws.get('exposure') or 0}",
                 f"ats_drawdown {ws.get('drawdown') or 0}", f"ats_breaker {int(bool(rs.get('breaker')))}",
                 f"ats_kill_switch {int(bool(rs.get('kill_switch')))}",
                 f"ats_heartbeat_age_seconds {(time.time() * 1000 - ws.get('heartbeat_ms', 0)) / 1000 if ws else -1}"]
        return Response("\n".join(lines) + "\n", media_type="text/plain")

    # SPA bundle (single-process/dev); in production Caddy serves it and proxies /api
    from pathlib import Path
    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if dist.is_dir():
        from fastapi.responses import FileResponse
        from fastapi.staticfiles import StaticFiles
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str):
            if path.startswith("api"):
                raise HTTPException(404, "not found")
            return FileResponse(dist / "index.html")

    return app
