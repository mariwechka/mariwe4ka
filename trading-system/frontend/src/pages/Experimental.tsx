import { useState } from "react";
import { api, fmt, pct, signed } from "../api";
import { ActionButton, Badge, Card, Empty, ErrorLine, Stat, tone } from "../components/ui";
import { usePoll } from "../hooks";
import { AccountDetail } from "./Challenge";

type Instrument = {
  symbol: string; turnover: number; spread_bps: number; range_24h: number; minimum_notional: number; lot: number; taker_fee: number;
  capital_check?: { minimum_qty: number; fee_open: number; fee_close_estimate: number; breakeven_move: number;
    position_cap: number; risk_position_cap: number; headroom: number; fits_estimate: boolean };
};
type Account = {
  id: number; run: number; name: string; status: string; cash: number;
  config: { strategy: string; symbol: string | null; market: string; tf: string };
  position: { symbol?: string; dir?: number; qty?: number; entry?: number; stop?: number; tp?: number };
  stats: {
    equity?: number; net?: number; fees?: number; slippage?: number; funding?: number; drawdown?: number; days_left_main?: number;
    trade_count?: number; profit_factor?: number | null; progress?: number;
    incident_comparison?: { clean_closed: number; clean_net: number };
    signal?: { symbol: string; category: string; reason: string };
    forecast?: { symbol: string; target: string; regime: string; timeframe: string };
    forecast_quality?: { resolved: number; correct: number };
    hypotheses?: { trade_id: number; cause: string; regime: string; strategy: string }[];
  };
};
type Overview = {
  mode: string; run: number; target: number; accounts: Account[]; unavailable: Record<string, string>;
  status: { heartbeat_ms?: number; quote_ms?: number; feed?: string; universe?: Instrument[];
    started_ms?: number; discovery?: { seen: number; eligible: number; excluded: Record<string, number> };
    clock?: { state: string; offset_ms?: number; uncertainty_ms?: number } | null;
    protection?: Record<string, string>; daily_reports?: string;
    disk?: { free_bytes: number; warning: boolean } };
};

type Activity = {
  run: number; instruments: number; assessed: number; signals: number; accepted: number; executed: number; rejected: number;
  reasons: [string, number][];
  by_account: Record<string, [string, number][]>;
  last_trade: { symbol: string; entry_ts: number; exit_ts: number | null; pnl: number | null; technical_incidents?: string[] } | null;
  recent_signals: { account: string; symbol: string; observed_ms: number; direction: number; horizon_ms: number;
    probability: number | null; sample: number; expected_move_pct: number | null; planned_move_pct: number | null;
    cost_pct: number | null; expected_net_pct: number | null; outcome: number | null; reason: string;
    entry: string; exit: string; stop_distance_pct: number | null; disposition: string;
    intelligence?: {
      initial_reason?: string;
      forecasts: Record<string, { sample: number; probabilities: {up: number; down: number; flat: number} | null;
        expected_move: number | null; expected_net: number | null; uncertainty: number | null }>;
      results: Record<string, { entry: number; exit: number; mfe: number; mae: number; net: number | null; class: string }>;
    } }[];
  daily: { day: number; milestone: boolean; worker_uptime_ms?: number | null; accounts: DailyAccount[] }[];
  research?: {
    checked_ms: number; next_report_ms: number | null; last_report_day: number;
    hourly: { missing_cost_on_directional: number; dominant_regime_changed?: boolean };
    study: {
      version: string; state: string; policy: { hypothesis: string; min_train: number };
      training_samples?: number; holdout_issued?: number; next_eligible_ms?: number;
      result?: { reason: string; training_samples: number; holdout_samples: number;
        models?: Record<string, { brier: number; modeled_net_return: number; max_drawdown: number }> };
    } | null;
  } | null;
  intelligence?: { window_hours: number;
    accounts: Record<string, { evaluations: number; raw_triggers: number; raw_directional_targets: number; transitions: number; passed: Record<string, number> }>;
    quality: Record<string, { resolved: number; scored: number; brier: number | null; shadow: number; mean_shadow_net: number | null }> };
};

type DailyAccount = {
  name: string; net: number; closed: number; closed_fees: number; equity: number | null; start_balance?: number;
  clean_closed?: number; clean_net?: number; win_rate?: number | null; profit_factor?: number | null;
  max_drawdown_sampled?: number | null; progress?: number | null; target?: number;
  costs?: { fees: number; funding: number; slippage: number };
  forecast_quality?: Record<string, { resolved: number; scored: number; brier: number | null }>;
  technical_incidents?: Record<string, number>;
};

function TradingActivity({ run, accounts, status }: { run: number; accounts: Account[]; status: Overview["status"] }) {
  const request = usePoll<Activity>(run ? `/experimental/${run}/activity` : null, 15000);
  const a = request.data?.run === run ? request.data : null;
  const time = (ms?: number | null) => ms ? new Date(ms).toLocaleString() : "—";
  const value = (v: number | null) => v === null ? "—" : pct(v);
  const positions = accounts.filter((account) => account.position.symbol);
  const classified = accounts.filter((account) => account.stats.incident_comparison);
  const research = a?.research;
  const study = research?.study;
  return <Card title="Trading Activity">
    <ErrorLine error={request.error} />
    <div className="stats">
      <Stat label="Instruments assessed · 1h" value={a?.instruments ?? "—"} sub={a ? `${a.assessed} account and candle evaluations` : undefined} />
      <Stat label="Spot market coverage" value={status.discovery ? `${status.discovery.eligible} / ${status.discovery.seen}` : "—"}
        sub="Eligible / live USDT listings" />
      <Stat label="Signals · 1h" value={a?.signals ?? "—"} sub={a ? `${a.accepted} risk-approved · ${a.executed} filled · ${a.rejected} declined` : undefined} />
      <Stat label="Last completed cycle" value={time(status.heartbeat_ms)} sub={status.feed} />
      <Stat label="OKX clock" value={status.clock?.state ?? "—"}
        sub={status.clock?.state === "synchronized" ? `${status.clock.offset_ms} ± ${status.clock.uncertainty_ms} ms` :
          status.clock ? "Quotes blocked until time is verified" : undefined} />
      <Stat label="Worker uptime" value={status.started_ms ? `${fmt(Math.max(0, Date.now() - status.started_ms) / 3600000, 1)} h` : "—"} />
      <Stat label="Last virtual trade" value={a?.last_trade?.symbol ?? "—"} sub={time(a?.last_trade?.exit_ts ?? a?.last_trade?.entry_ts)} />
      <Stat label="Position protection" value={status.protection ? Object.keys(status.protection).length ? "Degraded" : "Monitoring" : "—"}
        sub={Object.values(status.protection ?? {}).join(", ")} />
      <Stat label="Daily reporting" value={status.daily_reports ?? "—"} />
      <Stat label="Next report cutoff" value={time(research?.next_report_ms)} />
      <Stat label="Open positions" value={positions.length} sub={positions.map((p) => p.position.symbol).join(", ")} />
      <Stat label="Realized net" value={signed(accounts.reduce((sum, account) => sum + (account.stats.net ?? 0), 0))} />
      <Stat label="Realized net · without incidents" value={classified.length === accounts.length && accounts.length
        ? signed(classified.reduce((sum, account) => sum + (account.stats.incident_comparison?.clean_net ?? 0), 0), 4) : "—"} />
      <Stat label="Fees and funding" value={fmt(accounts.reduce((sum, account) => sum + (account.stats.fees ?? 0) + (account.stats.funding ?? 0), 0), 4)} />
      <Stat label="Disk free" value={status.disk ? `${fmt(status.disk.free_bytes / 1073741824, 1)} GiB` : "—"}
        sub={status.disk?.warning ? "Low disk space" : undefined} />
    </div>
    {!!a?.last_trade?.technical_incidents?.length && <p>Last trade incident · {a.last_trade.technical_incidents.join(", ")}</p>}
    {research && <details open><summary>Autonomous research</summary>
      <p>Last review {time(research.checked_ms)} · directional signals missing cost {research.hourly.missing_cost_on_directional}
        {research.hourly.dominant_regime_changed ? " · dominant regime changed" : ""}</p>
      {study ? <>
        <p>{study.policy.hypothesis} · {study.state.replaceAll("_", " ")} · {study.version.slice(0, 12)}</p>
        {study.result ? <>
          <p>{study.result.reason} · training {study.result.training_samples} · holdout {study.result.holdout_samples}</p>
          {Object.entries(study.result.models ?? {}).map(([name, model]) => <p key={name}>{name} · Brier {fmt(model.brier, 4)}
            {" · "}modeled net {pct(model.modeled_net_return)} · drawdown {pct(model.max_drawdown)}</p>)}
        </> : <p>Training {study.training_samples ?? 0} / {study.policy.min_train} · holdout signals issued {study.holdout_issued ?? 0}
          {" · "}eligible for evaluation {time(study.next_eligible_ms)}</p>}
      </> : <p>Waiting for an eligible spot experiment.</p>}
    </details>}
    {a && <p>{a.reasons.length ? a.reasons.map(([reason, count]) => `${reason} × ${count}`).join(" · ") : "No recorded refusals in the last hour."}</p>}
    {!!Object.keys(a?.by_account ?? {}).length && <details><summary>Breakdown by account</summary>
      {Object.entries(a?.by_account ?? {}).map(([account, reasons]) => <p key={account}>{account} · {reasons.map(([reason, count]) =>
        `${reason} × ${count}`).join(" · ")}</p>)}
    </details>}
    {!!a?.recent_signals.length && <div className="table-wrap"><table>
      <thead><tr><th>Signal</th><th>Horizon</th><th>Probability</th><th>Expected move</th><th>Estimated costs</th><th>Expected net</th><th>Observed result</th><th>Decision</th></tr></thead>
      <tbody>{a.recent_signals.map((s) => <tr key={`${s.account}-${s.symbol}-${s.observed_ms}`}>
        <td>{s.symbol} {s.direction > 0 ? "UP" : "DOWN"}<br />{s.account}</td>
        <td>{s.horizon_ms / 60000}m</td><td>{value(s.probability)} ({s.sample} scored)</td>
        <td>{value(s.expected_move_pct)}<br />Target {value(s.planned_move_pct)}</td><td>{value(s.cost_pct)}</td>
        <td>{value(s.expected_net_pct)}</td><td>{value(s.outcome)}</td>
        <td>{s.reason}<details><summary>Entry and exit</summary>{s.entry}<br />{s.exit}<br />Stop distance {value(s.stop_distance_pct)}</details></td>
      </tr>)}</tbody>
    </table></div>}
    {!!a?.daily.length && <details><summary>Daily reports · {a.daily.length}</summary>
      {a.daily.map((r) => <details key={r.day}>
        <summary>Day {r.day}{r.milestone ? " milestone" : ""} · net {
          signed(r.accounts.reduce((sum, account) => sum + account.net, 0))}</summary>
        <p>Worker uptime at cutoff · {r.worker_uptime_ms == null ? "—" : `${fmt(r.worker_uptime_ms / 3600000, 2)} h`}</p>
        {r.accounts.map((day) => <div key={day.name}>
          <h4>{day.name}</h4>
          <p>Capital {fmt(day.start_balance)} → {fmt(day.equity)} USDT · target {fmt(day.target)} USDT · progress {pct(day.progress)}</p>
          <p>Closed {day.closed} · net {signed(day.net, 4)} · without incidents {day.clean_closed ?? "—"} · net {
            day.clean_net == null ? "—" : signed(day.clean_net, 4)} · win rate {pct(day.win_rate)} · PF {fmt(day.profit_factor)} · drawdown {pct(day.max_drawdown_sampled)}</p>
          <p>Fees {fmt(day.costs?.fees ?? day.closed_fees, 4)} · slippage {fmt(day.costs?.slippage, 4)} · funding {fmt(day.costs?.funding, 4)} USDT</p>
          <p>Incidents · {Object.entries(day.technical_incidents ?? {}).map(([code, count]) => `${code} × ${count}`).join(", ") || "—"}</p>
          {!!day.forecast_quality && <details><summary>Forecast quality</summary>
            {Object.entries(day.forecast_quality).map(([h, q]) => <p key={h}>{h}m · {q.resolved} resolved · {q.scored} scored · Brier {fmt(q.brier, 4)}</p>)}
          </details>}
        </div>)}
      </details>)}
    </details>}
    {a?.intelligence && <>
      <details><summary>Signal funnel · last 24 hours</summary>
        {Object.entries(a.intelligence.accounts).map(([name, row]) => <p key={name}>
          {name} · {row.evaluations} evaluations · {row.raw_triggers} raw triggers · {row.raw_directional_targets} directional targets · {row.transitions} transitions
          <br />{Object.entries(row.passed).map(([gate, n]) => `${gate} ${n}`).join(" · ")}
        </p>)}
      </details>
      <h3>Forecasts and Shadow Trading</h3>
      <div className="table-wrap"><table><thead><tr><th>Horizon</th><th>Resolved</th><th>Probability scored</th><th>Brier</th>
        <th>Shadow paths</th><th>Mean shadow net</th></tr></thead>
        <tbody>{Object.entries(a.intelligence.quality).map(([h, row]) => <tr key={h}><td>{h}m</td><td>{row.resolved}</td>
          <td>{row.scored}</td><td>{fmt(row.brier, 4)}</td><td>{row.shadow}</td><td>{value(row.mean_shadow_net)}</td>
        </tr>)}</tbody></table></div>
      {a.recent_signals.filter((s) => s.intelligence).slice(0, 12).map((s) => <details key={`${s.account}-${s.symbol}-${s.observed_ms}`}>
        <summary>{s.symbol} · {s.direction > 0 ? "UP" : "DOWN"} · {s.reason}</summary>
        {s.intelligence?.initial_reason && s.intelligence.initial_reason !== s.reason &&
          <p>Initial decision: {s.intelligence.initial_reason}</p>}
        <div className="table-wrap"><table><thead><tr><th>Horizon</th><th>Up / Down / Flat</th><th>Expected move / Net</th>
          <th>Uncertainty</th><th>Observed path</th></tr></thead><tbody>
          {Object.entries(s.intelligence!.forecasts).map(([h, f]) => {
            const r = s.intelligence!.results[h];
            return <tr key={h}><td>{h}m</td>
              <td>{f.probabilities ? [f.probabilities.up, f.probabilities.down, f.probabilities.flat].map(value).join(" / ")
                : `Uncertain · ${f.sample} samples`}</td>
              <td>{value(f.expected_move)} / {value(f.expected_net)}</td><td>{value(f.uncertainty)}</td>
              <td>{r ? `${r.class} · ${fmt(r.entry, 6)} → ${fmt(r.exit, 6)} · MFE ${value(r.mfe)} · MAE ${value(r.mae)} · net ${value(r.net)}`
                : "No settled path yet"}</td>
            </tr>;
          })}
        </tbody></table></div>
      </details>)}
    </>}
  </Card>;
}

export function Experimental() {
  const data = usePoll<Overview>("/experimental", 3000);
  const [password, setPassword] = useState("");
  const [run, setRun] = useState<number | null>(null);
  const [detail, setDetail] = useState<number | null>(null);
  const [notice, setNotice] = useState("");
  const d = data.data;
  if (!d) return <ErrorLine error={data.error} />;
  const shownRun = run ?? d.run;
  const accounts = d.accounts.filter((account) => account.run === shownRun);
  const active = accounts.some((account) => ["running", "paused", "stopping"].includes(account.status));
  const workerOk = Date.now() - (d.status.heartbeat_ms ?? 0) < 60_000;
  const wsOk = Date.now() - (d.status.quote_ms ?? 0) < 3_000;
  const action = async (command: string) => {
    await api.post(command === "start" ? "/experimental/start" : `/experimental/${shownRun}/control/${command}`, { password });
    if (command === "start") setRun(null);
    setNotice(command === "start" ? "Experiment created." : "Command accepted. The worker applies it on its next cycle.");
    await data.reload();
  };
  const download = async () => {
    const report = await api.get<unknown>(`/experimental/${shownRun}/report`);
    const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `experimental-${shownRun}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return <div className="page">
    <h2>Experimental Paper Trading</h2>
    <p className="banner warn">Virtual accounts on live OKX market data. Each attempt starts at $10 and targets $100.</p>
    <ErrorLine error={data.error} />
    <Card title="Connection and controls">
      <div className="stats">
        <Stat label="Worker" value={workerOk ? "Online" : "Offline"} />
        <Stat label="OKX order book" value={wsOk ? "WebSocket connected" : "Waiting for fresh quotes"} />
        <Stat label="Last quote" value={d.status.quote_ms ? new Date(d.status.quote_ms).toLocaleTimeString() : "—"} />
      </div>
      <div className="filters">
        <label>Attempt history <select aria-label="Attempt history" value={shownRun} onChange={(e) => { setRun(Number(e.target.value)); setDetail(null); }}>
          {[...new Set(d.accounts.map((a) => a.run))].map((id) => <option key={id} value={id}>Run {id}</option>)}
          {d.run === 0 && <option value={0}>No attempts</option>}
        </select></label>
        <label>Password <input autoComplete="current-password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} /></label>
        <ActionButton onClick={() => action("start")} disabled={!password || d.accounts.some((a) => ["running", "paused", "stopping"].includes(a.status))}>Start experiment</ActionButton>
        <ActionButton onClick={() => action("pause")} disabled={!active || !password}>Pause</ActionButton>
        <ActionButton onClick={() => action("resume")} disabled={!active || !password}>Resume</ActionButton>
        <ActionButton onClick={() => action("stop")} disabled={!active || !password} confirm="Close open virtual positions and stop this attempt?">Stop</ActionButton>
        <ActionButton variant="danger" onClick={() => action("emergency")} disabled={!active || !password}
          confirm="Halt this experimental attempt and request immediate virtual liquidation?">Emergency stop</ActionButton>
        <ActionButton variant="ghost" onClick={download} disabled={!shownRun}>Download report</ActionButton>
      </div>
      {notice && <p role="status">{notice}</p>}
    </Card>
    <TradingActivity run={shownRun} accounts={accounts} status={d.status} />
    {accounts.length === 0 && <Empty>No experimental attempts yet.</Empty>}
    {detail !== null && <AccountDetail id={detail} onClose={() => setDetail(null)} />}
    <div className="grid2">{accounts.map((a) => {
      const equity = a.stats.equity ?? a.cash;
      const q = a.stats.forecast_quality;
      return <Card key={a.id} title={<>{a.name} <Badge tone={a.status === "running" ? "ok" : "muted"}>{a.status}</Badge></>}
        actions={<ActionButton variant="ghost" onClick={async () => setDetail(a.id)}>History and chart</ActionButton>}>
        <p className="small">{a.config.strategy} · {a.config.symbol ?? "dynamic spot universe"} · {a.config.market} · {a.config.tf}</p>
        <div className="stats">
          <Stat label="Virtual equity" value={`$${fmt(equity)} / $${d.target}`}
            sub={`cash $${fmt(a.cash)} · drawdown ${pct(a.stats.drawdown)} · main period ${fmt(a.stats.days_left_main, 1)} d left`} />
          <Stat label="Net P&L" value={signed(a.stats.net)} tone={tone(a.stats.net)}
            sub={`fees $${fmt(a.stats.fees, 4)} · funding $${fmt(a.stats.funding, 4)} · slippage $${fmt(a.stats.slippage, 4)}`} />
          <Stat label="Closed trades" value={a.stats.trade_count ?? 0} sub={`profit factor ${fmt(a.stats.profit_factor)}`} />
          <Stat label="Forecast" value={a.stats.forecast?.target ?? "—"} sub={q?.resolved ? `${q.correct}/${q.resolved} correct` : "No scored forecasts yet"} />
        </div>
        <p>{a.stats.signal ? <><Badge tone="info">{a.stats.signal.category}</Badge> {a.stats.signal.symbol} · {a.stats.signal.reason}</> : "Waiting for the first decision."}</p>
        <p className="small">{a.position.symbol ? `${a.position.symbol} ${a.position.dir === 1 ? "long" : "short"} · qty ${a.position.qty} · entry ${a.position.entry} · stop ${a.position.stop} · target ${a.position.tp ?? "—"}` : "No open virtual position."}</p>
        {!!a.stats.hypotheses?.length && <p className="small muted">Research review: {a.stats.hypotheses.map((h) => `#${h.trade_id} ${h.cause.replaceAll("_", " ")}`).join(", ")}</p>}
      </Card>;
    })}</div>
    <Card title="Ranked liquid USDT spot instruments">
      {d.status.universe?.length ? <><p className="small">Ranked by position headroom at $10. Uses the minimum permitted stop distance; an actual signal can require a wider stop.</p>
        <div className="table-wrap"><table><thead><tr><th>Instrument</th><th>24h turnover</th><th>24h range</th><th>Spread</th><th>Order minimum</th>
          <th>Lot</th><th>Fee per side</th><th>Maximum position</th><th>Break-even move</th><th>Fits $10</th></tr></thead>
        <tbody>{[...d.status.universe].sort((a, b) => (b.capital_check?.headroom ?? 0) - (a.capital_check?.headroom ?? 0))
          .map((r) => <tr key={r.symbol}><td>{r.symbol}</td><td>{fmt(r.turnover, 0)}</td><td>{pct(r.range_24h)}</td>
          <td>{fmt(r.spread_bps)} bps</td><td>${fmt(r.minimum_notional, 4)} · {r.capital_check?.minimum_qty}</td><td>{r.lot}</td>
          <td>{pct(r.taker_fee)} · ${fmt(r.capital_check?.fee_open, 6)}</td>
          <td>${r.capital_check ? fmt(Math.min(r.capital_check.position_cap, r.capital_check.risk_position_cap), 4) : "—"}</td>
          <td>{pct(r.capital_check?.breakeven_move)}</td><td>{r.capital_check ? (r.capital_check.fits_estimate ? "Fits estimate" : "Below minimum") : "—"}</td>
        </tr>)}</tbody></table></div></> : <Empty>Waiting for instrument discovery.</Empty>}
      {d.unavailable["216"] && <p className="small muted">#216 · {d.unavailable["216"]}</p>}
    </Card>
  </div>;
}
