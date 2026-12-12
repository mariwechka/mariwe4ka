import { fmt, pct, signed } from "../api";
import { LineChart } from "../components/charts";
import { Badge, Card, Empty, Stat, tone } from "../components/ui";

type Milestone = { milestone: number; hours: number; capital: number; recent_accuracy: number | null; edge_holds: boolean };
type Ledger = { name: string; track: string; policy: string; risk: string; capital: number; peak: number; pending: number;
  roadmap: { capital: number; peak: number; drawdown: number; max_drawdown: number; reached: Milestone[]; next: number | null;
    progress: number; hours: number; return: number; contracts: number; pause: string[] } };
type Horizon = { p20: number; p50: number; p100: number; lost_most: number; median: number };
type Scenario = { policy: string; risk: string; accuracy: number | string; rate: number; payout: number; min_stake: number;
  paths: number; horizon_h: number; by_h: Record<string, Horizon>; end: Record<string, number>; never_staked: number;
  median_drawdown: number; median_contracts: number; mean_stake: number };
export type Growth = { stage40?: import("./PredictiveIntel").Stage40Summary | null;
  stage41?: import("./PredictiveStage41").Stage41Summary | null; protocol: string; scenarios: number; kelly_note: string; empirical: Scenario[]; accuracy_grid: Scenario[];
  payouts: Scenario[]; min_stake: Scenario[]; required_accuracy_48h: Record<string, number | null>;
  pareto: { config: string; p100_48h: number; p100_30d: number; lost_most_30d: number; median_max_drawdown: number; acceptable: boolean }[] };
type WindowStats = { decisions: number; signals: number; wins: number; losses: number; voids: number; net_units: number;
  accuracy: number | null; complete: boolean };
type Stake = { ledger: string; proposed: number; capital_before: number; applied: number; delta: number | null };
export type GrowthData = {
  ledgers?: Ledger[]; windows?: Record<string, { control: WindowStats; adaptive: WindowStats; meta?: WindowStats }>;
  history?: { bar_ms: number; action: string; p_up: number | null; ev: number | null }[];
  recent?: { id: number; track: string; decision_ms: number; symbol: string; horizon: number; action: string; stakes?: Stake[]; outcome: string | null }[];
  microstructure?: { rows: number; bytes: number; last_sec: number | null; quality: { reconnects: number; duplicates: number; out_of_order: number;
    clock: { offset_ms: number; rtt_ms: number } } | null };
};

const H = ["1", "3", "6", "12", "24", "48", "168", "720"];
const hname = (h: string) => (+h >= 168 ? `${+h / 24} d` : `${h} h`);
const POLICY: Record<string, string> = {
  fixed_1: "Fixed 1 USDT", proportional_05: "5% of capital", proportional_10: "10% of capital", proportional_20: "20% of capital",
  signal_scaled: "Signal-scaled", ev_scaled: "EV-scaled", kelly_025: "¼ Kelly", kelly_05: "½ Kelly", kelly_1: "Full Kelly",
  kelly_conservative: "Conservative Kelly (lower bound)", risk_constrained_kelly: "Risk-constrained Kelly",
  drawdown_limited: "Drawdown-limited", profit_protect: "Profit-protect",
};
const name = (p: string) => POLICY[p] ?? p;

export function DecisionChart({ history }: { history: GrowthData["history"] }) {
  const pts = (history ?? []).filter((x) => x.p_up != null).map((x) => ({ t: new Date(x.bar_ms).toISOString(), v: x.p_up as number }));
  return <Card title="Predictive Intelligence · adaptive track, P(UP) of the best candidate each minute">
    {pts.length ? <LineChart points={pts} height={180} /> : <Empty>No adaptive-track decisions yet.</Empty>}
    <p className="muted small">A dot above 50% leans UP, below leans DOWN; a signal still needs expected value above +0.02 per stake.</p>
  </Card>;
}

export function StakeIntelligence({ data, kellyNote }: { data: GrowthData; kellyNote?: string }) {
  const recent = (data.recent ?? []).filter((r) => r.stakes?.length).slice(0, 8);
  return <Card title="Dynamic Stake Intelligence · shadow only, execution stake 0"
    actions={<Badge tone="warn">no model admitted: nothing executes</Badge>}>
    {kellyNote && <p className="muted">{kellyNote}</p>}
    {recent.length ? <div className="table-wrap"><table>
      <thead><tr><th>Time</th><th>Track</th><th>Contract</th><th>Ledgers staking ≥ 1 USDT</th><th>Proposed stakes</th><th>Result</th></tr></thead>
      <tbody>{recent.map((r) => <tr key={r.id}><td>{new Date(r.decision_ms).toLocaleTimeString()}</td><td>{r.track}</td>
        <td>{r.symbol} · {r.horizon} min · {r.action}</td><td>{r.stakes!.length}</td>
        <td>{fmt(Math.min(...r.stakes!.map((s) => s.proposed)), 2)} – {fmt(Math.max(...r.stakes!.map((s) => s.proposed)), 2)} USDT</td>
        <td>{r.outcome ?? "open"}</td></tr>)}</tbody>
    </table></div> : <Empty>No signal has been sized yet. Ledgers that would need less than 1 USDT hold instead of rounding up.</Empty>}
  </Card>;
}

export function GrowthRoadmap({ ledgers }: { ledgers: Ledger[] | undefined }) {
  if (!ledgers?.length) return <Card title="Capital Growth Roadmap · 10 → 100 USDT"><Empty>No virtual growth ledger yet.</Empty></Card>;
  const rows = [...ledgers].sort((a, b) => b.capital - a.capital);
  return <Card title="Capital Growth Roadmap · 10 → 100 USDT, virtual shadow ledgers (one continuous capital each)">
    <div className="table-wrap"><table>
      <thead><tr><th>Track</th><th>Policy</th><th>Risk</th><th>Capital</th><th>Progress</th><th>Milestones reached</th><th>Next</th>
        <th>Contracts</th><th>Max DD</th><th>Status</th></tr></thead>
      <tbody>{rows.map((l) => <tr key={l.name}><td>{l.track}</td><td>{name(l.policy)}</td><td>{l.risk}</td>
        <td className={tone(l.capital - 10) === "neg" ? "neg" : undefined}>{fmt(l.capital, 2)}</td>
        <td>{pct(Math.max(0, l.roadmap.progress), 1)}</td>
        <td>{l.roadmap.reached.map((m) => `${m.milestone} (${fmt(m.hours, 1)} h)`).join(", ") || "—"}</td>
        <td>{l.roadmap.next ?? "goal"}</td><td>{l.roadmap.contracts}{l.pending ? ` + ${l.pending} open` : ""}</td>
        <td>{pct(l.roadmap.max_drawdown, 1)}</td>
        <td>{l.roadmap.pause.length ? <Badge tone="warn">{l.roadmap.pause.join("; ")}</Badge> : <Badge tone="muted">shadow</Badge>}</td></tr>)}</tbody>
    </table></div>
  </Card>;
}

export function Reports({ windows }: { windows: GrowthData["windows"] }) {
  if (!windows || !Object.keys(windows).length) return null;
  return <Card title="Automatic reports · shadow contracts by window">
    <div className="table-wrap"><table>
      <thead><tr><th>Window</th><th>Track</th><th>Minutes</th><th>Signals</th><th>W / L / VOID</th><th>Accuracy</th><th>Net, stakes</th><th>Data</th></tr></thead>
      <tbody>{Object.entries(windows).flatMap(([w, t]) => (["control", "adaptive", "meta"] as const).filter((k) => t[k]).map((k) =>
        <tr key={w + k}><td>{w}</td><td>{k}</td><td>{t[k]!.decisions}</td><td>{t[k]!.signals}</td>
          <td>{t[k]!.wins} / {t[k]!.losses} / {t[k]!.voids}</td><td>{pct(t[k]!.accuracy, 1)}</td>
          <td>{signed(t[k]!.net_units, 2)}</td><td>{t[k]!.complete ? "complete" : <Badge tone="warn">incomplete: track younger than window</Badge>}</td></tr>))}</tbody>
    </table></div>
  </Card>;
}

const Probs = ({ s }: { s: Scenario }) => <>{H.filter((h) => s.by_h[h]).map((h) =>
  <td key={h}>{pct(s.by_h[h]?.p100, 2)}</td>)}</>;

export function Simulator({ g, micro }: { g: Growth | null | undefined; micro: GrowthData["microstructure"] }) {
  if (!g) return <Card title="Accelerated Growth Simulator"><Empty>The Monte Carlo study is not bundled with this build.</Empty></Card>;
  const emp = g.empirical;
  return <>
    <Card title={`Accelerated Growth Simulator · ${g.scenarios} scenarios, protocol ${g.protocol}`}>
      <p className="muted">Accuracy drawn from the stage 38 holdout posterior (56.4%, 1,430 decisive contracts), 2.06 signals per hour,
        85% payout, 20.5% VOID, 1 USDT minimum, no deposits, no martingale. P(reach 100 USDT) by time:</p>
      <div className="table-wrap"><table>
        <thead><tr><th>Policy</th><th>Risk</th>{H.map((h) => <th key={h}>{hname(h)}</th>)}<th>P(20) 48 h</th><th>Risk stop</th>
          <th>Frozen below 1 USDT</th><th>Median max DD</th></tr></thead>
        <tbody>{emp.map((s) => <tr key={s.policy + s.risk}><td>{name(s.policy)}</td><td>{s.risk}</td><Probs s={s} />
          <td>{pct(s.by_h["48"]?.p20, 1)}</td><td>{pct(s.end.risk_stop, 1)}</td>
          <td>{pct((s.end.frozen_below_minimum ?? 0) + (s.end.cannot_stake ?? 0), 1)}</td><td>{pct(s.median_drawdown, 0)}</td></tr>)}</tbody>
      </table></div>
    </Card>
    <Card title="What it would take · P(100 USDT within 48 h), risk level R2">
      <div className="table-wrap"><table>
        <thead><tr><th>Accuracy</th><th>Signals / h</th><th>Policy</th><th>P(20)</th><th>P(50)</th><th>P(100)</th><th>Risk stop</th></tr></thead>
        <tbody>{g.accuracy_grid.map((s) => <tr key={`${s.accuracy}${s.rate}${s.policy}`}><td>{pct(+s.accuracy, 1)}</td><td>{s.rate}</td>
          <td>{name(s.policy)}</td><td>{pct(s.by_h["48"]?.p20, 1)}</td><td>{pct(s.by_h["48"]?.p50, 1)}</td><td>{pct(s.by_h["48"]?.p100, 2)}</td>
          <td>{pct(s.end.risk_stop, 1)}</td></tr>)}</tbody>
      </table></div>
      <p className="muted small">Lowest accuracy giving P(100 in 48 h) ≥ 50% with P(capital ≤ 5) ≤ 5%:{" "}
        {Object.entries(g.required_accuracy_48h).map(([k, v]) => `${k.replace(/\|/g, " · ")}: ${v == null ? "none ≤ 90%" : pct(v, 1)}`).join("; ")}</p>
    </Card>
    <Card title="Payout and minimum-stake sensitivity · 30 days">
      <div className="stats">{g.payouts.filter((s) => s.accuracy === "empirical").map((s) => <Stat key={s.policy + s.payout}
        label={`${name(s.policy)} · payout ${Math.round(s.payout * 100)}%`} value={pct(s.by_h["720"]?.p100, 1)} sub="P(100) in 30 days" />)}</div>
      <div className="stats">{g.min_stake.map((s) => <Stat key={s.policy + s.min_stake}
        label={`${name(s.policy)} · min ${s.min_stake} USDT`} value={pct(s.by_h["720"]?.p100, 1)} sub={`risk stop ${pct(s.end.risk_stop, 0)}`} />)}</div>
      <p className="muted small">Minimum 0.5 and 0.1 USDT are hypothetical, to isolate the effect of the 1 USDT rule.</p>
    </Card>
    <Card title="Pareto frontier · growth vs. loss vs. drawdown (30 days, empirical accuracy)">
      <div className="table-wrap"><table>
        <thead><tr><th>Configuration</th><th>P(100) 48 h</th><th>P(100) 30 d</th><th>P(capital ≤ 5)</th><th>Median max DD</th><th>Within 5% loss rule</th></tr></thead>
        <tbody>{g.pareto.map((p) => <tr key={p.config}><td>{p.config.split("/").map((x, i) => (i ? ` / ${x}` : name(x)))}</td>
          <td>{pct(p.p100_48h, 3)}</td><td>{pct(p.p100_30d, 1)}</td><td>{pct(p.lost_most_30d, 2)}</td><td>{pct(p.median_max_drawdown, 0)}</td>
          <td>{p.acceptable ? <Badge tone="ok">yes</Badge> : <Badge tone="bad">no</Badge>}</td></tr>)}</tbody>
      </table></div>
    </Card>
    {micro && <Card title="Order-book recorder · OKX books5 + trades, BTC / ETH / SOL">
      <div className="stats">
        <Stat label="Seconds stored" value={micro.rows} sub={`${fmt(micro.bytes / 1048576, 1)} MB`} />
        <Stat label="Last second" value={micro.last_sec ? new Date(micro.last_sec * 1000).toLocaleTimeString() : "—"} />
        <Stat label="Reconnects / duplicates" value={micro.quality ? `${micro.quality.reconnects} / ${micro.quality.duplicates}` : "—"} />
        <Stat label="Clock vs OKX" value={micro.quality ? `${micro.quality.clock.offset_ms} ms` : "—"} sub={micro.quality ? `round trip ${micro.quality.clock.rtt_ms} ms` : undefined} />
      </div>
      <p className="muted small">Microstructure features enter models only after 14 days of data (protocol growth-v1, E3/E4).</p>
    </Card>}
  </>;
}
