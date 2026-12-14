import { fmt, pct, signed } from "../api";
import { LineChart } from "../components/charts";
import { Badge, Card, Stat } from "../components/ui";

type Forecast = {
  model: string; lane: string; symbol?: string; direction?: string; probability?: number | null;
  horizon?: number; series?: string; remaining_s?: number; regime?: string; ev?: number;
  suggested_usdt?: number; source_ms?: number | null; available: boolean; reason: string;
};
export type Experiment46 = {
  rules: { initial_azn: number; initial_usdt: number; minimum_usdt: number; minimum_capital_usdt: number };
  started_at: string; ends_at: string; observed_at: string; active: boolean; max_stake_usdt: number;
  balance_usdt: number; balance_azn: number; net_usdt: number; net_return: number; fees_usdt: number;
  trades: number; wins: number; losses: number; win_rate: number | null; profit_factor: number | null;
  max_drawdown: number; open_positions: number; holds: number; observed_slots: number; expected_slots: number;
  latest: Forecast[]; refusal_reasons: Record<string, number>;
  targets: { azn: number; reached_at: string | null }[];
  history: { at_ms: number; azn: number }[];
  checkpoints: { hour: number; holds: number; trades: number; balance_azn: number; cutoff: string }[];
};

const REASON: Record<string, string> = {
  capital_cap_below_minimum: "R1 cap below 1 USDT",
  data_unavailable: "No usable forecast in this sample",
  registered_filter_excludes: "Registered filter excludes the signal",
  no_experiment_position: "No experiment position to manage",
};
const label = (reason: string) => REASON[reason] ?? reason;
const baku = (value: string | number) => new Date(value).toLocaleString("en-GB", { timeZone: "Asia/Baku" });
const hours = (ms: number) => `${fmt(Math.max(0, ms) / 3600000, 1)} h`;
const price = (n: number | undefined | null, digits = 2) => n == null ? "—" : fmt(n, digits);

export function CapitalExperiment({ state }: { state?: Experiment46 | null }) {
  if (!state) return null;
  const start = Date.parse(state.started_at);
  const end = Date.parse(state.ends_at);
  const now = Math.min(Date.now(), end);
  return <Card title="10 AZN Capital Growth Experiment" actions={<Badge tone="warn">VIRTUAL ONLY</Badge>}>
    <p className="small muted">{state.active ? "Sampling live shadow forecasts" : "Observation window complete"} ·
      R1 cap {price(state.max_stake_usdt, 4)} USDT · minimum {state.rules.minimum_usdt} USDT ·
      theoretical floor {state.rules.minimum_capital_usdt} USDT</p>
    <div className="stats">
      <Stat label="Starting balance" value={`${price(state.rules.initial_azn)} AZN`} sub={`${price(state.rules.initial_usdt, 5)} USDT`} />
      <Stat label="Current balance" value={`${price(state.balance_azn)} AZN`} sub={`${price(state.balance_usdt, 5)} USDT`} />
      <Stat label="Net return" value={`${signed(state.net_usdt, 2)} USDT`} sub={pct(state.net_return)} />
      <Stat label="Trades / HOLD cycles" value={`${state.trades} / ${state.holds}`} sub={`${state.observed_slots} of ${state.expected_slots} observation slots`} />
      <Stat label="Wins / losses" value={`${state.wins} / ${state.losses}`} sub={`Win rate ${pct(state.win_rate)}`} />
      <Stat label="Profit factor" value={price(state.profit_factor)} sub={`Maximum drawdown ${pct(state.max_drawdown)}`} />
      <Stat label="Open positions" value={state.open_positions} sub={`Fees ${price(state.fees_usdt)} USDT`} />
      <Stat label="Elapsed / remaining" value={`${hours(now - start)} / ${hours(end - now)}`}
        sub={`Latest sample ${baku(state.observed_at)} (Baku)`} />
    </div>
    <LineChart points={state.history.map(p => ({ t: new Date(p.at_ms).toISOString(), v: p.azn }))} height={160} />
    <p className="muted small">Capital in AZN at the registered conversion reference.</p>
    <ul className="small">{state.targets.map(target => <li key={target.azn}>{target.azn} AZN · {target.reached_at
      ? `reached ${baku(target.reached_at)}` : `${pct(state.balance_azn / target.azn, 1)} of target`}</li>)}</ul>
    <div className="table-wrap"><table>
      <thead><tr><th>Forecast</th><th>Asset</th><th>Side</th><th>Expiry</th><th>Probability</th><th>Regime</th><th>Source time (Baku)</th><th>HOLD reason</th></tr></thead>
      <tbody>{state.latest.map(row => <tr key={row.model}>
        <td>{row.model} <small className="muted">{row.lane}</small></td>
        <td>{row.available ? row.symbol ?? "—" : "—"}</td><td>{row.available ? row.direction ?? "—" : "—"}</td>
        <td>{row.horizon != null ? `${row.horizon} min` : row.series?.split("-").at(-1) ?? "—"}</td>
        <td>{row.available ? pct(row.probability) : "—"}</td><td>{row.regime ?? "—"}</td>
        <td>{row.source_ms ? baku(row.source_ms) : "—"}</td><td>{label(row.reason)}</td>
      </tr>)}</tbody>
    </table></div>
    <p className="small muted">{Object.entries(state.refusal_reasons).map(([k, v]) => `${label(k)} · ${v}`).join(" / ")}</p>
    {state.checkpoints.length > 0 && <ul className="small">{state.checkpoints.map(report =>
      <li key={report.hour}>{report.hour} h · {price(report.balance_azn)} AZN · {report.trades} trades · {report.holds} HOLD</li>)}</ul>}
  </Card>;
}
