from unittest.mock import AsyncMock

import pytest

from research import market, okx_clock
from research.market import Instrument, OKXPublic, execute, fresh_book
from research.okx_clock import OKXClock


@pytest.fixture
def clocks(monkeypatch):
    values = [1_800_000_000_000.0, 50_000.0]
    for module in (market, okx_clock):
        monkeypatch.setattr(module, "wall_ms", lambda: values[0])
        monkeypatch.setattr(module, "mono_ms", lambda: values[1])
    return values


async def test_calibrated_books_preserve_freshness_and_fail_closed(clocks):
    client = OKXPublic(calibrated_clock=True)

    async def fetch():
        exchange = clocks[0] + 1550 + 40
        clocks[0] += 80
        clocks[1] += 80
        return exchange

    client.clock.fetch_time = fetch
    ins = Instrument("TRX/USDT", "spot", "TRX-USDT", 1, 0.01, 1, 0.00001, True, False)

    def quote(age):
        return client._book_data({"ts": clocks[0] + 1550 - age, "bids": [["0.2693", "100"]],
                                  "asks": [["0.2694", "100"]]}, ins)

    try:
        assert not fresh_book(quote(100))
        await client.clock.refresh()
        assert client.clock.status()["offset_ms"] == 1550
        current = quote(100)
        assert fresh_book(current)
        assert execute(current, ins, -1, 9, 20, clocks[0]).ok
        assert execute(current, ins, -1, 9, 20, clocks[0]).book_age_ms == pytest.approx(100)
        for age in (-950, -1500, 2950, 3500):
            bad = quote(age)
            assert not fresh_book(bad)
            assert not execute(bad, ins, 1, 9, 20, clocks[0]).ok
        clocks[0] += 300
        assert not fresh_book(current)
        assert client.clock.status()["state"] == "unavailable"
        await client.clock.refresh()
        assert fresh_book(quote(100))
        clocks[0] += 3100
        clocks[1] += 3100
        assert not fresh_book(current)
    finally:
        await client.close()


async def test_sample_timeout_expiry_and_disagreement(clocks):
    clock = OKXClock(AsyncMock(return_value=clocks[0] + 10))
    clock.MAX_RTT_MS = 750

    async def measure(offset):
        clocks[0] += 40
        clocks[1] += 40
        return clocks[0] + offset

    offsets = iter((10, 10, 10))

    async def fetch():
        return await measure(next(offsets))

    clock.fetch_time = fetch
    await clock.refresh()
    assert clock.status()["state"] == "synchronized"
    clock.fetch_time = AsyncMock(side_effect=TimeoutError)
    await clock.refresh()
    assert clock.status()["state"] == "synchronized"
    clocks[0] += 46_000
    clocks[1] += 46_000
    assert clock.status()["state"] == "unavailable"
    offsets = iter((10, 500, 10))
    clock.fetch_time = fetch
    await clock.refresh()
    assert clock.status()["state"] == "unavailable"
