"""Names and defaults of the persistent state shared by worker, API and Telegram bot
(stored in the `kv` table). The worker owns risk_state / worker_status; the API and bot
only write requests into `control`, which the worker applies."""
from __future__ import annotations

from dataclasses import asdict

from core.config import Settings
from database.session import Database
from decision_engine.engine import DecisionConfig
from risk_management.engine import RiskLimits

SETTINGS = "settings"
STRATEGIES = "strategies"
DECISION = "decision_config"
RISK_LIMITS = "risk_limits"
RISK_CONFIRMED = "risk_limits_confirmed"
RISK_STATE = "risk_state"
CONTROL = "control"
LIVE_PERMISSION = "live_permission"
PAPER_ACCOUNT = "paper_account"
WORKER_STATUS = "worker_status"
TELEGRAM = "telegram"


def default_settings(s: Settings) -> dict:
    return {"exchange_id": s.exchange_id, "market_type": s.market_type, "symbols": s.symbol_list,
            "timeframes": s.timeframe_list, "decision_timeframe": s.decision_timeframe}


async def get_settings(db: Database, s: Settings) -> dict:
    return {**default_settings(s), **(await db.kv_get(SETTINGS, {}))}


async def get_limits(db: Database) -> RiskLimits:
    return RiskLimits(**(await db.kv_get(RISK_LIMITS, {})))


async def get_decision_cfg(db: Database) -> DecisionConfig:
    d = await db.kv_get(DECISION, {})
    return DecisionConfig(**{k: v for k, v in d.items() if k in DecisionConfig.__dataclass_fields__ and k != "require_validated"},
                          require_validated=True)


def decision_defaults() -> dict:
    return asdict(DecisionConfig())


async def get_control(db: Database) -> dict:
    fields = {k: v["v"] for k, v in (await db.kv_prefix(CONTROL + ".")).items()}
    return {"paused": False, "desired_mode": "paper", **fields}


async def update_control(db: Database, **changes) -> dict:
    """One row per field, so concurrent writers of different fields never lose updates."""
    for k, v in changes.items():
        await db.kv_set(f"{CONTROL}.{k}", {"v": v})
    return await get_control(db)
