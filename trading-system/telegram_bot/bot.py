"""Telegram bot: monitoring, notifications and a few safe controls.

* only allowed Telegram user ids (env TELEGRAM_ALLOWED_IDS + ids added in the panel);
* commands write the same `control` requests as the panel, so they pass through the
  worker and the risk engine; nothing here can loosen a limit, reset a breaker,
  enable live trading or show a secret;
* /resume only lifts a user pause; it cannot clear a kill switch or circuit breaker.
Uses the Bot API directly over HTTPS (long polling), no extra library.
"""
from __future__ import annotations

import asyncio
import html
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import desc, func, select

from core.config import Settings
from core.events import EventBus
from database.models import DecisionRow, PositionRow
from database.session import Database
from backend import state as st

log = logging.getLogger(__name__)

NOTIFY = {  # event kind -> notification category
    "position_opened": "trades", "position_closed": "trades", "position_reduced": "trades",
    "order_failed": "errors", "error": "errors", "reconcile_mismatch": "errors", "execution_refused": "errors",
    "circuit_breaker": "risk", "kill_switch": "risk", "kill_requested": "risk", "risk_reset": "risk",
    "risk_limits_changed": "risk", "mode_switched": "risk", "mode_fallback": "risk", "mode_requested": "risk",
    "system_started": "risk", "trading_paused": "risk", "trading_resumed": "risk", "settings_deferred": "errors",
    "connection_lost": "errors", "decision": "decisions", "model_trained": "risk",
}
HELP = ("/status /balance /positions /profit /signals /history /report /risk\n"
        "/pause — no new trades\n/resume — lift a pause (does not clear risk halts)\n/stop — EMERGENCY stop: close all, halt")


class TelegramBot:
    def __init__(self, s: Settings, db: Database, bus: EventBus, client: httpx.AsyncClient | None = None) -> None:
        if s.telegram_bot_token is None:
            raise RuntimeError("TELEGRAM_BOT_TOKEN not set")
        self.s, self.db, self.bus = s, db, bus
        self.base = f"https://api.telegram.org/bot{s.telegram_bot_token.get_secret_value()}"
        self.http = client or httpx.AsyncClient(timeout=40)
        self.offset = 0
        self._stop_confirm: dict[int, float] = {}

    async def allowed_ids(self) -> set[int]:
        return self.s.telegram_ids | set((await self.db.kv_get(st.TELEGRAM, {})).get("allowed_ids", []))

    async def send(self, chat_id: int, text: str) -> None:
        try:
            await self.http.post(f"{self.base}/sendMessage", json={"chat_id": chat_id, "text": text[:4000], "parse_mode": "HTML",
                                                                     "disable_web_page_preview": True})
        except httpx.HTTPError as e:
            log.warning("telegram send failed: %s", type(e).__name__)   # never log the URL: it holds the token

    async def broadcast(self, text: str) -> None:
        for cid in await self.allowed_ids():
            await self.send(cid, text)

    # --- loops -----------------------------------------------------------------------------
    async def run(self) -> None:
        listener = asyncio.create_task(self.bus.listen())
        notifier = asyncio.create_task(self.notify_loop())
        try:
            await self.poll_loop()
        finally:
            listener.cancel()
            notifier.cancel()

    async def poll_loop(self) -> None:
        while True:
            try:
                r = await self.http.get(f"{self.base}/getUpdates", params={"offset": self.offset, "timeout": 30})
                for upd in r.json().get("result", []):
                    self.offset = upd["update_id"] + 1
                    msg = upd.get("message") or {}
                    # private chats only: replies in a group would leak account data to its members
                    if msg.get("text") and msg.get("chat", {}).get("type") == "private":
                        await self.handle(msg["from"]["id"], msg["chat"]["id"], msg["text"])
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("telegram poll error: %s", type(e).__name__)
                await asyncio.sleep(5)

    async def notify_loop(self) -> None:
        q = self.bus.subscribe()
        while True:
            evt = await q.get()
            cat = NOTIFY.get(evt["kind"])
            prefs = {"trades": True, "errors": True, "risk": True, "decisions": False, **(await self.db.kv_get(st.TELEGRAM, {})).get("notify", {})}
            if cat and prefs.get(cat):
                await self.broadcast(self.format_event(evt))

    @staticmethod
    def format_event(evt: dict) -> str:
        icon = {"critical": "🛑", "error": "⚠️", "warning": "⚠️"}.get(evt.get("level"), "ℹ️")
        d = evt.get("data", {})
        body = "\n".join(f"{k}: {html.escape(str(v))[:300]}" for k, v in d.items())
        return f"{icon} <b>{html.escape(evt['kind'])}</b>\n{body}"

    # --- commands --------------------------------------------------------------------------
    async def handle(self, user_id: int, chat_id: int, text: str) -> str | None:
        if user_id not in await self.allowed_ids():
            log.warning("telegram: rejected user %s", user_id)
            await self.db.audit(str(user_id), "telegram", "unauthorized", {"text": text[:50]})
            return None
        cmd = text.strip().split()[0].split("@")[0].lower()
        fn = getattr(self, f"cmd_{cmd.lstrip('/')}", None) if cmd.startswith("/") else None
        reply = await fn(user_id) if fn else HELP
        await self.send(chat_id, reply)
        return reply

    async def _ws(self) -> dict:
        return await self.db.kv_get(st.WORKER_STATUS, {})

    async def cmd_start(self, uid: int) -> str:
        return "Trading system bot.\n" + HELP

    cmd_help = cmd_start

    async def cmd_status(self, uid: int) -> str:
        ws, ctl, rs = await self._ws(), await st.get_control(self.db), await self.db.kv_get(st.RISK_STATE, {})
        age = (time.time() * 1000 - ws.get("heartbeat_ms", 0)) / 1000 if ws else None
        state = ("KILL SWITCH" if rs.get("kill_switch") else "CIRCUIT BREAKER" if rs.get("breaker") else
                 "offline" if age is None or age > 30 else "paused" if ctl.get("paused") else "running")
        if age is None:
            return f"<b>Status:</b> {state}\nWorker has not reported yet."
        out = (f"<b>Status:</b> {state}\n<b>Mode:</b> {ws.get('mode', '?')}{' (virtual balance)' if ws.get('paper', True) else ''}\n"
               f"Exchange: {ws.get('exchange')} {ws.get('market_type')}\nHeartbeat: {age:.0f}s ago")
        if state in ("KILL SWITCH", "CIRCUIT BREAKER"):
            out += f"\nHalt reason: {html.escape(rs.get('kill_reason') or rs.get('breaker_reason') or '')}"
        return out

    async def cmd_balance(self, uid: int) -> str:
        ws = await self._ws()
        if ws.get("equity") is None:
            return "No balance reported yet."
        return (f"<b>Equity:</b> {ws['equity']:.2f}\n<b>Available:</b> {ws.get('free', 0):.2f}\n"
                f"Exposure: {ws.get('exposure', 0):.2f}\nMode: {ws.get('mode')}{' (virtual)' if ws.get('paper', True) else ''}")

    async def cmd_positions(self, uid: int) -> str:
        ws = await self._ws()
        async with self.db.session() as s:
            rows = (await s.execute(select(PositionRow).where(PositionRow.mode == ws.get("mode", "paper"), PositionRow.status == "open"))).scalars().all()
        if not rows:
            return "No open positions."
        out = []
        for p in rows:
            px = (ws.get("symbols", {}).get(p.symbol) or {}).get("price")
            u = ((px - p.entry_price) if p.direction == "long" else (p.entry_price - px)) * p.qty if px else None
            out.append(f"<b>{p.symbol}</b> {p.direction} {p.qty:g} @ {p.entry_price:g}\nSL {p.stop_loss or '-'} TP {p.take_profit or '-'}"
                       + (f"\nuPnL {u:+.2f}" if u is not None else ""))
        return "\n\n".join(out)

    async def _closed(self, since: datetime | None = None) -> list[PositionRow]:
        mode = (await self._ws()).get("mode", "paper")
        q = select(PositionRow).where(PositionRow.mode == mode, PositionRow.status == "closed")
        if since:
            q = q.where(PositionRow.closed_at >= since)
        async with self.db.session() as s:
            return list((await s.execute(q)).scalars().all())

    async def cmd_profit(self, uid: int) -> str:
        now = datetime.now(timezone.utc)
        parts = []
        for label, since in (("Today", now.replace(hour=0, minute=0, second=0, microsecond=0)), ("7 days", now - timedelta(days=7)), ("All time", None)):
            rows = await self._closed(since)
            pnl = sum(r.pnl or 0 for r in rows)
            wins = sum(1 for r in rows if (r.pnl or 0) > 0)
            parts.append(f"<b>{label}:</b> {pnl:+.2f} ({len(rows)} trades, {wins} wins)")
        return "\n".join(parts)

    async def cmd_signals(self, uid: int) -> str:
        syms = (await self._ws()).get("symbols", {})
        if not syms:
            return "No analysis yet."
        out = []
        for sym, d in syms.items():
            dec = d.get("decision") or {}
            f = d.get("forecast")
            fs = f" | P↑{f['p_up']:.2f} P↓{f['p_down']:.2f}" if f else ""
            out.append(f"<b>{sym}</b> {dec.get('action')} ({d.get('regime')}){fs}\n{html.escape((dec.get('reasons') or [''])[0])[:300]}")
        return "\n\n".join(out)

    async def cmd_history(self, uid: int) -> str:
        rows = sorted(await self._closed(), key=lambda r: r.closed_at, reverse=True)[:10]
        if not rows:
            return "No closed trades yet."
        return "\n".join(f"{r.closed_at:%m-%d %H:%M} {r.symbol} {r.direction} {r.pnl or 0:+.2f} ({html.escape(r.close_reason or '')[:40]})" for r in rows)

    async def cmd_risk(self, uid: int) -> str:
        ws, rs = await self._ws(), await self.db.kv_get(st.RISK_STATE, {})
        l = ws.get("risk_limits") or {}
        dd = ws.get("drawdown") or 0
        day = (ws.get("equity") or 0) / rs["day_start_equity"] - 1 if rs.get("day_start_equity") else 0
        return (f"Drawdown: {dd:.2%} (limit {l.get('max_drawdown', 0):.0%})\nToday: {day:+.2%} (limit -{l.get('max_daily_loss', 0):.0%})\n"
                f"Exposure: {ws.get('exposure', 0):.2f}\nRisk/trade: {l.get('max_risk_per_trade', 0):.2%}, leverage ≤ {l.get('max_leverage')}\n"
                f"Breaker: {rs.get('breaker_reason') or 'off'}\nKill switch: {rs.get('kill_reason') or 'off'}")

    async def cmd_report(self, uid: int) -> str:
        rows = await self._closed()
        pnls = [r.pnl or 0 for r in rows]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]
        pf = sum(wins) / -sum(losses) if losses and sum(losses) < 0 else float("inf") if wins else 0
        async with self.db.session() as s:
            n_dec = (await s.execute(select(DecisionRow.action, func.count()).group_by(DecisionRow.action))).all()
        return "\n\n".join([await self.cmd_status(uid), await self.cmd_balance(uid),
                            f"<b>Trades:</b> {len(rows)}, win rate {len(wins) / len(rows):.0%}, PF {pf:.2f}, net {sum(pnls):+.2f}" if rows else "<b>Trades:</b> none",
                            "<b>Decisions:</b> " + ", ".join(f"{a} {n}" for a, n in n_dec), await self.cmd_risk(uid)])

    async def cmd_pause(self, uid: int) -> str:
        await st.update_control(self.db, paused=True)
        await self.db.audit(str(uid), "telegram", "trading_pause", {})
        return "Paused: no new positions. Open positions keep their stops."

    async def cmd_resume(self, uid: int) -> str:
        rs = await self.db.kv_get(st.RISK_STATE, {})
        await st.update_control(self.db, paused=False)
        await self.db.audit(str(uid), "telegram", "trading_resume", {})
        if rs.get("kill_switch") or rs.get("breaker"):
            return "Pause lifted, but trading stays HALTED by the risk engine. Reset requires the web panel and password."
        return "Resumed in the current mode."

    async def cmd_stop(self, uid: int) -> str:
        now = time.time()
        if now - self._stop_confirm.get(uid, 0) > 60:
            self._stop_confirm[uid] = now
            return "Send /stop again within 60s to confirm EMERGENCY STOP (closes all positions, halts trading)."
        self._stop_confirm.pop(uid, None)
        await st.update_control(self.db, kill={"requested": True, "reason": "telegram /stop", "by": f"tg:{uid}"}, paused=True)
        await self.db.audit(str(uid), "telegram", "kill_switch_requested", {})
        await self.bus.publish("kill_requested", {"by": f"tg:{uid}"}, "critical")
        return "🛑 Emergency stop requested. Positions are being closed."
