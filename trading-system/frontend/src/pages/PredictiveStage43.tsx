import { fmt, pct, signed } from "../api";
import { Badge, Card, Empty, ErrorLine, Stat } from "../components/ui";
import { usePoll } from "../hooks";

type Check = { inst: string; d: number; cls: string; tau_s: number | null; p_up: number | null; side: string | null;
  cost: number | null; band: string | null; ev_share: number | null; ev_cons_worst: number | null; roi: number | null;
  profit_to_risk: number | null; ev_per_min: number | null; action: string; reasons?: string[];
  reversal_prob?: number | null; remaining_s: number };
type Model = { decisions?: number; hold?: number; unique_events?: number | null; wins?: number; accuracy?: number | null;
  net_units?: number; net_usdt?: number; max_drawdown_units?: number; max_drawdown?: number; void?: number;
  data_unavailable?: number; unit?: string; note?: string; brier_R1?: number; brier_market?: number };
type Boot = { mean: number; ci90: [number, number]; p_le_0: number } | null;
type Cell = { trades: number; accuracy: number | null; mean_cost: number | null; net_per_usdt: Boot };
type Policy = { primary: Cell; settlement_2pct: Cell; taker_double: Cell };
type Status43 = { protocol: string; generated_ms: number; latest: Check[]; hold_reasons_24h: Record<string, number>;
  counts: Record<string, number>; validation: string;
  timing: Record<string, { checks: number; enter: number | null; mean_ev_cons: number | null }>;
  ledger: { capital: number; peak: number; start: number; milestones: Record<string, number>; note: string };
  decisions: { inst: string; side: string; cls: string; band: string; p: number; cost: number; stake: number;
    status: string; net: number | null }[];
  growth?: { trades: number; signals_per_hour: number | null; status: string; mean_net_per_usdt?: number;
    hours_to_target_at_mean?: number };
  models?: Record<string, Model>;
  micro?: Record<string, { imb5: number; microprice_gap_bp: number; trade_imbalance: number; cvd_z: number;
    spread_bp: number; book_updates_30s: number; age_s: number }>;
  e34?: { ready: boolean; days_left: number; required_days: number; leakage_probe_ok: boolean | string | null;
    symbols: Record<string, { days: number; coverage: number; stale_share: number; progress: number }> };
  ec42?: { "5MIN"?: { confirmation_contracts: number; required: number }; "15MIN"?: { confirmation_contracts: number;
    required: number }; ready?: boolean };
  ec42_validation?: string;
  confirmation_progress?: { engine_trades: number; required_trades: number; contracts: number; required_contracts: number };
  infra?: { disk_free_gb: number; postgres_backup_age_h: number | null; clock_offset_ms: number | string;
    watchdog: { age_min: number; problems: string } | null; load: number;
    websocket: { last_book_age_s: number | null; index_delivery_lag_ms_mean_300: number | null;
      quality: { reconnects: number; errors: number } | null } };
  errors: { ms: number; error: string }[] };
type Study43 = { protocol: string; mode: string; contracts: number; fresh_checkpoints: number;
  price_bands: Record<string, { n: number; win_freq?: number; mean_cost?: number; market_gap?: number; per_hour?: number;
    blind_net_per_usdt?: Boot; median_spread?: number | null; wide_book_share?: number;
    f1_selected?: { n: number; net_per_usdt_by_scenario?: Record<string, Boot> } }>;
  flb1: { slope?: number; slope_ci90?: [number, number]; n: number };
  economics: { engine: Policy; accuracy_first_p085: Policy; ec42_rule: Policy; engine_by_timing: Record<string, Policy>;
    stake3_ledger: { end: number; trades: number; max_drawdown: number; hold_reasons: Record<string, number> } };
  features: Record<string, { rows: number; test?: number; log_loss_model?: number; log_loss_base?: number;
    vs_base?: { mean_diff: number; p_one_sided: number }; status?: string;
    diagnostics?: Record<string, { corr_with_past_30s_move: number; corr_with_outcome_residual: number }> }> };

const KIND = { real: <Badge tone="info">market data</Badge>, virtual: <Badge tone="muted">virtual shadow</Badge>,
  hypo: <Badge tone="warn">exploratory / hypothetical</Badge> };
const ci = (b: Boot) => (b ? `${signed(b.mean, 3)} [${signed(b.ci90[0], 2)} … ${signed(b.ci90[1], 2)}]` : "—");
const TIMING: Record<string, string> = { start: "Start", after_first_move: "After first move", middle: "Middle",
  late: "Late", near_expiry: "Near expiry" };

const Entry = ({ st }: { st: Status43 }) => (
  <div className="table-wrap"><table>
    <thead><tr><th>Contract</th><th>Timing</th><th>Left</th><th>Model P(Up)</th><th>Best side · cost</th><th>Band</th>
      <th>EV / share</th><th>Conservative EV (worst fee)</th><th>ROI</th><th>Win / loss ratio</th><th>EV / min</th>
      <th>Reversal P {KIND.hypo}</th><th>Verdict</th></tr></thead>
    <tbody>{st.latest.map((r) => <tr key={r.inst}>
      <td>{r.inst.replace("-UPDOWN-", " ")}</td><td>{TIMING[r.cls] ?? r.cls} ({r.d} s)</td>
      <td>{Math.round(r.remaining_s)} s</td><td>{pct(r.p_up, 1)}</td>
      <td>{r.side ? `${r.side} ${fmt(r.cost, 3)}` : "—"}</td><td>{r.band ?? "—"}</td>
      <td>{signed(r.ev_share, 3)}</td><td>{signed(r.ev_cons_worst, 3)}</td><td>{pct(r.roi, 1)}</td>
      <td>{fmt(r.profit_to_risk, 2)}</td><td>{pct(r.ev_per_min, 2)}</td><td>{pct(r.reversal_prob, 0)}</td>
      <td><Badge tone={r.action === "ENTER" ? "ok" : r.action === "HOLD" ? "muted" : "warn"}>{r.action}</Badge>
        {!!r.reasons?.length && <div className="muted small">{r.reasons.join("; ")}</div>}</td>
    </tr>)}</tbody>
  </table></div>
);

const Policies = ({ e }: { e: Study43["economics"] }) => (
  <div className="table-wrap"><table>
    <thead><tr><th>Policy (1 USDT each, exploration) {KIND.hypo}</th><th>Trades</th><th>Accuracy</th><th>Mean cost</th>
      <th>Net / USDT, primary fees [90% CI]</th><th>+2% settlement fee</th><th>Double taker fee</th></tr></thead>
    <tbody>{([["Intelligent Entry (EV after costs)", e.engine], ["Accuracy first (P ≥ 85 %)", e.accuracy_first_p085],
      ["Stage 42 rule", e.ec42_rule]] as [string, Policy][]).map(([n, p]) => <tr key={n}><td>{n}</td>
      <td>{p.primary.trades}</td><td>{pct(p.primary.accuracy, 1)}</td><td>{fmt(p.primary.mean_cost, 3)}</td>
      <td>{ci(p.primary.net_per_usdt)}</td><td>{ci(p.settlement_2pct.net_per_usdt)}</td><td>{ci(p.taker_double.net_per_usdt)}</td>
    </tr>)}
    {Object.entries(e.engine_by_timing).map(([c, p]) => <tr key={c} className="muted"><td>· entry timing: {TIMING[c] ?? c}</td>
      <td>{p.primary.trades}</td><td>{pct(p.primary.accuracy, 1)}</td><td>{fmt(p.primary.mean_cost, 3)}</td>
      <td>{ci(p.primary.net_per_usdt)}</td><td>{ci(p.settlement_2pct.net_per_usdt)}</td><td>{ci(p.taker_double.net_per_usdt)}</td>
    </tr>)}</tbody>
  </table></div>
);

const Bands = ({ s }: { s: Study43 }) => (
  <div className="table-wrap"><table>
    <thead><tr><th>Share price band {KIND.hypo}</th><th>n</th><th>Per hour</th><th>Won</th><th>Mean cost</th><th>Won − cost</th>
      <th>Net / USDT buying all</th><th>Model-selected n · net / USDT</th><th>Median spread</th><th>Spread ≥ 0.8</th></tr></thead>
    <tbody>{Object.entries(s.price_bands).map(([b, v]) => <tr key={b}><td>{b}</td><td>{v.n}</td>
      <td>{fmt(v.per_hour, 1)}</td><td>{pct(v.win_freq, 1)}</td><td>{fmt(v.mean_cost, 3)}</td><td>{signed(v.market_gap, 3)}</td>
      <td>{ci(v.blind_net_per_usdt ?? null)}</td>
      <td>{v.f1_selected?.n ?? 0} · {ci(v.f1_selected?.net_per_usdt_by_scenario?.primary ?? null)}</td>
      <td>{fmt(v.median_spread, 2)}</td><td>{pct(v.wide_book_share, 0)}</td></tr>)}</tbody>
  </table></div>
);

const Models = ({ m }: { m: Record<string, Model> }) => (
  <div className="table-wrap"><table>
    <thead><tr><th>Model (never pooled) {KIND.virtual}</th><th>Decisions</th><th>HOLD</th><th>Unique events</th>
      <th>Accuracy</th><th>Net</th><th>Max drawdown</th><th>VOID / no data</th><th>Unit</th></tr></thead>
    <tbody>{Object.entries(m).map(([n, v]) => <tr key={n}><td>{n}</td><td>{v.decisions ?? "—"}</td><td>{v.hold ?? "—"}</td>
      <td>{v.unique_events ?? "—"}</td><td>{pct(v.accuracy, 1)}</td>
      <td>{v.net_units != null ? signed(v.net_units, 2) : v.net_usdt != null ? signed(v.net_usdt, 2) :
        v.brier_R1 != null ? `Brier ${fmt(v.brier_R1, 3)} vs market ${fmt(v.brier_market, 3)}` : "—"}</td>
      <td>{v.max_drawdown_units != null ? fmt(v.max_drawdown_units, 2) : v.max_drawdown != null ? pct(v.max_drawdown, 1) : "—"}</td>
      <td>{v.void ?? v.data_unavailable ?? "—"}</td><td className="muted small">{v.unit ?? v.note}</td></tr>)}</tbody>
  </table></div>
);

export const IntelligentEntry = () => {
  const { data, error } = usePoll<{ stage43: Status43 | null; study43: Study43 | null }>("/fixed-time/event-contracts", 5000);
  const st = data?.stage43;
  const s = data?.study43;
  const g = st?.growth;
  const inf = st?.infra;
  return <Card title="Intelligent Entry · profit-to-risk selection (stage 43, shadow only, no orders)"
    actions={<Badge tone="muted">Live off</Badge>}>
    <ErrorLine error={error} />
    <p className="muted small">{KIND.real} prices and books as received · {KIND.virtual} decisions of the shadow agent with
      virtual money · {KIND.hypo} research results that are not confirmed. Nothing here is a realised profit.</p>
    {!st ? <Empty>The stage 43 agent has not written a status yet.</Empty> : <>
      <div className="stats">
        <Stat label="Virtual EC43 ledger" value={`${fmt(st.ledger.capital, 2)} USDT`}
          sub={`start ${st.ledger.start} · milestones ${Object.keys(st.ledger.milestones).join(", ") || "none"}`} />
        <Stat label="Checks" value={Object.entries(st.counts).map(([k, v]) => `${k} ${v}`).join(" · ")} sub="every 10 s per contract" />
        <Stat label="Growth 10 → 100" value={g?.trades ? `${g.trades} trades` : "no trades"} sub={g?.status ?? "—"} />
        <Stat label="Stage 43 confirmation" value={st.validation}
          sub={st.confirmation_progress ? `${st.confirmation_progress.engine_trades}/${st.confirmation_progress.required_trades} trades`
            : "own sample from 19.12"} />
        <Stat label="Stage 42 check (ec42-v2)" value={st.ec42_validation ?? "—"}
          sub={`5 min ${st.ec42?.["5MIN"]?.confirmation_contracts ?? 0}/${st.ec42?.["5MIN"]?.required ?? "—"} · 15 min ${
            st.ec42?.["15MIN"]?.confirmation_contracts ?? 0}/${st.ec42?.["15MIN"]?.required ?? "—"}`} />
      </div>
      <h3>Intelligent Entry {KIND.virtual}</h3>
      {st.latest.length ? <Entry st={st} /> : <Empty>No live contract window right now.</Empty>}
      <h3>Why HOLD (24 h)</h3>
      <ul className="small">{Object.entries(st.hold_reasons_24h).sort((a, b) => b[1] - a[1]).map(([k, v]) =>
        <li key={k}>{k}: {v}</li>)}</ul>
      <h3>Entry timing (live checks) {KIND.virtual}</h3>
      <div className="stats">{Object.entries(st.timing).map(([c, t]) => <Stat key={c} label={TIMING[c] ?? c}
        value={`${t.enter ?? 0} enter / ${t.checks}`} sub={`mean conservative EV ${signed(t.mean_ev_cons, 3)}`} />)}</div>
      <h3>Dynamic Stake 3.0 {KIND.virtual}</h3>
      {st.decisions.length ? <div className="table-wrap"><table>
        <thead><tr><th>Contract</th><th>Side</th><th>Timing</th><th>Band</th><th>P</th><th>Cost</th><th>Stake</th><th>Status</th><th>Net</th></tr></thead>
        <tbody>{st.decisions.map((d) => <tr key={d.inst}><td>{d.inst.replace("-UPDOWN-", " ")}</td><td>{d.side}</td>
          <td>{TIMING[d.cls] ?? d.cls}</td><td>{d.band}</td><td>{pct(d.p, 1)}</td><td>{fmt(d.cost, 3)}</td>
          <td>{fmt(d.stake, 2)}</td><td>{d.status}</td><td>{signed(d.net, 3)}</td></tr>)}</tbody>
      </table></div> : <Empty>No virtual entry yet: the stake rule needs at least 1 USDT justified by the edge.</Empty>}
      <h3>Market microstructure, spot (last 30 s) {KIND.real}</h3>
      <div className="stats">{Object.entries(st.micro ?? {}).map(([sym, m]) => <Stat key={sym} label={sym}
        value={`OBI ${signed(m.imb5, 2)} · CVD z ${signed(m.cvd_z, 1)}`}
        sub={`microprice gap ${fmt(m.microprice_gap_bp, 3)} bp · spread ${fmt(m.spread_bp, 2)} bp · ${m.book_updates_30s} updates`} />)}</div>
      <h3>Models, independently</h3>
      {st.models ? <Models m={st.models} /> : <Empty>Collected every 10 minutes.</Empty>}
      <h3>E3/E4 data (order book, {st.e34?.required_days ?? 14} days required)</h3>
      <div className="stats">{Object.entries(st.e34?.symbols ?? {}).map(([sym, v]) => <Stat key={sym} label={sym}
        value={`${fmt(v.days, 2)} / ${st.e34?.required_days ?? 14} d`}
        sub={`coverage ${pct(v.coverage, 1)} · stale ${pct(v.stale_share, 2)}`} />)}
        <Stat label="Training" value={st.e34?.ready ? "allowed" : "refused"}
          sub={`leakage probe ${String(st.e34?.leakage_probe_ok ?? "—")}`} /></div>
      {inf && <p className="muted small">Infrastructure: disk free {inf.disk_free_gb} GB · Postgres backup {inf.postgres_backup_age_h} h old ·
        Watchdog ran {inf.watchdog?.age_min ?? "—"} min ago {inf.watchdog?.problems ? `(${inf.watchdog.problems})` : ""} ·
        clock vs OKX {String(inf.clock_offset_ms)} ms · last book {fmt(inf.websocket.last_book_age_s, 1)} s ago ·
        index delay {fmt(inf.websocket.index_delivery_lag_ms_mean_300, 0)} ms · reconnects {inf.websocket.quality?.reconnects ?? 0} ·
        load {fmt(inf.load, 1)}</p>}
      {!!st.errors.length && <p className="error small">Agent error: {st.errors.at(-1)?.error}</p>}
    </>}
    {s && <>
      <h3>Expected net profit by policy {KIND.hypo}</h3>
      <p className="muted small">Study {s.protocol} · {s.mode} · {s.contracts} contracts · {s.fresh_checkpoints} checks with a current book.</p>
      <Policies e={s.economics} />
      <h3>Contract price analysis {KIND.hypo}</h3>
      <p className="muted small">Win frequency vs cost slope {fmt(s.flb1.slope, 2)} (1 = fair pricing) on {s.flb1.n} side-checks.
        Cheap shares are not automatically good, dear shares not automatically safe.</p>
      <Bands s={s} />
      <h3>Reversal and microstructure models {KIND.hypo}</h3>
      <div className="table-wrap"><table>
        <thead><tr><th>Hypothesis</th><th>Rows (test)</th><th>Log loss, model</th><th>Log loss, F1 only</th><th>Gain</th><th>p</th></tr></thead>
        <tbody>{Object.entries(s.features).map(([k, v]) => <tr key={k}><td>{k}</td><td>{v.rows} ({v.test ?? "—"})</td>
          <td>{fmt(v.log_loss_model, 4)}</td><td>{fmt(v.log_loss_base, 4)}</td><td>{signed(v.vs_base?.mean_diff, 4)}</td>
          <td>{fmt(v.vs_base?.p_one_sided, 3)}{v.status ? ` ${v.status}` : ""}</td></tr>)}</tbody>
      </table></div>
    </>}
  </Card>;
};
