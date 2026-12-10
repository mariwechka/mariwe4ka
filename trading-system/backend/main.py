"""Entry point: python -m backend.main {worker|api|telegram|research|all}"""
from __future__ import annotations

import asyncio
import signal
import sys

from core.config import get_settings
from core.events import EventBus
from core.logging import setup_logging
from database.session import Database


async def run_worker() -> None:
    from .service import TradingService
    s = get_settings()
    db, bus = Database(s.database_url), EventBus(s.redis_url)
    svc = TradingService(s, db, bus)
    await svc.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await svc.stop()
    await db.close()


async def run_telegram() -> None:
    from telegram_bot.bot import TelegramBot
    s = get_settings()
    db, bus = Database(s.database_url), EventBus(s.redis_url)
    await db.create_all()
    await TelegramBot(s, db, bus).run()


async def run_research() -> None:
    """24/7 strategy research. Separate process: it never touches trading state."""
    from research.runner import run_forever
    s = get_settings()
    db = Database(s.database_url)
    await db.create_all()
    await run_forever(s, db)


def run_api() -> None:
    import uvicorn
    uvicorn.run("backend.app:create_app", factory=True, host="0.0.0.0", port=8000, proxy_headers=True,
                forwarded_allow_ips="*", log_config=None)


async def run_all() -> None:
    """Single process (development): worker + telegram + api."""
    import uvicorn
    from .app import create_app
    from .service import TradingService
    from telegram_bot.bot import TelegramBot
    s = get_settings()
    db, bus = Database(s.database_url), EventBus(s.redis_url)
    app = create_app(db=db, bus=bus)
    svc = TradingService(s, db, bus)
    await svc.start()
    tasks = [asyncio.create_task(uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=8000, log_config=None)).serve())]
    if s.telegram_bot_token:
        tasks.append(asyncio.create_task(TelegramBot(s, db, bus).run()))
    try:
        await asyncio.gather(*tasks)
    finally:
        await svc.stop()


def main() -> None:
    s = get_settings()
    setup_logging(s.log_level, s.secret_values(), s.log_json)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    if cmd == "api":
        run_api()
    else:
        asyncio.run({"worker": run_worker, "telegram": run_telegram, "research": run_research, "all": run_all}[cmd]())


if __name__ == "__main__":
    main()
