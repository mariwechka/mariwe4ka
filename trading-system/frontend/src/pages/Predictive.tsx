import { fmt, pct, signed } from "../api";
import { Badge, Card, Empty, ErrorLine, Stat, tone } from "../components/ui";
import { usePoll } from "../hooks";
import { DecisionChart, Growth, GrowthData, GrowthRoadmap, Reports, Simulator, StakeIntelligence } from "./PredictiveGrowth";
import { Intel, Intelligence } from "./PredictiveIntel";
import { Stage41 } from "./PredictiveStage41";
import { EventContractsIntel } from "./PredictiveStage42";
import { IntelligentEntry } from "./PredictiveStage43";
import { PositionManagement } from "./PredictiveStage44";
import { SystemHealth } from "./PredictiveStage45";

type Stats = { trades: number; accuracy: number | null; net_per_trade: number | null; profit_factor: number | null;
  max_drawdown: number; lower_bound: number | null };
type Candidate = { symbol: string; horizon: number; p_up: number; p_down: number; p_flat: number; ev: number;
  ev_conservative: number; uncertainty: number; direction: string; regime: string | null;
  explanation?: { supporting: string[]; opposing: string[] } };
type Research = {
  protocol: string; period: { start: string; end: string; holdout_start: string }; verdict: string;
  paper: { opened: boolean; reason: string };
  models: { model: string; policy: string; development: Stats; holdout?: Stats | null; promoted: boolean }[];
  horizons: { h: number; model: string; accuracy: number; brier: number; brier_climatology: number; ece: number }[];
  baselines: { name: string; h: number; net_per_sample: number }[];
  payouts: { payout: number; net_per_trade: number | null; trades: number }[];
  regimes: { regime: string; accuracy: number | null; n: number }[];
  monte_carlo: { probabilities: Record<string, number>; source: string } | null;
};
type TrackStats = { decisions: number; signals: number; wins: number; losses: number; voids: number; net_units: number; accuracy: number | null };
type Data = Omit<GrowthData, "recent"> & {
  enabled: boolean; research: Research | null; heartbeat_ms?: number; last_error?: { error: string } | null;
  service?: { model: string | null; status: string };
  latest?: { decision_ms: number; action: string; reasons: string[]; best: Candidate | null; candidates: Candidate[];
    quality: { status: string; decisive?: number; accuracy?: number | null } };
  shadow?: { decisions: number; holds: number; signals: number; wins: number; losses: number; flats: number; voids: number;
    net_units: number; accuracy: number | null };
  meta?: TrackStats | null;
  adaptive?: TrackStats | null;
  intelligence?: Intelligence | null;
  latest_tracks?: Parameters<typeof Intel>[0]["latest"];
  recent?: { id: number; track: string; decision_ms: number; action: string; symbol: string; horizon: number; p_up: number; ev: number;
    state: string; entry: number | null; exit: number | null; outcome: string | null; result: number | null; void_reason: string | null;
    stakes?: { ledger: string; proposed: number; capital_before: number; applied: number; delta: number | null }[] }[];
};

const time = (ms: number) => new Date(ms).toLocaleTimeString();

export function Predictive({ now }: { now: number }) {
  const { data, error } = usePoll<Data>("/fixed-time/predictive", 5000);
  const growth = usePoll<Growth>("/fixed-time/predictive/growth", 600_000).data;
  const r = data?.research;
  const latest = data?.latest;
  const alive = data?.heartbeat_ms ? now - data.heartbeat_ms < 180_000 : false;
  const best = latest?.best;
  return <div className="stack">
    <ErrorLine error={error} />
    <Card title="Predictive Intelligence · decision now" actions={<Badge tone={alive ? "ok" : "warn"}>{alive ? "Shadow service live" : "Shadow service not reporting"}</Badge>}>
      {!data?.enabled ? <Empty>The predictive shadow service has not written any data yet.</Empty> : <>
        <div className="stats">
          <Stat label="Decision" value={latest?.action ?? "—"} sub={latest ? time(latest.decision_ms) : undefined} />
          <Stat label="Model" value={data.service?.model ?? "none"} sub={`status: ${latest?.quality.status ?? data.service?.status ?? "—"}`} />
          <Stat label="Best candidate" value={best ? `${best.symbol} · ${best.horizon} min · ${best.direction}` : "—"} sub={best?.regime ?? undefined} />
          <Stat label="UP / DOWN / FLAT" value={best ? `${pct(best.p_up * (1 - best.p_flat), 1)} / ${pct(best.p_down * (1 - best.p_flat), 1)} / ${pct(best.p_flat, 1)}` : "—"}
            sub="Calibrated on the last 10 days; not validated by the holdout" />
          <Stat label="Expected value / stake" value={best ? signed(best.ev, 4) : "—"} tone={tone(best?.ev)}
            sub={best ? `conservative ${signed(best.ev_conservative, 4)}` : undefined} />
          <Stat label="Uncertainty" value={pct(best?.uncertainty, 1)} sub="normalised entropy, 100% = coin flip" />
        </div>
        {!!latest?.reasons.length && <ul className="reasons">{latest.reasons.map((x) => <li key={x}>{x}</li>)}</ul>}
        {best?.explanation && <p className="muted">For: {best.explanation.supporting.join(", ") || "—"} · Against: {best.explanation.opposing.join(", ") || "—"}</p>}
        {data.last_error && <p className="error small">Last data error: {data.last_error.error}</p>}
      </>}
    </Card>
    {data?.enabled && <DecisionChart history={data.history} />}
    <EventContractsIntel />
    <IntelligentEntry />
    <PositionManagement />
    <SystemHealth />
    {data?.enabled && <Stage41 s={growth?.stage41} latest={data.latest_tracks} />}
    {data?.enabled && <Intel data={data.intelligence} latest={data.latest_tracks} summary={growth?.stage40} />}
    <Card title="Shadow contracts · real OKX ticks, no money">
      {data?.shadow ? <div className="stats">
        <Stat label="Minutes decided" value={data.shadow.decisions} sub={`${data.shadow.holds} HOLD`} />
        <Stat label="Shadow signals" value={data.shadow.signals} />
        <Stat label="Wins / losses" value={`${data.shadow.wins} / ${data.shadow.losses}`} sub={`${data.shadow.flats} FLAT · ${data.shadow.voids} VOID`} />
        <Stat label="Accuracy" value={pct(data.shadow.accuracy, 1)} sub="break-even 54.05% at 85%" />
        <Stat label="Net, stakes" value={signed(data.shadow.net_units, 2)} tone={tone(data.shadow.net_units)} sub="control: frozen RF 6 min" />
        {data.adaptive && <Stat label="Adaptive track" value={`${data.adaptive.wins} / ${data.adaptive.losses}`}
          sub={`${data.adaptive.signals} signals · ${data.adaptive.voids} VOID · ${pct(data.adaptive.accuracy, 1)}`} />}
        {data.meta && <Stat label="Meta-filter track (E2, 10/15 min)" value={`${data.meta.wins} / ${data.meta.losses}`}
          sub={`${data.meta.signals} signals · ${data.meta.voids} VOID · ${pct(data.meta.accuracy, 1)} · forward test`} />}
      </div> : <Empty>No shadow contracts yet.</Empty>}
      {!!data?.recent?.length && <div className="table-wrap"><table>
        <thead><tr><th>Time</th><th>Track</th><th>Asset</th><th>Min</th><th>Signal</th><th>P(up)</th><th>EV</th><th>Entry</th><th>Settlement</th><th>Result</th></tr></thead>
        <tbody>{data.recent.map((x) => <tr key={x.id}><td>{time(x.decision_ms)}</td><td>{x.track}</td><td>{x.symbol}</td><td>{x.horizon}</td>
          <td>{x.action}</td><td>{pct(x.p_up, 1)}</td><td>{signed(x.ev, 3)}</td><td>{fmt(x.entry, 4)}</td><td>{fmt(x.exit, 4)}</td>
          <td>{x.outcome ? `${x.outcome}${x.void_reason ? ` (${x.void_reason})` : ""}` : x.state}</td></tr>)}</tbody>
      </table></div>}
    </Card>
    {data?.enabled && <><StakeIntelligence data={data} kellyNote={growth?.kelly_note} /><GrowthRoadmap ledgers={data.ledgers} /><Reports windows={data.windows} /></>}
    <Simulator g={growth} micro={data?.microstructure} />
    {r ? <>
      <Card title={`Research verdict · protocol ${r.protocol}`}>
        <p><strong>{r.verdict}</strong></p>
        <p className="muted">History {r.period.start} – {r.period.end}; untouched holdout from {r.period.holdout_start}. Paper account: {r.paper.opened ? "opened" : "not opened"} — {r.paper.reason}</p>
        <div className="table-wrap"><table>
          <thead><tr><th>Model</th><th>Policy</th><th>Dev trades</th><th>Dev accuracy</th><th>Dev net/trade</th><th>Dev PF</th><th>Dev lower 95%</th><th>Holdout net/trade</th><th>Promoted</th></tr></thead>
          <tbody>{r.models.map((m) => <tr key={`${m.model}${m.policy}`}><td>{m.model}</td><td>{m.policy}</td><td>{m.development.trades}</td>
            <td>{pct(m.development.accuracy, 1)}</td><td>{signed(m.development.net_per_trade, 4)}</td><td>{fmt(m.development.profit_factor, 2)}</td>
            <td>{signed(m.development.lower_bound, 4)}</td><td>{m.holdout ? signed(m.holdout.net_per_trade, 4) : "not screened"}</td>
            <td>{m.promoted ? <Badge tone="ok">yes</Badge> : <Badge tone="bad">no</Badge>}</td></tr>)}</tbody>
        </table></div>
      </Card>
      <Card title="Accuracy and calibration by expiry (walk-forward tests)">
        <div className="table-wrap"><table>
          <thead><tr><th>Expiry</th><th>Best model</th><th>Accuracy</th><th>Brier</th><th>Climatology</th><th>Calibration error</th></tr></thead>
          <tbody>{r.horizons.map((h) => <tr key={h.h}><td>{h.h} min</td><td>{h.model}</td><td>{pct(h.accuracy, 2)}</td>
            <td>{fmt(h.brier, 5)}</td><td>{fmt(h.brier_climatology, 5)}</td><td>{pct(h.ece, 2)}</td></tr>)}</tbody>
        </table></div>
      </Card>
      <Card title="Payout sensitivity and Monte Carlo 10 → 100 USDT">
        <div className="stats">{r.payouts.map((p) => <Stat key={p.payout} label={`Payout ${Math.round(p.payout * 100)}%`}
          value={signed(p.net_per_trade, 4)} tone={tone(p.net_per_trade)} sub={`${p.trades} trades · per stake`} />)}</div>
        {r.monte_carlo ? <div className="stats">{Object.entries(r.monte_carlo.probabilities).map(([k, v]) =>
          <Stat key={k} label={k.replace(/_/g, " ")} value={pct(v, 1)} />)}</div> : <Empty>No candidate to simulate.</Empty>}
        {r.monte_carlo && <p className="muted">{r.monte_carlo.source}</p>}
      </Card>
    </> : <Card title="Research"><Empty>The research results are not bundled with this build.</Empty></Card>}
  </div>;
}
