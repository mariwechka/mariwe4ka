"""Operational annotations for experimental trades. Financial fields are never edited here."""
from collections import Counter

from database.models import VirtualAccount, VirtualEvent, VirtualTrade


async def annotate_trade(db, trade_id: int, account_id: int, symbol: str, entry_ms: int,
                         code: str, first_ms: int, last_ms: int, detail: str) -> None:
    if not (entry_ms <= first_ms <= last_ms):
        raise ValueError("invalid incident chronology")
    async with db.session() as session, session.begin():
        trade = await session.get(VirtualTrade, trade_id, with_for_update=True)
        account = await session.get(VirtualAccount, account_id)
        if not (trade and account and account.kind == "experimental"
                and (trade.account_id, trade.symbol, trade.entry_ts) == (account_id, symbol, entry_ms)
                and (trade.exit_ts is None or last_ms <= trade.exit_ts)):
            raise ValueError("experimental trade fingerprint or incident interval does not match")
        incidents = dict(trade.detail.get("technical_incidents", {}))
        earlier = incidents.get(code)
        incidents[code] = {"first_ms": min(first_ms, earlier["first_ms"]) if earlier else first_ms,
                           "last_ms": max(last_ms, earlier["last_ms"]) if earlier else last_ms,
                           "detail": earlier["detail"] if earlier else detail}
        trade.detail = {**trade.detail, "technical_incidents": incidents}
        if earlier is None:
            session.add(VirtualEvent(account_id=account_id, ts=first_ms, kind="incident",
                                     detail={"trade_id": trade_id, "code": code, "detail": detail}))


def trade_results(trades, cutoff: int | None = None) -> dict:
    affected = Counter()
    clean = []
    closed = []
    for trade in trades:
        codes = [code for code, timing in trade.detail.get("technical_incidents", {}).items()
                 if cutoff is None or timing["first_ms"] <= cutoff]
        affected.update(codes)
        if trade.exit_ts is not None and (cutoff is None or trade.exit_ts <= cutoff):
            closed.append(trade.pnl or 0.0)
            if not codes:
                clean.append(trade.pnl or 0.0)
    profit = sum(pnl for pnl in closed if pnl > 0)
    loss = -sum(pnl for pnl in closed if pnl < 0)
    return {"closed": len(closed), "net": sum(closed), "win_rate": sum(pnl > 0 for pnl in closed) / len(closed) if closed else None,
            "profit_factor": profit / loss if len(closed) >= 10 and profit and loss else None,
            "clean_closed": len(clean), "clean_net": sum(clean), "technical_incidents": dict(affected)}
