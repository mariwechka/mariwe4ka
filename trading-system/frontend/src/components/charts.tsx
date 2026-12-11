import { useEffect, useRef } from "react";
import {
  CandlestickSeries, ColorType, HistogramSeries, LineSeries, LineStyle, createChart, createSeriesMarkers,
  type IChartApi, type SeriesMarker, type UTCTimestamp,
} from "lightweight-charts";

const theme = {
  layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#8b97a8", fontSize: 11 },
  grid: { vertLines: { color: "#1c2430" }, horzLines: { color: "#1c2430" } },
  rightPriceScale: { borderColor: "#263041" },
  timeScale: { borderColor: "#263041", timeVisible: true },
  crosshair: { mode: 0 },
};

const useChart = (height: number, build: (c: IChartApi) => void, deps: unknown[]) => {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!ref.current) return;
    const chart = createChart(ref.current, { ...theme, height, autoSize: true });
    build(chart);
    chart.timeScale().fitContent();
    return () => chart.remove();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return ref;
};

export const LineChart = ({ points, height = 220, color = "#3fb68b" }: { points: { t: string; v: number }[]; height?: number; color?: string }) => {
  const ref = useChart(height, (c) => {
    const s = c.addSeries(LineSeries, { color, lineWidth: 2, priceLineVisible: false });
    const seen = new Set<number>();
    s.setData(
      points
        .map((p) => ({ time: Math.floor(new Date(p.t).getTime() / 1000) as UTCTimestamp, value: p.v }))
        .filter((p) => (seen.has(p.time) ? false : (seen.add(p.time), true)))
        .sort((a, b) => a.time - b.time),
    );
  }, [points, color, height]);
  return <div ref={ref} className="chart" style={{ height }} />;
};

export type Candle = {
  t: number; open: number; high: number; low: number; close: number; volume: number;
  ema21: number | null; ema50: number | null; bb_up: number | null; bb_lo: number | null; vwap: number | null;
  rsi: number | null; macd_hist: number | null;
};

export type Level = { price: number; touches: number };

export const CandleChart = ({ candles, levels, show, marks = [] }: {
  candles: Candle[]; levels: Level[]; show: Record<string, boolean>; marks?: SeriesMarker<UTCTimestamp>[];
}) => {
  const ref = useChart(420, (c) => {
    const k = c.addSeries(CandlestickSeries, {
      upColor: "#3fb68b", downColor: "#e5534b", borderVisible: false, wickUpColor: "#3fb68b", wickDownColor: "#e5534b",
    });
    k.setData(candles.map((x) => ({ time: x.t as UTCTimestamp, open: x.open, high: x.high, low: x.low, close: x.close })));
    if (marks.length) createSeriesMarkers(k, marks);
    const line = (key: keyof Candle, color: string, style = LineStyle.Solid) => {
      if (!show[key as string]) return;
      const s = c.addSeries(LineSeries, { color, lineWidth: 1, lineStyle: style, priceLineVisible: false, lastValueVisible: false });
      s.setData(candles.filter((x) => x[key] !== null).map((x) => ({ time: x.t as UTCTimestamp, value: x[key] as number })));
    };
    line("ema21", "#58a6ff");
    line("ema50", "#d29922");
    line("bb_up", "#6e7681", LineStyle.Dashed);
    line("bb_lo", "#6e7681", LineStyle.Dashed);
    line("vwap", "#bc8cff");
    if (show.levels) {
      levels.forEach((l) => k.createPriceLine({ price: l.price, color: "#8b97a866", lineWidth: 1, lineStyle: LineStyle.Dotted, axisLabelVisible: true, title: `×${l.touches}` }));
    }
    const v = c.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
    c.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    v.setData(candles.map((x) => ({ time: x.t as UTCTimestamp, value: x.volume, color: x.close >= x.open ? "#3fb68b55" : "#e5534b55" })));
  }, [candles, levels, show, marks]);
  return <div ref={ref} className="chart" style={{ height: 420 }} />;
};

export const Oscillator = ({ candles, field, height = 120, bands }: { candles: Candle[]; field: "rsi" | "macd_hist"; height?: number; bands?: [number, number] }) => {
  const ref = useChart(height, (c) => {
    if (field === "macd_hist") {
      const s = c.addSeries(HistogramSeries, { priceLineVisible: false });
      s.setData(candles.filter((x) => x.macd_hist !== null).map((x) => ({ time: x.t as UTCTimestamp, value: x.macd_hist as number, color: (x.macd_hist as number) >= 0 ? "#3fb68b" : "#e5534b" })));
    } else {
      const s = c.addSeries(LineSeries, { color: "#58a6ff", lineWidth: 1, priceLineVisible: false });
      s.setData(candles.filter((x) => x.rsi !== null).map((x) => ({ time: x.t as UTCTimestamp, value: x.rsi as number })));
      bands?.forEach((b) => s.createPriceLine({ price: b, color: "#6e7681", lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false, title: "" }));
    }
  }, [candles, field]);
  return <div ref={ref} className="chart" style={{ height }} />;
};
