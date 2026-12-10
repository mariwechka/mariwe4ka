from __future__ import annotations

from typing import Any

import pandas as pd
from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .models import KV, AuditRow, Base, Candle


def _upgrade(conn) -> None:
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect
    cfg = Config(str(Path(__file__).with_name("alembic.ini")))
    cfg.attributes["connection"] = conn
    tables = set(inspect(conn).get_table_names())
    if "candles" in tables and "alembic_version" not in tables:
        command.stamp(cfg, "0001")  # database created by the pre-Alembic create_all
    command.upgrade(cfg, "head")


class Database:
    def __init__(self, url: str) -> None:
        kw: dict = {"pool_pre_ping": True} if url.startswith("postgresql") else {}
        self.engine = create_async_engine(url, **kw)
        self.session: async_sessionmaker[AsyncSession] = async_sessionmaker(self.engine, expire_on_commit=False)
        self.is_pg = url.startswith("postgresql")

    async def create_all(self) -> None:
        """Bring the schema to the latest Alembic revision (name kept for existing callers)."""
        from sqlalchemy import text
        async with self.engine.begin() as c:
            if self.is_pg:  # api and worker start together: serialise migrations
                await c.execute(text("select pg_advisory_xact_lock(724100)"))
            await c.run_sync(_upgrade)

    async def close(self) -> None:
        await self.engine.dispose()

    async def ping(self) -> bool:
        from sqlalchemy import text
        async with self.engine.connect() as c:
            await c.execute(text("select 1"))
        return True

    # --- key/value state -----------------------------------------------------------
    async def kv_get(self, key: str, default: Any = None) -> Any:
        async with self.session() as s:
            row = await s.get(KV, key)
            return row.value if row else default

    def _insert(self):
        if self.is_pg:
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        return insert

    async def kv_set(self, key: str, value: Any) -> None:
        """Atomic upsert: safe with several processes writing."""
        from .models import utcnow
        stmt = self._insert()(KV).values(key=key, value=value, updated_at=utcnow())
        stmt = stmt.on_conflict_do_update(index_elements=["key"], set_={"value": stmt.excluded.value, "updated_at": stmt.excluded.updated_at})
        async with self.session() as s, s.begin():
            await s.execute(stmt)

    async def kv_prefix(self, prefix: str) -> dict[str, Any]:
        async with self.session() as s:
            rows = (await s.execute(select(KV).where(KV.key.startswith(prefix)))).scalars().all()
        return {r.key[len(prefix):]: r.value for r in rows}

    async def audit(self, actor: str, source: str, action: str, details: dict | None = None, ip: str | None = None) -> None:
        async with self.session() as s, s.begin():
            s.add(AuditRow(actor=actor, source=source, action=action, details=details or {}, ip=ip))

    # --- candles -----------------------------------------------------------------
    async def upsert_candles(self, exchange: str, symbol: str, tf: str, df: pd.DataFrame) -> int:
        """Insert candles, ignoring duplicates (unique on exchange/symbol/tf/ts)."""
        if df.empty:
            return 0
        rows = [dict(exchange=exchange, symbol=symbol, timeframe=tf, ts=int(r.ts), open=r.open, high=r.high,
                     low=r.low, close=r.close, volume=r.volume) for r in df.itertuples()]
        stmt = self._insert()(Candle).values(rows)
        stmt = stmt.on_conflict_do_update(index_elements=["exchange", "symbol", "timeframe", "ts"],
                                          set_={k: stmt.excluded[k] for k in ("open", "high", "low", "close", "volume")})
        async with self.session() as s, s.begin():
            await s.execute(stmt)
        return len(rows)

    async def load_candles(self, exchange: str, symbol: str, tf: str, limit: int = 1000,
                           start: int | None = None, end: int | None = None) -> pd.DataFrame:
        q = select(Candle).where(Candle.exchange == exchange, Candle.symbol == symbol, Candle.timeframe == tf)
        if start is not None:
            q = q.where(Candle.ts >= start)
        if end is not None:
            q = q.where(Candle.ts <= end)
        q = q.order_by(Candle.ts.desc()).limit(limit)
        async with self.session() as s:
            rows = (await s.execute(q)).scalars().all()
        df = pd.DataFrame([(r.ts, r.open, r.high, r.low, r.close, r.volume) for r in reversed(rows)],
                          columns=["ts", "open", "high", "low", "close", "volume"])
        df.index = pd.to_datetime(df["ts"], unit="ms", utc=True)
        return df

    async def prune_candles(self, exchange: str, symbol: str, tf: str, keep_from_ts: int) -> None:
        async with self.session() as s, s.begin():
            await s.execute(delete(Candle).where(Candle.exchange == exchange, Candle.symbol == symbol,
                                                 Candle.timeframe == tf, Candle.ts < keep_from_ts))
