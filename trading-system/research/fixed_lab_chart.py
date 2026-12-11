"""Causal chart features for Fixed Time Paper; only closed candles feed indicators."""
from collections import deque
import math

import pandas as pd

from indicators import patterns, ta

SCALES = (1, 5, 15, 30, 60, 120, 180, 300, 600, 900, 1800, 3600)
COLUMNS = ("ts", "open", "high", "low", "close", "volume")


def number(value):
    return float(value) if math.isfinite(value) else None


def candle_patterns(previous, row):
    o, h, l, c = (row[k] for k in ("open", "high", "low", "close"))
    width = h - l
    if width <= 0:
        return ["doji"]
    body = abs(c - o) / width
    upper, lower = (h - max(o, c)) / width, (min(o, c) - l) / width
    out = []
    for condition, label in (
        (body <= .10, "doji"), (lower >= .60 and upper <= .20, "hammer"),
        (upper >= .60 and lower <= .20, "shooting_star"), (max(upper, lower) >= .65, "pin_bar"),
        (max(upper, lower) >= .5, "long_wick"), (body >= .75, "impulse"),
        (h < previous["high"] and l > previous["low"], "inside_bar"),
        (h > previous["high"] and l < previous["low"], "outside_bar"),
        (c > o and previous["close"] < previous["open"] and c >= previous["open"] and o <= previous["close"], "bullish_engulfing"),
        (c < o and previous["close"] > previous["open"] and c <= previous["open"] and o >= previous["close"], "bearish_engulfing"),
    ):
        if condition:
            out.append(label)
    return out


class Chart:
    def __init__(self):
        self.seconds = deque(maxlen=120)
        self.minutes = {}
        self.current_second = None
        self.current_minute = None
        self.context = {}
        self.dirty = True

    def seed(self, frame):
        for row in frame[list(COLUMNS)].itertuples(index=False, name=None):
            self.minutes[int(row[0])] = tuple(float(x) for x in row)
        self.dirty = True

    def tick(self, ts, price, amount):
        second, minute = ts // 1000 * 1000, ts // 60000 * 60000
        if self.current_second is None or second > self.current_second[0]:
            if self.current_second:
                self.seconds.append(self.current_second)
            self.current_second = [second, price, price, price, price, amount]
        else:
            self._update(self.current_second, price, amount)
        if self.current_minute is None or minute > self.current_minute[0]:
            # The first locally observed minute can be partial. Keep only complete local minutes.
            if self.current_minute and self.context.get("local_minute_started"):
                self.minutes.setdefault(self.current_minute[0], tuple(self.current_minute))
                self.dirty = True
            if self.current_minute:
                self.context["local_minute_started"] = True
            self.current_minute = [minute, price, price, price, price, amount]
        else:
            self._update(self.current_minute, price, amount)
        if len(self.minutes) > 320:
            del self.minutes[min(self.minutes)]

    @staticmethod
    def _update(bar, price, amount):
        bar[2] = max(bar[2], price)
        bar[3] = min(bar[3], price)
        bar[4] = price
        bar[5] += amount

    def chart_at(self, ts):
        # A candle's timestamp is the start, so its close is available one minute later.
        rows = [self.minutes[t] for t in sorted(self.minutes) if t + 60_000 <= ts]
        if len(rows) < 60:
            return {}, []
        if self.dirty or self.context.get("closed_ts") != rows[-1][0]:
            # A gap is not a zero-volume candle. Use the latest contiguous suffix.
            index = len(rows) - 1
            while index and rows[index][0] - rows[index - 1][0] == 60_000:
                index -= 1
            if len(rows) - index < 60:
                return {}, []
            frame = pd.DataFrame(rows[index:], columns=COLUMNS)
            frame.index = pd.to_datetime(frame.ts, unit="ms", utc=True)
            c = frame.close
            series = ta.compute_all(frame)
            previous, last = frame.iloc[-2], frame.iloc[-1]
            end = series.iloc[-1]
            ema21 = ta.ema(c, 21)
            ema50 = ta.ema(c, 50)
            sma20 = ta.sma(c, 20)
            stoch = ta.stoch_rsi(c)
            obv = ta.obv(frame)
            prior = frame.iloc[-21:-1]
            support, resistance = float(prior.low.min()), float(prior.high.max())
            current, prev_ema = float(last.close), float(ema21.iloc[-4])
            yield_rate = lambda a, b: a / b - 1
            retest = abs(current / resistance - 1) <= .0004 or abs(current / support - 1) <= .0004
            spread = current / sma20.iloc[-1] - 1
            boll = ta.bollinger(c)
            bars = []
            for j, row in frame.tail(70).iterrows():
                row_out = {key: float(row[key]) for key in COLUMNS[1:]}
                row_out.update(t=int(row.ts / 1000), ema21=number(ema21.loc[j]), ema50=number(ema50.loc[j]),
                               bb_up=number(boll.loc[j]["bb_up"]), bb_lo=number(boll.loc[j]["bb_lo"]),
                               vwap=number(series.loc[j]["vwap"]), rsi=number(series.loc[j]["rsi"]),
                               macd_hist=number(series.loc[j]["macd_hist"]))
                bars.append(row_out)
            context = {
                "ema_trend": yield_rate(ema21.iloc[-1], ema50.iloc[-1]), "ema_slope": yield_rate(ema21.iloc[-1], prev_ema),
                "ema_cross": int(ema21.iloc[-1] > ema50.iloc[-1]) - int(ema21.iloc[-2] > ema50.iloc[-2]),
                "sma20": number(sma20.iloc[-1]), "mean_distance": spread, "adx": number(end["adx"]),
                "adx_change": number(end["adx"] - series.iloc[-4]["adx"]),
                "rsi": number(end["rsi"]), "stoch_rsi": number(stoch.iloc[-1, 0]), "macd": number(end["macd_hist"]),
                "atr_pct": number(end["atr"] / current), "keltner_half_pct": number(2 * end["atr"] / current),
                "boll_width": number((end["bb_up"] - end["bb_lo"]) / current), "vwap": number(end["vwap"]),
                "obv_change": number(obv.iloc[-1] - obv.iloc[-6]),
                "volume_ratio": number(last.volume / prior.volume.mean()) if prior.volume.mean() > 0 else None,
                "support": support, "resistance": resistance, "retest": bool(retest),
                "breakout": 1 if current > resistance else -1 if current < support else 0,
                "higher_high": bool(last.high > previous.high), "higher_low": bool(last.low > previous.low),
                "lower_high": bool(last.high < previous.high), "lower_low": bool(last.low < previous.low),
                "false_breakout": int(patterns.false_breakout(series)), "divergence": int(patterns.divergence(series)),
                "candle_patterns": candle_patterns(previous, last),
            }
            self.context.update(closed_ts=rows[-1][0], features=context, bars=bars)
            self.dirty = False
        return self.context["features"], self.context["bars"]

    def momentum(self, ts, price):
        seconds = list(self.seconds)
        minutes = [self.minutes[t] for t in sorted(self.minutes)]
        out = {}
        for scale in SCALES:
            width = 1000 if scale < 60 else 60_000
            source = seconds if scale < 60 else minutes
            target = ts - scale * 1000
            previous = next((b for b in reversed(source) if b[0] + width <= target), None)
            out[str(scale)] = price / previous[4] - 1 if previous and target - previous[0] - width <= width * 2 else None
        return out
