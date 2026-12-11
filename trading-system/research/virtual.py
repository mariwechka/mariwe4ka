"""Operations on isolated research paper accounts (forward tests and challenge profiles).

One position per account, no leverage: the notional never exceeds equity. Opening and closing go
through research.market.execute against the live OKX book. Perpetual funding is charged from OKX's
realised funding-rate history for every settlement the position spanned. Every step is journaled.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time

from sqlalchemy import select

from database.models import VirtualAccount, VirtualEvent, VirtualTrade
from research.market import FEE_SOURCE, OKXPublic, execute, fresh_book

log = logging.getLogger("research.virtual")
FUNDING_EVERY_MS = 8 * 3600_000


def config_hash(cfg: dict) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode()).hexdigest()


def now_ms() -> int:
    return int(time.time() * 1000)


async def event(db, account_id: int, kind: str, detail: dict, ts: int | None = None) -> None:
    async with db.session() as s, s.begin():
        s.add(VirtualEvent(account_id=account_id, ts=ts or now_ms(), kind=kind, detail=json.loads(json.dumps(detail, default=str))))


async def save(db, acc: VirtualAccount) -> None:
    async with db.session() as s, s.begin():
        cur = await s.get(VirtualAccount, acc.id)
        if cur is not None and cur.status == "stopped":   # stopped by the user meanwhile: never resurrect
            acc.status = "stopped"
        await s.merge(acc)


async def accounts(db, kind: str, status: str | None = "running") -> list[VirtualAccount]:
    q = select(VirtualAccount).where(VirtualAccount.kind == kind)
    if status:
        q = q.where(VirtualAccount.status == status)
    async with db.session() as s:
        return list((await s.execute(q.order_by(VirtualAccount.id))).scalars())


def equity(acc: VirtualAccount, mark: float | None) -> float:
    p = acc.position
    if not p:
        return acc.cash
    return acc.cash + p["dir"] * ((mark or p["entry"]) - p["entry"]) * p["qty"]


async def funding_cost(mkt: OKXPublic, p: dict, until_ms: int) -> float:
    """Realised OKX funding for each 8h settlement between entry and exit (long pays a positive rate)."""
    if p["market"] != "swap":
        return 0.0
    first = (p["entry_ts"] // FUNDING_EVERY_MS + 1) * FUNDING_EVERY_MS
    if first > until_ms:
        return 0.0
    hist = await mkt.dl._get("/api/v5/public/funding-rate-history", {"instId": p["inst_id"], "limit": "100"})
    rates = {int(h["fundingTime"]): float(h.get("realizedRate") or h["fundingRate"]) for h in hist}
    cost = 0.0
    for t in range(first, until_ms + 1, FUNDING_EVERY_MS):
        cost += p["dir"] * rates.get(t, 0.0) * p["qty"] * p["entry"]
    return cost


async def open_position(db, mkt: OKXPublic, acc: VirtualAccount, *, symbol: str, market: str, direction: int, qty: float,
                        stop_d: float, tp_d: float | None, reason: str, max_slip_bps: float, decided_ms: int,
                        source: str = "", context: dict | None = None, entry_guard=None,
                        reference_price: float | None = None, max_notional: float | None = None) -> tuple[bool, str]:
    ins = await mkt.instrument(symbol, market)
    if direction < 0 and not ins.shorts:
        return False, "instrument does not support shorts"
    book = await mkt.book(symbol, market)
    f = execute(book, ins, direction, qty, max_slip_bps, decided_ms)
    if f.ok and reference_price is not None and direction * (f.avg / reference_price - 1) * 10_000 > max_slip_bps:
        f.ok, f.reason = False, "price moved beyond the entry slippage limit"
    if f.ok and max_notional is not None and f.qty * f.avg > max_notional + 1e-9:
        f.ok, f.reason = False, "final fill would exceed the position cap"
    if f.ok and f.qty * f.avg + f.fee > acc.cash + 1e-9:   # no leverage: notional + fee must be covered
        f.ok, f.reason = False, f"notional {f.qty * f.avg:.2f} + fee exceeds equity {acc.cash:.2f} (no leverage)"
    if not f.ok:
        await event(db, acc.id, "reject", {"symbol": symbol, "dir": direction, "qty": qty, "reason": f.reason, "source": source})
        return False, f.reason
    async with db.session() as s, s.begin():
        current = await s.get(VirtualAccount, acc.id, with_for_update=True)
        if current is None or current.position or current.status != "running":
            return False, "account already has a position or is not running"
        if entry_guard is not None and not await entry_guard(s):
            return False, "entries paused or stopped"
        if f.qty * f.avg + f.fee > current.cash + 1e-9:
            return False, "insufficient virtual balance"
        ts = now_ms()
        tr = VirtualTrade(account_id=acc.id, symbol=symbol, direction=direction, qty=f.qty, entry_ts=ts, entry_price=f.avg,
                          fees=f.fee, slippage_cost=f.slippage_cost, reason_open=reason[:1000],
                          detail={"open_fill": f.to_dict(), "market": market, "source": source, "requested_qty": qty,
                                  "context": context or {}})
        s.add(tr)
        await s.flush()
        current.cash -= f.fee
        current.position = {"trade_id": tr.id, "symbol": symbol, "market": market, "inst_id": ins.inst_id, "dir": direction,
                            "qty": f.qty, "entry": f.avg, "entry_ts": ts, "stop": f.avg - direction * stop_d,
                            "tp": (f.avg + direction * tp_d) if tp_d else None, "fees": f.fee, "source": source}
        current.state = acc.state
        s.add(VirtualEvent(account_id=acc.id, ts=ts, kind="open",
                           detail={"trade_id": tr.id, "symbol": symbol, "dir": direction, "fill": f.to_dict(), "reason": reason}))
    acc.cash, acc.position = current.cash, current.position
    return True, f"filled {f.qty:g} @ {f.avg:g}" + (" (partial)" if f.partial else "")


async def close_position(db, mkt: OKXPublic, acc: VirtualAccount, reason: str, max_slip_bps: float = 50.0,
                         *, on_book_failure=None) -> bool:
    p = acc.position
    if not p:
        return True
    ins = await mkt.instrument(p["symbol"], p["market"])
    decided = now_ms()
    book = await mkt.book(p["symbol"], p["market"])
    f = execute(book, ins, -p["dir"], p["qty"], max_slip_bps, decided)
    if not f.ok:
        if on_book_failure and not fresh_book(book):
            await on_book_failure()
        await event(db, acc.id, "reject", {"close": True, "reason": f.reason})
        return False
    fund = await funding_cost(mkt, {**p, "qty": f.qty}, now_ms())   # funding on the part being closed
    gross = p["dir"] * (f.avg - p["entry"]) * f.qty
    left = p["qty"] - f.qty
    partial = left > ins.qty_step / 2
    async with db.session() as s, s.begin():
        current = await s.get(VirtualAccount, acc.id, with_for_update=True)
        if current is None or not current.position:
            acc.position = {}
            return True
        if (current.position["trade_id"] != p["trade_id"] or current.position["qty"] != p["qty"]):
            acc.cash, acc.position = current.cash, current.position
            return False
        tr = await s.get(VirtualTrade, p["trade_id"])
        d = dict(tr.detail)
        d["gross"] = d.get("gross", 0.0) + gross
        d["funding"] = d.get("funding", 0.0) + fund
        d["closes"] = [*d.get("closes", []), f.to_dict()]
        tr.fees += f.fee
        tr.slippage_cost += f.slippage_cost
        if not partial:   # a partial close keeps the rest open on the same trade
            tr.exit_ts, tr.exit_price = now_ms(), f.avg
            tr.pnl = d["gross"] - tr.fees - d["funding"]
            tr.reason_close = reason[:1000]
            d["ret"] = tr.pnl / (p["entry"] * tr.qty)
            d["fee_source"] = FEE_SOURCE
        tr.detail = d
        current.cash += gross - f.fee - fund
        current.position = {**p, "qty": left} if partial else {}
        s.add(VirtualEvent(account_id=acc.id, ts=now_ms(), kind="close",
                           detail={"trade_id": p["trade_id"], "fill": f.to_dict(), "funding": fund, "gross": gross,
                                   "reason": reason, "partial": partial, "cash": current.cash}))
    acc.cash, acc.position = current.cash, current.position
    return not acc.position


def protection_reason(p: dict, book: dict) -> str | None:
    px = book["bids"][0][0] if p["dir"] > 0 else book["asks"][0][0]
    if (p["dir"] > 0 and px <= p["stop"]) or (p["dir"] < 0 and px >= p["stop"]):
        return f"stop {p['stop']:.6g} hit (exit-side price {px:.6g})"
    if p.get("tp") and ((p["dir"] > 0 and px >= p["tp"]) or (p["dir"] < 0 and px <= p["tp"])):
        return f"take-profit {p['tp']:.6g} hit (exit-side price {px:.6g})"
    return None


async def protective_check(db, mkt: OKXPublic, acc: VirtualAccount, book: dict | None = None,
                           max_slip_bps: float = 50.0) -> str | None:
    """Stop / take-profit against the exit side, filled from a newly fetched book."""
    p = acc.position
    if not p:
        return None
    book = book if book is not None else await mkt.book(p["symbol"], p["market"])
    if fresh_book(book) and (why := protection_reason(p, book)) and await close_position(db, mkt, acc, why, max_slip_bps):
        return why
    return None
