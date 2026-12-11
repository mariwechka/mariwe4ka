"""Autonomous experimental execution using only OKX public market data."""
from __future__ import annotations

import asyncio
import logging
import math
import shutil
import signal
import time
from collections import defaultdict
from datetime import timezone

from sqlalchemy import select, text

from backend import state as trading_state
from core.types import TF_SECONDS
from database.models import KV, ResearchHypothesis, VirtualAccount, VirtualTrade
from market_data.quality import validate_candles
from paper_trading import activity, incidents, intelligence
from paper_trading.entry import ENTRY_WINDOW_MS, MIN_DAILY_TURNOVER, capital_check, market_gate, plan_entry, transition, trigger_inputs
from paper_trading.experimental_control import ACTIVE, ALWAYS_VIRTUAL, KIND, STATUS_KEY, command_key, latest_run, strategy_version
from research.challenge import HORIZONS, MAIN_DAYS, TARGET
from research.market import FEES, MAX_FUTURE_MS, OKXPublic, fresh_book as fresh
from research.okx_clock import OKXClock
from research.strategies import Features, SPECS, run_spec
from research.virtual import close_position, config_hash, equity, event, now_ms, open_position, protection_reason, save
from risk_management.engine import RiskEngine, RiskLimits, RiskState

log = logging.getLogger(__name__)


def assess_ticker(row: dict, market: str, clock: OKXClock | None = None) -> dict | None:
    instrument = row.get("instId", "")
    suffix = "-USDT-SWAP" if market == "swap" else "-USDT"
    if not instrument.endswith(suffix):
        return None
    try:
        bid, ask, last, high, low, volume = (float(row.get(k) or 0) for k in
                                           ("bidPx", "askPx", "last", "high24h", "low24h", "volCcy24h"))
        ts = int(row.get("ts") or 0)
        ages = clock.age_bounds(ts) if clock is not None else (now_ms() - ts,) * 2
    except (ValueError, TypeError):
        return None
    if not (ages and -MAX_FUTURE_MS <= ages[0] <= ages[1] <= 120_000 and 0 < bid <= ask and 0 < low <= last <= high
            and all(map(math.isfinite, (bid, ask, last, high, low, volume)))):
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
        self.clock = getattr(market, "clock", None)
        self.quotes: dict[tuple[str, str], dict] = {}
        self.feeds: dict[tuple[str, str], asyncio.Task] = {}
        self.open_positions: dict[int, dict] = {}
        self.triggered: dict[int, dict] = {}
        self.wake = asyncio.Event()
        self.tickers: dict[tuple[str, str], dict] = {}
        self.universe: list[dict] = []
        self.frames = {}
        self.last_scan = 0
        self.last_scan_attempt = 0
        self.scanner: asyncio.Task | None = None
        self.prefetch: asyncio.Task | None = None
        self.last_prefetch_ms = 0
        self.spot_cursor = 0
        self.spot_errors: dict[str, tuple[int, str]] = {}
        self.pending_books: dict[tuple[str, str], int] = {}
        self.discovery: dict = {}
        self.started_ms = now_ms()
        self.last_ops_ms = 0
        self.last_quote_ms = self.started_ms
        self.disk: dict = {}
        self.ops: asyncio.Task | None = None
        self.protection: dict[int, str] = {}
        self.incident_written: dict[tuple[int, str], int] = {}
        self.previous_heartbeat: int | None = None
        self.report_monitor = "pending"
        self.report_day = 0

    async def scan(self, limits: RiskLimits) -> None:
        rows = {}
        for market in ("spot", "swap"):
            for raw in await self.market.tickers(market):
                row = assess_ticker(raw, market, self.clock)
                if row:
                    rows[row["symbol"], market] = row
        instruments = await self.market.spot_usdt()
        excluded = defaultdict(int)
        universe = []
        for symbol, ins in instruments.items():
            row = rows.get((symbol, "spot"))
            if row is None:
                excluded["missing ticker"] += 1
                continue
            if row["turnover"] < MIN_DAILY_TURNOVER or row["range_24h"] < 0.003:
                excluded["liquidity or volatility"] += 1
                continue
            if row["spread_bps"] > limits.max_spread_bps:
                excluded["spread"] += 1
                continue
            if not (0 < ins.min_qty and 0 < ins.qty_step and math.isfinite(ins.min_qty + ins.qty_step)):
                excluded["invalid instrument sizes"] += 1
                continue
            min_qty = math.ceil(ins.min_qty / ins.qty_step - 1e-9) * ins.qty_step
            min_notional = min_qty * row["ask"]
            if min_notional * (1 + ins.taker) > 10 * limits.max_position_pct:
                excluded["minimum order above position cap"] += 1
                continue
            suitability = capital_check(min_qty, row["ask"], ins.taker, row["spread_bps"], 10, limits)
            universe.append({**row, "minimum_notional": min_notional, "lot": ins.qty_step, "taker_fee": ins.taker,
                             "capital_check": suitability})
        self.tickers = rows
        self.universe = sorted(universe, key=lambda item: (-item["turnover"], item["spread_bps"], item["symbol"]))
        self.last_scan = now_ms()
        self.discovery = {"seen": len(instruments), "eligible": len(universe), "excluded": dict(excluded),
                          "scanned_ms": self.last_scan}

    async def _prefetch_spot(self, account_id: int) -> None:
        symbols = [row["symbol"] for row in self.universe]
        bucket = now_ms() // 900_000
        pending = set(await activity.pending_spot(self.db, account_id, now_ms())) - set(symbols)
        self.frames = {key: value for key, value in self.frames.items() if key[1] != "15m" or key[0] in symbols}

        async def load(symbol):
            try:
                frame = await asyncio.wait_for(self._frames(symbol, "15m"), timeout=12)
                if symbol in pending and not validate_candles(frame, "15m", now_ms(), min_bars=120):
                    prices = dict(zip(frame["ts"] + 900_000, frame["close"]))
                    await activity.settle_and_estimate(self.db, account_id, symbol, prices, max(prices), 0)
                self.spot_errors.pop(symbol, None)
            except Exception as error:
                self.spot_errors[symbol] = (bucket, type(error).__name__)

        symbols.extend(sorted(pending))
        for offset in range(0, len(symbols), 8):
            await asyncio.gather(*(load(symbol) for symbol in symbols[offset:offset + 8]))

    async def _scan(self, limits: RiskLimits) -> None:
        try:
            await self.scan(limits)
        except Exception:
            log.exception("experimental instrument refresh failed")

    async def _operational_checks(self) -> None:
        disk = shutil.disk_usage(self.settings.data_dir)
        self.disk = {"free_bytes": disk.free, "total_bytes": disk.total,
                     "warning": disk.free < 2 * 1024**3 or disk.free / disk.total < 0.10}
        alerts = await self.db.kv_get("experimental_alerts", {})
        quote_age = now_ms() - self.last_quote_ms
        problems = {"disk": self.disk["warning"], "okx_websocket": bool(self.feeds) and quote_age > 120_000}
        problems["position_protection"] = bool(self.protection)
        if self.clock is not None:
            problems["okx_clock"] = self.clock.status()["state"] == "unavailable"
        run = await latest_run(self.db)
        self.report_monitor = "ok"
        if run:
            try:
                self.report_day, missing_reports = await activity.build_daily_reports(self.db, run)
                if missing_reports:
                    self.report_monitor = "overdue"
            except Exception:
                self.report_monitor = "error"
                log.exception("experimental daily report generation failed")
        problems["daily_reports"] = self.report_monitor != "ok"
        for problem, raised in problems.items():
            alerted = alerts.get(problem, 0)
            if raised and (not alerted or now_ms() - alerted >= 3_600_000):
                await self.bus.publish("experimental_error", {"mode": ALWAYS_VIRTUAL, "problem": problem}, "error")
                alerts[problem] = now_ms()
            elif not raised and alerted:
                await self.bus.publish("experimental_status", {"mode": ALWAYS_VIRTUAL, "recovered": problem})
                alerts.pop(problem)
        await self.db.kv_set("experimental_alerts", alerts)
        if run:
            await intelligence.score_recent(self.db, self.market)

    async def _run_ops(self) -> None:
        try:
            await self._operational_checks()
        except Exception:
            log.exception("experimental operational checks failed")

    async def _watch(self, key: tuple[str, str]) -> None:
        delay = 1
        while True:
            try:
                async for quote in self.market.watch_books(*key):
                    if fresh(quote) and quote["ts"] > self.quotes.get(key, {}).get("ts", 0):
                        delay = 1
                        self.last_quote_ms = int(quote["recv_ms"])
                        self.quotes[key] = quote
                        for aid, p in self.open_positions.items():
                            if (p["symbol"], p["market"]) != key:
                                continue
                            exit_price = quote["bids"][0][0] if p["dir"] > 0 else quote["asks"][0][0]
                            if ((exit_price - p["stop"]) * p["dir"] <= 0
                                    or p.get("tp") is not None and (exit_price - p["tp"]) * p["dir"] >= 0):
                                self.triggered.setdefault(aid, quote)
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

    async def _protection_incident(self, acc, code: str, detail: str, since: int | None = None) -> None:
        position = acc.position
        stamp = max(now_ms(), position["entry_ts"])
        key = position["trade_id"], code
        if key not in self.incident_written or stamp - self.incident_written[key] >= 60_000:
            await incidents.annotate_trade(self.db, position["trade_id"], acc.id, position["symbol"], position["entry_ts"],
                                           code, max(position["entry_ts"], since if since is not None else stamp),
                                           stamp, detail)
            self.incident_written[key] = stamp

    async def _record_quote_gap(self, acc) -> None:
        code = "clock_sync" if self.clock is not None and self.clock.status()["state"] == "unavailable" else "market_data_gap"
        self.protection[acc.id] = code
        await self._protection_incident(acc, code, "No usable quote for position protection")

    async def _protect(self, acc, pos, trigger, limits) -> float | None:
        key = pos["symbol"], pos["market"]
        quote = self.quotes.get(key)
        if not fresh(quote):
            try:
                quote = await asyncio.wait_for(self.market.book(*key), timeout=5)
            except (TimeoutError, OSError, RuntimeError, KeyError, IndexError, ValueError):
                quote = None
        if not fresh(quote):
            await self._record_quote_gap(acc)
            return None
        mark = quote["bids"][0][0] if pos["dir"] > 0 else quote["asks"][0][0]
        if limits.trailing_stop and "stop_distance" in pos:
            candidate = mark - pos["dir"] * pos["stop_distance"]
            if (candidate - pos["stop"]) * pos["dir"] > 0:
                acc.position = {**pos, "stop": candidate}
        if why := pos.get("protection_exit") or protection_reason(acc.position, trigger if fresh(trigger) else quote):
            if "protection_exit" not in pos:
                # Keep a confirmed trigger across partial fills, disconnects and process restarts.
                acc.position = {**acc.position, "protection_exit": why}
                await save(self.db, acc)
            self.protection.pop(acc.id, None)
            if not await close_position(self.db, self.market, acc, why, limits.max_slippage_bps,
                                        on_book_failure=lambda: self._record_quote_gap(acc)) and acc.position:
                self.protection.setdefault(acc.id, "protection_execution")
                return mark
        self.protection.pop(acc.id, None)
        return mark

    async def step(self, acc, current_limits: RiskLimits, control: dict, global_kill: bool = False,
                   trigger: dict | None = None) -> None:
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
        mark = await self._protect(acc, pos, trigger, limits) if pos else None
        if not pos:
            self.protection.pop(acc.id, None)
        eq = equity(acc, mark)
        risk.on_equity(eq)
        terminate = (acc.status == "stopping" or elapsed >= 30 * 86400 or eq >= TARGET or risk.state.breaker)
        if terminate and acc.position:
            acc.status = "stopping"
            if mark is not None:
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
        if acc.position and not cfg["symbol"]:
            held = acc.position["symbol"]
            await self._evaluate_symbol(acc, state, risk, eq, held)
            symbols = [symbol for symbol in symbols if symbol != held]
        if not symbols:
            if not self.last_scan or now_ms() - self.last_scan > 120_000:
                if not state.get("signal"):
                    await self._decision(acc, state, None, "data", "waiting for fresh instrument discovery")
            else:
                await self._decision(acc, state, None, "risk", "no liquid spot market fits the current balance limits")
        if not cfg["symbol"] and symbols:
            if (state.get("signal") or {}).get("reason") == "waiting for fresh instrument discovery":
                await self._decision(acc, state, None, "signal", "waiting for the next confirmed candle", stage="transition")
            start = self.spot_cursor % len(symbols)
            scanned = symbols[start:start + 16]
            self.spot_cursor = (start + len(scanned)) % len(symbols)
            now = now_ms()
            bucket = now // 900_000
            for symbol in scanned:
                cached = self.frames.get((symbol, "15m"))
                if cached and cached[0] == bucket:
                    if await self._evaluate_symbol(acc, state, risk, eq, symbol, frame=cached[2]):
                        break
                elif (error := self.spot_errors.get(symbol)) and error[0] == bucket:
                    await self._decision(acc, state, symbol, "data", "candle request failed: " + error[1])
                    await activity.record(self.db, acc.id, symbol, bucket * 900_000, 0, state["signal"], {})
            return
        for symbol in symbols:
            if await self._evaluate_symbol(acc, state, risk, eq, symbol):
                break

    async def _evaluate_symbol(self, acc, state, risk, eq, symbol, frame=None) -> bool:
        cfg = acc.config
        market, tf = cfg["market"], cfg["tf"]
        interval = TF_SECONDS[tf] * 1000
        observed = now_ms()
        slot = observed // interval * interval
        if frame is None:
            try:
                frame = await asyncio.wait_for(self._frames(symbol, tf), timeout=6)
            except Exception as error:
                await self._decision(acc, state, symbol, "data", "candle request failed: " + type(error).__name__)
                await activity.record(self.db, acc.id, symbol, slot, 0, state["signal"], {})
                return False
        observed = now_ms()
        errors = validate_candles(frame, tf, observed, min_bars=120)
        if errors:
            await self._decision(acc, state, symbol, "data", "; ".join(errors))
            await activity.record(self.db, acc.id, symbol, slot, 0, state["signal"], {"candles": len(frame)})
            return False
        ts = int(frame["ts"].iat[-1])
        bars = dict(state.get("bars", {}))
        retries = dict(state.get("pending_entries", {}))
        if bars.get(symbol) == ts and symbol not in retries:
            return False
        try:
            features = Features(frame, tf)
            signals, stop, tp, max_hold = run_spec(SPECS[cfg["strategy"]], features, cfg["params"])
            prev, direction, regime_now = int(signals[-2]), int(signals[-1]), str(features.regime().iat[-1])
            trigger = trigger_inputs(features, cfg["strategy"], cfg["params"], regime_now)
        except (ValueError, FloatingPointError, KeyError, IndexError) as error:
            log.exception("experimental signal calculation failed for %s on account %s", symbol, acc.id)
            await self._decision(acc, state, symbol, "validation", "signal calculation failed: " + type(error).__name__)
            await activity.record(self.db, acc.id, symbol, ts + interval, 0, state["signal"], {})
            state["bars"] = bars | {symbol: ts}
            return False
        close_ms = ts + interval
        candidate = transition(prev, direction)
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
        live_signal = candidate and 0 <= observed - close_ms <= ENTRY_WINDOW_MS
        model = await activity.settle_and_estimate(self.db, acc.id, symbol,
            dict(zip(frame["ts"] + interval, frame["close"])), close_ms, candidate)
        ticker = self.tickers.get((symbol, market), {})
        book = self.quotes.get((symbol, market))
        spread = ((book["asks"][0][0] - book["bids"][0][0]) / ref * 10_000 if fresh(book)
                  else ticker.get("spread_bps"))
        cost_pct = (spread / 10_000 + 2 * (FEES[market]["taker"] + risk.limits.max_slippage_bps / 10_000)
                    if spread is not None else None)
        move = model["expected_move_pct"]
        detail = {**model, "horizon_ms": interval, "regime": regime_now, "signal_age_ms": observed - close_ms,
                  "candle_close_ms": close_ms, "cost_pct": cost_pct,
                  "expected_net_pct": move - cost_pct if move is not None and cost_pct is not None else None,
                  "reference": ref, "planned_move_pct": float(tp[-1] / ref) if math.isfinite(tp[-1]) else None,
                  "stop_distance_pct": float(stop[-1] / ref) if math.isfinite(stop[-1]) else None,
                  "entry": "fresh directional transition, live book and risk approval",
                  "exit": "virtual stop, take profit, signal reversal or max hold",
                  "max_hold_bars": int(max_hold), "raw_target": direction, "previous_target": prev,
                  "trigger_inputs": trigger,
                  "turnover": ticker.get("turnover"), "range_24h": ticker.get("range_24h")}
        if acc.position:
            if acc.position["symbol"] == symbol:
                aged = max_hold and now_ms() - acc.position["entry_ts"] >= max_hold * interval
                if direction != acc.position["dir"] or aged:
                    await close_position(self.db, self.market, acc, "strategy exit or holding period", risk.limits.max_slippage_bps)
            await self._decision(acc, state, symbol, "position", "existing position managed; no additional entry", stage="position")
            filled = False
        else:
            filled = await self._entry(acc, state, risk, eq, symbol, prev, direction, close_ms, stop[-1], tp[-1], regime_now)
        result = state["signal"]
        detail["stage"] = result.get("stage")
        detail["checks"] = result.get("checks", {})
        if live_signal:
            estimate = await intelligence.forecast(self.db, acc.id, candidate, observed, market, cost_pct)
            detail["intelligence"] = {**estimate, "initial_reason": result["reason"],
                                      "initial_disposition": result["category"]}
        if result.get("stage") in ("metadata", "book") and live_signal:
            retries[symbol] = close_ms
        else:
            retries.pop(symbol, None)
            self.pending_books.pop((symbol, market), None)
        state["pending_entries"] = {s: ms for s, ms in retries.items() if observed - ms <= ENTRY_WINDOW_MS}
        await activity.record(self.db, acc.id, symbol, close_ms, candidate, result, detail,
                              due_ms=close_ms + interval if live_signal else None, reference=ref, observed_ms=observed)
        return filled

    async def _decision(self, acc, state, symbol, category, reason, **detail) -> None:
        msg = {"symbol": symbol, "category": category, "reason": reason, **detail}
        if state.get("signal") != msg:
            await self._event(acc, "decision", reason, symbol=symbol, category=category, **detail)
        state["signal"] = msg

    async def _entry(self, acc, state, risk, eq, symbol, prev, direction, close_ms, stop, tp, market_regime) -> bool:
        market = acc.config["market"]
        limits = risk.limits
        age = now_ms() - close_ms
        if not transition(prev, direction):
            await self._decision(acc, state, symbol, "signal", "HOLD: no fresh directional entry", stage="transition")
            return False
        if self.protection:
            await self._decision(acc, state, symbol, "data", "open position protection degraded", stage="book")
            return False
        if not 0 <= age <= ENTRY_WINDOW_MS:
            await self._decision(acc, state, symbol, "data", "signal arrived after the entry window", stage="timing",
                                 checks={"age_ms": age, "remaining_ms": ENTRY_WINDOW_MS - age})
            return False
        ticker = self.tickers.get((symbol, market))
        if not ticker or now_ms() - self.last_scan > 120_000:
            await self._decision(acc, state, symbol, "data", "instrument discovery is missing or stale", stage="metadata")
            return False
        try:
            ins = await asyncio.wait_for(self.market.instrument(symbol, market), timeout=4)
        except (TimeoutError, RuntimeError, ValueError) as error:
            await self._decision(acc, state, symbol, "data", "instrument metadata failed: " + type(error).__name__, stage="metadata")
            return False
        if check := market_gate(ticker, ins, eq, acc.cash, limits):
            await self._decision(acc, state, symbol, check.category, check.reason, stage=check.stage, checks=check.values)
            return False
        book = self.quotes.get((symbol, market))
        if not fresh(book):
            if market == "spot" and len(self.pending_books) < 16:
                self.pending_books[(symbol, market)] = close_ms + ENTRY_WINDOW_MS
            await self._decision(acc, state, symbol, "data", "no fresh websocket book", stage="book")
            return False
        if now_ms() - close_ms > ENTRY_WINDOW_MS:
            await self._decision(acc, state, symbol, "data", "signal arrived after the entry window", stage="timing")
            return False
        return await self._size_and_fill(acc, state, risk, eq, symbol, direction, close_ms, stop, tp, market_regime, ins, book)

    async def _size_and_fill(self, acc, state, risk, eq, symbol, direction, close_ms, stop, tp, market_regime, ins, book):
        plan = plan_entry(risk, eq, acc.cash, symbol, direction, stop, tp, ins, book, now_ms())
        if not plan.qty:
            await self._decision(acc, state, symbol, plan.category, plan.reason, stage=plan.stage, checks=plan.values)
            return False
        async def guard(session):
            if self.protection or not fresh(book):
                return False
            if self.db.is_pg:
                await session.execute(text("SELECT pg_advisory_xact_lock(724120)"))
            row = await session.get(KV, command_key(acc.run))
            ctl = await session.get(KV, f"{trading_state.CONTROL}.kill")
            kill = (ctl.value.get("v") or {}) if ctl else {}
            return not (row and row.value["action"] in ("pause", "stop", "emergency") or kill.get("requested"))
        context = {"regime": market_regime, "signal_close_ms": close_ms, **plan.values}
        acc.state = state
        ok, reason = await open_position(self.db, self.market, acc, symbol=symbol, market=acc.config["market"],
                                         direction=direction, qty=plan.qty, stop_d=float(stop), tp_d=plan.values["target_distance"],
                                         reason=f"{acc.config['strategy']} ({market_regime}) · {plan.reason}",
                                         max_slip_bps=risk.limits.max_slippage_bps, decided_ms=now_ms(),
                                         source=acc.name, context=context, entry_guard=guard,
                                         reference_price=plan.values["reference_price"], max_notional=plan.values["position_cap"])
        await self._decision(acc, state, symbol, "open" if ok else "execution", reason, stage="execution", checks=plan.values)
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
                "regimes": dict(regimes), "hypotheses": hypotheses[-10:],
                "incident_comparison": incidents.trade_results(trades)}

    async def cycle(self) -> None:
        if self.db.is_pg:
            await self._check_lease()
        if now_ms() - self.last_ops_ms >= 60_000 and (self.ops is None or self.ops.done()):
            self.last_ops_ms = now_ms()
            self.ops = asyncio.create_task(self._run_ops())
        current = await trading_state.get_limits(self.db)
        global_ctl = await trading_state.get_control(self.db)
        clock_ready = self.clock is None or self.clock.status()["state"] == "synchronized"
        if clock_ready and now_ms() - self.last_scan_attempt > 60_000 and (self.scanner is None or self.scanner.done()):
            self.last_scan_attempt = now_ms()
            self.scanner = asyncio.create_task(self._scan(current))
        async with self.db.session() as ses:
            active = (await ses.scalars(select(VirtualAccount).where(VirtualAccount.kind == KIND,
                                                                     VirtualAccount.status.in_(ACTIVE)))).all()
        keys = {(a.config["symbol"], a.config["market"]) for a in active if a.config["symbol"]}
        spot = next((a for a in active if not a.config["symbol"]), None)
        if spot and now_ms() - self.last_prefetch_ms >= 5_000 and (self.prefetch is None or self.prefetch.done()):
            self.last_prefetch_ms = now_ms()
            self.prefetch = asyncio.create_task(self._prefetch_spot(spot.id))
        self.pending_books = {key: expiry for key, expiry in self.pending_books.items() if expiry >= now_ms()}
        keys.update(self.pending_books)
        keys.update((a.position["symbol"], a.position["market"]) for a in active if a.position)
        for key in self.feeds.keys() - keys:
            self.feeds.pop(key).cancel()
            self.quotes.pop(key, None)
        for key in keys - self.feeds.keys():
            self.feeds[key] = asyncio.create_task(self._watch(key))
        self.open_positions = {a.id: a.position for a in active if a.position}
        self.protection = {aid: reason for aid, reason in self.protection.items() if aid in self.open_positions}
        trade_ids = {p["trade_id"] for p in self.open_positions.values()}
        self.incident_written = {k: ts for k, ts in self.incident_written.items() if k[0] in trade_ids}
        priority, self.triggered = self.triggered, {}
        active.sort(key=lambda a: (not bool(a.position), a.id not in priority))
        for a in active:
            control = await self.db.kv_get(command_key(a.run), {})
            try:
                if a.position and self.previous_heartbeat:
                    await self._protection_incident(a, "worker_gap", "No worker heartbeat for more than 60 seconds",
                                                    since=self.previous_heartbeat)
                await asyncio.wait_for(
                    self.step(a, current, control, bool((global_ctl.get("kill") or {}).get("requested")),
                              priority.get(a.id)), timeout=12,
                )
            except Exception as exc:
                log.exception("experimental paper account %s failed", a.id)
                if a.position:
                    self.protection[a.id] = "position_cycle_error"
                    await self._protection_incident(a, "position_cycle_error", type(exc).__name__)
                await self._event(a, "error", type(exc).__name__)
                await self._notify(a, "error", error=type(exc).__name__)
            if a.position:
                self.open_positions[a.id] = a.position
            else:
                self.open_positions.pop(a.id, None)
        latest = max((int(q["recv_ms"]) for q in self.quotes.values() if fresh(q)), default=0)
        self.previous_heartbeat = None
        await self.db.kv_set(STATUS_KEY, {"heartbeat_ms": now_ms(), "quote_ms": latest, "mode": ALWAYS_VIRTUAL,
                                          "feed": "websocket" if latest else "no fresh websocket",
                                          "universe": self.universe, "active_accounts": len(active),
                                          "discovery": self.discovery, "started_ms": self.started_ms, "disk": self.disk,
                                          "clock": self.clock.status() if self.clock is not None else None,
                                          "protection": self.protection, "daily_reports": self.report_monitor,
                                          "report_day": self.report_day})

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
            previous = (await self.db.kv_get(STATUS_KEY, {})).get("heartbeat_ms", 0)
            if previous and now_ms() - previous > 60_000:
                self.previous_heartbeat = previous
            clock_task = asyncio.create_task(self.clock.run()) if self.clock is not None else None
            try:
                while True:
                    self.wake.clear()
                    await self.cycle()
                    try:
                        await asyncio.wait_for(self.wake.wait(), 2)
                    except TimeoutError:
                        pass
            finally:
                tasks = list(self.feeds.values()) + [task for task in (self.scanner, self.prefetch, self.ops, clock_task) if task]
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
    db, market = Database(settings.database_url), OKXPublic(settings.data_dir, calibrated_clock=True)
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
