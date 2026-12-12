import { fmt, pct, signed } from "../api";
import { Badge, Card, Empty } from "../components/ui";

type PolicyStats = { trades: number | null; accuracy: number | null; net_per_trade: number | null; profit_factor?: number | null;
  max_drawdown?: number | null; p_holm?: number | null; passed?: boolean | null };
type ModelRow = { model: string; label: string; accuracy: number | null; brier_skill: number | null; logloss: number | null;
  ece: number | null; adaptive: PolicyStats; adaptive_per_minute: PolicyStats; h10: PolicyStats; event_adaptive: PolicyStats;
  index_rules_adaptive: PolicyStats;
  replication?: { accuracy: number | null; brier_skill: number | null; policies: Record<string, PolicyStats> } | null };
type ExecModel = { brier: number; logloss: number; auc: number | null; ece: number;
  keep_06: { kept_share: number; false_rejection_rate: number; failure_share_kept: number | null } };
type VoidKind = { windows: number; okx_fill_in_window: number; share_with_fill: number; median_first_fill_ms: number | null };
type Feasible = { policy: string; risk: string; void: number; payout: number; signals_per_hour: number; expiry_min: number;
  min_accuracy_p100_10pct: number | null; min_accuracy_p100_50pct: number | null; lost_half_at_50pct: number | null };
export type Stage41Summary = {
  protocol: string; digest: string; models: ModelRow[]; nominated: string[]; replication_passed: string[];
  joint_vs_separate: Record<string, { joint_brier: number | null; separate_brier: number | null }>;
  distribution: Record<string, { below_q10: number; below_q90: number; strong_brier: number; strong_brier_climatology: number;
    median_width: number }> | null;
  regimes: { state_share: number[] | null; moe_dominant_expert_by_state: Record<string, number[]> };
  execution: Record<string, ExecModel> | null;
  execution_joint: { decisive_executed_test: number; correlation: number | null; permutation_p_two_sided: number | null;
    win_rate_by_p_execute_tercile: { tercile: number; n: number; win_rate: number | null }[] } | null;
  void_check: Record<string, VoidKind> | null;
  stale: { symbols: Record<string, { stale_share: number; episodes: number; longest_s: number }>;
    episodes_starting_together_on_all_symbols: number } | null;
  sensitivity: { cells: number; feasible_cells_p100_50pct: number; table: Feasible[];
    max_p100_48_at_accuracy_le_0625: number | null } | null;
  fixed_time_rules: { rule: string; laboratory: string; okx_event_contracts: string }[];
  event_contracts?: EventContracts | null;
};
type ExecStats = { candidates: number; executed: number; not_executed_share: number | null; accuracy: number | null;
  ev_per_usdt: number | null; net_usdt_per_1usdt_stake: number; fee_impact?: number; price_impact_vs_050?: number;
  mean_entry_cost?: number; p_lose_half_48h_min_stake?: number };
type EventContracts = { windows_total: number; windows_with_oos_prediction: number; priced_windows: number;
  up_share_all_windows: number; ties_settle_eq_strike: number; disputed: number;
  direction_real_rule: Record<string, { n: number; accuracy: number }>;
  event_contracts: Record<string, ExecStats>; fixed_time_lab_rule: Record<string, ExecStats>;
  lab_void_reasons: Record<string, number>; note: string };
type Latest = import("./PredictiveIntel").Latest;

const Tag = ({ kind }: { kind: "historical" | "independent" | "hypothetical" | "shadow" | "documented" }) =>
  <Badge tone={kind === "shadow" || kind === "independent" ? "ok" : kind === "hypothetical" ? "warn" : "muted"}>{kind}</Badge>;
const EXPERTS = ["trend", "momentum", "volatility", "flow", "structure", "cross"];

export function Stage41({ s, latest }: { s: Stage41Summary | null | undefined; latest: Latest | null | undefined }) {
  const regimes = latest ? Object.values(latest).find((t) => t.regimes)?.regimes : null;
  return <>
    <Card title="Market regime now (stage 38 rule, causal)" actions={<Tag kind="shadow" />}>
      {regimes ? <p>{Object.entries(regimes).map(([k, v]) => `${k}: ${v ?? "—"}`).join(" · ")}</p> : <Empty>No live decision yet.</Empty>}
      <p className="muted small">The HMM regimes and the mixture of experts of stage 41 run live only if they pass the registered
        replication; until then the panel shows the rule-based label of stage 38.</p>
    </Card>
    {!s ? <Card title="Stage 41 · AI model study"><Empty>Stage 41 summary not built yet.</Empty></Card> : <>
      <Card title={`Stage 41 · model comparison (${s.protocol})`} actions={<span><Tag kind="historical" /> <Tag kind="independent" /></span>}>
        <div className="table-wrap"><table>
          <thead><tr><th>Model</th><th>Accuracy</th><th>Brier skill</th><th>Adaptive: trades</th><th>accuracy</th><th>net / stake</th>
            <th>Holm p</th><th>Nominated</th><th>Replication (untouched 2026-01…06)</th></tr></thead>
          <tbody>{s.models.map((m) => {
            const a = m.adaptive;
            const rep = m.replication?.policies?.adaptive;
            return <tr key={m.model}><td>{m.label}</td><td>{pct(m.accuracy, 1)}</td><td>{signed(m.brier_skill, 4)}</td>
              <td>{a.trades ?? "—"}</td><td>{pct(a.accuracy, 1)}</td><td>{signed(a.net_per_trade, 3)}</td>
              <td>{a.p_holm == null ? "—" : fmt(a.p_holm, 3)}</td>
              <td>{s.nominated.some((k) => k.startsWith(m.model + "|")) ? <Badge tone="ok">yes</Badge> : "no"}</td>
              <td>{m.replication ? `${pct(m.replication.accuracy, 1)} · ${rep ? `${rep.trades} trades, ${signed(rep.net_per_trade, 3)}` : "—"}` : "not run"}</td></tr>;
          })}</tbody>
        </table></div>
        <p className="muted small">Development = stage 38 window (already used, not independent). Replication = 150 untouched days
          before it, scored once. Passed replication: {s.replication_passed.length ? s.replication_passed.join(", ") : "none"}.
          Joint vs separate horizons (Brier): {Object.entries(s.joint_vs_separate).map(([h, v]) =>
            `${h} min ${fmt(v.joint_brier, 4)} vs ${fmt(v.separate_brier, 4)}`).join(" · ")}.</p>
      </Card>

      {s.distribution && <Card title="Probabilistic forecast · N1 quantiles and strong moves" actions={<Tag kind="historical" />}>
        <div className="table-wrap"><table>
          <thead><tr><th>Horizon</th><th>Below q10 (ideal 10%)</th><th>Below q90 (ideal 90%)</th><th>Median q10–q90 width, ATR</th>
            <th>P(strong move) Brier vs climatology</th></tr></thead>
          <tbody>{Object.entries(s.distribution).map(([h, d]) => <tr key={h}><td>{h} min</td><td>{pct(d.below_q10, 1)}</td>
            <td>{pct(d.below_q90, 1)}</td><td>{fmt(d.median_width, 2)}</td>
            <td>{fmt(d.strong_brier, 4)} / {fmt(d.strong_brier_climatology, 4)}</td></tr>)}</tbody>
        </table></div>
      </Card>}

      <Card title="Execution intelligence · predicting VOID" actions={<Tag kind="historical" />}>
        {s.execution ? <div className="table-wrap"><table>
          <thead><tr><th>Model</th><th>Brier</th><th>AUC</th><th>Calibration error</th><th>Kept at P ≥ 0.6</th><th>False rejections</th>
            <th>Failures among kept</th></tr></thead>
          <tbody>{Object.entries(s.execution).map(([m, e]) => <tr key={m}><td>{m}</td><td>{fmt(e.brier, 4)}</td><td>{fmt(e.auc, 3)}</td>
            <td>{fmt(e.ece, 3)}</td><td>{pct(e.keep_06.kept_share, 0)}</td><td>{pct(e.keep_06.false_rejection_rate, 0)}</td>
            <td>{pct(e.keep_06.failure_share_kept, 0)}</td></tr>)}</tbody>
        </table></div> : <Empty>No execution study.</Empty>}
        {s.execution_joint && <p className="muted small">Direction vs execution: win rate by P(execute) tercile {s.execution_joint.win_rate_by_p_execute_tercile
          .map((t) => `${pct(t.win_rate, 1)} (n=${t.n})`).join(" / ")}; correlation {fmt(s.execution_joint.correlation, 3)},
          permutation p = {fmt(s.execution_joint.permutation_p_two_sided, 3)}.</p>}
      </Card>

      {s.void_check && <Card title="VOID audit · did OKX record a trade in the window?" actions={<Tag kind="historical" />}>
        <div className="table-wrap"><table>
          <thead><tr><th>Window</th><th>Windows</th><th>With an OKX trade</th><th>Median first trade</th></tr></thead>
          <tbody>{Object.entries(s.void_check).map(([k, v]) => <tr key={k}><td>{k}</td><td>{v.windows}</td>
            <td>{pct(v.share_with_fill, 1)}</td><td>{v.median_first_fill_ms == null ? "—" : `${v.median_first_fill_ms} ms`}</td></tr>)}</tbody>
        </table></div>
        {s.stale && <p className="muted small">Stale order-book seconds: {Object.entries(s.stale.symbols).map(([k, v]) =>
          `${k} ${pct(v.stale_share, 2)} (${v.episodes} episodes, longest ${v.longest_s} s)`).join(" · ")};
          {" "}{s.stale.episodes_starting_together_on_all_symbols} episodes start on all symbols at once (host stalls).</p>}
      </Card>}

      {s.sensitivity && <Card title="10 → 100 USDT in 48 h · where is it mathematically possible?" actions={<Tag kind="hypothetical" />}>
        <p>{s.sensitivity.feasible_cells_p100_50pct} of {s.sensitivity.cells} hypothetical cells reach P(100 USDT in 48 h) ≥ 50%.
          Best P at accuracy ≤ 62.5%: {pct(s.sensitivity.max_p100_48_at_accuracy_le_0625, 2)}.</p>
        <div className="table-wrap"><table>
          <thead><tr><th>Policy</th><th>VOID</th><th>Payout</th><th>Signals / h</th><th>Expiry</th><th>Accuracy for P ≥ 10%</th>
            <th>Accuracy for P ≥ 50%</th><th>Lost half at that point</th></tr></thead>
          <tbody>{s.sensitivity.table.filter((r) => r.payout === .85 && r.expiry_min === 15).map((r) =>
            <tr key={`${r.policy}${r.void}${r.signals_per_hour}`}><td>{r.policy} {r.risk}</td><td>{pct(r.void, 0)}</td>
              <td>{pct(r.payout, 0)}</td><td>{r.signals_per_hour}</td><td>{r.expiry_min} min</td>
              <td>{pct(r.min_accuracy_p100_10pct, 1)}</td><td>{pct(r.min_accuracy_p100_50pct, 1)}</td>
              <td>{pct(r.lost_half_at_50pct, 1)}</td></tr>)}</tbody>
        </table></div>
        <p className="muted small">Hypothetical parameters, 4 000 paths per cell, minimum stake 1 USDT, registered risk limits.
          Not a property of the bot.</p>
      </Card>}

      {s.event_contracts && <EventContractsCard e={s.event_contracts} />}

      <Card title="Laboratory rules vs documented OKX Event Contracts" actions={<Tag kind="documented" />}>
        <div className="table-wrap"><table>
          <thead><tr><th>Rule</th><th>Laboratory (virtual)</th><th>OKX Event Contracts (help pages)</th></tr></thead>
          <tbody>{s.fixed_time_rules.map((r) => <tr key={r.rule}><td>{r.rule}</td><td>{r.laboratory}</td>
            <td>{r.okx_event_contracts}</td></tr>)}</tbody>
        </table></div>
        {s.regimes.state_share && <p className="muted small">HMM state shares on development tests:
          {" "}{s.regimes.state_share.map((x) => pct(x, 0)).join(" / ")}; dominant MoE expert by state:
          {" "}{Object.entries(s.regimes.moe_dominant_expert_by_state).map(([k, v]) =>
            `${k}: ${EXPERTS[v.indexOf(Math.max(...v))]}`).join(" · ")}.</p>}
      </Card>
    </>}
  </>;
}

function EventContractsCard({ e }: { e: EventContracts }) {
  const keys = Object.keys(e.event_contracts);
  const row = (k: string, kind: string, x: ExecStats | undefined) => x && <tr key={kind + k}><td>{k}</td><td>{kind}</td>
    <td>{x.candidates}</td><td>{pct(x.not_executed_share, 1)}</td><td>{pct(x.accuracy, 1)}</td><td>{signed(x.ev_per_usdt, 3)}</td>
    <td>{signed(x.net_usdt_per_1usdt_stake, 2)}</td><td>{x.fee_impact == null ? "—" : signed(-x.fee_impact, 2)}</td>
    <td>{x.mean_entry_cost == null ? "—" : fmt(x.mean_entry_cost, 3)}</td><td>{pct(x.p_lose_half_48h_min_stake, 1)}</td></tr>;
  return <Card title="OKX Event Contracts vs the virtual Fixed Time rule · same windows" actions={<Tag kind="historical" />}>
    <p>{e.windows_total} settled Up/Down contracts archived ({e.disputed} disputed, {e.ties_settle_eq_strike} ties resolved Up,
      Up share {pct(e.up_share_all_windows, 1)}); {e.windows_with_oos_prediction} with an out-of-sample forecast,
      {" "}{e.priced_windows} with the contract's own trades.</p>
    <p className="muted small">Direction under the documented index rule: {Object.entries(e.direction_real_rule).map(([k, v]) =>
      `${k} min ${pct(v.accuracy, 1)} (n=${v.n})`).join(" · ")}</p>
    {keys.length ? <div className="table-wrap"><table>
      <thead><tr><th>Model | policy | expiry</th><th>Execution model</th><th>Candidates</th><th>Not executed</th><th>Accuracy</th>
        <th>EV / USDT</th><th>Net, 1 USDT stakes</th><th>Fees</th><th>Mean entry price</th><th>P(lose half in 48 h)</th></tr></thead>
      <tbody>{keys.flatMap((k) => [row(k, "Event Contracts", e.event_contracts[k]), row(k, "Fixed Time lab", e.fixed_time_lab_rule[k])])}</tbody>
    </table></div> : <Empty>No window with contract prices and a forecast yet.</Empty>}
    <p className="muted small">{e.note} Lab VOID reasons on these windows: {Object.entries(e.lab_void_reasons).map(([k, v]) =>
      `${k} ${v}`).join(" · ") || "—"}. Removing VOID does not by itself make a strategy profitable.</p>
  </Card>;
}
