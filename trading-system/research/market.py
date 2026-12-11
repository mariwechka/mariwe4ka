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

import asyncio
import json
import math
import time
from dataclasses import dataclass

import httpx
from websockets.asyncio.client import connect

from paper_trading.simulator import walk_book
from research.data import Downloader
from research.okx_clock import OKXClock, mono_ms, wall_ms

FEES = {"spot": {"maker": 0.0008, "taker": 0.0010}, "swap": {"maker": 0.0002, "taker": 0.0005}}
FEE_SOURCE = "okx_lv1_public_unconfirmed"
MAX_BOOK_AGE_MS = 3000
MAX_FUTURE_MS = 1000


def book_age(book: dict, *, at_receipt: bool = False) -> float | None:
    """Accept only when the full estimated age interval lies inside the freshness window."""
    if "clock_age" in book:
        now_wall, now_mono = wall_ms(), mono_ms()
        if book["clock_age"] is None or book["clock"].current(now_wall, now_mono) is None:
            return None
        low, high = book["clock_age"]
        elapsed = now_mono - book["recv_mono_ms"]
        if elapsed < 0 or abs(now_wall - book["recv_ms"] - elapsed) > 100:
            return None
        low, high = low + elapsed, high + elapsed
    else:
        low = high = (book["recv_ms"] if at_receipt else wall_ms()) - book["ts"]
    return (low + high) / 2 if -MAX_FUTURE_MS <= low <= high <= MAX_BOOK_AGE_MS else None


def fresh_book(book: dict | None) -> bool:
    if not book or not book["bids"] or not book["asks"]:
        return False
    bid, ask = book["bids"][0][0], book["asks"][0][0]
    return math.isfinite(bid) and math.isfinite(ask) and 0 < bid <= ask and book_age(book) is not None


def round_trip_budget_bps(fee_open, fee_close, spread_bps, slip_open_bps, slip_close_bps):
    """Fees are fractions; spread is the full bid/ask gap, not two full crossings."""
    return (fee_open + fee_close) * 10_000 + spread_bps + slip_open_bps + slip_close_bps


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
    def __init__(self, root: str = "./data", *, calibrated_clock: bool = False):
        self.dl = Downloader(root, rate_per_s=8.0)
        self.clock = OKXClock(self._server_time) if calibrated_clock else None
        self._inst: dict[tuple[str, str], tuple[float, Instrument]] = {}

    async def _server_time(self) -> int:
        try:
            response = await self.dl.client.get("/api/v5/public/time", headers={"Cache-Control": "no-cache"})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise RuntimeError("OKX public time request failed") from exc
        body = response.json()
        if body["code"] != "0":
            raise RuntimeError("OKX public time unavailable")
        return int(body["data"][0]["ts"])

    async def close(self) -> None:
        await self.dl.close()

    async def instrument(self, symbol: str, market: str) -> Instrument:
        k = (symbol, market)
        if k in self._inst and time.time() - self._inst[k][0] < 3600:
            return self._inst[k][1]
        records = await self.dl._get("/api/v5/public/instruments", {"instType": market.upper(), "instId": inst_id(symbol, market)})
        if not records:
            raise ValueError(f"OKX instrument unavailable: {inst_id(symbol, market)}")
        return self._cache_instrument(symbol, market, records[0])

    def _cache_instrument(self, symbol: str, market: str, d: dict) -> Instrument:
        ct = float(d.get("ctVal") or 1) * float(d.get("ctMult") or 1) if market == "swap" else 1.0
        ins = Instrument(symbol, market, d["instId"], float(d["minSz"]) * ct, float(d["lotSz"]) * ct, ct,
                         float(d["tickSz"]), d.get("state") == "live", market == "swap")
        self._inst[symbol, market] = (time.time(), ins)
        return ins

    async def spot_usdt(self) -> dict[str, Instrument]:
        rows = await self.dl._get("/api/v5/public/instruments", {"instType": "SPOT"})
        return {symbol: self._cache_instrument(symbol, "spot", row)
                for row in rows if row.get("quoteCcy") == "USDT" and row.get("state") == "live"
                and row.get("minSz") and row.get("lotSz") and row.get("tickSz")
                if (symbol := row["baseCcy"] + "/USDT")}

    async def book(self, symbol: str, market: str, depth: int = 50) -> dict:
        ins = await self.instrument(symbol, market)
        d = (await self.dl._get("/api/v5/market/books", {"instId": ins.inst_id, "sz": str(depth)}))[0]
        return self._book_data(d, ins)

    def _book_data(self, data: dict, ins: Instrument) -> dict:
        def levels(side: str) -> list:
            return [[float(p), float(q) * ins.ct_val] for p, q, *_ in data[side]]
        recv_ms, recv_mono_ms = wall_ms(), mono_ms()
        book = {"bids": levels("bids"), "asks": levels("asks"), "ts": int(data["ts"]), "recv_ms": recv_ms}
        if self.clock is not None:
            book.update(clock=self.clock, recv_mono_ms=recv_mono_ms,
                        clock_age=self.clock.age_at(book["ts"], recv_ms, recv_mono_ms))
        return book

    async def watch_books(self, symbol: str, market: str):
        ins = await self.instrument(symbol, market)
        async with connect("wss://ws.okx.com:8443/ws/v5/public", open_timeout=10) as ws:
            await ws.send(json.dumps({"op": "subscribe", "args": [{"channel": "books5", "instId": ins.inst_id}]}))
            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=25)
                if raw == "pong":
                    continue
                packet = json.loads(raw)
                if packet.get("event") == "error":
                    raise RuntimeError(f"OKX subscription refused for {ins.inst_id}")
                for data in packet.get("data", []):
                    yield self._book_data(data, ins)

    async def candles(self, symbol: str, tf: str):
        from research.data import OKX_BAR
        data = await self.dl._get("/api/v5/market/candles", {"instId": inst_id(symbol, "spot"), "bar": OKX_BAR[tf], "limit": "300"})
        return self.dl._rows(data).sort_values("ts").drop_duplicates("ts")

    async def outcome_candles(self, symbol: str, market: str):
        data = await self.dl._get("/api/v5/market/candles", {"instId": inst_id(symbol, market), "bar": "1m", "limit": "300"})
        return self.dl._rows(data).sort_values("ts").drop_duplicates("ts")

    async def tickers(self, market: str) -> list[dict]:
        return await self.dl.tickers(market.upper())


def round_down(q: float, step: float) -> float:
    return int(q / step + 1e-9) * step if step > 0 else q


def execute(book: dict, ins: Instrument, side: int, qty: float, max_slip_bps: float, decided_ms: float,
            fee_mult: float = 1.0) -> Fill:
    """side +1 buy / -1 sell. Pure function of the fetched book (testable offline)."""
    if not ins.live:
        return Fill(False, reason=f"{ins.inst_id} not live")
    age = book_age(book, at_receipt=True)
    if age is None:
        return Fill(False, reason="order book timestamp out of bounds or clock unavailable")
    if not book["bids"] or not book["asks"]:
        return Fill(False, reason="empty order book")
    bid, ask = book["bids"][0][0], book["asks"][0][0]
    if not (math.isfinite(bid) and math.isfinite(ask) and 0 < bid <= ask):
        return Fill(False, reason="invalid best bid/ask")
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
    available, avg = walk_book(levels, qty)
    filled = round_down(available, ins.qty_step)
    if filled < ins.min_qty:
        return Fill(False, mid=mid, reason=f"insufficient liquidity within {max_slip_bps:g} bps")
    if filled < available:
        _, avg = walk_book(levels, filled)
    return Fill(True, filled, avg, filled * avg * ins.taker * fee_mult, mid, abs(avg - mid) * filled,
                filled < qty - 1e-12, book["recv_ms"] - decided_ms, age)
