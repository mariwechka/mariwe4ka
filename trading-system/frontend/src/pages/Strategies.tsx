import { useState } from "react";
import { api, fmt, pct, type Json } from "../api";
import { LineChart } from "../components/charts";
import { ActionButton, Badge, Card, Empty, ErrorLine } from "../components/ui";
import { usePoll } from "../hooks";

type Strat = { name: string; description: string; enabled: boolean; params: Record<string, number | boolean>; regime_fit: Record<string, number> };
type Metrics = Record<string, number | string[]> & { warnings: string[] };
type BtRow = { id: number; created_at: string; params: Json; status: string; error: string | null; metrics: Metrics | null; beats_baselines: Record<string, boolean> | null };
type Model = { id: number; created_at: string; symbol: string; timeframe: string; status: string; metrics: Json & { passes: boolean; verdict: string; test: Json } };

const M = ["total_return", "net_profit", "trades", "win_rate", "profit_factor", "sharpe", "sortino", "max_drawdown", "expectancy", "avg_win", "avg_loss", "max_consecutive_wins", "max_consecutive_losses", "fees_paid"];
const show = (k: string, v: unknown) => typeof v !== "number" ? String(v) : ["total_return", "win_rate", "max_drawdown"].includes(k) ? pct(v) : fmt(v);

const StrategyRow = ({ s, onSaved }: { s: Strat; onSaved: () => void }) => {
  const [params, setParams] = useState(s.params);
  return (
    <tr>
      <td><b>{s.name}</b><div className="small muted">{s.description}</div></td>
      <td className="small">{Object.entries(s.regime_fit).map(([r, v]) => `${r} ${v}`).join(" · ")}</td>
      <td>{Object.entries(params).map(([k, v]) => (
        <label key={k} className="param">{k}
          <input type="number" step="any" value={Number(v)} onChange={(e) => setParams({ ...params, [k]: Number(e.target.value) })} />
        </label>))}</td>
      <td><Badge tone={s.enabled ? "ok" : "muted"}>{s.enabled ? "on" : "off"}</Badge></td>
      <td className="nowrap">
        <ActionButton variant="ghost" onClick={async () => { await api.put(`/strategies/${s.name}`, { enabled: !s.enabled, params }); onSaved(); }}>{s.enabled ? "Disable" : "Enable"}</ActionButton>
        {Object.keys(params).length > 0 && <ActionButton variant="ghost" onClick={async () => { await api.put(`/strategies/${s.name}`, { enabled: s.enabled, params }); onSaved(); }}>Save</ActionButton>}
      </td>
    </tr>
  );
};

export const Strategies = () => {
  const st = usePoll<{ strategies: Strat[]; decision_config: Json }>("/strategies", 30000);
  const bts = usePoll<BtRow[]>("/backtests", 5000);
  const models = usePoll<Model[]>("/ml/models", 10000);
  const [form, setForm] = useState({ symbol: "BTC/USDT", timeframe: "15m", bars: 3000, fee: 0.001, slippage_bps: 3, allow_short: false, walk_forward: true, stress: true });
  const [detail, setDetail] = useState<Json | null>(null);
  const [mlForm, setMlForm] = useState({ symbol: "BTC/USDT", timeframe: "15m", horizon: 8, bars: 5000 });

  return (
    <>
      <Card title="Strategies" actions={<span className="small muted">Changes apply to the running worker within seconds and are audited.</span>}>
        <ErrorLine error={st.error} />
        {st.data && (
          <div className="table-wrap"><table>
            <thead><tr><th>Strategy</th><th>Regime fit (vote weight)</th><th>Parameters</th><th>State</th><th /></tr></thead>
            <tbody>{st.data.strategies.map((s) => <StrategyRow key={s.name + JSON.stringify(s.params) + s.enabled} s={s} onSaved={st.reload} />)}</tbody>
          </table></div>
        )}
        {st.data && <p className="small muted">Decision thresholds: {Object.entries(st.data.decision_config).map(([k, v]) => `${k}=${String(v)}`).join(" · ")}</p>}
      </Card>

      <Card title="Run a backtest" actions={<span className="small muted">Uses real historical candles from the exchange; costs, slippage, latency, partial fills included.</span>}>
        <div className="form-grid">
          <label>Symbol<input value={form.symbol} onChange={(e) => setForm({ ...form, symbol: e.target.value })} /></label>
          <label>Timeframe<select value={form.timeframe} onChange={(e) => setForm({ ...form, timeframe: e.target.value })}>{["5m", "15m", "30m", "1h", "4h"].map((t) => <option key={t}>{t}</option>)}</select></label>
          <label>Bars<input type="number" value={form.bars} onChange={(e) => setForm({ ...form, bars: Number(e.target.value) })} /></label>
          <label>Taker fee<input type="number" step="0.0001" value={form.fee} onChange={(e) => setForm({ ...form, fee: Number(e.target.value) })} /></label>
          <label>Slippage bps<input type="number" value={form.slippage_bps} onChange={(e) => setForm({ ...form, slippage_bps: Number(e.target.value) })} /></label>
          <label className="check"><input type="checkbox" checked={form.allow_short} onChange={(e) => setForm({ ...form, allow_short: e.target.checked })} />allow shorts (perp)</label>
          <label className="check"><input type="checkbox" checked={form.walk_forward} onChange={(e) => setForm({ ...form, walk_forward: e.target.checked })} />walk-forward</label>
          <label className="check"><input type="checkbox" checked={form.stress} onChange={(e) => setForm({ ...form, stress: e.target.checked })} />stress tests</label>
        </div>
        <ActionButton variant="primary" onClick={async () => { await api.post("/backtests", form); await bts.reload(); }}>Start backtest</ActionButton>
      </Card>

      <Card title="Backtest results & comparison">
        {!bts.data?.length ? <Empty>No backtests yet.</Empty> : (
          <div className="table-wrap"><table>
            <thead><tr><th>#</th><th>Market</th><th>Status</th>{["total_return", "trades", "win_rate", "profit_factor", "sharpe", "max_drawdown"].map((k) => <th key={k}>{k}</th>)}<th>Beats baselines</th><th>Warnings</th><th /></tr></thead>
            <tbody>{bts.data.map((b) => (
              <tr key={b.id}>
                <td>{b.id}</td><td className="nowrap">{String(b.params.symbol)} {String(b.params.timeframe)}</td>
                <td><Badge tone={b.status === "done" ? "ok" : b.status === "failed" ? "bad" : "info"}>{b.status}</Badge>{b.error && <div className="small error">{b.error}</div>}</td>
                {["total_return", "trades", "win_rate", "profit_factor", "sharpe", "max_drawdown"].map((k) => <td key={k} className={k === "total_return" && b.metrics ? ((b.metrics[k] as number) >= 0 ? "pos" : "neg") : ""}>{b.metrics ? show(k, b.metrics[k]) : "…"}</td>)}
                <td className="small">{b.beats_baselines ? Object.entries(b.beats_baselines).map(([k, v]) => `${v ? "✓" : "✗"} ${k}`).join(" ") : ""}</td>
                <td className="small warn">{b.metrics?.warnings.join("; ")}</td>
                <td>{b.status === "done" && <button className="btn ghost" onClick={async () => setDetail(await api.get<Json>(`/backtests/${b.id}`))}>Details</button>}</td>
              </tr>))}
            </tbody>
          </table></div>
        )}
      </Card>

      {detail && <BacktestDetail d={detail} onClose={() => setDetail(null)} />}

      <Card title="Experimental ML models" actions={<span className="small muted">A model is used only after it beats the naive baseline on unseen data AND you approve it.</span>}>
        <div className="form-grid">
          <label>Symbol<input value={mlForm.symbol} onChange={(e) => setMlForm({ ...mlForm, symbol: e.target.value })} /></label>
          <label>Timeframe<input value={mlForm.timeframe} onChange={(e) => setMlForm({ ...mlForm, timeframe: e.target.value })} /></label>
          <label>Horizon (bars)<input type="number" value={mlForm.horizon} onChange={(e) => setMlForm({ ...mlForm, horizon: Number(e.target.value) })} /></label>
          <label>History bars<input type="number" value={mlForm.bars} onChange={(e) => setMlForm({ ...mlForm, bars: Number(e.target.value) })} /></label>
        </div>
        <ActionButton onClick={async () => { await api.post("/ml/train", mlForm); }}>Train candidate</ActionButton>
        {!models.data?.length ? <Empty>No models trained.</Empty> : (
          <div className="table-wrap"><table>
            <thead><tr><th>#</th><th>Market</th><th>Status</th><th>Test log-loss / baseline</th><th>Test acc / baseline</th><th>ECE</th><th>Verdict</th><th /></tr></thead>
            <tbody>{models.data.map((m) => {
              const t = m.metrics.test as Record<string, number>;
              return (
                <tr key={m.id}>
                  <td>{m.id}</td><td>{m.symbol} {m.timeframe}</td><td><Badge tone={m.status === "approved" ? "ok" : m.status === "candidate" ? "info" : "muted"}>{m.status}</Badge></td>
                  <td>{fmt(t.logloss, 4)} / {fmt(t.baseline_logloss, 4)}</td><td>{pct(t.accuracy)} / {pct(t.baseline_accuracy)}</td><td>{fmt(t.ece, 3)}</td>
                  <td className={m.metrics.passes ? "small pos" : "small warn"}>{m.metrics.verdict}</td>
                  <td className="nowrap">
                    {m.status === "candidate" && m.metrics.passes && <ActionButton variant="primary" onClick={async () => {
                      const password = window.prompt("Confirm with your password to approve this model");
                      if (password) { await api.post(`/ml/models/${m.id}/approve`, { password }); await models.reload(); }
                    }}>Approve</ActionButton>}
                    {m.status !== "rejected" && m.status !== "retired" && <ActionButton variant="ghost" onClick={async () => { await api.post(`/ml/models/${m.id}/${m.status === "approved" ? "retire" : "reject"}`); await models.reload(); }}>{m.status === "approved" ? "Retire" : "Reject"}</ActionButton>}
                  </td>
                </tr>);
            })}</tbody>
          </table></div>
        )}
      </Card>
    </>
  );
};

const BacktestDetail = ({ d, onClose }: { d: Json; onClose: () => void }) => {
  const r = d.result as Json & { metrics: Metrics; baselines: Record<string, Metrics>; trades: Json[]; equity: { t: string; v: number }[]; walk_forward?: Json & { folds: Json[] }; stress?: Record<string, Metrics> };
  return (
    <Card title={`Backtest #${String(d.id)}`} actions={<button className="btn ghost" onClick={onClose}>Close</button>}>
      <LineChart points={r.equity} color={(r.metrics.total_return as number) >= 0 ? "#3fb68b" : "#e5534b"} />
      <div className="table-wrap"><table>
        <thead><tr><th>Metric</th><th>Strategy</th>{Object.keys(r.baselines).map((b) => <th key={b}>{b}</th>)}</tr></thead>
        <tbody>{M.map((k) => (
          <tr key={k}><td>{k}</td><td><b>{show(k, r.metrics[k])}</b></td>{Object.values(r.baselines).map((b, i) => <td key={i}>{show(k, b[k])}</td>)}</tr>))}
        </tbody>
      </table></div>
      {r.metrics.warnings.length > 0 && <ul className="reasons warn">{r.metrics.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
      {r.walk_forward && (
        <>
          <h3>Walk-forward (out-of-sample only)</h3>
          <p className="small">{String(r.walk_forward.oos_positive_folds)}/{String(r.walk_forward.n_folds)} folds positive · mean OOS return {pct(r.walk_forward.oos_mean_return as number)}</p>
          <div className="table-wrap"><table><thead><tr><th>Fold</th><th>OOS period</th><th>min_score</th><th>Return</th><th>Trades</th><th>Sharpe</th><th>Max DD</th></tr></thead>
            <tbody>{r.walk_forward.folds.map((f) => { const o = f.oos as Metrics; return (
              <tr key={String(f.fold)}><td>{String(f.fold)}</td><td className="small">{(f.out_of_sample as string[]).map((x) => x.slice(0, 10)).join(" → ")}</td><td>{String(f.chosen_min_score)}</td>
                <td>{show("total_return", o.total_return)}</td><td>{String(o.trades)}</td><td>{show("sharpe", o.sharpe)}</td><td>{show("max_drawdown", o.max_drawdown)}</td></tr>); })}</tbody></table></div>
        </>
      )}
      {r.stress && (
        <>
          <h3>Stress tests</h3>
          <div className="table-wrap"><table><thead><tr><th>Scenario</th><th>Return</th><th>Trades</th><th>Sharpe</th><th>Max DD</th></tr></thead>
            <tbody>{Object.entries(r.stress).map(([k, m]) => <tr key={k}><td>{k}</td><td>{show("total_return", m.total_return)}</td><td>{String(m.trades)}</td><td>{show("sharpe", m.sharpe)}</td><td>{show("max_drawdown", m.max_drawdown)}</td></tr>)}</tbody></table></div>
        </>
      )}
      <h3>Trades ({r.trades.length})</h3>
      <div className="table-wrap"><table><thead><tr><th>Entry</th><th>Exit</th><th>Side</th><th>Entry px</th><th>Exit px</th><th>P&L</th><th>Fees</th><th>Exit reason</th></tr></thead>
        <tbody>{r.trades.slice(-100).map((t, i) => (
          <tr key={i}><td className="nowrap small">{String(t.entry_time).slice(0, 16)}</td><td className="nowrap small">{String(t.exit_time).slice(0, 16)}</td><td>{String(t.direction)}</td>
            <td>{fmt(t.entry as number)}</td><td>{fmt(t.exit as number)}</td><td className={(t.pnl as number) >= 0 ? "pos" : "neg"}>{fmt(t.pnl as number)}</td><td>{fmt(t.fees as number)}</td><td>{String(t.reason)}</td></tr>))}</tbody></table></div>
    </Card>
  );
};
