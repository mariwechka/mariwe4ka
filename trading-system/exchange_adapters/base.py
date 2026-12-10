from __future__ import annotations

from abc import ABC, abstractmethod
from typing import AsyncIterator

import pandas as pd

from core.types import MarketInfo, MarketSnapshot, OrderRequest, OrderResult, Position


class ExchangeError(Exception):
    """Non-retryable exchange error (bad request, insufficient funds, auth)."""


class ExchangeUnavailable(Exception):
    """Network / rate limit / maintenance. Caller may retry later."""


class ExchangeAdapter(ABC):
    """Uniform interface every platform adapter implements. Methods a platform cannot
    support raise NotImplementedError (callers treat that as 'not available')."""

    name: str
    mode: str                      # paper | testnet | live | data

    # --- market data -----------------------------------------------------------
    @abstractmethod
    async def server_time_offset_ms(self) -> int: ...
    @abstractmethod
    async def fetch_ohlcv(self, symbol: str, timeframe: str, since: int | None = None, limit: int = 300) -> pd.DataFrame: ...
    @abstractmethod
    async def fetch_snapshot(self, symbol: str) -> MarketSnapshot: ...
    @abstractmethod
    async def fetch_order_book(self, symbol: str, depth: int = 20) -> dict: ...
    @abstractmethod
    async def market_info(self, symbol: str) -> MarketInfo: ...

    async def watch_snapshots(self, symbol: str) -> AsyncIterator[MarketSnapshot]:  # pragma: no cover - default polling
        raise NotImplementedError
        yield  # type: ignore[unreachable]

    # --- account -------------------------------------------------------------------
    @abstractmethod
    async def fetch_balance(self) -> dict[str, dict[str, float]]: ...
    @abstractmethod
    async def fetch_positions(self, symbols: list[str]) -> list[Position]: ...
    @abstractmethod
    async def create_order(self, req: OrderRequest) -> OrderResult: ...
    @abstractmethod
    async def cancel_order(self, client_id: str, symbol: str, exchange_id: str | None = None) -> OrderResult: ...
    @abstractmethod
    async def fetch_order(self, client_id: str, symbol: str, exchange_id: str | None = None) -> OrderResult | None: ...

    # --- exchange-native protective orders (stop-loss + take-profit as one OCO) -------------------
    supports_protective: bool = False

    async def place_protective(self, symbol: str, side: str, qty: float, stop: float, take_profit: float,
                               client_id: str) -> OrderResult:
        raise ExchangeError("protective orders not supported by this adapter")

    async def cancel_protective(self, symbol: str, exchange_id: str) -> None:
        raise ExchangeError("protective orders not supported by this adapter")

    async def fetch_protective(self, symbol: str, exchange_id: str) -> OrderResult | None:
        """Status of the protective order; once triggered, filled/avg_price/fee describe the closing fill."""
        raise ExchangeError("protective orders not supported by this adapter")

    async def check_key_permissions(self) -> dict:
        """{'can_trade': bool|None, 'can_withdraw': bool|None, 'detail': str}. None = unknown."""
        return {"can_trade": None, "can_withdraw": None, "detail": "not supported by adapter"}

    async def close(self) -> None:
        return None
