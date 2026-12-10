import { useState } from "react";
import { api, fmt, pct, type Json } from "../api";
import { ActionButton, Badge, Card, Empty, ErrorLine, Stat } from "../components/ui";
import { usePoll } from "../hooks";

type M = { total_return: number; profit_factor: number | null; sharpe: number; max_drawdown: number; trades: number; win_rate: number } | null;
type Exp = {
  id: number; created_at: string; strategy: string; symbol: string; timeframe: string; status: string; stage: string; n_trials: number;
  params: Json; dev: M; validation: M; holdout: M; oos: M; reasons: string[]; approval: string; regimes: string[]; duration_s: number;
};
type Trial = { number: number; score: number; params: Json; dev_return: number | null; dev_trades: number | null };
type Detail = Exp & { result: Json; trials: Trial[] };
type StratAgg = { experiments: number; passed: number; reached_holdout: number; best_val_return: number | null };
type Summary = {
  summary: { experiments: number; trials: number; by_status: Record<string, number>; by_strategy: Record<string, StratAgg> };
  status: Json; criteria: Record<string, number>;
  ml_study: { markets: (Json & { symbol: string; tf: string; models?: Record<string, Json & { passes: boolean; logloss: number; trading_test: Json }> })[]; any_model_passes: boolean } | null;
  orderbook_study: { symbols: Record<string, Json> } | null;
};

const ret = (m: M) => (m ? pct(m.total_return) : "—");
const statusTone = (s: string) => (s === "passed" ? "ok" : s === "rejected" ? "bad" : "warn");

const Trials = ({ trials }: { trials: Trial[] }) => {
  const ok = trials.filter((t) => t.score > -10);
  if (!ok.length) return <Empty>No trial reached the minimum trade count.</Empty>;
  const lo = Math.min(...ok.map((t) => t.score)), hi = Math.max(...ok.map((t) => t.score));
  const W = 600, H = 140, n = Math.max(1, trials.length - 1);
  let best = -Infinity;
  const path = trials.map((t, i) => { best = Math.max(best, t.score); return `${i ? "L" : "M"}${(i / n) * W},${H - ((Math.max(best, lo) - lo) / (hi - lo || 1)) * H}`; }).join(" ");
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="trials" role="img" aria-label="Optimisation history: development score per trial and best so far">
      {ok.map((t) => <circle key={t.number} cx={(t.number / n) * W} cy={H - ((t.score - lo) / (hi - lo || 1)) * H} r={2.5} />)}
      <path d={path} />
    </svg>
  );
};

const ExperimentDetail = ({ id, onClose, onChange }: { id: number; onClose: () => void; onChange: () => void }) => {
  const d = usePoll<Detail>(`/research/experiments/${id}`, 60000);
  const [pw, setPw] = useState("");
  if (!d.data) return <Card title={`Experiment #${id}`}><ErrorLine error={d.error} /></Card>;
  const e = d.data;
  const checks = (e.result.checks ?? {}) as Record<string, Json>;
  return (
    <Card title={`Experiment #${e.id}: ${e.strategy} ${e.symbol} ${e.timeframe}`} actions={<ActionButton variant="ghost" onClick={async () => onClose()}>Close</ActionButton>}>
      <div className="stats">
        <Stat label="Development (optimised)" value={ret(e.dev)} sub={`${e.dev?.trades ?? 0} trades · PF ${fmt(e.dev?.profit_factor)}`} />
        <Stat label="Validation (unseen)" value={ret(e.validation)} tone={(e.validation?.total_return ?? 0) > 0 ? "pos" : "neg"} sub={`${e.validation?.trades ?? 0} trades · PF ${fmt(e.validation?.profit_factor)}`} />
        <Stat label="Holdout (unseen)" value={ret(e.holdout)} tone={e.holdout ? ((e.holdout.total_return > 0) ? "pos" : "neg") : undefined} sub={e.holdout ? `${e.holdout.trades} trades · PF ${fmt(e.holdout.profit_factor)}` : "not evaluated: failed validation"} />
        <Stat label="Status" value={<Badge tone={statusTone(e.status)}>{e.status}</Badge>} sub={`approval: ${e.approval}`} />
      </div>
      <h4>Optimisation history ({e.trials.length} trials, development data only)</h4>
      <Trials trials={e.trials} />
      <p className="small muted">Dots: score of each trial. Line: best score so far. Only the best configuration is ever evaluated on unseen data.</p>
      <h4>Parameters</h4>
      <p className="small mono">{Object.entries(e.params).map(([k, v]) => `${k}=${typeof v === "number" ? fmt(v, 3) : String(v)}`).join(" · ")}</p>
      {e.reasons.length > 0 && <><h4>Rejection reasons</h4><ul className="reasons">{e.reasons.map((r) => <li key={r}>{r}</li>)}</ul></>}
      {Object.keys(checks).length > 0 && (
        <>
          <h4>Independent checks</h4>
          <div className="table-wrap"><table>
            <tbody>
              {"bootstrap" in checks && <tr><td>Bootstrap 95% CI, mean trade</td><td>{pct(checks.bootstrap.lo as number, 3)} … {pct(checks.bootstrap.hi as number, 3)} (p={fmt(checks.bootstrap.p as number, 3)})</td></tr>}
              {"deflated_sharpe" in checks && <tr><td>Deflated Sharpe (after {String(checks.deflated_sharpe.n_trials)} trials)</td><td>{fmt(checks.deflated_sharpe.dsr as number)} · PSR {fmt(checks.deflated_sharpe.psr as number)}</td></tr>}
              {"cost_stress" in checks && <tr><td>Fees ×{String(checks.cost_stress.fee_mult)}, slippage ×{String(checks.cost_stress.slip_mult)}</td><td>{pct(checks.cost_stress.total_return as number)}</td></tr>}
              {"sensitivity" in checks && <tr><td>±20% parameter variants profitable</td><td>{pct(checks.sensitivity.positive_share as number, 0)}</td></tr>}
              {"walk_forward" in checks && <tr><td>Walk-forward folds positive / compounded</td><td>{pct(checks.walk_forward.positive_share as number, 0)} / {pct(checks.walk_forward.compounded_return as number)}</td></tr>}
              {"monte_carlo" in checks && <tr><td>Monte Carlo drawdown median / 95th pct, P(loss)</td><td>{pct(checks.monte_carlo.dd_median as number)} / {pct(checks.monte_carlo.dd_p95 as number)}, {pct(checks.monte_carlo.p_loss as number)}</td></tr>}
              {"crash_days" in checks && <tr><td>Stress: {String(checks.crash_days.days)} worst days of the asset (asset / strategy mean)</td><td>{pct(checks.crash_days.underlying_mean as number)} / {pct(checks.crash_days.strategy_mean as number)}</td></tr>}
              {"fee_curve" in checks && <tr><td>OOS return at fee multiples ×0.5 / ×1 / ×1.5 / ×2 / ×3</td><td>{(checks.fee_curve as unknown as { oos_return: number }[]).map((f) => pct(f.oos_return, 1)).join(" / ")}</td></tr>}
              {"regimes" in checks && <tr><td>Market states with an edge</td><td>{((checks.regimes.allowed as string[]) ?? []).join(", ") || "none"}</td></tr>}
              {"baseline" in checks && <tr><td>Buy & hold over the same OOS period</td><td>{pct(checks.baseline.buy_and_hold_oos as number)}</td></tr>}
            </tbody>
          </table></div>
        </>
      )}
      {e.status === "passed" && e.approval !== "approved" && (
        <div className="row">
          <label>Password<input type="password" value={pw} onChange={(ev) => setPw(ev.target.value)} /></label>
          <ActionButton variant="primary" confirm="Allow this strategy to generate trades in the regimes where it was validated?"
            onClick={async () => { await api.post(`/research/experiments/${e.id}/approve`, { password: pw }); setPw(""); d.reload(); onChange(); }}>Approve for trading</ActionButton>
        </div>
      )}
      {e.approval === "approved" && <ActionButton variant="danger" onClick={async () => { await api.post(`/research/experiments/${e.id}/retire`); d.reload(); onChange(); }}>Retire</ActionButton>}
    </Card>
  );
};

export const Research = () => {
  const s = usePoll<Summary>("/research/summary", 15000);
  const [filter, setFilter] = useState<{ status: string; strategy: string; stage: string }>({ status: "", strategy: "", stage: "" });
  const q = new URLSearchParams(Object.entries(filter).filter(([, v]) => v)).toString();
  const exps = usePoll<Exp[]>(`/research/experiments?limit=300&${q}`, 30000);
  const [open, setOpen] = useState<number | null>(null);
  const sum = s.data?.summary;
  const st = s.data?.status ?? {};
  const age = st.heartbeat ? (Date.now() - new Date(String(st.heartbeat)).getTime()) / 60000 : null;

  return (
    <>
      <Card title="Strategy Research Lab" actions={<span className="small muted">All numbers are computed from real OKX history; costs included. Nothing here trades until you approve it.</span>}>
        <ErrorLine error={s.error} />
        <div className="stats">
          <Stat label="Experiments" value={sum?.experiments ?? "—"} sub={`${sum?.trials ?? 0} optimisation trials`} />
          <Stat label="Passed every check" value={sum?.by_status.passed ?? 0} tone={(sum?.by_status.passed ?? 0) > 0 ? "pos" : undefined} sub={`${sum?.by_status.rejected ?? 0} rejected`} />
          <Stat label="Research process" value={<Badge tone={st.state === "error" ? "bad" : age !== null && age < 90 ? "ok" : "warn"}>{String(st.state ?? "not running")}</Badge>}
            sub={age !== null ? `heartbeat ${age.toFixed(0)} min ago · ${String(st.current ?? "")}` : "no heartbeat: is the research service running?"} />
          <Stat label="ML models usable" value={s.data?.ml_study ? (s.data.ml_study.any_model_passes ? "yes" : "none") : "—"} tone={s.data?.ml_study?.any_model_passes ? "pos" : undefined} sub="must beat baselines after costs" />
        </div>
        {st.batch_total ? <p className="small muted">Current batch: {String(st.batch_done)} / {String(st.batch_total)} experiments</p> : null}
      </Card>

      <Card title="Strategies under research">
        {sum && Object.keys(sum.by_strategy).length ? (
          <div className="table-wrap"><table>
            <thead><tr><th>Strategy</th><th>Experiments</th><th>Reached holdout</th><th>Passed</th><th>Best validation return</th></tr></thead>
            <tbody>{Object.entries(sum.by_strategy).sort().map(([k, v]) => (
              <tr key={k} className="clickable" onClick={() => setFilter({ ...filter, strategy: filter.strategy === k ? "" : k })}>
                <td><b>{k}</b></td><td>{v.experiments}</td><td>{v.reached_holdout}</td>
                <td>{v.passed ? <Badge tone="ok">{v.passed}</Badge> : 0}</td><td>{v.best_val_return === null ? "—" : pct(v.best_val_return)}</td>
              </tr>))}</tbody>
          </table></div>
        ) : <Empty>No experiments yet.</Empty>}
      </Card>

      {open !== null && <ExperimentDetail id={open} onClose={() => setOpen(null)} onChange={() => { s.reload(); exps.reload(); }} />}

      <Card title="Experiments" actions={
        <div className="row">
          <select aria-label="status" value={filter.status} onChange={(e) => setFilter({ ...filter, status: e.target.value })}><option value="">any status</option><option>passed</option><option>rejected</option><option>error</option></select>
          <select aria-label="stage" value={filter.stage} onChange={(e) => setFilter({ ...filter, stage: e.target.value })}><option value="">any stage</option><option value="independent">reached holdout</option><option value="validation">stopped at validation</option></select>
          {filter.strategy && <Badge tone="info">{filter.strategy}</Badge>}
        </div>}>
        <ErrorLine error={exps.error} />
        {exps.data?.length ? (
          <div className="table-wrap"><table>
            <thead><tr><th>#</th><th>Strategy</th><th>Market</th><th>Dev</th><th>Validation</th><th>Holdout</th><th>OOS PF</th><th>OOS Sharpe</th><th>OOS MaxDD</th><th>OOS trades</th><th>Status</th><th>Main reason</th></tr></thead>
            <tbody>{exps.data.map((e) => (
              <tr key={e.id} className="clickable" onClick={() => setOpen(e.id)}>
                <td>{e.id}</td><td>{e.strategy}</td><td className="nowrap">{e.symbol} {e.timeframe}</td>
                <td>{ret(e.dev)}</td><td>{ret(e.validation)}</td><td>{ret(e.holdout)}</td>
                <td>{fmt(e.oos?.profit_factor)}</td><td>{fmt(e.oos?.sharpe)}</td><td>{e.oos ? pct(e.oos.max_drawdown) : "—"}</td><td>{e.oos?.trades ?? e.validation?.trades ?? "—"}</td>
                <td><Badge tone={statusTone(e.status)}>{e.status}</Badge>{e.approval === "approved" && <Badge tone="info">approved</Badge>}</td>
                <td className="small">{e.reasons[0] ?? ""}</td>
              </tr>))}</tbody>
          </table></div>
        ) : <Empty>No experiments match.</Empty>}
      </Card>

      <Card title="Machine-learning study (test period, after costs)">
        {s.data?.ml_study?.markets?.length ? (
          <div className="table-wrap"><table>
            <thead><tr><th>Market</th><th>Model</th><th>Log-loss</th><th>Baseline</th><th>ECE</th><th>Trades</th><th>Mean net trade</th><th>Passes</th></tr></thead>
            <tbody>{s.data.ml_study.markets.flatMap((m) => Object.entries(m.models ?? {}).map(([name, v]) => (
              <tr key={`${m.symbol}${m.tf}${name}`}>
                <td className="nowrap">{m.symbol} {m.tf}</td><td>{name}</td><td>{fmt(v.logloss as number, 4)}</td><td>{fmt((m.baseline as Json)?.logloss as number, 4)}</td>
                <td>{fmt(v.ece as number, 3)}</td><td>{String(v.trading_test?.trades ?? "—")}</td><td>{pct(v.trading_test?.mean_net as number, 3)}</td>
                <td><Badge tone={v.passes ? "ok" : "bad"}>{v.passes ? "yes" : "no"}</Badge></td>
              </tr>)))}</tbody>
          </table></div>
        ) : <Empty>The ML study has not run yet.</Empty>}
      </Card>

      <Card title="Order-book study">
        {s.data?.orderbook_study && Object.keys(s.data.orderbook_study.symbols).length ? (
          <ul>{Object.entries(s.data.orderbook_study.symbols).map(([k, v]) => <li key={k}>{k}: {String(v.samples)} snapshots, median spread {fmt(v.spread_bps_median as number)} bps — {String(v.verdict)}</li>)}</ul>
        ) : <Empty>No order-book snapshots analysed yet (OKX has no historical order books; the worker collects them).</Empty>}
      </Card>

      <Card title="Acceptance criteria (fixed before the experiments)">
        <p className="small mono">{s.data ? Object.entries(s.data.criteria).map(([k, v]) => `${k}=${v}`).join(" · ") : ""}</p>
      </Card>
    </>
  );
};
