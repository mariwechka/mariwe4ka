"""Independent indicator, gate, replay and shadow accounting checks."""
import math

import pandas as pd
import pytest
from sqlalchemy import func, select

from database.models import ExperimentalAssessment, VirtualAccount, VirtualTrade
from indicators.ta import atr
from market_data.quality import validate_candles
from paper_trading import activity, experimental_control, intelligence
from paper_trading.entry import capital_check, market_gate, plan_entry, trigger_inputs
from research.experimental_replay import replay
from research.market import Instrument
from research.strategies import Features
from research.virtual import now_ms
from risk_management.engine import RiskEngine, RiskLimits
from tests.test_api_bot import settings
from tests.test_experimental_paper import ReplayMarket, market_book


def test_atr_and_closed_candle_invariants():
    frame = ReplayMarket().frame
    tr = []
    for i, b in enumerate(frame.itertuples()):
        prev = frame["close"].iat[i - 1] if i else b.open
        tr.append(max(b.high - b.low, abs(b.high - prev), abs(b.low - prev)))
    value = sum(tr[:14]) / 14
    for item in tr[14:]:
        value = (value * 13 + item) / 14
    assert atr(frame).iat[-1] == pytest.approx(value)
    assert validate_candles(frame, "30m", int(frame.ts.iat[-1]) + 1_799_999, min_bars=120) == [
        "30m: latest candle is still open"]
    assert not validate_candles(frame, "30m", int(frame.ts.iat[-1]) + 1_800_000, min_bars=120)
    trigger = trigger_inputs(Features(frame, "30m"), "volatility_breakout", {"k": 3, "side": "both"}, "range")
    assert trigger["raw"] == 1
    assert trigger["breakout_headroom"] == pytest.approx((2 - 3 * 0.3) / 102)


def test_gate_size_with_independent_arithmetic():
    limits = RiskLimits()
    btc = Instrument("BTC/USDT", "swap", "BTC-USDT-SWAP", 0.0001, 0.0001, 0.01, 0.1, True, True)
    ticker = {"turnover": 100_000_000, "range_24h": 0.04, "ask": 47_000}
    assert market_gate(ticker, btc, 10, 10, limits).stage == "minimum"
    assert market_gate(ticker, btc, 25, 25, limits) is None
    cap = capital_check(btc.min_qty, ticker["ask"], btc.taker, 6, 10, limits)
    assert cap["minimum_notional"] == pytest.approx(4.70)
    assert cap["breakeven_move"] == pytest.approx(0.0056)
    assert not cap["fits_estimate"]
    ins = Instrument("ETH/USDT", "spot", "ETH-USDT", 0.001, 0.001, 1, 0.01, True, False)
    book = market_book(100)
    plan = plan_entry(RiskEngine(limits), 10, 10, ins.symbol, 1, 1, 3, ins, book, book["ts"])
    price = 100.01
    total_cost = 0.02 + 2 * price * (0.001 + 0.002)
    assert plan.qty == pytest.approx(math.floor(1000 * min(0.1 / (1 + total_cost), 2.50 / (price * 1.002))) / 1000)
    assert plan_entry(RiskEngine(limits), 10, 10, ins.symbol, 1, 1, 0.25, ins, book, book["ts"]).category == "cost"


async def test_shadow_settles_all_horizons_without_trade_or_balance_write(db):
    start = await experimental_control.start_run(db, settings())
    aid = start["account_ids"][0]
    issued = now_ms() - 4 * 3_600_000 - 120_000
    forecast = await intelligence.forecast(db, aid, -1, issued, "swap", 0.006)
    anchor = forecast["anchor_ms"]
    data = pd.DataFrame([{"ts": anchor + i * 60_000, "open": 100, "low": 98,
                          "high": 100.5, "close": 99} for i in range(240)])

    class Market:
        async def outcome_candles(self, symbol, market):
            assert (symbol, market) == ("ETH/USDT", "swap")
            return data

    sample = {"category": "risk", "reason": "fixture rejection"}
    await activity.record(db, aid, "ETH/USDT", issued, -1, sample, {"intelligence": forecast},
                          due_ms=issued + 1_800_000, reference=100, observed_ms=issued)
    # A retry must keep the first issued forecast and its anchor.
    await activity.record(db, aid, "ETH/USDT", issued, -1, sample, {"intelligence": {**forecast, "anchor_ms": anchor + 60_000}},
                          due_ms=issued + 1_800_000, reference=100, observed_ms=issued + 1)
    await intelligence.score_recent(db, Market())
    async with db.session() as session:
        row = await session.get(ExperimentalAssessment, (aid, "ETH/USDT", issued))
        a = await session.get(VirtualAccount, aid)
        assert a.cash == 10 and not a.position
        assert await session.scalar(select(func.count()).select_from(VirtualTrade)) == 0
    saved = row.detail["intelligence"]
    assert saved["anchor_ms"] == anchor and all(f["probabilities"] is None for f in saved["forecasts"].values())
    assert set(saved["results"]) == {"1", "5", "15", "30", "60", "240"}
    result = saved["results"]["240"]
    assert result["class"] == "down" and result["entry"] == 100 and result["exit"] == 99
    assert result["mfe"] == pytest.approx(0.02) and result["mae"] == pytest.approx(-0.005)
    assert result["net"] == pytest.approx(0.004)
    assert intelligence.realized_path(data.drop(index=20), anchor, 30, -1, 0.006) is None
    d = intelligence.distribution([0.003] * 15 + [-0.002] * 10 + [0.0001] * 5)
    assert d["probabilities"] == pytest.approx({"up": 16 / 33, "down": 11 / 33, "flat": 6 / 33})


def test_replay_uses_same_buy_and_sell_size_and_charges_fees():
    now = now_ms()
    day = 86_400_000
    symbol = "ETH/USDT"
    ins = Instrument(symbol, "spot", "ETH-USDT", 0.001, 0.001, 1, 0.01, True, False)
    bar = {"current": 1, "previous": 0, "stop": 1.0, "tp": 3.0, "hold_ms": 0, "interval": 900_000,
           "open": 100, "high": 104, "low": 99.5, "close": 102, "turnover": 30_000_000, "range_24h": 0.03}
    events = [(now - 31 * day, symbol, None), (now - day, symbol, bar),
              (now, symbol, {**bar, "current": 0})]
    actual = replay(events, {symbol: ins}, 30, 10, RiskLimits(), 6, 5)
    assert actual["closed"] == 1 and actual["fees"] > 0 and actual["spread_and_slip"] > 0
    assert actual["equity"] == pytest.approx(10 + actual["closed_net"])
