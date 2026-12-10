"""Settings come only from the environment (.env), never from code or the database.

Secrets (exchange keys, Telegram token, JWT secret) live here and nowhere else.
"""
from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # infrastructure
    database_url: str = "sqlite+aiosqlite:///./trading.db"
    postgres_password: SecretStr | None = None
    redis_url: str | None = None
    data_dir: str = "./data"

    # exchange
    exchange_id: str = "okx"
    market_type: str = "spot"           # spot | swap
    exchange_api_key: SecretStr | None = None
    exchange_api_secret: SecretStr | None = None
    exchange_api_password: SecretStr | None = None   # OKX passphrase
    testnet_api_key: SecretStr | None = None
    testnet_api_secret: SecretStr | None = None
    testnet_api_password: SecretStr | None = None
    use_env_proxy: bool = True          # honour HTTPS_PROXY for exchange traffic

    # trading defaults (editable later in the panel, stored in DB)
    symbols: str = "BTC/USDT,ETH/USDT"
    timeframes: str = "1m,5m,15m,1h,4h"
    decision_timeframe: str = "15m"
    paper_start_balance: float = 10_000.0
    # strategy research process (python -m backend.main research)
    research_symbols: str = "BTC/USDT,ETH/USDT,SOL/USDT,XRP/USDT,DOGE/USDT,NEAR/USDT"
    research_timeframes: str = "1m,3m,5m,15m,30m,1h,4h"
    research_trials: int = 80
    research_workers: int = 2
    research_refresh_days: float = 7.0
    research_max_jobs_per_cycle: int = 24   # hypotheses tested per hourly cycle (CPU budget; docker caps cpus/memory)
    quote_currency: str = "USDT"
    loop_interval_s: float = 15.0

    # live trading gate: the env flag is one of several independent conditions
    live_trading_allowed: bool = False
    hard_max_leverage: float = 1.0      # ceiling no panel setting can exceed
    hard_max_risk_per_trade: float = 0.02

    # api / auth
    jwt_secret: SecretStr = SecretStr("change-me")
    jwt_ttl_minutes: int = 60 * 12
    admin_username: str = "admin"
    admin_password_hash: str | None = None   # scrypt hash, see backend/auth.py
    cors_origins: str = ""
    rate_limit_per_minute: int = 120

    # telegram
    telegram_bot_token: SecretStr | None = None
    telegram_allowed_ids: str = ""

    log_level: str = "INFO"
    log_json: bool = False

    extra_secret_names: list[str] = Field(default_factory=list)

    @property
    def symbol_list(self) -> list[str]:
        return [s.strip() for s in self.symbols.split(",") if s.strip()]

    @property
    def timeframe_list(self) -> list[str]:
        return [s.strip() for s in self.timeframes.split(",") if s.strip()]

    @property
    def telegram_ids(self) -> set[int]:
        return {int(x) for x in self.telegram_allowed_ids.replace(" ", "").split(",") if x}

    def secret_values(self) -> list[str]:
        vals = []
        for name in ("exchange_api_key", "exchange_api_secret", "exchange_api_password",
                     "testnet_api_key", "testnet_api_secret", "testnet_api_password",
                     "telegram_bot_token", "jwt_secret", "postgres_password"):
            v = getattr(self, name)
            if v is not None and len(v.get_secret_value()) >= 6:
                vals.append(v.get_secret_value())
        return vals + ([self.admin_password_hash] if self.admin_password_hash else [])


@lru_cache
def get_settings() -> Settings:
    return Settings()
