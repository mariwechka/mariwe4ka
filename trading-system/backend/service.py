"""Trading worker: ties market data, strategies, decision, risk and execution together.

Start-up order: DB -> resolve mode (live/testnet only if pre-flight passes, else paper)
-> recover in-flight orders -> reconcile positions -> start data -> loops.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from datetime import datetime, timezone

from sqlalchemy import select

from core.config import Settings
from core.events import EventBus
from core.types import TF_SECONDS, Action, Decision, Direction, MarketSnapshot, Mode, Position, now_ms
from database.models import DecisionRow, EquityRow, ModelRow
from database.session import Database
from decision_engine.engine import DataQuality, DecisionEngine
from exchange_adapters.base import ExchangeError, ExchangeUnavailable
from exchange_adapters.factory import build_adapter
from execution_engine.engine import ExecutionEngine
from indicators import patterns, ta
from machine_learning.model import Predictor
from market_data.collector import MarketDataCollector
from market_data.quality import validate_snapshot
from monitoring.health import resources
from paper_trading.simulator import PaperExchange
from risk_management.engine import RiskEngine, RiskState
from strategies.base import StrategyContext
from research import regime as market_state
from strategies.library import build as build_strategies
from strategies.validated import exit_signal, load_approved, select_for
from . import state as st
from .live_gate import preflight

log = logging.getLogger(__name__)


class TradingService:
    def __init__(self, settings: Settings, db: Database, bus: EventBus) -> None:
        self.s, self.db, self.bus = settings, db, bus
        self.mode = Mode.PAPER
        self.adapter = None
        self.collector: MarketDataCollector | None = None
        self.risk: RiskEngine | None = None
        self.execution: ExecutionEngine | None = None
        self.cfg: dict = {}
        self.last_bar: dict[str, int] = {}
        self.status: dict = {"symbols": {}}
        self.predictors: dict[str, tuple[int, Predictor]] = {}
        self._tasks: list[asyncio.Task] = []
        self._killed_handled = False
        self._breaker_notified = False
        self._config_version = 0
        self._last_equity_save = 0.0
        self._paper_close_attempts: dict[str, int] = {}

    # --- lifecycle ---------------------------------------------------------------------
    async def start(self) -> None:
        await self.db.create_all()
        ctl = await st.get_control(self.db)
        self._config_version = ctl.get("config_version", 0)
        desired = Mode(ctl.get("desired_mode", "paper"))
        if desired == Mode.LIVE:
            permission = await self.db.kv_get(st.LIVE_PERMISSION, {})
            await self.db.kv_set(st.LIVE_PERMISSION, {**permission, "revoked": True, "revoked_reason": "worker restart"})
            await st.update_control(self.db, desired_mode="paper", paused=True)
            await self.db.audit("system", "system", "live_permission_revoked_on_start", {})
            ctl["paused"] = True
            desired = Mode.PAPER
        self.mode = await self._resolve_mode(desired)
        await self._build()
        self.risk.state.paused = bool(ctl.get("paused"))
        notes = await self.execution.recover()
        for n in notes:
            log.info("recovery: %s", n)
        await self.collector.start()
        try:
            await self.execution.reconcile(self.cfg["symbols"])
        except (ExchangeError, ExchangeUnavailable) as e:
            self.risk.record_error(f"reconcile: {e}")
        self._enable_paper_protection()
        log.info("worker started: mode=%s symbols=%s", self.mode, self.cfg["symbols"])
        await self.bus.publish("system_started", {"mode": str(self.mode), "recovery": notes, "symbols": self.cfg["symbols"]})
        await self.db.audit("system", "system", "worker_started", {"mode": str(self.mode), "recovery": notes})
        self._tasks = [asyncio.create_task(self._trade_loop(), name="trade"),
                       asyncio.create_task(self._control_loop(), name="control")]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self.collector:
            await self.collector.stop()
        await self._persist()
        if self.adapter:
            await self.adapter.close()

    async def _resolve_mode(self, desired: Mode) -> Mode:
        if desired in (Mode.PAPER, Mode.BACKTEST):
            return Mode.PAPER
        pf = await preflight(self.db, self.s, desired)
        if pf["ok"]:
            return desired
        failed = [c["check"] for c in pf["checks"] if not c["ok"]]
        await st.update_control(self.db, desired_mode="paper")
        await self.db.audit("system", "system", "mode_fallback_to_paper", {"wanted": str(desired), "failed": failed})
        await self.bus.publish("mode_fallback", {"wanted": str(desired), "failed": failed}, "warning")
        return Mode.PAPER

    async def _build(self) -> None:
        self.cfg = await st.get_settings(self.db, self.s)
        s = self.s.model_copy(update={"exchange_id": self.cfg["exchange_id"], "market_type": self.cfg["market_type"]})
        limits = await st.get_limits(self.db)
        self.risk = RiskEngine(limits, RiskState.from_dict(await self.db.kv_get(st.RISK_STATE, {})),
                               self.s.hard_max_leverage, self.s.hard_max_risk_per_trade)
        self.risk.state.last_exchange_ok = time.time()   # downtime itself is not a lost connection
        self.adapter = build_adapter(s, self.mode, paper_leverage=limits.max_leverage)
        if isinstance(self.adapter, PaperExchange):
            saved = await self.db.kv_get(st.PAPER_ACCOUNT)
            if saved:
                self.adapter.load_state(saved)
        tfs = sorted(set(self.cfg["timeframes"]) | {self.cfg["decision_timeframe"]}, key=TF_SECONDS.get)
        self.collector = MarketDataCollector(self.adapter, self.db, self.cfg["symbols"], tfs, self.bus,
                                             exchange_name=self.cfg["exchange_id"])
        self.execution = ExecutionEngine(self.adapter, self.db, self.risk, str(self.mode), self.bus, permission=self._permitted)
        self.strategies = build_strategies(await self.db.kv_get(st.STRATEGIES, {}))
        self.decider = DecisionEngine(await st.get_decision_cfg(self.db))
        self._live_ok = True

    def _enable_paper_protection(self) -> None:
        if isinstance(self.adapter, PaperExchange):
            self._paper_close_attempts.clear()
            self.collector.on_quote = self._protect_paper_quote

    async def _protect_paper_quote(self, snap: MarketSnapshot) -> None:
        limit = self.risk.limits.max_data_age_s
        if validate_snapshot(snap, self.collector.now(), limit):
            return
        try:
            for p in await self.execution.open_positions(snap.symbol):
                if validate_snapshot(snap, self.collector.now(), limit):
                    return
                px = snap.bid if p.direction == Direction.LONG else snap.ask
                hit = await self._update_virtual_stop(p, px)
                if hit and not validate_snapshot(snap, self.collector.now(), limit):
                    second = now_ms() // 1000
                    if self._paper_close_attempts.get(snap.symbol) == second:
                        return
                    self._paper_close_attempts[snap.symbol] = second
                    await self.execution.close_position(p.id, f"{hit[0]} at {hit[1]:.6g}")
        except Exception:
            log.exception("paper protection failed for %s", snap.symbol)
            self.risk.record_error(f"paper protection: {snap.symbol}")

    async def _update_virtual_stop(self, p: Position, px: float) -> tuple[str, float] | None:
        new_stop = self.risk.update_trailing(p, px)
        if new_stop != p.stop_loss:
            await self.execution.update_stop(p.id, new_stop)
            p.stop_loss = new_stop
        return self.risk.exit_reason(p, px, px)

    def _permitted(self) -> tuple[bool, str]:
        if self.mode == Mode.LIVE and not (self.s.live_trading_allowed and self._live_ok):
            return False, "live permission withdrawn"
        ok, why = self.risk.can_open()
        return ok, "; ".join(why)

    # --- loops ----------------------------------------------------------------------------
    async def _trade_loop(self) -> None:
        while True:
            try:
                await self.cycle()
            except asyncio.CancelledError:
                raise
            except Exception as e:   # a bug must not kill the worker silently, but it counts
                log.exception("cycle failed")
                self.risk.record_error(f"cycle: {type(e).__name__}: {e}")
                await self.bus.publish("error", {"where": "trade_cycle", "error": f"{type(e).__name__}: {e}"}, "error")
            await asyncio.sleep(self.s.loop_interval_s)

    async def _control_loop(self) -> None:
        while True:
            try:
                await self.apply_control()
                await self._persist()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("control loop failed")
            await asyncio.sleep(2)

    async def apply_control(self) -> None:
        c = await st.get_control(self.db)
        self.risk.state.paused = bool(c.get("paused"))
        kill = c.get("kill") or {}
        if kill.get("requested") and not self.risk.state.kill_switch:
            self.risk.kill(f"{kill.get('reason', 'manual')} (by {kill.get('by', '?')})")
        reset = c.get("reset") or {}
        if reset.get("requested"):
            self.risk.reset()
            self._killed_handled = False
            await st.update_control(self.db, reset={}, kill={})
            await self.db.audit(reset.get("by", "?"), "system", "risk_reset_applied", {})
            await self.bus.publish("risk_reset", {"by": reset.get("by")})
        for req in await self.db.kv_get("close_requests", []):   # manual closes from the panel
            await self.db.kv_set("close_requests", [])
            if any(p.id == req["id"] for p in await self.execution.open_positions()):
                await self.execution.close_position(req["id"], f"manual close by {req.get('by', '?')}")
        if self.risk.state.kill_switch and not self._killed_handled:
            self._killed_handled = True
            await self.kill_all(self.risk.state.kill_reason)
        if self.risk.state.breaker and not self._breaker_notified:
            self._breaker_notified = True
            await self._on_breaker()
        self._breaker_notified = self.risk.state.breaker
        desired = Mode(c.get("desired_mode", "paper"))
        if desired != self.mode and desired != Mode.BACKTEST:
            await self._switch_mode(desired)
        elif c.get("config_version", 0) != self._config_version:
            await self._reload_config(c.get("config_version", 0))

    async def _reload_config(self, version: int) -> None:
        """Strategies, decision thresholds and risk limits apply at once; market settings
        (exchange, symbols, timeframes) need a rebuild, refused while positions are open."""
        self._config_version = version
        self.strategies = build_strategies(await self.db.kv_get(st.STRATEGIES, {}))
        self.decider = DecisionEngine(await st.get_decision_cfg(self.db))
        limits = await st.get_limits(self.db)
        self.risk.limits = RiskEngine(limits, hard_max_leverage=self.s.hard_max_leverage,
                                      hard_max_risk=self.s.hard_max_risk_per_trade).limits
        new_cfg = await st.get_settings(self.db, self.s)
        if new_cfg != self.cfg:
            if await self.execution.open_positions():
                await self.bus.publish("settings_deferred", {"reason": "open positions; market settings apply after they close"}, "warning")
                self._config_version = -1   # retry next loop
                return
            await self.collector.stop()
            await self._persist()
            await self.adapter.close()
            await self._build()
            await self.collector.start()
            self._enable_paper_protection()
            self.last_bar.clear()
        await self.bus.publish("config_reloaded", {"version": version})

    async def _on_breaker(self) -> None:
        await self.bus.publish("circuit_breaker", {"reason": self.risk.state.breaker_reason}, "critical")
        await self.db.audit("system", "system", "circuit_breaker", {"reason": self.risk.state.breaker_reason})
        if self.mode == Mode.LIVE:   # a critical violation withdraws live permission
            perm = await self.db.kv_get(st.LIVE_PERMISSION, {})
            await self.db.kv_set(st.LIVE_PERMISSION, {**perm, "revoked": True, "revoked_reason": self.risk.state.breaker_reason})
            self._live_ok = False

    async def _switch_mode(self, desired: Mode) -> None:
        if await self.execution.open_positions():
            await self.bus.publish("mode_switch_blocked", {"wanted": str(desired), "reason": "close open positions first"}, "warning")
            await st.update_control(self.db, desired_mode=str(self.mode))
            return
        new = await self._resolve_mode(desired)
        if new == self.mode:
            return
        await self.collector.stop()
        await self._persist()
        await self.adapter.close()
        self.mode = new
        await self._build()
        await self.execution.recover()
        await self.collector.start()
        self._enable_paper_protection()
        await self.db.audit("system", "system", "mode_switched", {"mode": str(new)})
        await self.bus.publish("mode_switched", {"mode": str(new)}, "warning")

    async def kill_all(self, reason: str) -> None:
        await self.bus.publish("kill_switch", {"reason": reason}, "critical")
        await self.db.audit("system", "system", "kill_switch", {"reason": reason})
        for p in await self.execution.open_positions():
            for _ in range(3):
                try:
                    if await self.execution.close_position(p.id, f"kill switch: {reason}"):
                        break
                except Exception as e:
                    log.error("kill close %s failed: %s", p.symbol, e)
                await asyncio.sleep(1)
        if self.mode == Mode.LIVE:
            perm = await self.db.kv_get(st.LIVE_PERMISSION, {})
            await self.db.kv_set(st.LIVE_PERMISSION, {**perm, "revoked": True, "revoked_reason": f"kill switch: {reason}"})
            self._live_ok = False

    # --- one trading cycle ----------------------------------------------------------------
    async def _equity(self) -> tuple[float, float, float]:
        bal = await self.adapter.fetch_balance()
        q = bal.get(self.s.quote_currency, {"free": 0.0, "total": 0.0})
        equity, free = q["total"], q["free"]
        if not isinstance(self.adapter, PaperExchange) and self.cfg["market_type"] == "spot":
            for sym in self.cfg["symbols"]:
                snap = self.collector.snapshots.get(sym)
                held = bal.get(sym.split("/")[0], {}).get("total", 0.0)
                if snap and held:
                    equity += held * snap.mid
        exposure = sum(p.notional(self.collector.snapshots[p.symbol].mid if p.symbol in self.collector.snapshots else p.entry_price)
                       for p in await self.execution.open_positions())
        return equity, free, exposure

    async def cycle(self) -> None:
        r = self.risk
        r.state.last_exchange_ok = max(r.state.last_exchange_ok, self.collector.last_ok)
        r.check_connection()
        equity, free, exposure = await self._equity()
        r.record_exchange_ok()
        r.on_equity(equity)
        self.status.update(equity=equity, free=free, exposure=exposure, drawdown=r.drawdown(equity))
        if time.time() - self._last_equity_save > 60:
            self._last_equity_save = time.time()
            async with self.db.session() as ses, ses.begin():
                ses.add(EquityRow(mode=str(self.mode), equity=equity, cash=free, exposure=exposure))

        # exchange-side protection: book exchange-closed positions, restore missing stops
        await self.execution.sync_protection()
        # protective exits on every cycle (not only on bar close)
        if not isinstance(self.adapter, PaperExchange):
            for p in await self.execution.open_positions():
                snap = self.collector.snapshots.get(p.symbol)
                if validate_snapshot(snap, self.collector.now(), r.limits.max_data_age_s):
                    continue
                px = snap.bid if p.direction == Direction.LONG else snap.ask
                hit = await self._update_virtual_stop(p, px)
                if hit:
                    await self.execution.close_position(p.id, f"{hit[0]} at {hit[1]:.6g}")

        tf = self.cfg["decision_timeframe"]
        for sym in self.cfg["symbols"]:
            df = self.collector.frame(sym, tf)
            if df.empty:
                continue
            last_ts = int(df["ts"].iloc[-1])
            if self.last_bar.get(sym) == last_ts:
                continue   # evaluate once per closed bar
            self.last_bar[sym] = last_ts
            await self.evaluate_symbol(sym, equity, free)

    async def _forecast(self, sym: str, tf: str, frame) -> dict | None:
        async with self.db.session() as ses:
            m = (await ses.execute(select(ModelRow).where(ModelRow.symbol == sym, ModelRow.timeframe == tf,
                                                         ModelRow.status == "approved").order_by(ModelRow.id.desc()))).scalars().first()
        if m is None:
            self.predictors.pop(sym, None)
            return None
        if self.predictors.get(sym, (None,))[0] != m.id:
            self.predictors[sym] = (m.id, Predictor(m.path))
        return self.predictors[sym][1].predict(frame)

    async def evaluate_symbol(self, sym: str, equity: float, free: float) -> None:
        tf = self.cfg["decision_timeframe"]
        tfs = sorted(set(self.cfg["timeframes"]) | {tf}, key=TF_SECONDS.get)
        frames = {t: ta.compute_all(self.collector.frame(sym, t)) for t in tfs if not self.collector.frame(sym, t).empty}
        issues = self.collector.quality_issues(sym, [tf], self.risk.limits.max_data_age_s)
        for t in tfs:
            if t != tf and t in frames:
                issues += [i for i in self.collector.quality_issues(sym, [t], 1e9) if "stale" in i or "corrupt" in i]
        snap = self.collector.snapshots.get(sym)
        info = await self.adapter.market_info(sym)
        df = frames.get(tf)
        if df is None or len(df) < 60:
            return
        regime = patterns.detect_regime(df)
        state = market_state.current(df)
        forecast = await self._forecast(sym, tf, df)
        ctx = StrategyContext(sym, tf, frames, regime, snap, forecast)
        positions = await self.execution.open_positions()
        pos = next((p for p in positions if p.symbol == sym), None)
        quality = DataQuality(not issues, issues)
        if self.decider.cfg.require_validated or self.mode != Mode.PAPER:
            approved = await load_approved(self.db, sym, tf)
            chosen, why = select_for(approved, state)
            signals = [s.evaluate(ctx) for s in chosen]
            target = exit_signal(approved, pos.strategy, df) if pos is not None else None
            if pos is not None and target is not None and quality.ok and target != (1 if pos.direction == Direction.LONG else -1):
                d = Decision(Action.CLOSE, sym, 1.0, [f"{pos.strategy}: strategy target is now {target:+d}"], details={"market_state": state})
            elif not chosen and pos is None:
                d = Decision(Action.HOLD, sym, 0.0, [why], details={"market_state": state, "approved_strategies": len(approved)})
            else:
                d = DecisionEngine(replace(self.decider.cfg, min_agree=1)).decide(sym, signals, chosen, regime, quality, info, snap, pos, forecast)
        else:
            signals = [s.evaluate(ctx) for s in self.strategies]
            d = self.decider.decide(sym, signals, self.strategies, regime, quality, info, snap, pos, forecast)
        d.details["market_state"] = state
        verdict = None
        if d.action in (Action.LONG, Action.SHORT):
            verdict = self.risk.evaluate(d, equity, free, positions, snap, info, now_ms=self.collector.now())
        async with self.db.session() as ses, ses.begin():
            row = DecisionRow(mode=str(self.mode), symbol=sym, action=str(d.action), confidence=d.confidence,
                              reasons=d.reasons, details=d.details,
                              risk={"approved": verdict.approved, "qty": verdict.qty, "reasons": verdict.reasons, "checks": verdict.checks} if verdict else None)
            ses.add(row)
            await ses.flush()
            decision_id = row.id
        self.status["symbols"][sym] = {
            "price": snap.mid if snap else None, "spread_bps": snap.spread_bps if snap else None,
            "imbalance": snap.imbalance if snap else None, "funding_rate": snap.funding_rate if snap else None,
            "open_interest": snap.open_interest if snap else None,
            "regime": str(regime), "market_state": state, "patterns": patterns.summarize(df), "quality_issues": issues,
            "forecast": forecast, "decision": d.to_dict() | {"id": decision_id},
            "risk": {"approved": verdict.approved, "reasons": verdict.reasons} if verdict else None,
            "signals": [s.to_dict() for s in signals], "bar": str(df.index[-1]),
        }
        await self.bus.publish("decision", {"symbol": sym, "action": str(d.action), "confidence": d.confidence,
                                            "reason": d.reasons[0] if d.reasons else ""})
        if d.action == Action.CLOSE and pos is not None:
            await self.execution.close_position(pos.id, "signal: " + "; ".join(d.reasons))
        elif verdict is not None and verdict.approved:
            try:
                await self.execution.open_position(d, verdict, info, snap, decision_id, self.risk.limits.max_data_age_s)
                async with self.db.session() as ses, ses.begin():
                    (await ses.get(DecisionRow, decision_id)).executed = True
            except (PermissionError, ValueError) as e:
                await self.bus.publish("execution_refused", {"symbol": sym, "reason": str(e)}, "warning")
        elif verdict is not None:
            await self.bus.publish("risk_rejected", {"symbol": sym, "action": str(d.action), "reasons": verdict.reasons}, "info")

    async def _persist(self) -> None:
        if self.risk is None:
            return
        await self.db.kv_set(st.RISK_STATE, self.risk.state.to_dict())
        if isinstance(self.adapter, PaperExchange):
            await self.db.kv_set(st.PAPER_ACCOUNT, self.adapter.state_dict())
        md_age = time.time() - self.collector.last_ok if self.collector else None
        quotes = {}
        if self.collector:
            now = self.collector.now()
            for sym in self.cfg["symbols"]:
                snap = self.collector.snapshots.get(sym)
                quotes[sym] = {
                    "source": self.collector.quote_sources.get(sym),
                    "age_s": snap.age_s(now) if snap else None,
                    "issues": validate_snapshot(snap, now, self.risk.limits.max_data_age_s),
                }
        await self.db.kv_set(st.WORKER_STATUS, {
            **self.status, "mode": str(self.mode), "heartbeat": datetime.now(timezone.utc).isoformat(),
            "heartbeat_ms": now_ms(), "market_data_age_s": md_age, "clock_offset_ms": self.collector.offset_ms if self.collector else None,
            "protective_quotes": quotes,
            "exchange": self.cfg.get("exchange_id"), "market_type": self.cfg.get("market_type"),
            "risk_limits": self.risk.limits.model_dump(), "resources": resources(),
            "paper": isinstance(self.adapter, PaperExchange),
        })
