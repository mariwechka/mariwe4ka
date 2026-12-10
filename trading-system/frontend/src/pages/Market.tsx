import { useEffect, useState } from "react";
import { api, fmt, pct } from "../api";
import { CandleChart, Oscillator, type Candle, type Level } from "../components/charts";
import { Badge, Card, Empty, ErrorLine } from "../components/ui";
import { usePoll } from "../hooks";

type Signal = { strategy: string; direction: string; strength: number; reasons: string[]; entry: number | null; stop_loss: number | null; take_profit: number | null; invalidation: number | null; risk_score: number; horizon_bars: number };
type SymbolAnalysis = {
  price: number | null; spread_bps: number | null; imbalance: number | null; funding_rate: number | null; open_interest: number | null;
  regime: string; patterns: Record<string, unknown>; quality_issues: string[];
  forecast: { p_up: number; p_down: number; p_flat: number; horizon: number; uncertainty: number } | null;
  decision: { action: string; confidence: number; reasons: string[]; entry: number | null; stop_loss: number | null; take_profit: number | null; details: Record<string, unknown> };
  risk: { approved: boolean; reasons: string[] } | null; signals: Signal[]; bar: string;
};
type CandleResp = { candles: Candle[]; levels: { support: Level[]; resistance: Level[] }; volume_profile: { poc: number | null; vah: number | null; val: number | null }; patterns: Record<string, unknown>; note?: string };

const dirTone = (d: string) => (d === "long" || d === "LONG" ? "ok" : d === "short" || d === "SHORT" ? "bad" : "muted");

export const Market = () => {
  const { data: an } = usePoll<{ symbols: Record<string, SymbolAnalysis>; decision_timeframe: string }>("/market/analysis", 10000);
  const { data: settings } = usePoll<{ market: { symbols: string[]; timeframes: string[] } }>("/settings", 60000);
  const symbols = settings?.market.symbols ?? [];
  const [symbol, setSymbol] = useState<string>("");
  const [tf, setTf] = useState("15m");
  const [chart, setChart] = useState<CandleResp | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [show, setShow] = useState<Record<string, boolean>>({ ema21: true, ema50: true, bb_up: false, bb_lo: false, vwap: false, levels: true });
  const sym = symbol || symbols[0] || "";

  useEffect(() => {
    if (!sym) return;
    let live = true;
    const load = () => api.get<CandleResp>(`/market/candles?symbol=${encodeURIComponent(sym)}&tf=${tf}&limit=300`)
      .then((r) => live && (setChart(r), setErr(null))).catch((e: Error) => live && setErr(e.message));
    void load();
    const id = window.setInterval(load, 30000);
    return () => { live = false; window.clearInterval(id); };
  }, [sym, tf]);

  const a = an?.symbols[sym];
  const levels = chart ? [...chart.levels.support, ...chart.levels.resistance] : [];
  return (
    <>
      <div className="row wrap toolbar">
        <select value={sym} onChange={(e) => setSymbol(e.target.value)} aria-label="Symbol">{symbols.map((s) => <option key={s}>{s}</option>)}</select>
        <select value={tf} onChange={(e) => setTf(e.target.value)} aria-label="Timeframe">{(settings?.market.timeframes ?? ["15m"]).map((t) => <option key={t}>{t}</option>)}</select>
        {Object.keys(show).map((k) => (
          <label key={k} className="check"><input type="checkbox" checked={show[k]} onChange={(e) => setShow({ ...show, [k]: e.target.checked })} />{k}</label>
        ))}
      </div>
      <ErrorLine error={err} />
      <Card title={`${sym} · ${tf}`}>
        {chart?.candles.length ? (
          <>
            <CandleChart candles={chart.candles} levels={levels} show={show} />
            <div className="grid-2 tight">
              <div><div className="muted small">RSI(14)</div><Oscillator candles={chart.candles} field="rsi" bands={[30, 70]} /></div>
              <div><div className="muted small">MACD histogram</div><Oscillator candles={chart.candles} field="macd_hist" /></div>
            </div>
          </>
        ) : <Empty>{chart?.note ?? "Loading candles…"}</Empty>}
      </Card>

      <div className="grid-2">
        <Card title="Decision" actions={a && <span className="muted small">bar {a.bar}</span>}>
          {!a ? <Empty>The worker has not analysed this symbol yet.</Empty> : (
            <>
              <div className="row"><Badge tone={dirTone(a.decision.action)}>{a.decision.action}</Badge><span className="muted">confidence {fmt(a.decision.confidence)} · regime {a.regime}</span></div>
              <ul className="reasons">{a.decision.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
              {a.decision.entry && <p className="small">entry {fmt(a.decision.entry)} · stop {fmt(a.decision.stop_loss)} · target {fmt(a.decision.take_profit)}</p>}
              {a.risk && <p className={a.risk.approved ? "small pos" : "small warn"}>Risk engine: {a.risk.approved ? "approved" : "rejected"} — {a.risk.reasons.join("; ")}</p>}
              {a.quality_issues.length > 0 && <p className="small warn">Data issues: {a.quality_issues.join("; ")}</p>}
            </>
          )}
        </Card>

        <Card title="Probabilities (experimental model)">
          {a?.forecast ? (
            <>
              <div className="probs">
                <div className="prob up" style={{ flex: a.forecast.p_up }}>↑ {pct(a.forecast.p_up, 0)}</div>
                <div className="prob flat" style={{ flex: a.forecast.p_flat }}>· {pct(a.forecast.p_flat, 0)}</div>
                <div className="prob down" style={{ flex: a.forecast.p_down }}>↓ {pct(a.forecast.p_down, 0)}</div>
              </div>
              <p className="small muted">horizon {a.forecast.horizon} bars · uncertainty {fmt(a.forecast.uncertainty)} · can veto, never trades alone</p>
            </>
          ) : <Empty>No approved model. Probabilities appear only after a model passes the out-of-sample check and you approve it (Strategies page).</Empty>}
        </Card>

        <Card title="Market microstructure">
          {a ? (
            <table className="kv"><tbody>
              <tr><td>Price</td><td>{fmt(a.price)}</td></tr>
              <tr><td>Spread</td><td>{fmt(a.spread_bps)} bps</td></tr>
              <tr><td>Book imbalance</td><td>{fmt(a.imbalance)}</td></tr>
              <tr><td>Funding rate</td><td>{a.funding_rate === null ? "n/a (spot)" : pct(a.funding_rate, 4)}</td></tr>
              <tr><td>Open interest</td><td>{a.open_interest === null ? "n/a" : fmt(a.open_interest, 0)}</td></tr>
              {chart?.volume_profile.poc && <tr><td>Volume POC / VA</td><td>{fmt(chart.volume_profile.poc)} ({fmt(chart.volume_profile.val)}–{fmt(chart.volume_profile.vah)})</td></tr>}
              {Object.entries(a.patterns).map(([k, v]) => <tr key={k}><td>{k}</td><td>{String(v)}</td></tr>)}
            </tbody></table>
          ) : <Empty>—</Empty>}
        </Card>

        <Card title="Levels">
          {chart ? (
            <table className="kv"><tbody>
              {chart.levels.resistance.slice().reverse().map((l, i) => <tr key={`r${i}`}><td className="neg">resistance</td><td>{fmt(l.price)} ×{l.touches}</td></tr>)}
              {chart.levels.support.map((l, i) => <tr key={`s${i}`}><td className="pos">support</td><td>{fmt(l.price)} ×{l.touches}</td></tr>)}
            </tbody></table>
          ) : <Empty>—</Empty>}
        </Card>
      </div>

      <Card title="Strategy signals">
        {!a ? <Empty>—</Empty> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Strategy</th><th>Signal</th><th>Strength</th><th>Entry</th><th>Stop</th><th>Target</th><th>Cancel if</th><th>Risk</th><th>Horizon</th><th>Why</th></tr></thead>
            <tbody>{a.signals.map((s) => (
              <tr key={s.strategy}>
                <td>{s.strategy}</td><td><Badge tone={dirTone(s.direction)}>{s.direction}</Badge></td><td>{fmt(s.strength)}</td>
                <td>{fmt(s.entry)}</td><td>{fmt(s.stop_loss)}</td><td>{fmt(s.take_profit)}</td><td>{fmt(s.invalidation)}</td>
                <td>{fmt(s.risk_score)}</td><td>{s.horizon_bars}</td><td className="small">{s.reasons.join("; ")}</td>
              </tr>))}
            </tbody>
          </table></div>
        )}
      </Card>
    </>
  );
};
