"""Paper exchange: virtual balance, real market data.

Quotes and order books come from the real exchange (public endpoints). Market orders
walk the live order book level by level, so fills include real spread and depth impact;
orders larger than the visible book fill partially. Fees use the venue's taker fee.
State is serialisable so the service can persist it across restarts.
"""
from __future__ import annotations

import asyncio
from typing import AsyncIterator

import pandas as pd

from core.types import Direction, MarketInfo, MarketSnapshot, OrderRequest, OrderResult, OrderStatus, Position, Side
from exchange_adapters.base import ExchangeAdapter, ExchangeError


def walk_book(levels: list[list[float]], qty: float) -> tuple[float, float]:
    """Return (filled_qty, avg_price) consuming `levels` [[price, size], ...] best first."""
    left, cost = qty, 0.0
    for price, size, *_ in levels:
        take = min(left, float(size))
        cost += take * float(price)
        left -= take
        if left <= 1e-12:
            break
    filled = qty - max(left, 0.0)
    return filled, (cost / filled if filled > 0 else 0.0)


class PaperExchange(ExchangeAdapter):
    def __init__(self, data: ExchangeAdapter, start_balance: float, quote: str = "USDT",
                 allow_short: bool | None = None, leverage: float = 1.0, latency_s: float = 0.0) -> None:
        self.data, self.name, self.mode = data, f"paper:{data.name}", "paper"
        self.quote, self.leverage, self.latency_s = quote, leverage, latency_s
        self.allow_short = allow_short
        self.cash = float(start_balance)
        self.start_balance = float(start_balance)
        self.positions: dict[str, dict] = {}         # symbol -> {"qty": signed, "entry": avg}
        self.orders: dict[str, OrderResult] = {}
        self.marks: dict[str, float] = {}

    # --- persistence ----------------------------------------------------------------
    def state_dict(self) -> dict:
        return {"cash": self.cash, "start_balance": self.start_balance, "positions": self.positions,
                "orders": {k: {"exchange_id": v.exchange_id, "status": str(v.status), "filled": v.filled,
                               "avg_price": v.avg_price, "fee": v.fee} for k, v in list(self.orders.items())[-500:]}}

    def load_state(self, d: dict) -> None:
        self.cash = float(d["cash"])
        self.start_balance = float(d.get("start_balance", self.cash))
        self.positions = {k: dict(v) for k, v in d.get("positions", {}).items()}
        self.orders = {k: OrderResult(k, v["exchange_id"], OrderStatus(v["status"]), v["filled"], v["avg_price"], v["fee"])
                       for k, v in d.get("orders", {}).items()}

    # --- market data: delegated ----------------------------------------------------
    async def server_time_offset_ms(self) -> int:
        return await self.data.server_time_offset_ms()

    async def fetch_ohlcv(self, symbol, timeframe, since=None, limit=300) -> pd.DataFrame:
        return await self.data.fetch_ohlcv(symbol, timeframe, since, limit)

    async def fetch_snapshot(self, symbol) -> MarketSnapshot:
        s = await self.data.fetch_snapshot(symbol)
        self.marks[symbol] = s.mid
        return s

    async def watch_snapshots(self, symbol) -> AsyncIterator[MarketSnapshot]:
        async for s in self.data.watch_snapshots(symbol):
            self.marks[symbol] = s.mid
            yield s

    async def fetch_order_book(self, symbol, depth=20) -> dict:
        return await self.data.fetch_order_book(symbol, depth)

    async def market_info(self, symbol) -> MarketInfo:
        info = await self.data.market_info(symbol)
        if self.allow_short is not None:
            info.supports_short = self.allow_short
        return info

    # --- account ------------------------------------------------------------------------
    def equity(self) -> float:
        return self.cash + sum((self.marks.get(s, p["entry"]) - p["entry"]) * p["qty"] for s, p in self.positions.items())

    def used(self) -> float:
        return sum(abs(p["qty"]) * self.marks.get(s, p["entry"]) for s, p in self.positions.items())

    async def fetch_balance(self) -> dict[str, dict[str, float]]:
        eq = self.equity()
        return {self.quote: {"free": max(0.0, eq * self.leverage - self.used()), "total": eq}}

    async def fetch_positions(self, symbols) -> list[Position]:
        return [Position(s, Direction.LONG if p["qty"] > 0 else Direction.SHORT, abs(p["qty"]), p["entry"])
                for s, p in self.positions.items() if p["qty"] != 0 and (not symbols or s in symbols)]

    def _apply_fill(self, symbol: str, side: Side, qty: float, price: float, fee: float) -> None:
        p = self.positions.get(symbol, {"qty": 0.0, "entry": 0.0})
        q, e = p["qty"], p["entry"]
        d = qty if side == Side.BUY else -qty
        if q == 0 or (q > 0) == (d > 0):
            p = {"qty": q + d, "entry": (q * e + d * price) / (q + d)}
        else:
            closed = min(abs(d), abs(q))
            self.cash += (price - e) * closed * (1 if q > 0 else -1)
            nq = q + d
            p = {"qty": nq, "entry": e if (nq != 0 and (nq > 0) == (q > 0)) else price}
        self.cash -= fee
        if abs(p["qty"]) < 1e-12:
            self.positions.pop(symbol, None)
        else:
            self.positions[symbol] = p

    async def create_order(self, req: OrderRequest) -> OrderResult:
        if req.client_id in self.orders:                      # idempotent like a real venue
            return self.orders[req.client_id]
        if req.type != "market":
            raise ExchangeError("paper exchange supports market orders only")
        info = await self.market_info(req.symbol)
        cur = self.positions.get(req.symbol, {"qty": 0.0})["qty"]
        after = cur + (req.qty if req.side == Side.BUY else -req.qty)
        if after < -1e-12 and not info.supports_short:
            return self._reject(req, "short selling not supported on this instrument")
        if req.reduce_only and abs(after) > abs(cur) + 1e-12:
            return self._reject(req, "reduce-only order would increase position")
        if self.latency_s:
            await asyncio.sleep(self.latency_s)
        ob = await self.data.fetch_order_book(req.symbol, 50)
        levels = ob["asks"] if req.side == Side.BUY else ob["bids"]
        filled, avg = walk_book(levels, req.qty)
        self.marks[req.symbol] = (float(ob["bids"][0][0]) + float(ob["asks"][0][0])) / 2
        increases = abs(after) > abs(cur)
        if increases and filled * avg > (self.equity() * self.leverage - self.used()) + 1e-9:
            return self._reject(req, "insufficient virtual balance")
        if filled <= 0:
            return self._reject(req, "empty order book")
        fee = filled * avg * info.taker_fee
        self._apply_fill(req.symbol, req.side, filled, avg, fee)
        status = OrderStatus.FILLED if filled >= req.qty - 1e-12 else OrderStatus.CANCELED  # IOC: rest canceled
        r = OrderResult(req.client_id, f"paper-{len(self.orders) + 1}", status, filled, avg, fee, {"simulated": True})
        self.orders[req.client_id] = r
        return r

    def _reject(self, req: OrderRequest, why: str) -> OrderResult:
        r = OrderResult(req.client_id, None, OrderStatus.REJECTED, raw={"error": why, "simulated": True})
        self.orders[req.client_id] = r
        return r

    async def cancel_order(self, client_id, symbol, exchange_id=None) -> OrderResult:
        r = self.orders.get(client_id)
        if r is None:
            raise ExchangeError("order not found")
        return r  # market orders complete synchronously; nothing rests on the book

    async def fetch_order(self, client_id, symbol, exchange_id=None) -> OrderResult | None:
        return self.orders.get(client_id)

    async def check_key_permissions(self) -> dict:
        return {"can_trade": True, "can_withdraw": False, "detail": "paper simulator, no keys"}

    async def close(self) -> None:
        await self.data.close()
