"""MetaTrader 5 adapter via the official `MetaTrader5` Python package.

The package only runs on Windows next to an installed MT5 terminal, so this adapter is
NOT verified in CI (tests skip it). Use it with a demo account first; see docs/ADAPTERS.md.
"""
from __future__ import annotations

import asyncio

import pandas as pd

from core.types import Direction, MarketInfo, MarketSnapshot, OrderRequest, OrderResult, OrderStatus, Position, Side, now_ms
from .base import ExchangeAdapter, ExchangeError

_TF = {"1m": "TIMEFRAME_M1", "3m": "TIMEFRAME_M3", "5m": "TIMEFRAME_M5", "15m": "TIMEFRAME_M15",
       "30m": "TIMEFRAME_M30", "1h": "TIMEFRAME_H1", "4h": "TIMEFRAME_H4", "1d": "TIMEFRAME_D1"}
MAGIC = 770077


class MT5Adapter(ExchangeAdapter):
    def __init__(self, login: int, password: str, server: str, mode: str = "testnet", path: str | None = None) -> None:
        try:
            import MetaTrader5 as mt5  # type: ignore
        except ImportError as e:
            raise ExchangeError("MetaTrader5 package not installed (Windows only)") from e
        self.mt5, self.name, self.mode = mt5, "mt5", mode
        if not mt5.initialize(path=path, login=login, password=password, server=server):
            raise ExchangeError(f"MT5 initialize failed: {mt5.last_error()}")
        acc = mt5.account_info()
        if mode == "testnet" and acc.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
            raise ExchangeError("testnet mode requires an MT5 demo account")

    async def _t(self, fn, *a):
        return await asyncio.to_thread(fn, *a)

    async def server_time_offset_ms(self) -> int:
        return 0  # MT5 quotes carry broker server time; offset handled by broker timezone setting

    async def fetch_ohlcv(self, symbol, timeframe, since=None, limit=300) -> pd.DataFrame:
        rates = await self._t(self.mt5.copy_rates_from_pos, symbol, getattr(self.mt5, _TF[timeframe]), 0, limit)
        if rates is None:
            raise ExchangeError(f"no rates: {self.mt5.last_error()}")
        df = pd.DataFrame(rates)
        df["ts"] = df["time"] * 1000
        df.index = pd.to_datetime(df["ts"], unit="ms", utc=True)
        return df.rename(columns={"tick_volume": "volume"})[["ts", "open", "high", "low", "close", "volume"]]

    async def fetch_order_book(self, symbol, depth=20) -> dict:
        await self._t(self.mt5.market_book_add, symbol)
        book = await self._t(self.mt5.market_book_get, symbol) or []
        bids = [[b.price, b.volume] for b in book if b.type == self.mt5.BOOK_TYPE_BUY]
        asks = [[b.price, b.volume] for b in book if b.type == self.mt5.BOOK_TYPE_SELL]
        return {"bids": sorted(bids, reverse=True)[:depth], "asks": sorted(asks)[:depth], "timestamp": now_ms()}

    async def fetch_snapshot(self, symbol) -> MarketSnapshot:
        t = await self._t(self.mt5.symbol_info_tick, symbol)
        if t is None:
            raise ExchangeError(f"no tick for {symbol}")
        return MarketSnapshot(symbol, int(t.time_msc), t.bid, t.ask, t.last or (t.bid + t.ask) / 2)

    async def market_info(self, symbol) -> MarketInfo:
        s = await self._t(self.mt5.symbol_info, symbol)
        if s is None:
            raise ExchangeError(f"unknown symbol {symbol}")
        return MarketInfo(symbol, s.volume_min, s.volume_step, 0.0, s.point,
                          supports_short=s.trade_mode == self.mt5.SYMBOL_TRADE_MODE_FULL,
                          taker_fee=0.0, maker_fee=0.0, contract_size=s.trade_contract_size)

    async def fetch_balance(self):
        a = await self._t(self.mt5.account_info)
        return {a.currency: {"free": a.margin_free, "total": a.equity}}

    async def fetch_positions(self, symbols):
        ps = await self._t(self.mt5.positions_get) or []
        return [Position(p.symbol, Direction.LONG if p.type == self.mt5.POSITION_TYPE_BUY else Direction.SHORT,
                         p.volume, p.price_open) for p in ps if not symbols or p.symbol in symbols]

    async def create_order(self, req: OrderRequest) -> OrderResult:
        tick = await self._t(self.mt5.symbol_info_tick, req.symbol)
        r = await self._t(self.mt5.order_send, {
            "action": self.mt5.TRADE_ACTION_DEAL, "symbol": req.symbol, "volume": req.qty,
            "type": self.mt5.ORDER_TYPE_BUY if req.side == Side.BUY else self.mt5.ORDER_TYPE_SELL,
            "price": tick.ask if req.side == Side.BUY else tick.bid, "deviation": 20, "magic": MAGIC,
            "comment": req.client_id[:31], "type_filling": self.mt5.ORDER_FILLING_IOC})
        if r is None or r.retcode != self.mt5.TRADE_RETCODE_DONE:
            return OrderResult(req.client_id, None, OrderStatus.REJECTED, raw={"retcode": getattr(r, "retcode", None)})
        return OrderResult(req.client_id, str(r.order), OrderStatus.FILLED if r.volume >= req.qty else OrderStatus.PARTIALLY_FILLED,
                           r.volume, r.price, 0.0, {"deal": r.deal})

    async def cancel_order(self, client_id, symbol, exchange_id=None) -> OrderResult:
        r = await self._t(self.mt5.order_send, {"action": self.mt5.TRADE_ACTION_REMOVE, "order": int(exchange_id or 0)})
        return OrderResult(client_id, exchange_id, OrderStatus.CANCELED if r and r.retcode == self.mt5.TRADE_RETCODE_DONE else OrderStatus.UNKNOWN)

    async def fetch_order(self, client_id, symbol, exchange_id=None) -> OrderResult | None:
        hist = await self._t(self.mt5.history_orders_get, 0, now_ms() // 1000 + 60) or []
        for o in hist:
            if o.comment == client_id[:31] or (exchange_id and str(o.ticket) == exchange_id):
                st = OrderStatus.FILLED if o.volume_current == 0 else OrderStatus.PARTIALLY_FILLED
                return OrderResult(client_id, str(o.ticket), st, o.volume_initial - o.volume_current, o.price_current)
        return None

    async def check_key_permissions(self) -> dict:
        return {"can_trade": True, "can_withdraw": False, "detail": "MT5 terminal accounts cannot withdraw via API"}

    async def close(self) -> None:
        self.mt5.shutdown()
