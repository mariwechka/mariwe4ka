"""Bound the OKX clock offset using only its authenticated HTTPS time endpoint."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass


def wall_ms() -> float:
    return time.time_ns() / 1_000_000


def mono_ms() -> float:
    return time.monotonic_ns() / 1_000_000


@dataclass(frozen=True)
class ClockReading:
    low: float
    high: float
    wall: float
    mono: float

    def elapsed(self, wall: float, mono: float) -> float | None:
        elapsed = mono - self.mono
        if elapsed >= 0 and abs(wall - self.wall - elapsed) <= 100:
            return elapsed
        return None


class OKXClock:
    REFRESH_SECONDS = 15
    MAX_SAMPLE_AGE_MS = 45_000
    MAX_RTT_MS = 750
    MAX_OFFSET_MS = 10_000
    # Reserve for millisecond quantization and short-term relative drift.
    MARGIN_MS = 50

    def __init__(self, fetch_time):
        self.fetch_time = fetch_time
        self.reading: ClockReading | None = None

    def current(self, wall: float, mono: float) -> ClockReading | None:
        reading = self.reading
        elapsed = reading.elapsed(wall, mono) if reading else None
        if elapsed is not None and elapsed <= self.MAX_SAMPLE_AGE_MS:
            return reading
        # A wall jump invalidates old samples even if the clock subsequently steps back.
        self.reading = None
        return None

    async def refresh(self) -> None:
        intervals = []
        start_wall, start_mono = wall_ms(), mono_ms()
        anchor = ClockReading(0, 0, start_wall, start_mono)
        for _ in range(3):
            sent, sent_mono = wall_ms(), mono_ms()
            try:
                server = await asyncio.wait_for(self.fetch_time(), timeout=2)
            except (TimeoutError, OSError, RuntimeError, ValueError, TypeError, KeyError, IndexError):
                continue
            received, received_mono = wall_ms(), mono_ms()
            if anchor.elapsed(received, received_mono) is None:
                self.reading = None
                return
            if 0 < received_mono - sent_mono <= self.MAX_RTT_MS:
                intervals.append((server - received, server - sent))
        end_wall, end_mono = wall_ms(), mono_ms()
        if anchor.elapsed(end_wall, end_mono) is None:
            self.reading = None
        elif len(intervals) >= 2:
            low, high = max(x[0] for x in intervals), min(x[1] for x in intervals)
            if low <= high and max(abs(low), abs(high)) + self.MARGIN_MS <= self.MAX_OFFSET_MS:
                self.reading = ClockReading(low - self.MARGIN_MS, high + self.MARGIN_MS, end_wall, end_mono)
            else:
                self.reading = None

    async def run(self) -> None:
        while True:
            await self.refresh()
            await asyncio.sleep(self.REFRESH_SECONDS)

    def status(self) -> dict:
        wall, mono = wall_ms(), mono_ms()
        reading = self.current(wall, mono)
        if reading is None:
            return {"state": "unavailable"}
        return {"state": "synchronized", "offset_ms": round((reading.low + reading.high) / 2),
                "uncertainty_ms": round((reading.high - reading.low) / 2), "sample_age_ms": round(mono - reading.mono)}

    def age_bounds(self, exchange_ts: int) -> tuple[float, float] | None:
        wall, mono = wall_ms(), mono_ms()
        return self.age_at(exchange_ts, wall, mono)

    def age_at(self, exchange_ts: int, wall: float, mono: float) -> tuple[float, float] | None:
        if reading := self.current(wall, mono):
            return wall + reading.low - exchange_ts, wall + reading.high - exchange_ts
        return None
