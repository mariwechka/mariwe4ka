import { fmt, pct, signed } from "../api";
import { Badge, Card, Empty } from "../components/ui";

type Gate = { decisive: number; required: number; accuracy: number | null; lower_bound: number | null; break_even: number;
  net_units: number; met: boolean };
type Exec = Record<string, { rate: number | null; p_raw: number | null; p: number | null }>;
type Readiness = { ready: boolean; required_days: number;
  symbols: Record<string, { days: number; progress: number; coverage?: number; stale_share?: number; ready: boolean }> };
type MovedAccount = { id: string; balance: number; balance_now: number; at_ms: number; reason: string; decisions?: number;
  wins?: number; losses?: number; voids?: number };
type Historical = { model: string; sample: string; trades: number; accuracy: number; net_per_trade: number | null;
  lower_bound: number | null; independent: boolean };
type Tier = { horizon: string; threshold: number; trades: number; per_day: number; accuracy: number | null;
  wilson_low: number | null; wilson_high: number | null; net_per_trade: number | null };
type GrowthRow = { scenario: string; policy: string; risk: string; p100: Record<string, number>; lost_half_30d: number;
  stopped_30d: number; median_capital_30d: number; median_max_drawdown: number; contracts_to_goal: number | null };
export type Stage40Summary = { protocol: string; historical: Historical[]; calibration: { fold: number; mean_meta: number; observed_right: number }[];
  tiers: Tier[]; hypotheses: { name: string; horizon: string; trades: number; accuracy: number | null; net_per_trade: number | null;
    holm_lower: number | null; passes: boolean }[]; growth: GrowthRow[]; notes: string[] };
export type Intelligence = {
  admission: Record<string, Gate>;
  comparable: { bars: number; rf_signals: number; e2_signals: number; both_signal: number; rf_wins: number; rf_losses: number;
    e2_wins: number; e2_losses: number };
  voids: { track: string; symbol: string; signals: number; voids: number; decisive: number }[];
  holds_24h: { track: string; decisions: number; holds: number }[];
  micro_readiness: Readiness | null;
  resources: { cpus: number; load?: number[]; mem_total_mb?: number; mem_available_mb?: number; disk_free_gb: number; overloaded: boolean };
  lab_shadow_accounts: MovedAccount[];
  execution: Exec | null;
  alerts: string[];
};
export type Latest = Record<string, { action: string; reasons?: string[]; best?: { symbol: string; horizon: number; p_up: number; ev: number } | null;
  execution?: Exec | null; regimes?: Record<string, string | null> }>;

const TRACK: Record<string, string> = { control: "RF (stage 38, frozen)", meta: "E2 · RF + false-signal filter (frozen)",
  "meta+H5": "E2 + H5 volatility filter (nominated)", "meta+H6": "E2 + H6 liquidity filter (nominated)",
  adaptive: "Adaptive RF (research)" };
const Tag = ({ kind }: { kind: "historical" | "hypothetical" | "shadow" }) =>
  <Badge tone={kind === "shadow" ? "ok" : kind === "historical" ? "muted" : "warn"}>{kind}</Badge>;

export function Intel({ data, latest, summary }: { data: Intelligence | null | undefined; latest: Latest | null | undefined;
  summary: Stage40Summary | null | undefined }) {
  if (!data) return null;
  const s = summary;
  const micro = data.micro_readiness;
  return <>
    <Card title="Stage 40 · alerts">
      {data.alerts.length ? <ul>{data.alerts.map((a) => <li key={a}>{a}</li>)}</ul> : <Empty>No admission, degradation, overload or execution alert.</Empty>}
    </Card>

    <Card title="Model comparison · RF, E2, E3, E4" actions={<span><Tag kind="historical" /> <Tag kind="shadow" /></span>}>
      <div className="table-wrap"><table>
        <thead><tr><th>Model</th><th>Historical sample</th><th>Trades</th><th>Accuracy</th><th>Net / stake</th><th>Independent</th>
          <th>Shadow decisive</th><th>Shadow accuracy</th><th>Shadow net</th></tr></thead>
        <tbody>
          {(s?.historical ?? []).map((h) => {
            const track = h.model.startsWith("E2") ? "meta" : h.model.startsWith("RF") ? "control" : "";
            const g = data.admission[track];
            return <tr key={h.model + h.sample}><td>{h.model}</td><td>{h.sample} <Tag kind="historical" /></td><td>{h.trades}</td>
              <td>{pct(h.accuracy, 1)}</td><td>{signed(h.net_per_trade, 3)}</td><td>{h.independent ? "yes" : <Badge tone="warn">no</Badge>}</td>
              <td>{g ? `${g.decisive} / ${g.required}` : "—"}</td><td>{g ? pct(g.accuracy, 1) : "—"}</td><td>{g ? signed(g.net_units, 2) : "—"}</td></tr>;
          })}
          {["E3", "E4"].map((m) => <tr key={m}><td>{m} · chart + order book{m === "E4" ? " + filter" : ""}</td>
            <td colSpan={8}>{micro ? `waiting for ${micro.required_days} days of order-book data: ` +
              Object.entries(micro.symbols).map(([k, v]) => `${k} ${fmt(v.days, 2)} d`).join(", ") : "no order-book recorder"}</td></tr>)}
        </tbody>
      </table></div>
      <p className="muted small">Same closed bars, RF vs E2: {data.comparable.bars} bars, RF {data.comparable.rf_signals} signals
        ({data.comparable.rf_wins} W / {data.comparable.rf_losses} L), E2 {data.comparable.e2_signals} signals
        ({data.comparable.e2_wins} W / {data.comparable.e2_losses} L), both at once {data.comparable.both_signal}.</p>
    </Card>

    <Card title="Current forecasts · every track, this minute" actions={<Tag kind="shadow" />}>
      {latest ? <div className="table-wrap"><table>
        <thead><tr><th>Track</th><th>Decision</th><th>Contract</th><th>P(UP)</th><th>EV / stake</th><th>P(valid execution)</th><th>Why</th></tr></thead>
        <tbody>{Object.entries(latest).map(([t, d]) => {
          const ex = d.best && d.execution ? d.execution[d.best.symbol] : null;
          return <tr key={t}><td>{TRACK[t] ?? t}</td><td>{d.action}</td>
            <td>{d.best ? `${d.best.symbol} · ${d.best.horizon} min` : "—"}</td><td>{d.best ? pct(d.best.p_up, 1) : "—"}</td>
            <td>{d.best ? signed(d.best.ev, 3) : "—"}</td><td>{ex ? pct(ex.p, 0) : "—"}</td>
            <td className="small">{(d.reasons ?? []).slice(0, 2).join("; ") || "—"}</td></tr>;
        })}</tbody>
      </table></div> : <Empty>No decision yet.</Empty>}
    </Card>

    <Card title="Execution quality · VOID" actions={<Tag kind="shadow" />}>
      {data.execution && <p>Predicted P(valid contract) now: {Object.entries(data.execution).map(([k, v]) =>
        `${k} ${pct(v.p, 0)} (${fmt(v.rate, 2)} trades/s)`).join(" · ")}</p>}
      {data.voids.length ? <div className="table-wrap"><table>
        <thead><tr><th>Track</th><th>Symbol</th><th>Signals</th><th>VOID</th><th>Decisive</th></tr></thead>
        <tbody>{data.voids.map((v) => <tr key={v.track + v.symbol}><td>{v.track}</td><td>{v.symbol}</td><td>{v.signals}</td>
          <td>{v.voids} ({pct(v.voids / Math.max(v.signals, 1), 0)})</td><td>{v.decisive}</td></tr>)}</tbody>
      </table></div> : <Empty>No settled shadow signal yet.</Empty>}
      <p className="muted small">HOLD share, last 24 h: {data.holds_24h.map((h) => `${h.track} ${pct(h.holds / Math.max(h.decisions, 1), 1)}`).join(" · ")}.
        Entry and settlement windows are never widened; a missing trade makes the contract VOID.</p>
    </Card>

    <Card title="Independent validation and order-book collection" actions={<Tag kind="shadow" />}>
      <div className="table-wrap"><table>
        <thead><tr><th>Track</th><th>Decisive / required</th><th>Accuracy</th><th>One-sided 95% bound</th><th>Break-even</th><th>Net</th><th>Gate</th></tr></thead>
        <tbody>{Object.entries(data.admission).map(([t, g]) => <tr key={t}><td>{TRACK[t] ?? t}</td><td>{g.decisive} / {g.required}</td>
          <td>{pct(g.accuracy, 1)}</td><td>{pct(g.lower_bound, 1)}</td><td>{pct(g.break_even, 2)}</td><td>{signed(g.net_units, 2)}</td>
          <td>{g.met ? <Badge tone="ok">met · owner decides</Badge> : <Badge tone="muted">collecting</Badge>}</td></tr>)}</tbody>
      </table></div>
      {micro && <p>Order book for E3/E4: {Object.entries(micro.symbols).map(([k, v]) =>
        `${k} ${pct(v.progress, 1)} of ${micro.required_days} d (coverage ${pct(v.coverage, 1)})`).join(" · ")}</p>}
    </Card>

    <Card title="Computer resources (Docker VM)">
      <p>Load {data.resources.load?.map((x) => fmt(x, 2)).join(" / ") ?? "—"} on {data.resources.cpus} CPUs ·
        memory free {data.resources.mem_available_mb ?? "—"} of {data.resources.mem_total_mb ?? "—"} MB ·
        disk free {fmt(data.resources.disk_free_gb, 1)} GB {data.resources.overloaded && <Badge tone="bad">overloaded</Badge>}</p>
      <p className="muted small">Research jobs run through deployment/research-job.ps1: one at a time, at most 6 CPUs, lowest CPU
        priority, paused while a trading container is unhealthy.</p>
    </Card>

    <Card title="Laboratory accounts moved to shadow (owner approved, stage 40)">
      {data.lab_shadow_accounts.length ? <div className="table-wrap"><table>
        <thead><tr><th>Account</th><th>Balance at transfer</th><th>Balance now</th><th>Shadow decisions</th><th>W / L / VOID</th><th>Reason</th></tr></thead>
        <tbody>{data.lab_shadow_accounts.map((a) => <tr key={a.id}><td>{a.id}</td><td>{fmt(a.balance / 1e6, 3)}</td>
          <td>{fmt(a.balance_now / 1e6, 3)}</td><td>{a.decisions ?? 0}</td><td>{a.wins ?? 0} / {a.losses ?? 0} / {a.voids ?? 0}</td>
          <td className="small">{a.reason}</td></tr>)}</tbody>
      </table></div> : <Empty>No account moved.</Empty>}
    </Card>

    {s && <Card title="Accuracy tiers on development folds · E2 meta threshold" actions={<Tag kind="historical" />}>
      <div className="table-wrap"><table>
        <thead><tr><th>Expiry</th><th>Meta ≥</th><th>Trades</th><th>Per day</th><th>Accuracy (95% interval)</th><th>Net / stake</th></tr></thead>
        <tbody>{s.tiers.map((t) => <tr key={t.horizon + t.threshold}><td>{t.horizon}</td><td>{fmt(t.threshold, 3)}</td><td>{t.trades}</td>
          <td>{fmt(t.per_day, 1)}</td><td>{pct(t.accuracy, 1)} ({pct(t.wilson_low, 1)} – {pct(t.wilson_high, 1)})</td>
          <td>{signed(t.net_per_trade, 3)}</td></tr>)}</tbody>
      </table></div>
      <p className="muted small">Calibration of the E2 filter by fold: {s.calibration.map((c) =>
        `fold ${c.fold} predicted ${pct(c.mean_meta, 1)} / observed ${pct(c.observed_right, 1)}`).join(" · ")}</p>
    </Card>}

    {s && <Card title="Filter hypotheses H1–H9 on top of E2" actions={<Tag kind="historical" />}>
      <div className="table-wrap"><table>
        <thead><tr><th>Hypothesis</th><th>Expiry</th><th>Trades</th><th>Accuracy</th><th>Net / stake</th><th>Holm lower bound</th><th>Result</th></tr></thead>
        <tbody>{s.hypotheses.map((h) => <tr key={h.name + h.horizon}><td>{h.name}</td><td>{h.horizon}</td><td>{h.trades}</td>
          <td>{pct(h.accuracy, 1)}</td><td>{signed(h.net_per_trade, 3)}</td><td>{signed(h.holm_lower, 3)}</td>
          <td>{h.passes ? <Badge tone="ok">nominated for shadow test</Badge> : "rejected"}</td></tr>)}</tbody>
      </table></div>
    </Card>}

    {s && <Card title="Capital growth 10 → 100 USDT with E2 · Monte Carlo, 100 000 paths" actions={<Tag kind="hypothetical" />}>
      <div className="table-wrap"><table>
        <thead><tr><th>Scenario</th><th>Policy</th><th>Risk</th><th>24 h</th><th>48 h</th><th>3 d</th><th>7 d</th><th>14 d</th><th>30 d</th>
          <th>Lost half, 30 d</th><th>Stopped</th><th>Median capital, 30 d</th><th>Contracts to goal</th></tr></thead>
        <tbody>{s.growth.map((g) => <tr key={g.scenario + g.policy + g.risk}><td>{g.scenario}</td><td>{g.policy}</td><td>{g.risk}</td>
          {["24", "48", "72", "168", "336", "720"].map((h) => <td key={h}>{pct(g.p100[h], 2)}</td>)}
          <td>{pct(g.lost_half_30d, 1)}</td><td>{pct(g.stopped_30d, 0)}</td><td>{fmt(g.median_capital_30d, 2)}</td>
          <td>{g.contracts_to_goal ?? "—"}</td></tr>)}</tbody>
      </table></div>
      {s.notes.map((n) => <p key={n} className="muted small">{n}</p>)}
    </Card>}
  </>;
}
