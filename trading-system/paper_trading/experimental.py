"""Autonomous experimental execution using only OKX public market data."""
from __future__ import annotations

import asyncio
import logging
import math
import signal
import time
from collections import defaultdict
from datetime import timezone

from sqlalchemy import select, text

from backend import state as trading_state
from core.types import Action, Decision, MarketInfo, MarketSnapshot, TF_SECONDS
from database.models import KV, ResearchHypothesis, VirtualAccount, VirtualTrade
from market_data.quality import validate_candles
from paper_trading.experimental_control import ACTIVE, ALWAYS_VIRTUAL, KIND, STATUS_KEY, command_key, strategy_version
from research import regime
from research.challenge import HORIZONS, MAIN_DAYS, TARGET
from research.market import MAX_BOOK_AGE_MS, OKXPublic, round_down
from research.strategies import Features, SPECS, run_spec
from research.virtual import close_position, config_hash, equity, event, now_ms, open_position, protective_check, save
from risk_management.engine import RiskEngine, RiskLimits, RiskState

log = logging.getLogger(__name__)
MIN_DAILY_TURNOVER = 2_000_000
UNIVERSE_SIZE = 6
ENTRY_WINDOW_MS = 90_000


def fresh(book: dict | None) -> bool:
    if not book or not book["bids"] or not book["asks"]:
        return False
    bid, ask = book["bids"][0][0], book["asks"][0][0]
    return math.isfinite(bid) and math.isfinite(ask) and 0 < bid <= ask and -1000 <= now_ms() - book["ts"] <= MAX_BOOK_AGE_MS


def assess_ticker(row: dict, market: str) -> dict | None:
    instrument = row["instId"]
    suffix = "-USDT-SWAP" if market == "swap" else "-USDT"
    if not instrument.endswith(suffix):
        return None
    bid, ask, last = (float(row.get(k) or 0) for k in ("bidPx", "askPx", "last"))
    high, low, volume = (float(row.get(k) or 0) for k in ("high24h", "low24h", "volCcy24h"))
    if not (0 < bid <= ask and 0 < low <= last <= high):
        return None
    return {"symbol": f"{instrument.removesuffix(suffix)}/USDT", "market": market,
            "turnover": volume * last if market == "swap" else volume, "ask": ask,
            "spread_bps": 10_000 * (ask - bid) / ((ask + bid) / 2), "range_24h": (high - low) / last}


def limits_for(acc, current: RiskLimits, hard_max_risk: float) -> RiskLimits:
    frozen = RiskLimits(**acc.config["limits"])
    return RiskLimits(**{key: (getattr(frozen, key) or getattr(current, key)) if key == "trailing_stop"
                         else min(getattr(frozen, key), getattr(current, key))
                         for key in RiskLimits.model_fields}).model_copy(update={
                             "max_leverage": 1.0, "max_risk_per_trade":
                             min(frozen.max_risk_per_trade, current.max_risk_per_trade, hard_max_risk)})


class ExperimentalWorker:
    def __init__(self, db, market: OKXPublic, bus, settings):
        self.db, self.market, self.bus, self.settings = db, market, bus, settings
        self.quotes: dict[tuple[str, str], dict] = {}
        self.feeds: dict[tuple[str, str], asyncio.Task] = {}
        self.open_positions: dict[int, dict] = {}
        self.triggered: set[int] = set()
        self.wake = asyncio.Event()
        self.tickers: dict[tuple[str, str], dict] = {}
        self.universe: list[dict] = []
        self.frames = {}
        self.last_scan = 0
        self.last_scan_attempt = 0
        self.scanner: asyncio.Task | None = None

    async def scan(self, limits: RiskLimits) -> None:
        rows = {}
        for market in ("spot", "swap"):
            for raw in await self.market.tickers(market):
                row = assess_ticker(raw, market)
                if row:
                    rows[row["symbol"], market] = row
        self.tickers = rows
        shortlist = sorted((r for r in rows.values() if r["market"] == "spot"
                            and r["turnover"] >= MIN_DAILY_TURNOVER and r["range_24h"] >= 0.003
                            and r["spread_bps"] <= limits.max_spread_bps),
                           key=lambda r: -r["turnover"])[:20]
        universe = []
        for row in shortlist:
            try:
                ins = await self.market.instrument(row["symbol"], "spot")
            except (RuntimeError, ValueError):
                continue
            min_notional = ins.min_qty * row["ask"]
            if ins.live and min_notional * (1 + ins.taker) <= 10 * limits.max_position_pct:
                universe.append({**row, "minimum_notional": min_notional, "lot": ins.qty_step,
                                 "taker_fee": ins.taker})
                if len(universe) >= UNIVERSE_SIZE:
                    break
        self.universe = universe
        self.last_scan = now_ms()

    async def _scan(self, limits: RiskLimits) -> None:
        try:
            await self.scan(limits)
        except Exception:
            log.exception("experimental instrument refresh failed")

    async def _watch(self, key: tuple[str, str]) -> None:
        delay = 1
        while True:
            try:
                async for quote in self.market.watch_books(*key):
                    if fresh(quote):
                        delay = 1
                        self.quotes[key] = quote
                        for aid, p in self.open_positions.items():
                            if (p["symbol"], p["market"]) != key:
                                continue
                            exit_price = quote["bids"][0][0] if p["dir"] > 0 else quote["asks"][0][0]
                            if ((exit_price - p["stop"]) * p["dir"] <= 0
                                    or p.get("tp") is not None and (exit_price - p["tp"]) * p["dir"] >= 0):
                                self.triggered.add(aid)
                                self.wake.set()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("experimental websocket lost for %s", key)
            self.quotes.pop(key, None)
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)

    async def _frames(self, symbol: str, tf: str):
        bucket = int(now_ms() // (TF_SECONDS[tf] * 1000))
        key = (symbol, tf)
        cached = self.frames.get(key)
        if cached is None or cached[0] != bucket or now_ms() - cached[1] > 12_000 and cached[2]["ts"].iat[-1] < (bucket - 1) * TF_SECONDS[tf] * 1000:
            frame = await self.market.candles(symbol, tf)
            if not frame.empty:
                self.frames[key] = (bucket, now_ms(), frame)
            return frame
        return cached[2]

    async def _event(self, acc, kind: str, reason: str, **fields) -> None:
        await event(self.db, acc.id, kind, {"mode": ALWAYS_VIRTUAL, "reason": reason, **fields})

    async def _notify(self, acc, kind: str, **fields) -> None:
        await self.bus.publish(f"experimental_{kind}", {"mode": ALWAYS_VIRTUAL, "account": acc.name,
                                                        "run": acc.run, **fields})

    async def step(self, acc, current_limits: RiskLimits, control: dict, global_kill: bool = False) -> None:
        mode = control.get("action")
        state = dict(acc.state)
        if acc.status in ("running", "paused") and (mode in ("stop", "emergency") or global_kill):
            acc.status = "stopping"
            await self._event(acc, "control", "stopping requested")
        elif acc.status in ("running", "paused") and mode in ("pause", "resume"):
            acc.status = "paused" if mode == "pause" else "running"
        if acc.status not in ACTIVE:
            return
        limits = limits_for(acc, current_limits, self.settings.hard_max_risk_per_trade)
        risk = RiskEngine(limits, RiskState.from_dict(state["risk"]), hard_max_risk=self.settings.hard_max_risk_per_trade)
        started = acc.started_at.replace(tzinfo=acc.started_at.tzinfo or timezone.utc)
        elapsed = time.time() - started.timestamp()
        pos = dict(acc.position)
        quote = self.quotes.get((pos["symbol"], pos["market"])) if pos else None
        mark = None
        if pos:
            if not fresh(quote):
                quote = await asyncio.wait_for(self.market.book(pos["symbol"], pos["market"]), timeout=5)
            if fresh(quote):
                mark = quote["bids"][0][0] if pos["dir"] > 0 else quote["asks"][0][0]
                if limits.trailing_stop and "stop_distance" in pos:
                    candidate = mark - pos["dir"] * pos["stop_distance"]
                    if (candidate - pos["stop"]) * pos["dir"] > 0:
                        acc.position = {**acc.position, "stop": candidate}
                await protective_check(self.db, self.market, acc, quote, limits.max_slippage_bps)
        eq = equity(acc, mark)
        risk.on_equity(eq)
        terminate = (acc.status == "stopping" or elapsed >= 30 * 86400 or eq >= TARGET or risk.state.breaker)
        if terminate and acc.position:
            acc.status = "stopping"
            await close_position(self.db, self.market, acc, "experimental stop, risk limit, time limit or target",
                                 limits.max_slippage_bps)
        if terminate and not acc.position:
            acc.status = "finished" if elapsed >= 30 * 86400 or acc.cash >= TARGET else "stopped"
            await self._event(acc, "finish", "experiment settled", cash=acc.cash, status=acc.status)
            await self._notify(acc, "finish", cash=acc.cash, status=acc.status)
        elif not terminate and acc.status == "running":
            if config_hash(acc.config) != acc.config_hash or acc.version != strategy_version():
                state["signal"] = {"category": "validation", "reason": "frozen strategy or configuration changed"}
            else:
                await self._evaluate(acc, state, risk, eq)
        if pos != acc.position and not acc.position:
            await self._notify(acc, "close", symbol=pos["symbol"], cash=acc.cash)
        eq = equity(acc, mark)
        checkpoints = dict(state.get("checkpoints", {}))
        for horizon, days in HORIZONS.items():
            if elapsed >= days * 86400 and horizon not in checkpoints:
                checkpoints[horizon] = eq
                await self._event(acc, "checkpoint", horizon, equity=eq)
                await self._notify(acc, "checkpoint", horizon=horizon, equity=eq)
        if now_ms() - state.get("last_equity_ms", 0) >= 60_000 or pos != acc.position or acc.status not in ACTIVE:
            state["last_equity_ms"] = now_ms()
            await self._event(acc, "equity", "mark", equity=eq, cash=acc.cash)
        state.update(risk=risk.state.to_dict(), checkpoints=checkpoints)
        acc.state = state
        acc.stats = {**acc.stats, "equity": eq, "drawdown": risk.drawdown(eq),
                     "progress": (eq - acc.start_balance) / (TARGET - acc.start_balance),
                     "signal": state.get("signal"), "forecast": state.get("forecast"),
                     "forecast_quality": state.get("forecast_quality", {"resolved": 0, "correct": 0}),
                     "days_elapsed": elapsed / 86400, "days_left_main": max(0, MAIN_DAYS - elapsed / 86400)}
        if pos != acc.position or now_ms() - state.get("last_summary_ms", 0) >= 60_000:
            acc.stats.update(await self.summarize(acc, state))
        await save(self.db, acc)

    async def _evaluate(self, acc, state: dict, risk: RiskEngine, eq: float) -> None:
        cfg = acc.config
        symbols = [cfg["symbol"]] if cfg["symbol"] else [r["symbol"] for r in self.universe]
        if acc.position:
            symbols = [acc.position["symbol"]]
        if not symbols:
            if not self.last_scan or now_ms() - self.last_scan > 120_000:
                await self._decision(acc, state, None, "data", "waiting for fresh instrument discovery")
            else:
                await self._decision(acc, state, None, "risk", "no liquid spot market fits the current balance limits")
        for symbol in symbols:
            if await self._evaluate_symbol(acc, state, risk, eq, symbol):
                break

    async def _evaluate_symbol(self, acc, state, risk, eq, symbol) -> bool:
        cfg = acc.config
        market, tf = cfg["market"], cfg["tf"]
        frame = await self._frames(symbol, tf)
        errors = validate_candles(frame, tf, now_ms(), min_bars=120)
        if errors:
            await self._decision(acc, state, symbol, "data", "; ".join(errors))
            return False
        ts = int(frame["ts"].iat[-1])
        bars = dict(state.get("bars", {}))
        previous_signal = state.get("signal") or {}
        retry = previous_signal.get("symbol") == symbol and previous_signal.get("reason") in (
            "instrument discovery is missing or stale", "no fresh websocket book")
        if bars.get(symbol) == ts and not retry:
            return False
        current = Features(frame, tf)
        signals, stop, tp, max_hold = run_spec(SPECS[cfg["strategy"]], current, cfg["params"])
        prev, direction, regime_now = int(signals[-2]), int(signals[-1]), regime.current(frame)
        close_ms = ts + TF_SECONDS[tf] * 1000
        old_forecasts = dict(state.get("forecast_slots", {}))
        old = old_forecasts.pop(symbol, None)
        ref = float(frame["close"].iat[-1])
        if old and ts == old["settlement_bar"]:
            q = dict(state.get("forecast_quality", {"resolved": 0, "correct": 0}))
            q["resolved"] += 1
            q["correct"] += int(old["direction"] == ((ref > old["reference"]) - (ref < old["reference"])))
            state["forecast_quality"] = q
        if direction:
            old_forecasts[symbol] = {"direction": direction, "reference": ref, "settlement_bar": close_ms}
        state["forecast_slots"] = old_forecasts
        state["forecast"] = {"symbol": symbol, "target": {1: "UP", -1: "DOWN", 0: "HOLD"}[direction],
                             "regime": regime_now, "timeframe": tf, "as_of_ms": close_ms}
        state["bars"] = bars | {symbol: ts}
        if acc.position:
            aged = max_hold and now_ms() - acc.position["entry_ts"] >= max_hold * TF_SECONDS[tf] * 1000
            if direction != acc.position["dir"] or aged:
                await close_position(self.db, self.market, acc, "strategy exit or holding period", risk.limits.max_slippage_bps)
            return bool(acc.position)
        return await self._entry(acc, state, risk, eq, symbol, prev, direction, close_ms, stop[-1], tp[-1], regime_now)

    async def _decision(self, acc, state, symbol, category, reason, **detail) -> None:
        msg = {"symbol": symbol, "category": category, "reason": reason, **detail}
        if state.get("signal") != msg:
            await self._event(acc, "decision", reason, symbol=symbol, category=category, **detail)
        state["signal"] = msg

    async def _entry(self, acc, state, risk, eq, symbol, prev, direction, close_ms, stop, tp, market_regime) -> bool:
        market = acc.config["market"]
        limits = risk.limits
        ins = await self.market.instrument(symbol, market)
        ticker = self.tickers.get((symbol, market))
        if not ticker or now_ms() - self.last_scan > 120_000:
            await self._decision(acc, state, symbol, "data", "instrument discovery is missing or stale")
        elif not ins.live or ticker["turnover"] < MIN_DAILY_TURNOVER or ticker["range_24h"] < 0.003:
            await self._decision(acc, state, symbol, "risk", "market availability, volatility or liquidity requirement")
        elif ins.min_qty * ticker["ask"] * (1 + ins.taker) > min(acc.cash, eq * limits.max_position_pct):
            await self._decision(acc, state, symbol, "risk", "exchange minimum exceeds the current position cap",
                                 min_notional=ins.min_qty * ticker["ask"])
        elif direction == 0 or direction == prev:
            await self._decision(acc, state, symbol, "signal", "HOLD: no fresh directional entry")
        elif not 0 <= now_ms() - close_ms <= ENTRY_WINDOW_MS:
            await self._decision(acc, state, symbol, "data", "signal arrived after the entry window")
        else:
            book = self.quotes.get((symbol, market))
            if not fresh(book):
                await self._decision(acc, state, symbol, "data", "no fresh websocket book")
                return False
            return await self._size_and_fill(acc, state, risk, eq, symbol, direction, close_ms, stop, tp, market_regime, ins, book)
        return False

    async def _size_and_fill(self, acc, state, risk, eq, symbol, direction, close_ms, stop, tp, market_regime, ins, book):
        bid, ask = book["bids"][0][0], book["asks"][0][0]
        price = ask if direction > 0 else bid
        target = float(tp) if math.isfinite(tp) and tp > 0 else None
        cost = ask - bid + 2 * price * (ins.taker + risk.limits.max_slippage_bps / 10_000)
        if not math.isfinite(stop) or stop <= 0 or price - direction * stop <= 0 or (target or stop) <= cost:
            await self._decision(acc, state, symbol, "risk", "protective distance or projected move does not cover costs")
            return False
        quote = MarketSnapshot(symbol, book["ts"], bid, ask, (bid + ask) / 2,
                               bid_depth=sum(p * q for p, q in book["bids"] if p >= bid * 0.999),
                               ask_depth=sum(p * q for p, q in book["asks"] if p <= ask * 1.001))
        info = MarketInfo(symbol, ins.min_qty, ins.qty_step, ins.min_qty * price, ins.tick, ins.shorts, ins.taker, 0.0)
        risk.state.last_exchange_ok = book["ts"] / 1000
        decision = Decision(Action.LONG if direction > 0 else Action.SHORT, symbol, 1, ["frozen strategy on closed candle"],
                            entry=price, stop_loss=price - direction * stop)
        verdict = risk.evaluate(decision, eq, acc.cash, [], quote, info)
        qty = round_down(min(verdict.qty, eq * risk.limits.max_risk_per_trade / (stop + cost)), ins.qty_step)
        if not verdict.approved or qty < ins.min_qty:
            await self._decision(acc, state, symbol, "risk", "; ".join(verdict.reasons) if not verdict.approved
                                 else "risk budget including costs is below exchange minimum")
            return False
        async def guard(session):
            if self.db.is_pg:
                await session.execute(text("SELECT pg_advisory_xact_lock(724120)"))
            row = await session.get(KV, command_key(acc.run))
            ctl = await session.get(KV, f"{trading_state.CONTROL}.kill")
            kill = (ctl.value.get("v") or {}) if ctl else {}
            return not (row and row.value["action"] in ("pause", "stop", "emergency") or kill.get("requested"))
        context = {"regime": market_regime, "signal_close_ms": close_ms, "estimated_cost_per_unit": cost,
                   "expected_move_per_unit": target or float(stop), "reference_price": price}
        acc.state = state
        ok, reason = await open_position(self.db, self.market, acc, symbol=symbol, market=acc.config["market"],
                                         direction=direction, qty=qty, stop_d=float(stop), tp_d=target,
                                         reason=f"{acc.config['strategy']} ({market_regime}) · {verdict.reasons[0]}",
                                         max_slip_bps=risk.limits.max_slippage_bps, decided_ms=now_ms(),
                                         source=acc.name, context=context, entry_guard=guard)
        await self._decision(acc, state, symbol, "open" if ok else "execution", reason)
        if ok:
            if risk.limits.trailing_stop:
                acc.position = {**acc.position, "stop_distance": float(stop)}
            risk.record_order()
            await self._notify(acc, "open", symbol=symbol, direction=direction, cash=acc.cash)
        return ok

    async def summarize(self, acc, state: dict) -> dict:
        async with self.db.session() as ses:
            trades = (await ses.scalars(select(VirtualTrade).where(VirtualTrade.account_id == acc.id)
                                        .order_by(VirtualTrade.id))).all()
        closed = [t for t in trades if t.exit_ts is not None]
        profit = sum(max(0, t.pnl or 0) for t in closed)
        loss = sum(min(0, t.pnl or 0) for t in closed)
        regimes = defaultdict(float)
        hypotheses = []
        for t in closed:
            ctx = t.detail.get("context", {})
            regimes[ctx.get("regime", "unknown")] += t.pnl or 0
            if t.pnl is not None and t.pnl < 0:
                cause = ("fees_and_funding" if t.detail.get("gross", 0) > 0 else
                         "late_fill" if t.entry_ts - ctx.get("signal_close_ms", t.entry_ts) > 30_000 else
                         "stop_or_signal_failed")
                hypotheses.append({"trade_id": t.id, "cause": cause, "regime": ctx.get("regime"),
                                   "strategy": acc.config["strategy"], "symbol": t.symbol,
                                   "timeframe": acc.config["tf"], "status": "review_separately"})
        # A research proposal is separate from the strategy and risk configuration that produced it.
        if hypotheses:
            async with self.db.session() as ses, ses.begin():
                for hypothesis in hypotheses[-10:]:
                    proposal = self.db._insert()(ResearchHypothesis).values(
                        hash=config_hash({"source": "experimental", "account": acc.id, **hypothesis}),
                        kind="execution_review", name=hypothesis["strategy"],
                        spec={"account": acc.id, "frozen_config": acc.config_hash, **hypothesis},
                        status="review", result_ref=str(hypothesis["trade_id"]),
                        note="Experimental observation; evaluate on a disjoint period before proposing parameter changes.",
                    )
                    await ses.execute(proposal.on_conflict_do_nothing(index_elements=["hash"]))
        state["last_summary_ms"] = now_ms()
        return {"trade_count": len(closed), "profit": profit, "loss": loss, "net": profit + loss,
                "fees": sum(t.fees for t in trades), "funding": sum(t.detail.get("funding", 0) for t in trades),
                "slippage": sum(t.slippage_cost for t in trades), "profit_factor": profit / -loss if loss else None,
                "regimes": dict(regimes), "hypotheses": hypotheses[-10:]}

    async def cycle(self) -> None:
        if self.db.is_pg:
            await self._check_lease()
        current = await trading_state.get_limits(self.db)
        global_ctl = await trading_state.get_control(self.db)
        if now_ms() - self.last_scan_attempt > 60_000 and (self.scanner is None or self.scanner.done()):
            self.last_scan_attempt = now_ms()
            self.scanner = asyncio.create_task(self._scan(current))
        async with self.db.session() as ses:
            active = (await ses.scalars(select(VirtualAccount).where(VirtualAccount.kind == KIND,
                                                                     VirtualAccount.status.in_(ACTIVE)))).all()
        keys = {(a.config["symbol"], a.config["market"]) for a in active if a.config["symbol"]}
        if active:
            keys.update((x["symbol"], "spot") for x in self.universe)
        keys.update((a.position["symbol"], a.position["market"]) for a in active if a.position)
        for key in self.feeds.keys() - keys:
            self.feeds.pop(key).cancel()
            self.quotes.pop(key, None)
        for key in keys - self.feeds.keys():
            self.feeds[key] = asyncio.create_task(self._watch(key))
        self.open_positions = {a.id: a.position for a in active if a.position}
        priority = set(self.triggered)
        self.triggered.clear()
        active.sort(key=lambda a: a.id not in priority)
        for a in active:
            control = await self.db.kv_get(command_key(a.run), {})
            try:
                await asyncio.wait_for(
                    self.step(a, current, control, bool((global_ctl.get("kill") or {}).get("requested"))), timeout=12,
                )
            except Exception as exc:
                log.exception("experimental paper account %s failed", a.id)
                await self._event(a, "error", type(exc).__name__)
                await self._notify(a, "error", error=type(exc).__name__)
            if a.position:
                self.open_positions[a.id] = a.position
            else:
                self.open_positions.pop(a.id, None)
        latest = max((q["ts"] for q in self.quotes.values() if fresh(q)), default=0)
        await self.db.kv_set(STATUS_KEY, {"heartbeat_ms": now_ms(), "quote_ms": latest, "mode": ALWAYS_VIRTUAL,
                                          "feed": "websocket" if latest else "no fresh websocket",
                                          "universe": self.universe, "active_accounts": len(active)})

    async def _check_lease(self) -> None:
        # A broken persistent connection must exit rather than silently reacquire on a pooled connection.
        await self.lease.execute(text("SELECT 1"))
        await self.lease.commit()

    async def run(self) -> None:
        async with self.db.engine.connect() as lease:
            self.lease = lease
            if self.db.is_pg and not await lease.scalar(text("SELECT pg_try_advisory_lock(724121)")):
                raise RuntimeError("another experimental worker holds the database lease")
            await lease.commit()
            try:
                while True:
                    self.wake.clear()
                    await self.cycle()
                    try:
                        await asyncio.wait_for(self.wake.wait(), 2)
                    except TimeoutError:
                        pass
            finally:
                tasks = list(self.feeds.values()) + ([self.scanner] if self.scanner else [])
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if self.db.is_pg:
                    await lease.execute(text("SELECT pg_advisory_unlock(724121)"))


async def run() -> None:
    from core.config import Settings
    from core.events import EventBus
    from database.session import Database

    settings = Settings(_env_file=None)
    db, market = Database(settings.database_url), OKXPublic(settings.data_dir)
    try:
        await db.create_all()
        worker = asyncio.create_task(ExperimentalWorker(db, market, EventBus(settings.redis_url), settings).run())
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, worker.cancel)
        try:
            await worker
        except asyncio.CancelledError:
            pass
    finally:
        await market.close()
        await db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run())
