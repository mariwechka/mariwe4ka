"""Adapter for any CCXT-supported exchange (Binance, Bybit, OKX, ...) via the official
public/private REST APIs and WebSocket streams (ccxt.pro, bundled in ccxt).

Verified end to end against OKX public data. Testnet = ccxt sandbox mode
(OKX demo trading, Binance spot testnet, Bybit testnet).
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import AsyncIterator

import ccxt
import ccxt.async_support as ccxt_async
import ccxt.pro as ccxt_pro
import pandas as pd

from core.types import Direction, MarketInfo, MarketSnapshot, OrderRequest, OrderResult, OrderStatus, Position, now_ms
from .base import ExchangeAdapter, ExchangeError, ExchangeUnavailable

log = logging.getLogger(__name__)

RETRYABLE = (ccxt.NetworkError, ccxt.RateLimitExceeded, ccxt.ExchangeNotAvailable, ccxt.RequestTimeout, ccxt.DDoSProtection)
_STATUS = {"open": OrderStatus.OPEN, "closed": OrderStatus.FILLED, "canceled": OrderStatus.CANCELED,
           "cancelled": OrderStatus.CANCELED, "expired": OrderStatus.CANCELED, "rejected": OrderStatus.REJECTED}


def ohlcv_to_df(rows: list[list]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
    df = df.drop_duplicates("ts").sort_values("ts")
    df.index = pd.to_datetime(df["ts"], unit="ms", utc=True)
    return df.astype({"open": float, "high": float, "low": float, "close": float, "volume": float})


class CCXTAdapter(ExchangeAdapter):
    def __init__(self, exchange_id: str, mode: str = "data", market_type: str = "spot",
                 api_key: str | None = None, secret: str | None = None, password: str | None = None,
                 use_env_proxy: bool = True, retries: int = 3) -> None:
        if mode in ("testnet", "live") and not (api_key and secret):
            raise ExchangeError(f"{mode} mode needs API keys")
        self.name, self.mode, self.market_type, self.retries = exchange_id, mode, market_type, retries
        cfg: dict = {"enableRateLimit": True, "options": {"defaultType": market_type}, "timeout": 15000}
        if use_env_proxy:
            cfg["aiohttp_trust_env"] = True
            proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
            self._ws_proxy = proxy
        else:
            self._ws_proxy = None
        if api_key:
            cfg.update(apiKey=api_key, secret=secret)
            if password:
                cfg["password"] = password
        self._cfg = cfg
        self.ex = getattr(ccxt_async, exchange_id)(cfg)
        if mode == "testnet":
            self.ex.set_sandbox_mode(True)
        self._ws = None
        self._markets_loaded = False

    async def _call(self, fn, *args, **kwargs):
        delay = 1.0
        for attempt in range(self.retries + 1):
            try:
                return await fn(*args, **kwargs)
            except RETRYABLE as e:
                if attempt == self.retries:
                    raise ExchangeUnavailable(f"{self.name}: {type(e).__name__}: {str(e)[:200]}") from e
                await asyncio.sleep(delay * (3 if isinstance(e, ccxt.RateLimitExceeded) else 1))
                delay *= 2
            except ccxt.BaseError as e:
                raise ExchangeError(f"{self.name}: {type(e).__name__}: {str(e)[:300]}") from e

    async def _markets(self) -> dict:
        if not self._markets_loaded:
            await self._call(self.ex.load_markets)
            self._markets_loaded = True
        return self.ex.markets

    # --- market data -----------------------------------------------------------
    async def server_time_offset_ms(self) -> int:
        t0 = now_ms()
        server = await self._call(self.ex.fetch_time)
        t1 = now_ms()
        return int(server - (t0 + t1) / 2)

    async def fetch_ohlcv(self, symbol, timeframe, since=None, limit=300) -> pd.DataFrame:
        rows = await self._call(self.ex.fetch_ohlcv, symbol, timeframe, since, limit)
        return ohlcv_to_df(rows or [])

    async def fetch_order_book(self, symbol, depth=20) -> dict:
        return await self._call(self.ex.fetch_order_book, symbol, depth)

    def _snapshot_from_book(self, symbol: str, ob: dict, last: float | None = None, window: float = 0.01) -> MarketSnapshot:
        if not ob.get("bids") or not ob.get("asks"):
            raise ExchangeUnavailable(f"empty order book for {symbol}")
        bid, ask = float(ob["bids"][0][0]), float(ob["asks"][0][0])
        mid = (bid + ask) / 2
        bd = sum(p * q for p, q, *_ in ob["bids"] if p >= mid * (1 - window))
        ad = sum(p * q for p, q, *_ in ob["asks"] if p <= mid * (1 + window))
        return MarketSnapshot(symbol, int(ob.get("timestamp") or now_ms()), bid, ask, last or mid, bd, ad)

    async def fetch_snapshot(self, symbol) -> MarketSnapshot:
        ob, t = await asyncio.gather(self.fetch_order_book(symbol, 50), self._call(self.ex.fetch_ticker, symbol))
        snap = self._snapshot_from_book(symbol, ob, t.get("last"))
        snap.ts = int(ob.get("timestamp") or t.get("timestamp") or now_ms())
        if self.market_type == "swap":
            try:
                snap.funding_rate = (await self._call(self.ex.fetch_funding_rate, symbol)).get("fundingRate")
                snap.open_interest = (await self._call(self.ex.fetch_open_interest, symbol)).get("openInterestAmount")
            except (ExchangeError, ExchangeUnavailable, NotImplementedError) as e:
                log.debug("funding/OI unavailable for %s: %s", symbol, e)
        return snap

    async def watch_snapshots(self, symbol) -> AsyncIterator[MarketSnapshot]:
        """Real-time order book via WebSocket. Reconnects with backoff forever."""
        delay = 1.0
        while True:
            try:
                if self._ws is None:
                    cfg = dict(self._cfg)
                    if self._ws_proxy:
                        cfg["wssProxy"] = self._ws_proxy
                    self._ws = getattr(ccxt_pro, self.name)(cfg)
                    if self.mode == "testnet":
                        self._ws.set_sandbox_mode(True)
                ob = await self._ws.watch_order_book(symbol)
                delay = 1.0
                yield self._snapshot_from_book(symbol, {"bids": ob["bids"][:50], "asks": ob["asks"][:50],
                                                        "timestamp": ob.get("timestamp")})
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("ws %s %s error: %s; reconnect in %.0fs", self.name, symbol, str(e)[:200], delay)
                try:
                    if self._ws is not None:
                        await self._ws.close()
                finally:
                    self._ws = None
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)

    async def market_info(self, symbol) -> MarketInfo:
        m = (await self._markets()).get(symbol)
        if not m:
            raise ExchangeError(f"unknown symbol {symbol} on {self.name}")
        lim = m.get("limits") or {}
        step = float(m["precision"]["amount"]) if m.get("precision", {}).get("amount") else 0.0
        if self.ex.precisionMode != ccxt.TICK_SIZE and step:  # DECIMAL_PLACES mode
            step = 10 ** -step
        pstep = m.get("precision", {}).get("price") or 0.0
        if self.ex.precisionMode != ccxt.TICK_SIZE and pstep:
            pstep = 10 ** -pstep
        return MarketInfo(
            symbol=symbol,
            min_qty=float((lim.get("amount") or {}).get("min") or step or 0.0),
            qty_step=step,
            min_notional=float((lim.get("cost") or {}).get("min") or 0.0),
            price_step=float(pstep or 0.0),
            supports_short=bool(m.get("swap") or m.get("future")),
            taker_fee=float(m.get("taker") or 0.001),
            maker_fee=float(m.get("maker") or 0.001),
            contract_size=float(m.get("contractSize") or 1.0),
        )

    # --- account ---------------------------------------------------------------
    async def fetch_balance(self) -> dict[str, dict[str, float]]:
        b = await self._call(self.ex.fetch_balance)
        return {c: {"free": float(b["free"].get(c) or 0), "total": float(b["total"].get(c) or 0)}
                for c in b.get("total", {}) if b["total"].get(c)}

    async def fetch_positions(self, symbols) -> list[Position]:
        if self.market_type == "spot":
            return []  # spot holdings are reconciled from balances by the execution engine
        out = []
        for p in await self._call(self.ex.fetch_positions, symbols):
            qty = float(p.get("contracts") or 0) * float(p.get("contractSize") or 1)
            if qty:
                out.append(Position(p["symbol"], Direction.LONG if p.get("side") == "long" else Direction.SHORT,
                                    qty, float(p.get("entryPrice") or 0)))
        return out

    def _to_result(self, client_id: str, o: dict) -> OrderResult:
        st = _STATUS.get(o.get("status") or "", OrderStatus.UNKNOWN)
        filled = float(o.get("filled") or 0)
        if st == OrderStatus.OPEN and filled > 0:
            st = OrderStatus.PARTIALLY_FILLED
        avg = o.get("average") or o.get("price")
        base = (o.get("symbol") or "").split("/")[0]
        fee = 0.0
        for f in (o.get("fees") or ([o["fee"]] if o.get("fee") else [])):
            cost = float(f.get("cost") or 0)
            fee += cost * float(avg or 0) if f.get("currency") == base else cost   # normalise to quote ccy
        return OrderResult(client_id, o.get("id"), st, filled, avg, fee,
                           {k: o.get(k) for k in ("id", "status", "filled", "remaining", "average", "timestamp")})

    async def create_order(self, req: OrderRequest) -> OrderResult:
        if self.mode not in ("testnet", "live"):
            raise ExchangeError("order placement disabled in data mode")
        params: dict = {"clientOrderId": req.client_id}
        if req.reduce_only and self.market_type != "spot":
            params["reduceOnly"] = True
        o = await self._call(self.ex.create_order, req.symbol, req.type, str(req.side), req.qty, req.price, params)
        return self._to_result(req.client_id, o)

    async def cancel_order(self, client_id, symbol, exchange_id=None) -> OrderResult:
        o = await self._call(self.ex.cancel_order, exchange_id, symbol, {} if exchange_id else {"clientOrderId": client_id})
        return self._to_result(client_id, o or {"status": "canceled"})

    async def fetch_order(self, client_id, symbol, exchange_id=None) -> OrderResult | None:
        try:
            o = await self._call(self.ex.fetch_order, exchange_id, symbol, {} if exchange_id else {"clientOrderId": client_id})
        except ExchangeError as e:
            if "OrderNotFound" in str(e):
                return None
            raise
        return self._to_result(client_id, o)

    async def check_key_permissions(self) -> dict:
        """Reads the key's own permission flags where the exchange exposes them."""
        try:
            if self.name == "okx":
                d = (await self._call(self.ex.privateGetAccountConfig))["data"][0]
                perm = d.get("perm", "")
                return {"can_trade": "trade" in perm, "can_withdraw": "withdraw" in perm, "detail": f"okx perm={perm}"}
            if self.name == "binance":
                d = await self._call(self.ex.sapiGetAccountApiRestrictions)
                return {"can_trade": bool(d.get("enableSpotAndMarginTrading")), "can_withdraw": bool(d.get("enableWithdrawals")),
                        "detail": "binance apiRestrictions"}
            if self.name == "bybit":
                d = (await self._call(self.ex.privateGetV5UserQueryApi))["result"]
                perms = d.get("permissions", {})
                return {"can_trade": bool(perms.get("Spot") or perms.get("ContractTrade")),
                        "can_withdraw": "Withdraw" in (perms.get("Wallet") or []), "detail": "bybit query-api"}
        except (ExchangeError, ExchangeUnavailable) as e:
            return {"can_trade": None, "can_withdraw": None, "detail": f"check failed: {e}"}
        return await super().check_key_permissions()

    async def close(self) -> None:
        await self.ex.close()
        if self._ws is not None:
            await self._ws.close()
