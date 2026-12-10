import { useState } from "react";
import { api, fmt, pct, type Json } from "../api";
import { LineChart } from "../components/charts";
import { ActionButton, Badge, Card, Empty, ErrorLine, Stat, tone } from "../components/ui";
import { usePoll } from "../hooks";

type Acc = {
  id: number; kind: string; name: string; profile: string; run: number; experiment_id: number | null; status: string; started_at: string;
  start_balance: number; cash: number; position: Json; stats: Json; config: Json; config_hash: string; version: string; state: Json;
  risk: { breaker: boolean | null; breaker_reason: string | null };
};
type Reach = { p: number; ci95: [number, number]; hits: number; median_days: number | null; upper95_if_zero: number | null };
type ReachRow = {
  source: string; variant: string; profile: string; horizon: string; paths: number; frac: number; mean_trades: number; min_notional: number;
  final_p05: number; final_p50: number; final_p95: number; median_return: number; p_total_loss: number; p_cannot_trade: number;
  p_dd_limit: number; reach: Record<string, Reach>;
};
type Pred = { id: number; ts: number; source: string; symbol: string; direction: number; price: number; prob: Record<string, number>; traded: boolean; reason: string; realized: Record<string, number | null> };
type Quality = { source: string; traded: boolean; horizon: string; n: number; accuracy: number; brier: number; mean_net: number; net_ci: [number, number] };
type Overview = {
  run: number; profiles: Acc[]; forward: Acc[]; predictions: Pred[]; forecast_quality: Quality[];
  reachability: { rows?: ReachRow[]; note?: string; paths_per_scenario?: number; generated?: string };
  agent: { status: Json; live: Json; hypotheses: Record<string, Record<string, number>>; sources: Json[]; alt_study: Record<string, Json>; data_quality: Json };
};
type Detail = Acc & {
  trades: { id: number; symbol: string; direction: number; qty: number; entry_ts: number; entry_price: number; exit_ts: number | null; exit_price: number | null;
    fees: number; slippage_cost: number; pnl: number | null; reason_open: string; reason_close: string; detail: Json }[];
  events: { ts: number; kind: string; detail: Json }[];
  equity: { ts: number; equity: number }[];
};

const t = (ms: number) => new Date(ms).toISOString().replace("T", " ").slice(0, 16);
const n = (v: unknown) => (typeof v === "number" ? v : null);
const usd = (v: number | null | undefined, d = 2) => (v === null || v === undefined ? "—" : `$${fmt(v, d)}`);

const AccountDetail = ({ id, onClose }: { id: number; onClose: () => void }) => {
  const d = usePoll<Detail>(`/virtual/${id}`, 30000);
  if (!d.data) return <Card title={`Account #${id}`}><ErrorLine error={d.error} /></Card>;
  const a = d.data;
  const fees = a.trades.reduce((s, x) => s + x.fees, 0), slip = a.trades.reduce((s, x) => s + x.slippage_cost, 0);
  return (
    <Card title={`${a.name}`} actions={<ActionButton variant="ghost" onClick={async () => onClose()}>Close</ActionButton>}>
      <div className="stats">
        <Stat label="Start" value={usd(a.start_balance)} />
        <Stat label="Cash (realised)" value={usd(a.cash)} tone={tone(a.cash - a.start_balance)} />
        <Stat label="Fees paid (virtual)" value={usd(fees, 4)} sub={`slippage vs mid ${usd(slip, 4)} · ${String(a.config.fee_source ?? "OKX Lv1 public schedule, unconfirmed")}`} />
        <Stat label="Config hash" value={<span className="mono small">{a.config_hash.slice(0, 16)}</span>} sub={`code ${a.version} · started ${a.started_at.slice(0, 16)}`} />
      </div>
      <h4>Balance</h4>
      {a.equity.length > 1 ? <LineChart points={a.equity.map((p) => ({ t: new Date(p.ts).toISOString(), v: p.equity }))} height={180} /> : <Empty>Not enough equity points yet (one every 10 minutes).</Empty>}
      <h4>Virtual trades</h4>
      {a.trades.length === 0 ? <Empty>No virtual trades.</Empty> : (
        <div className="table-wrap"><table>
          <thead><tr><th>Opened</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>Fees</th><th>Slippage</th><th>Net P&L</th><th>Why opened / closed</th></tr></thead>
          <tbody>{a.trades.map((x) => (
            <tr key={x.id}><td>{t(x.entry_ts)}</td><td>{x.symbol}</td><td>{x.direction > 0 ? "long" : "short"}</td><td>{fmt(x.qty, 6)}</td>
              <td>{fmt(x.entry_price, 4)}</td><td>{x.exit_price ? fmt(x.exit_price, 4) : "open"}</td><td>{fmt(x.fees, 4)}</td><td>{fmt(x.slippage_cost, 4)}</td>
              <td className={tone(x.pnl)}>{x.pnl === null ? "—" : fmt(x.pnl, 4)}</td><td className="small">{x.reason_open}{x.reason_close ? ` → ${x.reason_close}` : ""}</td></tr>
          ))}</tbody>
        </table></div>
      )}
      <h4>Journal (signals, holds, rejections, fills)</h4>
      {a.events.length === 0 ? <Empty>No events.</Empty> : (
        <ul className="journal">{a.events.slice(0, 120).map((e, i) => (
          <li key={i}><span className="mono small">{t(e.ts)}</span> <Badge tone={e.kind === "open" || e.kind === "close" ? "info" : e.kind === "reject" || e.kind === "error" || e.kind === "breaker" ? "bad" : "muted"}>{e.kind}</Badge>{" "}
            <span className="small">{String(e.detail.reason ?? (e.detail.reasons as string[] | undefined)?.join("; ") ?? (e.kind === "signal" ? `target ${e.detail.target} (was ${e.detail.previous}) at ${e.detail.close}, state ${e.detail.market_state}` : JSON.stringify(e.detail).slice(0, 200)))}</span></li>
        ))}</ul>
      )}
    </Card>
  );
};

const Profile = ({ a, onOpen }: { a: Acc; onOpen: () => void }) => {
  const eq = n(a.stats.equity) ?? a.cash, target = Number(a.config.target ?? 100), start = a.start_balance;
  const prog = Math.max(0, Math.min(1, (eq - start) / (target - start)));
  return (
    <Card title={<>{a.profile.replace("_", " ")} <Badge tone={a.status === "running" ? "ok" : "muted"}>{a.status}</Badge></>} actions={<ActionButton variant="ghost" onClick={async () => onOpen()}>Details</ActionButton>}>
      <div className="stats">
        <Stat label="Start → target" value={`${usd(start)} → ${usd(target, 0)}`} />
        <Stat label="Current" value={usd(eq)} tone={tone(eq - start)} sub={`${pct(eq / start - 1)} · drawdown ${pct(n(a.stats.drawdown))}`} />
        <Stat label="Time left (7-day main)" value={`${fmt(n(a.stats.days_left_main), 2)} d`} sub={`elapsed ${fmt(n(a.stats.days_elapsed), 2)} d of 30`} />
      </div>
      <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(prog * 100)} aria-label="Progress to target"><div style={{ width: `${prog * 100}%` }} /></div>
      <p className="small muted">Risk per trade ≤ {pct(n((a.config.limits as Json)?.max_risk_per_trade))}, position ≤ {pct(n((a.config.limits as Json)?.max_position_pct))} of equity, drawdown stop {pct(n((a.config.limits as Json)?.max_drawdown))}, no leverage. {a.config.trades ? "Trades only validated + approved strategies." : "Never trades: records signals and forecasts only."}
        {a.risk.breaker && <><br /><Badge tone="bad">breaker</Badge> {a.risk.breaker_reason}</>}</p>
    </Card>
  );
};

const ReachTable = ({ rows }: { rows: ReachRow[] }) => {
  const [variant, setVariant] = useState("as_measured");
  const [horizon, setHorizon] = useState("7d");
  const sel = rows.filter((r) => r.variant === variant && r.horizon === horizon);
  const cell = (r: Reach | undefined) => r ? (r.hits ? `${pct(r.p, 2)} (${pct(r.ci95[0], 2)}–${pct(r.ci95[1], 2)})` : `0 hits; ≤ ${pct(r.upper95_if_zero, 2)}`) : "—";
  return (
    <>
      <div className="filters">
        <label>Scenario <select value={variant} onChange={(e) => setVariant(e.target.value)}>
          <option value="as_measured">as measured (costs ×1)</option><option value="costs_x0">no costs (gross)</option>
          <option value="costs_x2">costs ×2</option><option value="zero_edge">zero edge, same volatility</option></select></label>
        <label>Horizon <select value={horizon} onChange={(e) => setHorizon(e.target.value)}>{["24h", "3d", "7d", "14d", "30d"].map((h) => <option key={h}>{h}</option>)}</select></label>
      </div>
      <div className="table-wrap"><table>
        <thead><tr><th>Trade source</th><th>Profile</th><th>Pos. size</th><th>Trades</th><th>P($15)</th><th>P($25)</th><th>P($50)</th><th>P($75)</th><th>P($100)</th><th>P(&lt;$1)</th><th>P(can't trade)</th><th>P(DD stop)</th><th>Final p5 / median / p95</th></tr></thead>
        <tbody>{sel.map((r, i) => (
          <tr key={i}><td className="small">{r.source}</td><td>{r.profile}</td><td>{pct(r.frac, 1)}</td><td>{fmt(r.mean_trades, 1)}</td>
            {["15", "25", "50", "75", "100"].map((k) => <td key={k} className="small">{cell(r.reach[k])}</td>)}
            <td>{pct(r.p_total_loss, 2)}</td><td>{pct(r.p_cannot_trade, 2)}</td><td>{pct(r.p_dd_limit, 2)}</td>
            <td className="small">{usd(r.final_p05)} / {usd(r.final_p50)} / {usd(r.final_p95)}</td></tr>
        ))}</tbody>
      </table></div>
    </>
  );
};

export const Challenge = () => {
  const o = usePoll<Overview>("/challenge", 15000);
  const [open, setOpen] = useState<number | null>(null);
  const [pw, setPw] = useState("");
  if (!o.data) return <ErrorLine error={o.error} />;
  const d = o.data;
  const fq = d.forecast_quality ?? [];
  return (
    <div className="page">
      <p className="banner warn" role="note">Research paper accounts only: virtual money, live OKX order book, no real orders. Reaching $100 is not expected or guaranteed; with no validated strategy every profile holds.</p>
      {open !== null && <AccountDetail id={open} onClose={() => setOpen(null)} />}
      <h2>Small Capital Challenge — run {d.run}</h2>
      <div className="grid2">{d.profiles.map((a) => <Profile key={a.id} a={a} onOpen={() => setOpen(a.id)} />)}</div>

      <Card title="Probability of reaching the target (bootstrap, 10 000 paths per scenario)">
        {d.reachability.rows?.length ? <ReachTable rows={d.reachability.rows} /> : <Empty>Not computed yet.</Empty>}
        <p className="small muted">{d.reachability.note} Generated {d.reachability.generated?.slice(0, 16)}.</p>
      </Card>

      <Card title="Forward tests (frozen candidates, isolated research paper, never 'passed' automatically)">
        {d.forward.length === 0 ? <Empty>No forward tests yet.</Empty> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Candidate</th><th>Started</th><th>Status</th><th>Position</th><th>Closed trades</th><th>Return</th><th>PF</th><th>Mean trade 95% CI</th><th>Fees</th><th>Latency</th><th>Open issues</th><th /></tr></thead>
            <tbody>{d.forward.map((a) => {
              const c = (a.stats.checks ?? {}) as Json, b = (c.bootstrap ?? {}) as Json;
              return (
                <tr key={a.id}><td>{a.name}</td><td>{a.started_at.slice(0, 16)}</td><td><Badge tone={a.status === "running" ? "ok" : "bad"}>{a.status}</Badge></td>
                  <td>{a.position && (a.position as Json).dir ? `${(a.position as Json).dir === 1 ? "long" : "short"} @ ${fmt(n((a.position as Json).entry), 4)}` : "flat"}</td>
                  <td>{String(a.stats.trades ?? 0)} / 100</td><td className={tone(n(c.total_return))}>{pct(n(c.total_return))}</td><td>{fmt(n(c.profit_factor))}</td>
                  <td className="small">{b.lo !== undefined ? `${pct(n(b.lo), 2)} … ${pct(n(b.hi), 2)}` : "—"}</td><td>{usd(n(a.stats.fees_paid), 2)}</td>
                  <td>{a.stats.avg_latency_ms ? `${fmt(n(a.stats.avg_latency_ms), 0)} ms` : "—"}</td>
                  <td className="small">{((a.stats.reasons as string[] | undefined) ?? ["not evaluated yet"]).join("; ")}</td>
                  <td><ActionButton variant="ghost" onClick={async () => setOpen(a.id)}>Details</ActionButton></td></tr>
              );
            })}</tbody>
          </table></div>
        )}
      </Card>

      <Card title="Current forecasts (latest signals, traded or not)">
        {d.predictions.length === 0 ? <Empty>No signals yet: candidates fire a few times per week.</Empty> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Time</th><th>Source</th><th>Direction</th><th>Price</th><th>P(right, 1h)</th><th>P(right, 24h)</th><th>Traded</th><th>Reason</th><th>Realised 1h / 24h</th></tr></thead>
            <tbody>{d.predictions.map((p) => (
              <tr key={p.id}><td>{t(p.ts)}</td><td className="small">{p.source}</td><td>{p.direction > 0 ? "up" : "down"}</td><td>{fmt(p.price, 4)}</td>
                <td>{pct(p.prob["1h"], 1)}</td><td>{pct(p.prob["24h"], 1)}</td><td>{p.traded ? "yes" : "no"}</td><td className="small">{p.reason}</td>
                <td>{pct(p.realized["1h"] ?? null)} / {pct(p.realized["24h"] ?? null)}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>

      <Card title="Forecast quality (accuracy is not profitability)">
        {fq.length === 0 ? <Empty>No resolved forecasts yet.</Empty> : (
          <div className="table-wrap"><table>
            <thead><tr><th>Source</th><th>Traded</th><th>Horizon</th><th>n</th><th>Direction accuracy</th><th>Brier (0.25 = coin flip)</th><th>Mean net after costs</th><th>95% CI</th></tr></thead>
            <tbody>{fq.map((q, i) => (
              <tr key={i}><td className="small">{q.source}</td><td>{q.traded ? "yes" : "no"}</td><td>{q.horizon}</td><td>{q.n}</td><td>{pct(q.accuracy, 1)}</td>
                <td>{fmt(q.brier, 3)}</td><td className={tone(q.mean_net)}>{pct(q.mean_net, 3)}</td><td className="small">{pct(q.net_ci[0], 3)} … {pct(q.net_ci[1], 3)}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>

      <Card title="Autonomous researcher">
        <div className="stats">
          <Stat label="State" value={String(d.agent.status.state ?? "—")} sub={`heartbeat ${String(d.agent.status.heartbeat ?? "—").slice(0, 19)}`} />
          <Stat label="Live loop" value={d.agent.live.heartbeat ? "running" : "—"} sub={`heartbeat ${String(d.agent.live.heartbeat ?? "—").slice(0, 19)}`} />
          <Stat label="Hypotheses" value={Object.values(d.agent.hypotheses).reduce((s, x) => s + Object.values(x).reduce((a, b) => a + b, 0), 0)}
            sub={`queued ${Object.values(d.agent.hypotheses).reduce((s, x) => s + (x.queued ?? 0), 0)} · done ${Object.values(d.agent.hypotheses).reduce((s, x) => s + (x.done ?? 0), 0)}`} />
          <Stat label="Data problems" value={Object.keys((d.agent.data_quality.problems ?? {}) as Json).length} sub={`series checked ${String(d.agent.data_quality.checked ?? "—")}`} />
        </div>
        <h4>Data sources</h4>
        <div className="table-wrap"><table>
          <thead><tr><th>Source</th><th>Available</th><th>Request</th><th>Freshness</th><th>On disk since</th><th>Cost</th><th>Leakage rule</th></tr></thead>
          <tbody>{d.agent.sources.map((s, i) => (
            <tr key={i}><td>{String(s.source)}</td><td>{s.available ? "yes" : "no"}</td><td>{s.request_ms ? `${String(s.request_ms)} ms` : "—"}</td>
              <td>{s.freshness_s !== undefined ? `${String(s.freshness_s)} s` : "—"}</td><td className="small">{String(s.history_from ?? "—").slice(0, 10)}</td>
              <td className="small">{String(s.cost)}</td><td className="small">{String(s.leakage_rule)}</td></tr>
          ))}</tbody>
        </table></div>
        <h4>Alternative-data hypotheses</h4>
        <ul className="reasons">{Object.entries(d.agent.alt_study).map(([k, v]) => <li key={k}><b>{k}</b>: {String(v.verdict)}{v.test_trades !== undefined ? ` (${String(v.test_trades)} test trades, mean net ${pct(n(v.mean_net), 3)})` : ""}</li>)}</ul>
      </Card>

      <Card title="New attempt">
        <p className="small">Stops the current run and starts all profiles again at $10 (no top-ups of a running attempt). Requires your password.</p>
        <label>Password <input type="password" value={pw} onChange={(e) => setPw(e.target.value)} autoComplete="current-password" /></label>{" "}
        <ActionButton variant="danger" confirm="Stop the current challenge run and start a new $10 run?" onClick={async () => { await api.post("/challenge/start", { password: pw }); setPw(""); await o.reload(); }}>Start new run</ActionButton>
      </Card>
    </div>
  );
};
