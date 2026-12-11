import { useState } from "react";
import { api, fmt, pct, signed } from "../api";
import { ActionButton, Badge, Card, Empty, ErrorLine, Stat, tone } from "../components/ui";
import { usePoll } from "../hooks";
import { AccountDetail } from "./Challenge";

type Instrument = {
  symbol: string; turnover: number; spread_bps: number; range_24h: number; minimum_notional: number; lot: number; taker_fee: number;
};
type Account = {
  id: number; run: number; name: string; status: string; cash: number;
  config: { strategy: string; symbol: string | null; market: string; tf: string };
  position: { symbol?: string; dir?: number; qty?: number; entry?: number; stop?: number; tp?: number };
  stats: {
    equity?: number; net?: number; fees?: number; slippage?: number; funding?: number; drawdown?: number; days_left_main?: number;
    trade_count?: number; profit_factor?: number | null; progress?: number;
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
    disk?: { free_bytes: number; warning: boolean } };
};

type Activity = {
  run: number; instruments: number; assessed: number; signals: number; accepted: number; executed: number; rejected: number;
  reasons: [string, number][];
  by_account: Record<string, [string, number][]>;
  last_trade: { symbol: string; entry_ts: number; exit_ts: number | null; pnl: number | null } | null;
  recent_signals: { account: string; symbol: string; observed_ms: number; direction: number; horizon_ms: number;
    probability: number | null; sample: number; expected_move_pct: number | null; planned_move_pct: number | null;
    cost_pct: number | null; expected_net_pct: number | null; outcome: number | null; reason: string;
    entry: string; exit: string; stop_distance_pct: number | null }[];
  daily: { day: number; milestone: boolean; accounts: { net: number }[] }[];
};

function TradingActivity({ run, accounts, status }: { run: number; accounts: Account[]; status: Overview["status"] }) {
  const request = usePoll<Activity>(run ? `/experimental/${run}/activity` : null, 15000);
  const a = request.data?.run === run ? request.data : null;
  const time = (ms?: number | null) => ms ? new Date(ms).toLocaleString() : "—";
  const value = (v: number | null) => v === null ? "—" : pct(v);
  const positions = accounts.filter((account) => account.position.symbol);
  return <Card title="Trading Activity">
    <ErrorLine error={request.error} />
    <div className="stats">
      <Stat label="Instruments assessed · 1h" value={a?.instruments ?? "—"} sub={a ? `${a.assessed} account and candle evaluations` : undefined} />
      <Stat label="Spot market coverage" value={status.discovery ? `${status.discovery.eligible} / ${status.discovery.seen}` : "—"}
        sub="Eligible / live USDT listings" />
      <Stat label="Signals · 1h" value={a?.signals ?? "—"} sub={a ? `${a.accepted} risk-approved · ${a.executed} filled · ${a.rejected} declined` : undefined} />
      <Stat label="Last completed cycle" value={time(status.heartbeat_ms)} sub={status.feed} />
      <Stat label="Worker uptime" value={status.started_ms ? `${fmt(Math.max(0, Date.now() - status.started_ms) / 3600000, 1)} h` : "—"} />
      <Stat label="Last virtual trade" value={a?.last_trade?.symbol ?? "—"} sub={time(a?.last_trade?.exit_ts ?? a?.last_trade?.entry_ts)} />
      <Stat label="Open positions" value={positions.length} sub={positions.map((p) => p.position.symbol).join(", ")} />
      <Stat label="Realized net" value={signed(accounts.reduce((sum, account) => sum + (account.stats.net ?? 0), 0))} />
      <Stat label="Fees and funding" value={fmt(accounts.reduce((sum, account) => sum + (account.stats.fees ?? 0) + (account.stats.funding ?? 0), 0), 4)} />
      <Stat label="Disk free" value={status.disk ? `${fmt(status.disk.free_bytes / 1073741824, 1)} GiB` : "—"}
        sub={status.disk?.warning ? "Low disk space" : undefined} />
    </div>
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
    {!!a?.daily.length && <p className="small">Recorded milestones: {a.daily.filter((r) => r.milestone).map((r) =>
      `day ${r.day} · net ${signed(r.accounts.reduce((sum, account) => sum + account.net, 0))}`).join(" • ")}</p>}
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
      {d.status.universe?.length ? <div className="table-wrap"><table><thead><tr><th>Instrument</th><th>24h turnover</th><th>24h range</th><th>Spread</th><th>Minimum</th><th>Lot</th><th>Taker fee</th></tr></thead>
        <tbody>{d.status.universe.map((r) => <tr key={r.symbol}><td>{r.symbol}</td><td>{fmt(r.turnover, 0)}</td><td>{pct(r.range_24h)}</td>
          <td>{fmt(r.spread_bps)} bps</td><td>${fmt(r.minimum_notional, 4)}</td><td>{r.lot}</td><td>{pct(r.taker_fee)}</td></tr>)}</tbody></table></div> : <Empty>Waiting for instrument discovery.</Empty>}
      {d.unavailable["216"] && <p className="small muted">#216 · {d.unavailable["216"]}</p>}
    </Card>
  </div>;
}
