"""Execution Engine.

Order lifecycle (write-ahead, so a crash at any point is recoverable):
  1. OrderRow written as PENDING with a deterministic client id (same decision -> same id,
     so a retry or a restart cannot place it twice; the venue also dedupes on client id);
  2. order sent; a send that errors ambiguously is marked UNKNOWN, never assumed filled;
  3. status polled until terminal; leftovers of a partial fill are cancelled;
  4. only confirmed fills create / shrink positions.
On start-up `recover()` resolves every non-terminal order against the exchange and then
`reconcile()` compares local positions with the venue; a mismatch trips the breaker.

Protection: where the venue supports it (OKX OCO algo orders), every open position also carries an
exchange-side stop-loss + take-profit, so it stays protected if this server or its network dies.
The worker keeps checking stops itself as a second line. `sync_protection()` (every cycle) books
positions the exchange closed, re-places missing protection and resizes it after partial closes.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timezone

from sqlalchemy import select

from core.events import EventBus
from core.types import (Action, Decision, Direction, MarketInfo, MarketSnapshot, OrderRequest, OrderResult,
                        OrderStatus, Position, Side, now_ms)
from database.models import OrderRow, PositionRow
from database.session import Database
from exchange_adapters.base import ExchangeAdapter, ExchangeError, ExchangeUnavailable
from risk_management.engine import RiskEngine, RiskVerdict

log = logging.getLogger(__name__)
TERMINAL = {OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED}
OPEN_STATES = [str(s) for s in (OrderStatus.PENDING, OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED, OrderStatus.UNKNOWN)]


def client_id(*parts) -> str:
    return "ats" + hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest()[:29]


def row_to_position(r: PositionRow) -> Position:
    return Position(r.symbol, Direction(r.direction), r.qty, r.entry_price, r.stop_loss, r.take_profit,
                    r.trail_distance, int(r.opened_at.timestamp() * 1000), r.fees, r.id, r.strategy, r.open_reason)


class ExecutionEngine:
    def __init__(self, adapter: ExchangeAdapter, db: Database, risk: RiskEngine, mode: str,
                 bus: EventBus | None = None, poll_interval: float = 1.0, fill_timeout: float = 30.0,
                 permission=None) -> None:
        self.adapter, self.db, self.risk, self.mode, self.bus = adapter, db, risk, mode, bus
        self.poll_interval, self.fill_timeout = poll_interval, fill_timeout
        # callable -> (ok, reason): re-checked right before every order (mode may be revoked)
        self.permission = permission or (lambda: (True, ""))
        self._lock = asyncio.Lock()

    async def _emit(self, kind: str, data: dict, level: str = "info") -> None:
        if self.bus:
            await self.bus.publish(kind, data, level)

    # --- queries ----------------------------------------------------------------------
    async def open_positions(self, symbol: str | None = None) -> list[Position]:
        query = select(PositionRow).where(PositionRow.mode == self.mode, PositionRow.status == "open")
        if symbol is not None:
            query = query.where(PositionRow.symbol == symbol)
        async with self.db.session() as s:
            rows = (await s.execute(query)).scalars()
            return [row_to_position(r) for r in rows]

    async def _has_inflight(self, symbol: str) -> bool:
        async with self.db.session() as s:
            q = select(OrderRow.id).where(OrderRow.mode == self.mode, OrderRow.symbol == symbol, OrderRow.status.in_(OPEN_STATES))
            return (await s.execute(q)).first() is not None

    # --- core order flow ----------------------------------------------------------------
    async def _submit(self, req: OrderRequest, expected: float, purpose: str, decision_id: int | None,
                      position_id: int | None) -> OrderResult:
        async with self.db.session() as s, s.begin():
            if (await s.execute(select(OrderRow).where(OrderRow.client_id == req.client_id))).scalar_one_or_none():
                raise ExchangeError(f"duplicate order {req.client_id} refused")
            s.add(OrderRow(client_id=req.client_id, mode=self.mode, symbol=req.symbol, side=str(req.side), type=req.type,
                           qty=req.qty, price=req.price, expected_price=expected, status=str(OrderStatus.PENDING),
                           reduce_only=req.reduce_only, purpose=purpose, decision_id=decision_id, position_id=position_id))
        self.risk.record_order()
        try:
            res = await self.adapter.create_order(req)
            self.risk.record_exchange_ok()
        except ExchangeUnavailable as e:
            # ambiguous: may or may not have reached the venue -> look it up, never assume
            log.warning("send of %s ambiguous: %s", req.client_id, e)
            res = await self._lookup(req) or OrderResult(req.client_id, None, OrderStatus.UNKNOWN, raw={"error": str(e)})
        except ExchangeError as e:
            self.risk.record_error(str(e))
            res = OrderResult(req.client_id, None, OrderStatus.REJECTED, raw={"error": str(e)})
        res = await self._await_terminal(req, res)
        await self._save(res)
        return res

    async def _lookup(self, req: OrderRequest) -> OrderResult | None:
        for _ in range(3):
            try:
                return await self.adapter.fetch_order(req.client_id, req.symbol)
            except ExchangeUnavailable:
                await asyncio.sleep(self.poll_interval)
        return None

    async def _await_terminal(self, req: OrderRequest, res: OrderResult) -> OrderResult:
        deadline = asyncio.get_running_loop().time() + self.fill_timeout
        while res.status not in TERMINAL:
            if asyncio.get_running_loop().time() > deadline:
                try:  # cancel the unfilled remainder, then read the final state
                    await self.adapter.cancel_order(req.client_id, req.symbol, res.exchange_id)
                except (ExchangeError, ExchangeUnavailable) as e:
                    log.warning("cancel %s failed: %s", req.client_id, e)
                final = await self._lookup(req)
                return final or res  # still UNKNOWN -> recover() resolves it later
            await asyncio.sleep(self.poll_interval)
            try:
                res = await self.adapter.fetch_order(req.client_id, req.symbol, res.exchange_id) or res
            except ExchangeUnavailable:
                continue
        return res

    async def _save(self, res: OrderResult) -> None:
        async with self.db.session() as s, s.begin():
            row = (await s.execute(select(OrderRow).where(OrderRow.client_id == res.client_id))).scalar_one()
            row.status, row.exchange_id, row.filled = str(res.status), res.exchange_id, res.filled
            row.avg_price, row.fee, row.raw = res.avg_price, res.fee, res.raw
            row.error = (res.raw or {}).get("error")

    # --- open / close -------------------------------------------------------------------
    async def open_position(self, d: Decision, verdict: RiskVerdict, info: MarketInfo, snapshot: MarketSnapshot | None,
                            decision_id: int | None = None, max_quote_age_s: float = 30.0) -> PositionRow | None:
        async with self._lock:
            ok, why = self.permission()
            if not ok:
                raise PermissionError(f"trading not permitted: {why}")
            if not verdict.approved or d.action not in (Action.LONG, Action.SHORT):
                raise ValueError("decision not approved by risk engine")
            if snapshot is None or snapshot.age_s() > max_quote_age_s:
                raise ValueError("quote stale at execution time")
            if await self._has_inflight(d.symbol) or any(p.symbol == d.symbol for p in await self.open_positions()):
                raise ValueError("order or position already exists for symbol")
            side = Side.BUY if d.action == Action.LONG else Side.SELL
            expected = snapshot.ask if side == Side.BUY else snapshot.bid
            req = OrderRequest(d.symbol, side, verdict.qty, client_id(self.mode, d.symbol, d.action, d.ts))
            res = await self._submit(req, expected, "open", decision_id, None)
            if res.filled <= 0 or not res.avg_price:
                await self._emit("order_failed", {"symbol": d.symbol, "status": str(res.status), "error": (res.raw or {}).get("error")}, "warning")
                return None
            slip = self.risk.check_slippage(expected, res.avg_price)
            # keep the planned stop/target distances relative to the actual fill
            shift = res.avg_price - (d.entry or res.avg_price)
            async with self.db.session() as s, s.begin():
                pos = PositionRow(mode=self.mode, symbol=d.symbol, direction=str(Direction.LONG if side == Side.BUY else Direction.SHORT),
                                  qty=res.filled, entry_price=res.avg_price,
                                  stop_loss=d.stop_loss + shift if d.stop_loss else None,
                                  take_profit=d.take_profit + shift if d.take_profit else None,
                                  trail_distance=d.trail_distance, strategy=d.strategy[:200],
                                  open_reason=" | ".join(d.reasons)[:4000], fees=res.fee)
                s.add(pos)
                await s.flush()
                row = (await s.execute(select(OrderRow).where(OrderRow.client_id == req.client_id))).scalar_one()
                row.position_id = pos.id
            await self._protect(pos.id)
            await self._emit("position_opened", {"symbol": d.symbol, "direction": pos.direction, "qty": pos.qty,
                                                 "price": pos.entry_price, "stop": pos.stop_loss, "target": pos.take_profit,
                                                 "partial": res.status != OrderStatus.FILLED, "slippage_bps": round(slip, 2),
                                                 "mode": self.mode, "reason": d.reasons[0] if d.reasons else ""})
            return pos

    async def close_position(self, pos_id: int, reason: str) -> bool:
        """Close (fully, or as much as fills). Returns True when the position is fully closed."""
        async with self._lock:
            async with self.db.session() as s:
                p = await s.get(PositionRow, pos_id)
            if p is None or p.status != "open":
                return True
            if await self._has_inflight(p.symbol):
                return False
            if p.protective_state == "active":
                state = await self._unprotect(p)
                if state != "canceled":
                    return state == "triggered"   # triggered: the exchange closed it; live: retry next cycle
            side = Side.SELL if p.direction == str(Direction.LONG) else Side.BUY
            qty = p.qty
            if getattr(self.adapter, "market_type", "") == "spot" and self.mode in ("testnet", "live"):
                base = p.symbol.split("/")[0]
                free = (await self.adapter.fetch_balance()).get(base, {}).get("free", 0.0)
                qty = min(qty, free)   # fees charged in base can leave slightly less than bought
            attempt = int(now_ms() // 1000)
            req = OrderRequest(p.symbol, side, qty, client_id(self.mode, "close", pos_id, attempt), reduce_only=True)
            res = await self._submit(req, p.entry_price, "close", None, pos_id)
            if res.filled <= 0 or not res.avg_price:
                await self._emit("order_failed", {"symbol": p.symbol, "status": str(res.status), "purpose": "close",
                                                  "error": (res.raw or {}).get("error")}, "error")
                return False
            sign = 1 if p.direction == str(Direction.LONG) else -1
            async with self.db.session() as s, s.begin():
                p = await s.get(PositionRow, pos_id)
                gross = sign * (res.avg_price - p.entry_price) * res.filled
                fee_part = p.fees * (res.filled / p.qty) + res.fee
                remaining = p.qty - res.filled
                if remaining <= max(1e-12, p.qty * 1e-6) or qty < p.qty and res.status == OrderStatus.FILLED:
                    p.status, p.exit_price, p.closed_at = "closed", res.avg_price, datetime.now(timezone.utc)
                    p.pnl = (p.pnl or 0.0) + gross - fee_part
                    p.fees += res.fee
                    p.close_reason = reason
                    done = True
                else:   # partial close: book realised part, keep the rest open
                    p.pnl = (p.pnl or 0.0) + gross - fee_part
                    p.fees = p.fees * (remaining / p.qty) + 0.0
                    p.qty = remaining
                    done = False
                pnl, sym, direction = p.pnl, p.symbol, p.direction
            if not done:
                await self._protect(pos_id)   # resize protection to the remaining quantity
            await self._emit("position_closed" if done else "position_reduced",
                             {"symbol": sym, "direction": direction, "price": res.avg_price, "pnl": round(pnl or 0, 4),
                              "reason": reason, "mode": self.mode}, "info")
            return done

    async def update_stop(self, pos_id: int, stop: float) -> None:
        async with self.db.session() as s, s.begin():
            p = await s.get(PositionRow, pos_id)
            if not p or p.status != "open":
                return
            old = p.stop_loss
            p.stop_loss = stop
        # move the exchange stop only for meaningful changes (each move is a cancel + new order)
        if p.protective_state == "active" and (not old or abs(stop - old) / old > 0.002):
            async with self._lock:
                if await self._unprotect(p) == "canceled":
                    await self._protect(pos_id)

    # --- exchange-native protection ------------------------------------------------------
    async def _set_protection(self, pos_id: int, exchange_id: str | None, state: str) -> None:
        async with self.db.session() as s, s.begin():
            p = await s.get(PositionRow, pos_id)
            p.protective_id, p.protective_state = exchange_id, state

    async def _protect(self, pos_id: int) -> None:
        if not self.adapter.supports_protective:
            return
        async with self.db.session() as s:
            p = await s.get(PositionRow, pos_id)
        if p is None or p.status != "open" or not p.stop_loss or not p.take_profit:
            return
        side = "sell" if p.direction == str(Direction.LONG) else "buy"
        cid = client_id(self.mode, "protect", pos_id, now_ms())
        try:
            res = await self.adapter.place_protective(p.symbol, side, p.qty, p.stop_loss, p.take_profit, cid)
            ok = res.status not in (OrderStatus.REJECTED, OrderStatus.CANCELED) and res.exchange_id
            await self._set_protection(pos_id, res.exchange_id, "active" if ok else "failed")
            if not ok:
                raise ExchangeError(f"protective order {res.status}: {(res.raw or {}).get('error')}")
        except (ExchangeError, ExchangeUnavailable) as e:
            if p.protective_state != "failed":
                await self._set_protection(pos_id, None, "failed")
            self.risk.record_error(f"protective order for {p.symbol}: {e}")
            await self._emit("protection_failed", {"symbol": p.symbol, "error": str(e)[:300],
                                                   "note": "worker-side stop still active; retrying every cycle"}, "error")

    async def _unprotect(self, p: PositionRow) -> str:
        """Cancel the exchange stop -> 'canceled'; 'triggered' if it already fired (position booked as closed);
        'live' if it could not be cancelled (nothing else is sent, so the position is never closed twice)."""
        try:
            await self.adapter.cancel_protective(p.symbol, p.protective_id)
        except (ExchangeError, ExchangeUnavailable) as e:
            log.warning("cancel protection %s: %s", p.protective_id, e)
        try:
            res = await self.adapter.fetch_protective(p.symbol, p.protective_id)
        except (ExchangeError, ExchangeUnavailable) as e:
            log.warning("protection status unknown %s: %s", p.protective_id, e)
            return "live"   # unknown state: do not risk a second exit order
        if res is not None and res.status == OrderStatus.FILLED:
            await self._book_exchange_exit(p.id, res)
            return "triggered"
        if res is None or res.status in (OrderStatus.OPEN, OrderStatus.PENDING, OrderStatus.PARTIALLY_FILLED, OrderStatus.UNKNOWN):
            if res is not None:
                await self._emit("protection_cancel_failed", {"symbol": p.symbol, "id": p.protective_id}, "error")
                return "live"
        await self._set_protection(p.id, None, "canceled")
        return "canceled"

    async def _book_exchange_exit(self, pos_id: int, res: OrderResult) -> None:
        async with self.db.session() as s, s.begin():
            p = await s.get(PositionRow, pos_id)
            if p is None or p.status != "open":
                return
            px = res.avg_price or p.stop_loss or p.entry_price
            sign = 1 if p.direction == str(Direction.LONG) else -1
            p.status, p.exit_price, p.closed_at = "closed", px, datetime.now(timezone.utc)
            p.pnl = (p.pnl or 0.0) + sign * (px - p.entry_price) * p.qty - p.fees - res.fee
            p.fees += res.fee
            hit = "stop-loss" if sign * (px - p.entry_price) < 0 else "take-profit"
            p.close_reason = f"exchange {hit} triggered at {px:.6g}"
            p.protective_state = "triggered"
            sym, direction, pnl, reason = p.symbol, p.direction, p.pnl, p.close_reason
        await self._emit("position_closed", {"symbol": sym, "direction": direction, "price": px, "pnl": round(pnl, 4),
                                             "reason": reason, "mode": self.mode}, "info")

    async def sync_protection(self) -> None:
        if not self.adapter.supports_protective:
            return
        async with self.db.session() as s:
            rows = (await s.execute(select(PositionRow).where(PositionRow.mode == self.mode, PositionRow.status == "open"))).scalars().all()
        for p in rows:
            if p.protective_state == "active" and p.protective_id:
                try:
                    res = await self.adapter.fetch_protective(p.symbol, p.protective_id)
                except (ExchangeError, ExchangeUnavailable) as e:
                    log.warning("protection status %s: %s", p.protective_id, e)
                    continue
                if res is not None and res.status == OrderStatus.FILLED:
                    await self._book_exchange_exit(p.id, res)
                elif res is None or res.status in (OrderStatus.CANCELED, OrderStatus.REJECTED):
                    await self._protect(p.id)    # cancelled outside the system: restore it
            elif p.stop_loss and p.take_profit:
                await self._protect(p.id)

    # --- crash recovery & reconciliation ------------------------------------------------
    async def recover(self) -> list[str]:
        notes = []
        async with self.db.session() as s:
            rows = (await s.execute(select(OrderRow).where(OrderRow.mode == self.mode, OrderRow.status.in_(OPEN_STATES)))).scalars().all()
        for r in rows:
            try:
                res = await self.adapter.fetch_order(r.client_id, r.symbol, r.exchange_id)
            except (ExchangeError, ExchangeUnavailable) as e:
                notes.append(f"{r.client_id}: lookup failed ({e}); left for next recovery")
                continue
            if res is None:
                if r.status == str(OrderStatus.PENDING) or r.status == str(OrderStatus.UNKNOWN):
                    res = OrderResult(r.client_id, None, OrderStatus.REJECTED, raw={"error": "never reached exchange (recovered)"})
                else:
                    notes.append(f"{r.client_id}: not found on exchange; manual check required")
                    self.risk.trip(f"order {r.client_id} missing on exchange after restart")
                    continue
            await self._save(res)
            if res.filled > 0 and r.purpose == "open" and r.position_id is None:
                async with self.db.session() as s, s.begin():
                    pos = PositionRow(mode=self.mode, symbol=r.symbol, direction="long" if r.side == "buy" else "short",
                                      qty=res.filled, entry_price=res.avg_price or r.expected_price or 0.0, fees=res.fee,
                                      open_reason="recovered after restart: protective stop must be set by user",
                                      strategy="recovered")
                    s.add(pos)
                self.risk.trip(f"recovered unconfirmed fill on {r.symbol}; review stops before resuming")
            notes.append(f"{r.client_id}: recovered as {res.status} filled={res.filled}")
        return notes

    async def reconcile(self, symbols: list[str]) -> list[str]:
        """Compare local open positions with the venue. Never 'fixes' silently."""
        local = {p.symbol: p for p in await self.open_positions()}
        issues = []
        if getattr(self.adapter, "market_type", "swap") == "spot" and self.mode in ("testnet", "live"):
            bal = await self.adapter.fetch_balance()
            for sym, p in local.items():
                held = bal.get(sym.split("/")[0], {}).get("total", 0.0)
                if held < p.qty * 0.98:
                    issues.append(f"{sym}: local position {p.qty} but exchange holds {held}")
        else:
            remote = {p.symbol: p for p in await self.adapter.fetch_positions(symbols)}
            for sym in set(local) | set(remote):
                lq = local[sym].qty * (1 if local[sym].direction == Direction.LONG else -1) if sym in local else 0.0
                rq = remote[sym].qty * (1 if remote[sym].direction == Direction.LONG else -1) if sym in remote else 0.0
                if abs(lq - rq) > max(abs(lq), abs(rq)) * 0.01 + 1e-9:
                    issues.append(f"{sym}: local {lq} vs exchange {rq}")
        if issues:
            self.risk.trip("position mismatch with exchange: " + "; ".join(issues))
            await self._emit("reconcile_mismatch", {"issues": issues}, "error")
        return issues
