"""Event bus: in-process fan-out, mirrored to Redis pub/sub when REDIS_URL is set.

Worker, API and Telegram bot run as separate processes in production; Redis carries
events between them. Without Redis (tests, single-process dev) it is in-memory only.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

log = logging.getLogger(__name__)
CHANNEL = "ats:events"


class EventBus:
    def __init__(self, redis_url: str | None = None) -> None:
        self._subs: list[asyncio.Queue] = []
        self._redis = None
        if redis_url:
            import redis.asyncio as aioredis
            self._redis = aioredis.from_url(redis_url, decode_responses=True)

    async def publish(self, kind: str, data: dict[str, Any] | None = None, level: str = "info") -> None:
        evt = {"kind": kind, "level": level, "data": data or {}}
        if self._redis is not None:
            try:
                await self._redis.publish(CHANNEL, json.dumps(evt, default=str))
                return  # delivered back to us by listen()
            except Exception as e:  # never let notifications break trading
                log.warning("redis publish failed: %s", e)
        self._fanout(evt)

    def _fanout(self, evt: dict) -> None:
        for q in list(self._subs):
            if q.full():
                q.get_nowait()
            q.put_nowait(evt)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._subs.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        if q in self._subs:
            self._subs.remove(q)

    async def listen(self) -> None:
        """Pump Redis messages into local subscribers. Run as a background task."""
        if self._redis is None:
            return
        while True:
            try:
                ps = self._redis.pubsub()
                await ps.subscribe(CHANNEL)
                async for msg in ps.listen():
                    if msg.get("type") == "message":
                        self._fanout(json.loads(msg["data"]))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("redis listen error, retrying: %s", e)
                await asyncio.sleep(3)

    @property
    def redis(self):
        return self._redis
