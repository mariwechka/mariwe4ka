import { useState } from "react";
import type { SeriesMarker, UTCTimestamp } from "lightweight-charts";
import { CandleChart, LineChart, type Candle } from "../components/charts";
import { Card, Empty, ErrorLine, Stat } from "../components/ui";
import { fmt, pct, signed } from "../api";
import { usePoll } from "../hooks";

const SCALE = 1_000_000;
const DISPLAY = { ema21: true, ema50: true, bb_up: true, bb_lo: true, vwap: true, levels: true };
const label = (v: string) => v.replaceAll("_", " ");
const time = (ms?: number | null) => ms == null ? "—" : new Date(ms).toLocaleTimeString();

type Bet = {
  id: number; account: string; symbol: string; minutes: number; direction: string; stake: number; payout: number;
  model: string; regime: string; state: string; entry?: number | null; entry_ms?: number | null;
  expires_ms?: number | null; exit?: number | null; exit_ms?: number | null; outcome?: string | null;
  pnl?: number | null; balance_after?: number | null; void_reason?: string | null;
  explanation: { basis: string; expected_value: number | null; uncertainty: number | null;
    probabilities: Record<string, number> | null; supporting: Record<string, number>;
    opposing: Record<string, number>; rejected: Record<string, string>;
    lower_rank: { symbol: string; minutes: number; direction: string }[] };
};
type ShadowDecision = {
  version: string; directions: Record<string, string>; scores: Record<string, number>;
  issued_ms: number;
  minutes: number | null; persistence: number; ranks: Record<string, number>; regime: string;
  scales: Record<string, number>; book: { imbalance_1: number; imbalance_3: number; mean_imbalance_5: number; samples: number };
  flow: number; cvd: number;
};
type AdaptivePolicy = {
  direction: string; minutes: number | null; method?: string; reason: string; rank_method?: string;
  persistence_minutes?: number; supports?: string[]; opposes?: string[];
  horizons?: Record<string, { persistence_rank: number; ev: number | null;
    probabilities: Record<string, number> | null }>;
};
type AdaptiveDecision = {
  version: string; issued_ms: number; regime: string; hold?: string; chosen: string[];
  policies: Record<string, AdaptivePolicy>; selected_assets: Record<string, string | null>; priority?: string[];
  evidence?: { rsi: number; bar_1m: number; bar_5m: number; bar_15m: number;
    tech: { adx?: number; macd?: number; volume_ratio?: number; support?: number; resistance?: number } };
};
type AdaptiveEvaluation = {
  common: number; opportunities: number; calibrated_keys: number; deterioration?: boolean | null;
  metrics: Record<string, { wins: number; losses: number; flat: number; void: number; hold: number;
    busy: number; net: number; drawdown: number; per_opportunity: number | null;
    per_decisive: number | null; max_loss_run: number; unavailable: number }>;
  paired: Record<string, { "30m": { informative: number; adjusted_p: number | null } }>;
};
type ExecutionBet = Bet & {
  reference: number; decision_ms: number; decision_to_entry_ms?: number; entry_lag?: number;
  entry_move_bps?: number; shadow_outcome?: string; shadow_exit?: number;
  control_outcome?: string; control_price?: number; control_pnl?: number;
  explanation: Bet["explanation"] & { method: string; policy: string };
};
type ExecutionAccount = {
  id: string; balance: number; reserved: number; net: number; wins: number; losses: number; max_dd: number;
  voids: number; flats: number; skipped: number; stopped: number;
};
type ExecutionStats = {
  decisions: Record<string, number>; informative_blocks: number; accuracy_interval?: [number, number];
  shadow: { n: number; changed_directional_outcome: number; shadow_wins: number; execution_wins: number };
  settlement_control: { available: number; void: number; different_outcome: number; recovered_primary_void: number;
    counterfactual_net: number };
  delay: Record<string, { n: number; wins: number; losses: number; net: number; mean_move_bps: number }>;
  breakdown: Record<string, { bets: number; wins: number; losses: number; void: number; net: number }>;
};
type ExecutionData = {
  accounts: ExecutionAccount[]; bets: ExecutionBet[]; calibrated_keys: number;
  latest: Record<string, { state: string; reason: string; symbol?: string }>;
  analysis?: Record<string, ExecutionStats>;
  calibration_eta?: { observed_days: number; floor_days_from_empty: number; minimum_rate_per_day: number;
    keys: Record<string, { blocks: number; per_day?: number; meets_window_capacity?: boolean; days_from_empty?: number }> };
};
type LabData = {
  enabled: boolean; at_ms: number;
  chart?: { price: number; regime: string; candles: Candle[]; technical: { support?: number; resistance?: number; rsi?: number; adx?: number; candle_patterns?: string[] };
    micro: { spread: number; depth_quote: number; imbalance: number; flow: number } };
  decisions: Record<string, { reason?: string; rejected?: Record<string, string> }>;
  accounts: { id: string; balance: number; reserved: number; payout: number; stake: number; net: number; max_dd: number;
    closed: number; wins: number; losses: number; flats: number; voids: number; profit_factor?: number; stopped: number }[];
  bets: Bet[]; models: { active?: number; ready?: number }; horizons: { minutes: number; forecasts: number; scored: number; correct: number; voids: number }[];
  reports: { kind: string; latest: number }[]; backup?: { at_ms: number; integrity: string };
  void_reasons?: { reason: string; count: number }[];
  last_shadow?: ShadowDecision;
  last_adaptive?: AdaptiveDecision;
  adaptive_research?: AdaptiveEvaluation;
  active_execution?: ExecutionData;
  shadow?: { opportunities: number; metrics: Record<string, {
    wins: number; losses: number; flat: number; void: number; hold: number; net: number
  }>; paired: Record<string, { nonzero_blocks: number; adjusted_sign_p: number | null }> };
};

export function FixedLab({ symbol, now }: { symbol: string; now: number }) {
  const { data, error } = usePoll<LabData>(`/fixed-time/lab?symbol=${symbol}`, 3000);
  const [account, setAccount] = useState("adaptive");
  if (!data?.enabled) return <><ErrorLine error={error} /><Empty>Waiting for the active Paper laboratory.</Empty></>;
  const chart = data.chart;
  const shadow = data.last_shadow;
  const selected = data.accounts.find((r) => r.id === account);
  const history = data.bets.filter((b) => b.account === account);
  const last = history.find((b) => b.state === "open" || b.state === "closed");
  const decision = data.decisions[account];
  const priced = chart && now - data.at_ms < 20_000 ? chart.price : null;
  const active = data.bets.filter((b) => b.state === "open");
  const shown = new Set(chart?.candles.map((c) => c.t) ?? []);
  const markers: SeriesMarker<UTCTimestamp>[] = [];
  for (const row of history.filter((r) => r.symbol === symbol)) {
    for (const [stamp, exit] of [[row.entry_ms, false], [row.exit_ms, true]] as const) {
      if (stamp == null) continue;
      const candle = Math.floor(stamp / 60_000) * 60;
      if (shown.has(candle)) markers.push({ time: candle as UTCTimestamp, position: exit ? "aboveBar" : "belowBar",
        shape: exit ? "circle" : row.direction === "UP" ? "arrowUp" : "arrowDown",
        color: exit ? (row.pnl ?? 0) > 0 ? "#3fb68b" : (row.pnl ?? 0) < 0 ? "#e5534b" : "#8b97a8" : "#58a6ff" });
    }
  }
  markers.sort((a, b) => a.time - b.time);
  const balanceCurve = [...history].reverse().flatMap((row) => row.balance_after != null && row.exit_ms
    ? [{ t: new Date(row.exit_ms).toISOString(), v: row.balance_after / SCALE }] : []);

  return <>
    <ErrorLine error={error} />
    <Card title="Active Paper laboratory · unvalidated strategies">
      <div className="stats">
        <Stat label="Market" value={symbol} /><Stat label="Current price" value={fmt(priced, 4)} />
        <Stat label="Regime" value={label(chart?.regime ?? "unknown")} />
        <Stat label="RSI / ADX" value={`${fmt(chart?.technical.rsi, 1)} / ${fmt(chart?.technical.adx, 1)}`} />
        <Stat label="Spread / book imbalance" value={`${pct(chart?.micro.spread, 4)} / ${pct(chart?.micro.imbalance, 1)}`} />
      </div>
      {chart?.candles.length ? <CandleChart candles={chart.candles} show={DISPLAY} marks={markers} levels={
        [chart.technical.support, chart.technical.resistance].flatMap((v) => v == null ? [] : [{ price: v, touches: 1 }])
      } /> : <Empty>Waiting for exchange candles.</Empty>}
    </Card>
    <Card title="Decision and execution">
      <label>Research account<select value={account} onChange={(e) => setAccount(e.target.value)}>
        {data.accounts.map((a) => <option key={a.id} value={a.id}>{label(a.id)}</option>)}
      </select></label>
      <div className="stats">
        <Stat label="Available balance" value={fmt(selected ? selected.balance / SCALE : null, 4)} />
        <Stat label="Maximum drawdown" value={pct(selected?.max_dd)} />
        <Stat label="Realized P&L" value={selected ? signed(selected.net / SCALE, 4) : "—"} />
        <Stat label="Last decision" value={last ? `${last.symbol} · ${last.direction} · ${last.minutes}m` : "HOLD"} />
        <Stat label="Model" value={last?.model ?? "—"} />
        <Stat label="Expected value" value={pct(last?.explanation.expected_value)} />
        <Stat label="UP / DOWN / FLAT" value={`${pct(last?.explanation.probabilities?.UP)} / ${pct(last?.explanation.probabilities?.DOWN)} / ${pct(last?.explanation.probabilities?.FLAT)}`} />
        <Stat label="Uncertainty" value={pct(last?.explanation.uncertainty)} />
        <Stat label="Remaining" value={last?.state === "open" && last.expires_ms ? `${Math.max(0, Math.ceil((last.expires_ms - now) / 1000))}s` : "—"} />
      </div>
      {last && <><p>{last.explanation.basis} · {label(last.regime)} · entry {fmt(last.entry, 4)} at {time(last.entry_ms)} · expires {time(last.expires_ms)}
        {" · "}stake {fmt(last.stake / SCALE)} USDT · payout {last.payout}%</p>
        <details><summary>Evidence on entry</summary>
          <p>Supporting · {Object.entries(last.explanation.supporting).map(([k, v]) => `${label(k)} ${signed(v)}`).join(" · ") || "—"}</p>
          <p>Opposing · {Object.entries(last.explanation.opposing).map(([k, v]) => `${label(k)} ${signed(v)}`).join(" · ") || "—"}</p>
          <p>Lower ranked · {last.explanation.lower_rank.map((x) => `${x.symbol} ${x.direction} ${x.minutes}m`).join(" · ") || "—"}</p>
        </details>
      </>}
      {decision?.reason && <p>{decision.reason}</p>}
      {Object.entries(decision?.rejected ?? {}).map(([k, reason]) => <p key={k}>{k} · {reason}</p>)}
      {balanceCurve.length > 1 && <LineChart points={balanceCurve} height={150} />}
    </Card>
    <Card title="Active positions and recent outcomes">
      <div className="table-wrap"><table>
        <thead><tr><th>Account</th><th>Asset</th><th>Direction</th><th>Minutes</th><th>Entry</th><th>Expiry</th><th>Exit</th><th>Result</th></tr></thead>
        <tbody>{[...active, ...data.bets.filter((b) => b.state !== "open").slice(0, 16)].map((b) =>
          <tr key={b.id}><td>{label(b.account)}</td><td>{b.symbol}</td><td>{b.direction}</td><td>{b.minutes}</td>
            <td>{fmt(b.entry, 4)}</td><td>{time(b.expires_ms)}</td><td>{fmt(b.exit, 4)}</td>
            <td>{b.outcome ?? b.state}{b.void_reason ? ` · ${label(b.void_reason)}` : ""}
              {b.pnl != null ? ` · ${signed(b.pnl / SCALE, 4)}` : ""}</td></tr>)}</tbody>
      </table></div>
    </Card>
    <Card title="Strategy scoreboard">
      <p>Capital {fmt(data.accounts.reduce((sum, r) => sum + r.balance + r.reserved, 0) / SCALE, 4)} USDT
        {" · "}{data.models.active ?? 0} calibrated model slots
        {" · "}backup {data.backup ? time(data.backup.at_ms) : "pending"}</p>
      <div className="table-wrap"><table>
        <thead><tr><th>Algorithm</th><th>Capital</th><th>Net</th><th>Win / Loss</th><th>FLAT / VOID</th><th>PF</th><th>Drawdown</th></tr></thead>
        <tbody>{data.accounts.map((r) => <tr key={r.id}><td>{label(r.id)}{r.stopped === 2 ? " · shadow (owner)" : r.stopped ? " · stopped" : ""}</td>
          <td>{fmt((r.balance + r.reserved) / SCALE, 4)}</td><td>{signed(r.net / SCALE, 4)}</td>
          <td>{r.wins} / {r.losses}</td><td>{r.flats} / {r.voids}</td><td>{fmt(r.profit_factor)}</td><td>{pct(r.max_dd)}</td></tr>)}</tbody>
      </table></div>
      <details><summary>Forecasts by horizon · {symbol}</summary>
        {data.horizons.map((h) => <p key={h.minutes}>{h.minutes}m · {h.forecasts} issued · {h.correct}/{h.scored} correct · {h.voids} VOID</p>)}
      </details>
      {!!data.void_reasons?.length && <details><summary>Technical refunds</summary>
        {data.void_reasons.map((row) => <p key={row.reason}>{label(row.reason)} · {row.count}</p>)}
      </details>}
    </Card>
    <Card title="Prospective shadow research">
      {shadow ? <>
        <div className="stats">
          <Stat label="Last recorded direction" value={shadow.directions.combined} />
          <Stat label="Selected horizon" value={shadow.minutes == null ? "HOLD" : `${shadow.minutes}m`} />
          <Stat label="Observed at" value={time(shadow.issued_ms)} />
          <Stat label="Regime" value={label(shadow.regime)} />
          <Stat label="Calibrated probability" value="Unavailable" />
        </div>
        <details><summary>Observed evidence and horizon comparison · {shadow.version}</summary>
          <p>{Object.entries(shadow.scales).map(([key, value]) => `${label(key)} ${signed(value)}`).join(" · ")}</p>
          <p>Book imbalance 1 / 3 / persistent 5 · {pct(shadow.book.imbalance_1)} / {pct(shadow.book.imbalance_3)}
            {" / "}{pct(shadow.book.mean_imbalance_5)} · {shadow.book.samples} observations · flow {pct(shadow.flow)}</p>
          <p>{Object.entries(shadow.scores).map(([key, value]) => `${label(key)} ${signed(value)} ${shadow.directions[key]}`).join(" · ")}</p>
          <p>Registered persistence {shadow.persistence}m · {Object.entries(shadow.ranks).map(([h, rank]) =>
            `${h}m ${fmt(rank, 3)}`).join(" · ")}</p>
        </details>
      </> : <Empty>Waiting for a fresh book and sufficient closed-bar context.</Empty>}
      {data.shadow?.opportunities ? <>
        <p>{data.shadow.opportunities} common observations with all eleven labels mature · last 24h</p>
        <div className="table-wrap"><table>
          <thead><tr><th>Rule</th><th>Win / Loss</th><th>FLAT / VOID</th><th>HOLD</th><th>Net stake units</th></tr></thead>
          <tbody>{Object.entries(data.shadow.metrics).map(([name, row]) => <tr key={name}><td>{label(name)}</td>
            <td>{row.wins} / {row.losses}</td><td>{row.flat} / {row.void}</td><td>{row.hold}</td>
            <td>{signed(row.net)}</td></tr>)}</tbody>
        </table></div>
        <p>Paired time-block tests · {Object.entries(data.shadow.paired).map(([key, value]) =>
          `${label(key)} ${value.adjusted_sign_p == null ? `${value.nonzero_blocks} informative blocks` : `adjusted p ${fmt(value.adjusted_sign_p, 3)}`}`).join(" · ")}</p>
      </> : <Empty>Common evaluation starts after the 15-minute horizon matures.</Empty>}
    </Card>
    {data.active_execution && <ExecutionResearch data={data.active_execution} now={now} symbol={symbol} chart={chart} />}
    <AdaptiveResearch decision={data.last_adaptive} results={data.adaptive_research} />
  </>;
}

function ExecutionResearch({ data, now, symbol, chart }: {
  data: ExecutionData; now: number; symbol: string; chart?: LabData["chart"];
}) {
  const [policy, setPolicy] = useState("adaptive_paper_A");
  const account = data.accounts.find((row) => row.id === policy);
  const history = data.bets.filter((row) => row.account === policy);
  const active = history.find((row) => row.state === "open" || row.state === "queued");
  const selected = active ?? history.find((row) => row.state === "closed") ?? history[0];
  const status = data.latest[policy];
  const audit = data.analysis?.[policy];
  return <Card title="A/B/C active Paper · separate experimental accounts">
    <div className="table-wrap"><table>
      <thead><tr><th>Policy</th><th>Equity / reserved</th><th>Net USDT</th><th>Win / loss</th><th>Accuracy</th>
        <th>FLAT / VOID</th><th>Drawdown</th><th>State</th></tr></thead>
      <tbody>{data.accounts.map(row => <tr key={row.id}><td>{row.id.slice(-1)}</td>
        <td>{fmt((row.balance + row.reserved) / SCALE, 4)} / {fmt(row.reserved / SCALE, 2)}</td>
        <td>{signed(row.net / SCALE, 4)}</td><td>{row.wins} / {row.losses}</td>
        <td>{pct(row.wins + row.losses ? row.wins / (row.wins + row.losses) : null)}</td>
        <td>{row.flats} / {row.voids}</td><td>{pct(row.max_dd)}</td>
        <td>{row.stopped === 2 ? "shadow (owner)" : row.stopped ? "risk stop" : label(data.latest[row.id]?.state ?? "waiting")}</td></tr>)}</tbody>
    </table></div>
    <label>Active execution policy <select value={policy} onChange={event => setPolicy(event.target.value)}>
      <option value="adaptive_paper_A">A · chart</option>
      <option value="adaptive_paper_B">B · chart + flow</option>
      <option value="adaptive_paper_C">C · regime selector</option>
    </select></label>
    <div className="stats">
      <Stat label="Available USDT" value={fmt(account ? account.balance / SCALE : null, 4)} />
      <Stat label="Expires in" value={active?.expires_ms ? `${Math.max(0, Math.ceil((active.expires_ms - now) / 1000))}s`
        : active ? "waiting for entry tick" : "—"} />
      <Stat label="Calibrated keys" value={data.calibrated_keys} />
      <Stat label="Decision to entry" value={selected?.decision_to_entry_ms == null ? "—" : `${selected.decision_to_entry_ms} ms`} />
    </div>
    <p>{status ? `${label(status.state)} · ${status.reason}` : "Waiting for the next decision."}</p>
    {selected && <><p>{selected.symbol} · {selected.direction} · {selected.minutes}m · {label(selected.explanation.method)}
      {" · "}{selected.explanation.basis}</p>
      <details><summary>Evidence and compared expiries</summary>
        <p>Supports · {Object.entries(selected.explanation.supporting).map(([k, v]) => `${label(k)} ${signed(v)}`).join(" · ") || "—"}</p>
        <p>Opposes · {Object.entries(selected.explanation.opposing).map(([k, v]) => `${label(k)} ${signed(v)}`).join(" · ") || "—"}</p>
        <p>{selected.explanation.lower_rank.map(row => `${row.minutes}m`).join(" · ")}</p>
      </details></>}
    {!!chart?.candles.length && <details><summary>Live chart · {symbol}</summary>
      <CandleChart candles={chart.candles} show={DISPLAY} levels={[chart.technical.support, chart.technical.resistance]
        .flatMap(v => v == null ? [] : [{ price: v, touches: 1 }])} />
    </details>}
    {!!history.length && <div className="table-wrap"><table>
      <thead><tr><th>Asset / decision</th><th>Side / expiry</th><th>Signal / entry / exit</th><th>Entry move</th>
        <th>Paper result</th><th>Signal-time shadow</th><th>Pre-expiry shadow</th></tr></thead>
      <tbody>{history.slice(0, 30).map(row => <tr key={row.id}><td>{row.symbol} · {time(row.decision_ms)}</td>
        <td>{row.direction} · {row.minutes}m · {time(row.expires_ms)}</td>
        <td>{fmt(row.reference, 4)} / {fmt(row.entry, 4)} / {fmt(row.exit, 4)}</td><td>{fmt(row.entry_move_bps)} bp</td>
        <td>{row.outcome ?? row.state}{row.void_reason ? ` · ${label(row.void_reason)}` : ""}
          {row.pnl == null ? "" : ` · ${signed(row.pnl / SCALE, 4)}`}</td>
        <td>{row.shadow_outcome ?? "—"} · {fmt(row.shadow_exit, 4)}</td>
        <td>{row.control_outcome ?? "—"} · {fmt(row.control_price, 4)}</td></tr>)}</tbody>
    </table></div>}
    {audit && <details><summary>Execution statistics and matched comparisons</summary>
      <p>{Object.entries(audit.decisions).map(([key, count]) => `${label(key)} ${count}`).join(" · ")}</p>
      <p>Paired directional outcomes {audit.shadow.n} · changed {audit.shadow.changed_directional_outcome}
        {" · "}shadow wins {audit.shadow.shadow_wins} · executed wins {audit.shadow.execution_wins}</p>
      <p>Pre-expiry control · available {audit.settlement_control.available} · VOID {audit.settlement_control.void}
        {" · "}counterfactual net {signed(audit.settlement_control.counterfactual_net / SCALE, 4)} USDT</p>
      <p>{audit.informative_blocks} informative blocks · {audit.accuracy_interval ?
        audit.accuracy_interval.map(v => pct(v)).join(" – ") : "confidence interval pending"}</p>
      {Object.entries(audit.delay).map(([band, row]) => <p key={band}>{band} · {row.n} closed · {row.wins}/{row.losses}
        {" · "}mean entry move {fmt(row.mean_move_bps)} bp · net {signed(row.net / SCALE, 4)} USDT</p>)}
      {Object.entries(audit.breakdown).map(([key, row]) => <p key={key}>{label(key)} · {row.wins}/{row.losses}
        {" · "}VOID {row.void} · net {signed(row.net / SCALE, 4)} USDT</p>)}
    </details>}
    {data.calibration_eta && <details><summary>Calibration collection by regime, method, direction and horizon</summary>
      <p>{fmt(data.calibration_eta.observed_days, 2)} observed days · theoretical minimum {data.calibration_eta.floor_days_from_empty} calendar days
        {" · "}required rate {fmt(data.calibration_eta.minimum_rate_per_day)} blocks/day for each key</p>
      {Object.entries(data.calibration_eta.keys).map(([key, row]) => <p key={key}>{label(key)}
        {" · "}{row.blocks} blocks · {row.per_day == null ? "rate pending" :
          row.meets_window_capacity ? `about ${fmt(row.days_from_empty, 1)} days from empty` : "below the fixed window rate"}</p>)}
    </details>}
  </Card>;
}

function AdaptiveResearch({ decision, results }: { decision?: AdaptiveDecision; results?: AdaptiveEvaluation }) {
  const chosen = decision?.policies.C;
  const estimate = chosen?.minutes ? chosen.horizons?.[chosen.minutes] : null;
  const evidence = decision?.evidence;
  return <Card title="Adaptive selector · shadow estimates">
    {decision ? <>
      <div className="stats">
        <Stat label="Last observation" value={time(decision.issued_ms)} />
        <Stat label="Regime" value={label(decision.regime)} />
        <Stat label="Policy C selects" value={decision.selected_assets.C ?? "HOLD"} />
        <Stat label="Local direction / method" value={`${chosen?.direction ?? "HOLD"} / ${label(chosen?.method ?? "unavailable")}`} />
        <Stat label="Expiry and estimated EV" value={`${chosen?.minutes == null ? "—" : `${chosen.minutes}m`} / ${pct(estimate?.ev)}`} />
        <Stat label="UP / DOWN / FLAT" value={`${pct(estimate?.probabilities?.UP)} / ${pct(estimate?.probabilities?.DOWN)} / ${pct(estimate?.probabilities?.FLAT)}`} />
      </div>
      <p>{decision.version} · {decision.hold ?? chosen?.reason}
        {chosen?.rank_method && ` · ${label(chosen.rank_method)} · persistence ${chosen.persistence_minutes}m`}</p>
      <details><summary>Decision evidence and alternatives</summary>
        {evidence && <p>Closed bars 1 / 5 / 15m · {pct(evidence.bar_1m)} / {pct(evidence.bar_5m)} / {pct(evidence.bar_15m)}
          {" · "}RSI {fmt(evidence.rsi)} · ADX {fmt(evidence.tech.adx)} · MACD {fmt(evidence.tech.macd)}
          {" · "}support {fmt(evidence.tech.support)} · resistance {fmt(evidence.tech.resistance)}</p>}
        <p>Regime priority · {decision.priority?.map(label).join(" / ") || "—"}</p>
        <p>Supports · {chosen?.supports?.map(label).join(", ") || "—"} · Opposes · {chosen?.opposes?.map(label).join(", ") || "—"}</p>
        {Object.entries(decision.policies).map(([name, row]) => <p key={name}>
          {name} · {decision.selected_assets[name] ?? "HOLD"} · local {row.direction} {row.minutes ?? "—"}m · {row.reason}</p>)}
        <p>{Object.entries(chosen?.horizons ?? {}).map(([minute, row]) =>
          `${minute}m ${row.ev == null ? fmt(row.persistence_rank, 3) : pct(row.ev)}`).join(" · ")}</p>
      </details>
    </> : <Empty>Waiting for a fresh registered observation.</Empty>}
    <p>{results?.common ?? 0} common mature observations · {results?.opportunities ?? 0} mature scans
      {" · "}{results?.calibrated_keys ?? 0} calibrated keys</p>
    {results?.deterioration != null && <p>Chart quality change · {results.deterioration ? "deterioration flagged" : "within comparison threshold"}</p>}
    {!!results?.opportunities && <details><summary>Mature shadow results by rule and horizon</summary>
      <div className="table-wrap"><table>
        <thead><tr><th>Rule</th><th>Correct / decisive</th><th>FLAT / VOID</th><th>HOLD / busy / unavailable</th>
          <th>Net / opportunity / decisive</th><th>Drawdown / loss run</th></tr></thead>
        <tbody>{Object.entries(results.metrics).map(([name, row]) => <tr key={name}><td>{label(name)}</td>
          <td>{row.wins} / {row.wins + row.losses}</td><td>{row.flat} / {row.void}</td>
          <td>{row.hold} / {row.busy} / {row.unavailable}</td>
          <td>{signed(row.net)} / {fmt(row.per_opportunity)} / {fmt(row.per_decisive)}</td>
          <td>{pct(row.drawdown)} / {row.max_loss_run}</td></tr>)}</tbody>
      </table></div>
      <p>Paired 30-minute comparison · {Object.entries(results.paired).map(([name, val]) =>
        `${label(name)} ${val["30m"].adjusted_p == null ? `${val["30m"].informative} blocks` : fmt(val["30m"].adjusted_p, 3)}`).join(" · ")}</p>
    </details>}
  </Card>;
}
