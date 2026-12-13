import { fmt, pct, signed } from "../api";
import { Badge, Card, Empty, ErrorLine, Stat } from "../components/ui";
import { usePoll } from "../hooks";

type Boot = { mean: number; ci90: [number, number]; p_le_0: number; p_holm?: number } | null;
type Cell = { net_per_usdt: Boot; total_flat_1: number; max_drawdown_flat_1: number; net_per_usdt_minute: number;
  vs_hold?: Boot };
type PolicyRes = { primary?: Cell; settlement_2pct?: Cell; taker_double?: Cell; mean_hold_min?: number;
  actions?: Record<string, number>; exit_actions?: number };
type Cohort = { positions: number; accuracy?: number; mean_cost?: number; policies?: Record<string, PolicyRes> };
type Maker = { signals: number; fill_rate_A?: number | null; fill_rate_B?: number | null; win_rate_filled_A?: number | null;
  win_rate_all?: number | null; A_primary?: Boot; B_primary?: Boot; A_no_rebate?: Boot; A_as_taker?: Boot };
type Open = { inst: string; cohort: string; side: string; entry_cost: number; shares: number; p_now: number | null;
  best_bid_now: number | null; sale_value_now: number | null; net_if_sold_now: number | null;
  expected_hold_payout: number | null; remaining_s: number; held_by_policy: Record<string, number>;
  exit_actions: { policy: string; action: string; reason: string; d: number }[]; taker_fee_k1: number };
type Status44 = { protocol: string; generated_ms: number; validation: string; open_positions: Open[];
  results_all: Record<string, Cohort> & { maker?: Record<string, Maker> };
  confirmation_progress?: { positions: Record<string, number>; required_positions_per_cohort: number;
    maker_signals: number; required_maker_signals: number } | null;
  counts: { positions: number; settled: number; exit_actions: number; price_rows: number };
  errors: { ms: number; error: string }[] };
type MakerStudy = { signals: number; taker_same_signals_net_per_usdt: Boot; win_rate_all_signals: number | null;
  mean_wait_s_A: number | null;
  A: { fill_rate: number | null; win_rate_filled: number | null; primary: Boot; no_rebate: Boot; as_taker: Boot };
  B: { fill_rate: number | null; win_rate_filled: number | null; primary: Boot; no_rebate: Boot; as_taker: Boot } };
type Study44 = { protocol: string; mode: string; contracts: number; fresh_checkpoints: number; quote_hours: number;
  exits: Record<string, Cohort>; maker: Record<string, MakerStudy>;
  spread: { n: number; median?: number; liquid_share?: Record<string, number>;
    round_trip_loss_per_usdt?: { median: number; p25: number; p75: number } | null;
    by_sym?: Record<string, { n: number; median: number; share_le_0_10?: number }> };
  contract_price: { n_test?: number; r2_vs_no_change?: number | null; mse_model?: number; mse_no_change?: number;
    improvement_vs_no_change?: Boot; round_trip_trades?: { n: number; net_per_usdt: Boot };
    immediate_round_trip_loss_per_usdt_median?: number | null; outcome_log_loss?: { f1: number; mid: number };
    status?: string };
  stake4: Record<string, { mu_low: number | null; stake_at_10_usdt: number; verdict: string; reason: string }> };

const KIND = { real: <Badge tone="info">market data</Badge>, virtual: <Badge tone="muted">virtual shadow</Badge>,
  hypo: <Badge tone="warn">exploratory / hypothetical</Badge> };
const ci = (b: Boot | undefined) => (b ? `${signed(b.mean, 3)} [${signed(b.ci90[0], 2)} … ${signed(b.ci90[1], 2)}]` : "—");
const POL: Record<string, string> = { P0_hold: "Hold to expiry", P1_take_profit: "Take profit (+25 %)",
  P2_stop_loss: "Stop loss (−50 %)", P3_ev_exit: "EV exit (sale ≥ pessimistic hold)", P4_regime: "Regime change",
  P5_adaptive: "Adaptive (half, then all)" };
const COH: Record<string, string> = { C1_engine: "Engine signals", C2_favourite: "Favourite ≥ 0.85",
  C3_f1_first: "Every contract (F1 side)" };

const Policies = ({ c }: { c: Cohort }) => (
  <div className="table-wrap"><table>
    <thead><tr><th>Policy</th><th>Net / USDT [90 % CI]</th><th>vs hold</th><th>Holm p</th><th>+2 % settlement</th>
      <th>Double taker</th><th>Total (1 USDT each)</th><th>Max drawdown</th><th>Capital held, min</th><th>Exits</th></tr></thead>
    <tbody>{Object.entries(c.policies ?? {}).map(([k, e]) => <tr key={k}>
      <td>{POL[k] ?? k}</td><td>{ci(e.primary?.net_per_usdt)}</td><td>{k === "P0_hold" ? "—" : ci(e.primary?.vs_hold)}</td>
      <td>{e.primary?.vs_hold?.p_holm != null ? fmt(e.primary.vs_hold.p_holm, 3) : "—"}</td>
      <td>{ci(e.settlement_2pct?.net_per_usdt)}</td><td>{ci(e.taker_double?.net_per_usdt)}</td>
      <td>{e.primary ? signed(e.primary.total_flat_1, 2) : "—"}</td>
      <td>{e.primary ? fmt(e.primary.max_drawdown_flat_1, 2) : "—"}</td>
      <td>{e.mean_hold_min != null ? fmt(e.mean_hold_min, 1) : "—"}</td>
      <td>{e.actions ? Object.entries(e.actions).map(([a, n]) => `${a} ${n}`).join(", ") || "—" : e.exit_actions ?? "—"}</td>
    </tr>)}</tbody></table></div>);

export const PositionManagement = () => {
  const { data, error } = usePoll<{ stage44: Status44 | null; study44: Study44 | null }>("/fixed-time/event-contracts", 5000);
  const st = data?.stage44;
  const s = data?.study44;
  const cp = st?.confirmation_progress;
  return <Card title="Position Management Intelligence · early exit (stage 44, shadow only, no orders)"
    actions={<Badge tone="muted">Live off</Badge>}>
    <ErrorLine error={error} />
    <p className="muted small">{KIND.real} bids and asks as received · {KIND.virtual} 1 USDT shadow positions managed by every
      registered exit policy · {KIND.hypo} model values and the study. A sale is priced at the real bid minus the taker fee
      (0.045 × P × (1 − P) per share), never at the mid; a higher displayed value is not a realised profit.
      OKX confirms selling before expiry; the exit cut-off before expiry is not published (no exit in the last W + 5 s).</p>
    {!st ? <Empty>The stage 44 position manager has not written a status yet.</Empty> : <>
      <div className="stats">
        <Stat label="Shadow positions" value={`${st.counts.positions}`} sub={`settled ${st.counts.settled} · exits ${st.counts.exit_actions}`} />
        <Stat label="Stage 44 confirmation" value={st.validation}
          sub={cp ? `C3 ${cp.positions.C3_f1_first ?? 0}/${cp.required_positions_per_cohort} · maker ${cp.maker_signals}/${cp.required_maker_signals}`
            : "own sample from 19.12"} />
        <Stat label="Price rows (CP1)" value={`${st.counts.price_rows}`} sub="contract-price forecasting data" />
      </div>
      <h3>Open positions {KIND.virtual}</h3>
      {st.open_positions.length ? <div className="table-wrap"><table>
        <thead><tr><th>Contract</th><th>Cohort</th><th>Side</th><th>Entry cost / share</th><th>Best bid now {KIND.real}</th>
          <th>Sale value now (net)</th><th>Net if sold now</th><th>Expected hold payout {KIND.hypo}</th><th>Model P</th>
          <th>Left</th><th>Still held by policy</th><th>Decision reasons</th></tr></thead>
        <tbody>{st.open_positions.map((o) => <tr key={`${o.inst}|${o.cohort}`}>
          <td>{o.inst.replace("-UPDOWN-", " ")}</td><td>{COH[o.cohort] ?? o.cohort}</td><td>{o.side}</td>
          <td>{fmt(o.entry_cost, 3)}</td><td>{o.best_bid_now != null ? fmt(o.best_bid_now, 3) : "—"}</td>
          <td>{o.sale_value_now != null ? fmt(o.sale_value_now, 3) : "book too thin"}</td>
          <td>{o.net_if_sold_now != null ? signed(o.net_if_sold_now, 3) : "—"}</td>
          <td>{o.expected_hold_payout != null ? fmt(o.expected_hold_payout, 3) : "—"}</td>
          <td>{o.p_now != null ? pct(o.p_now) : "—"}</td><td>{fmt(o.remaining_s, 0)} s</td>
          <td className="small">{Object.entries(o.held_by_policy).filter(([, h]) => h < 1)
            .map(([k, h]) => `${k.split("_")[0]} ${pct(h)}`).join(", ") || "all hold"}</td>
          <td className="small">{o.exit_actions.map((a) => `${a.policy.split("_")[0]} ${a.action} @${a.d}s: ${a.reason}`).join(" · ") || "HOLD_POSITION"}</td>
        </tr>)}</tbody></table></div> : <Empty>No open shadow position right now.</Empty>}
      <h3>Policy comparison on the same positions {KIND.virtual}</h3>
      {Object.entries(st.results_all).filter(([k]) => k !== "maker").map(([k, c]) =>
        <div key={k}><p className="small"><b>{COH[k] ?? k}</b> · {(c as Cohort).positions} settled positions</p>
          {(c as Cohort).positions ? <Policies c={c as Cohort} /> : null}</div>)}
      {st.errors.length ? <p className="error small">Last error: {st.errors[st.errors.length - 1]?.error}</p> : null}
    </>}
    {s ? <>
      <h3>Study {KIND.hypo}: {s.contracts} contracts, {s.quote_hours} hours of quotes</h3>
      {Object.entries(s.exits).map(([k, c]) => <div key={k}>
        <p className="small"><b>{COH[k] ?? k}</b> · {c.positions} positions · accuracy {c.accuracy != null ? pct(c.accuracy) : "—"}
          · mean cost {c.mean_cost != null ? fmt(c.mean_cost, 3) : "—"}</p>{c.positions ? <Policies c={c} /> : null}</div>)}
      <h3>Maker entry {KIND.hypo}</h3>
      <div className="table-wrap"><table>
        <thead><tr><th>Signals</th><th>n</th><th>Taker, same signals</th><th>Fill A (traded through)</th><th>Net A, rebate</th>
          <th>Net A, no rebate</th><th>Net A, taker fee</th><th>Fill B (queue model)</th><th>Net B</th><th>Win rate filled A / all</th></tr></thead>
        <tbody>{Object.entries(s.maker).map(([k, m]) => <tr key={k}>
          <td>{COH[k] ?? k}</td><td>{m.signals}</td><td>{ci(m.taker_same_signals_net_per_usdt)}</td>
          <td>{m.A.fill_rate != null ? pct(m.A.fill_rate) : "—"}</td><td>{ci(m.A.primary)}</td><td>{ci(m.A.no_rebate)}</td>
          <td>{ci(m.A.as_taker)}</td><td>{m.B.fill_rate != null ? pct(m.B.fill_rate) : "—"}</td><td>{ci(m.B.primary)}</td>
          <td>{m.A.win_rate_filled != null ? pct(m.A.win_rate_filled) : "—"} / {m.win_rate_all_signals != null ? pct(m.win_rate_all_signals) : "—"}</td>
        </tr>)}</tbody></table></div>
      <h3>Spread {KIND.real}</h3>
      <p className="small">Median spread {s.spread.median != null ? fmt(s.spread.median, 3) : "—"} ·
        liquid checkpoints: {Object.entries(s.spread.liquid_share ?? {}).map(([c, v]) => `≤ ${c}: ${pct(v)}`).join(" · ")} ·
        immediate round trip loses {s.spread.round_trip_loss_per_usdt ? pct(s.spread.round_trip_loss_per_usdt.median) : "—"} of
        the stake (median)</p>
      <h3>Contract price forecast (30 s) {KIND.hypo}</h3>
      <p className="small">{s.contract_price.status ?? `R² vs no change ${s.contract_price.r2_vs_no_change != null
        ? fmt(s.contract_price.r2_vs_no_change, 3) : "—"} on ${s.contract_price.n_test} test rows · gain ${ci(s.contract_price.improvement_vs_no_change)} ·
        round trips taken ${s.contract_price.round_trip_trades?.n ?? 0}, net/USDT ${ci(s.contract_price.round_trip_trades?.net_per_usdt)} ·
        outcome log loss F1 ${fmt(s.contract_price.outcome_log_loss?.f1 ?? null, 3)} vs mid ${fmt(s.contract_price.outcome_log_loss?.mid ?? null, 3)}`}</p>
      <h3>Dynamic Stake 4.0 at 10 USDT {KIND.hypo}</h3>
      <ul className="small">{Object.entries(s.stake4).map(([k, v]) => <li key={k}>{POL[k] ?? k}: {v.verdict}
        {v.stake_at_10_usdt ? ` ${fmt(v.stake_at_10_usdt, 2)} USDT` : ""} — {v.reason || "edge lower bound > 0"}</li>)}</ul>
    </> : null}
  </Card>;
};
