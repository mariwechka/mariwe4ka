"""Live OKX public market access and realistic virtual execution for research paper accounts.

Fills are computed ONLY from the order book fetched after the decision (never from a bar open or a
price that is no longer quoted): a market order is an IOC limit at best ± max_slip_bps, walks the
visible levels, rounds to the instrument's lot step, and is rejected below the minimum size, on a
stale book, or when the instrument is not live. Partial fills keep the filled part only.

Fees: OKX's PUBLIC regular-user (Lv1) schedule. The account's own rate is unconfirmed (needs keys:
GET /api/v5/account/trade-fee), so every record carries fee_source="okx_lv1_public_unconfirmed".
All virtual orders are takers; maker rates are shown for reference only.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from paper_trading.simulator import walk_book
from research.data import Downloader

FEES = {"spot": {"maker": 0.0008, "taker": 0.0010}, "swap": {"maker": 0.0002, "taker": 0.0005}}
FEE_SOURCE = "okx_lv1_public_unconfirmed"
MAX_BOOK_AGE_MS = 3000


def inst_id(symbol: str, market: str) -> str:
    base = symbol.replace("/", "-")
    return base + "-SWAP" if market == "swap" else base


@dataclass
class Instrument:
    symbol: str
    market: str
    inst_id: str
    min_qty: float      # base units
    qty_step: float     # base units
    ct_val: float       # base units per contract (1 for spot)
    tick: float
    live: bool
    shorts: bool

    @property
    def taker(self) -> float:
        return FEES[self.market]["taker"]


@dataclass
class Fill:
    ok: bool
    qty: float = 0.0
    avg: float = 0.0
    fee: float = 0.0
    mid: float = 0.0
    slippage_cost: float = 0.0   # quote currency vs mid at fill time
    partial: bool = False
    latency_ms: float = 0.0      # decision -> book received
    book_age_ms: float = 0.0
    reason: str = ""

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__} | {"fee_source": FEE_SOURCE}


class OKXPublic:
    def __init__(self, root: str = "./data"):
        self.dl = Downloader(root, rate_per_s=8.0)
        self._inst: dict[tuple[str, str], tuple[float, Instrument]] = {}

    async def close(self) -> None:
        await self.dl.close()

    async def instrument(self, symbol: str, market: str) -> Instrument:
        k = (symbol, market)
        if k in self._inst and time.time() - self._inst[k][0] < 3600:
            return self._inst[k][1]
        d = (await self.dl._get("/api/v5/public/instruments", {"instType": market.upper(), "instId": inst_id(symbol, market)}))[0]
        ct = float(d.get("ctVal") or 1) * float(d.get("ctMult") or 1) if market == "swap" else 1.0
        ins = Instrument(symbol, market, d["instId"], float(d["minSz"]) * ct, float(d["lotSz"]) * ct, ct,
                         float(d["tickSz"]), d.get("state") == "live", market == "swap")
        self._inst[k] = (time.time(), ins)
        return ins

    async def book(self, symbol: str, market: str, depth: int = 50) -> dict:
        ins = await self.instrument(symbol, market)
        d = (await self.dl._get("/api/v5/market/books", {"instId": ins.inst_id, "sz": str(depth)}))[0]
        conv = lambda lv: [[float(p), float(q) * ins.ct_val] for p, q, *_ in lv]   # contracts -> base units
        return {"bids": conv(d["bids"]), "asks": conv(d["asks"]), "ts": int(d["ts"]), "recv_ms": time.time() * 1000}


def round_down(q: float, step: float) -> float:
    return int(q / step + 1e-9) * step if step > 0 else q


def execute(book: dict, ins: Instrument, side: int, qty: float, max_slip_bps: float, decided_ms: float,
            fee_mult: float = 1.0) -> Fill:
    """side +1 buy / -1 sell. Pure function of the fetched book (testable offline)."""
    if not ins.live:
        return Fill(False, reason=f"{ins.inst_id} not live")
    age = book["recv_ms"] - book["ts"]
    if age > MAX_BOOK_AGE_MS:
        return Fill(False, reason=f"order book {age:.0f} ms old (stale)")
    if not book["bids"] or not book["asks"]:
        return Fill(False, reason="empty order book")
    bid, ask = book["bids"][0][0], book["asks"][0][0]
    mid = (bid + ask) / 2
    qty = round_down(qty, ins.qty_step)
    if qty < ins.min_qty:
        return Fill(False, mid=mid, reason=f"size {qty:g} below exchange minimum {ins.min_qty:g}")
    if side > 0:
        limit = ask * (1 + max_slip_bps / 1e4)
        levels = [lv for lv in book["asks"] if lv[0] <= limit]
    else:
        limit = bid * (1 - max_slip_bps / 1e4)
        levels = [lv for lv in book["bids"] if lv[0] >= limit]
    filled, avg = walk_book(levels, qty)
    filled = round_down(filled, ins.qty_step)
    if filled < ins.min_qty:
        return Fill(False, mid=mid, reason=f"insufficient liquidity within {max_slip_bps:g} bps")
    return Fill(True, filled, avg, filled * avg * ins.taker * fee_mult, mid, abs(avg - mid) * filled,
                filled < qty - 1e-12, book["recv_ms"] - decided_ms, age)
