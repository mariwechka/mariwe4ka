from __future__ import annotations

from core.config import Settings
from core.types import Mode
from paper_trading.simulator import PaperExchange
from .base import ExchangeAdapter, ExchangeError
from .ccxt_adapter import CCXTAdapter


def _s(v) -> str | None:
    return v.get_secret_value() if v is not None else None


def data_adapter(s: Settings) -> CCXTAdapter:
    """Public market data, no keys."""
    return CCXTAdapter(s.exchange_id, "data", s.market_type, use_env_proxy=s.use_env_proxy)


def build_adapter(s: Settings, mode: Mode, paper_leverage: float = 1.0) -> ExchangeAdapter:
    if mode == Mode.PAPER:
        return PaperExchange(data_adapter(s), s.paper_start_balance, s.quote_currency, leverage=paper_leverage)
    if mode == Mode.TESTNET:
        return CCXTAdapter(s.exchange_id, "testnet", s.market_type, _s(s.testnet_api_key), _s(s.testnet_api_secret),
                           _s(s.testnet_api_password), s.use_env_proxy)
    if mode == Mode.LIVE:
        if not s.live_trading_allowed:
            raise ExchangeError("LIVE_TRADING_ALLOWED is false in the environment")
        return CCXTAdapter(s.exchange_id, "live", s.market_type, _s(s.exchange_api_key), _s(s.exchange_api_secret),
                           _s(s.exchange_api_password), s.use_env_proxy)
    raise ExchangeError(f"no adapter for mode {mode}")
