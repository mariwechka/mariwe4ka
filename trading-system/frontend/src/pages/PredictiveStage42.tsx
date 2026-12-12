import { fmt, pct, signed } from "../api";
import { Badge, Card, Empty, ErrorLine, Stat } from "../components/ui";
import { usePoll } from "../hooks";

type Row = { inst: string; series: string; strike: number | null; remaining_s: number; d?: number; index_px?: number | null;
  up_bid?: number | null; up_ask?: number | null; p_model?: number | null; p_market?: number | null; side?: string | null;
  cost?: number | null; fee?: number | null; ev?: number | null; depth_usdt?: number | null; stake?: number | null;
  status?: string; reasons?: string[]; book_age_ms?: number | null };
type Progress = { confirmation_contracts: number; required: number; quote_coverage: number | null };
type Status = { protocol: string; generated_ms: number; live_trading: boolean; latest: Row[]; counts: Record<string, number>;
  ledger: { capital: number; peak: number; start: number; note: string };
  progress: { "5MIN"?: Progress; "15MIN"?: Progress; ready?: boolean;
    ws_quality?: { reconnects: number; duplicates: number; out_of_order: number; errors: number } | null };
  validation: string; degradation: { n: number; status: string; brier_model?: number; brier_market?: number };
  errors: { ms: number; error: string }[] };
type Score = { n: number; brier: number; log_loss: number; accuracy: number };
type Study = { protocol: string; mode: string; markets: number;
  rule_check: { contracts: number; strike_match: number; strike_prev_second_match: number; settle_A_match: number };
  index_only: { nu: number; confirmation_contracts: number; decisions: number;
    tests: { kind: string; d: number; coin: Score; F1: Score & { vs_coin: { p_holm?: number } }; F2: Score; F3: Score }[] };
  benchmark: Record<string, { n: number; status?: string; market?: Score; F1?: Score; F3?: Score;
    recalibration_intercept_slope?: [number, number] | null }>;
  economics: Record<string, { trades: number; mean_net: number | null; ci90_mean: [number, number] | null;
    statuses: Record<string, number> }>;
  liquidity: { spread: { median: number | null }; quote_without_trade_within_60s: number | null;
    UP_1usdt: { fill_share: number | null }; UP_10usdt: { fill_share: number | null; mean_slippage_vs_best: number | null } };
};

const STATUS_TONE: Record<string, "ok" | "warn" | "bad" | "muted" | "info"> = {
  HOLD: "muted", SIGNAL: "info", ORDER_NOT_FILLED: "warn", PARTIALLY_FILLED: "warn", FILLED: "info", WIN: "ok", LOSS: "bad",
  CANCELLED: "muted", DATA_UNAVAILABLE: "warn" };

const Live = ({ st }: { st: Status }) => (
  <div className="table-wrap"><table>
    <thead><tr><th>Contract</th><th>Index / strike</th><th>Left</th><th>Up bid / ask</th><th>Model P(Up)</th>
      <th>Market P(Up)</th><th>Diff</th><th>Pre-EV / USDT</th><th>Fee / share</th><th>Depth</th><th>Book age</th>
      <th>Virtual status</th></tr></thead>
    <tbody>{st.latest.map((r) => <tr key={r.inst}>
      <td>{r.inst.replace("-UPDOWN-", " ")}</td>
      <td>{fmt(r.index_px, 2)} / {fmt(r.strike, 2)}</td>
      <td>{Math.round(r.remaining_s)} s</td>
      <td>{fmt(r.up_bid, 3)} / {fmt(r.up_ask, 3)}</td>
      <td>{pct(r.p_model, 1)}</td>
      <td>{pct(r.p_market, 1)}</td>
      <td>{r.p_model != null && r.p_market != null ? signed(r.p_model - r.p_market, 3) : "—"}</td>
      <td>{r.side ? `${r.side} ${signed(r.ev, 3)}` : "—"}</td>
      <td>{fmt(r.fee, 4)}</td>
      <td>{fmt(r.depth_usdt, 1)}</td>
      <td>{r.book_age_ms != null ? `${r.book_age_ms} ms` : "—"}</td>
      <td>{r.status ? <Badge tone={STATUS_TONE[r.status] ?? "muted"}>{r.status}</Badge> : "waiting for offset"}
        {!!r.reasons?.length && <div className="muted small">{r.reasons.join("; ")}</div>}</td>
    </tr>)}</tbody>
  </table></div>
);

const StudyView = ({ s }: { s: Study }) => {
  const mid = s.benchmark?.mid;
  const lt = s.benchmark?.last_trade;
  const eco = s.economics?.primary;
  return <>
    <p className="muted">Study {s.protocol} · <Badge tone="warn">{s.mode}</Badge> · {s.markets} settled contracts with index data.
      Settlement rule reproduced for {s.rule_check.settle_A_match} of {s.rule_check.contracts} contracts.</p>
    <div className="stats">
      <Stat label="Market mid Brier" value={fmt(mid?.market?.brier, 4)} sub={`n ${mid?.n ?? 0} ${mid?.status ?? ""}`} />
      <Stat label="F1 Brier (same points)" value={fmt(mid?.F1?.brier, 4)} sub="lower is better" />
      <Stat label="Last-trade Brier" value={fmt(lt?.market?.brier, 4)} sub={`n ${lt?.n ?? 0}, not executable`} />
      <Stat label="Median spread" value={fmt(s.liquidity?.spread?.median, 3)} sub={`10 USDT fills ${pct(s.liquidity?.UP_10usdt?.fill_share, 0)}`} />
      <Stat label="Exploratory net / trade" value={signed(eco?.mean_net, 3)}
        sub={eco?.ci90_mean ? `90% CI ${signed(eco.ci90_mean[0], 3)} … ${signed(eco.ci90_mean[1], 3)} · ${eco.trades} trades` : `${eco?.trades ?? 0} trades`} />
    </div>
    {!!s.index_only?.tests?.length && <div className="table-wrap"><table>
      <thead><tr><th>Index-only (confirmation)</th><th>n</th><th>Coin Brier</th><th>F1</th><th>F2</th><th>F3</th><th>F1 p (Holm)</th></tr></thead>
      <tbody>{s.index_only.tests.map((t) => <tr key={`${t.kind}${t.d}`}><td>{t.kind} at {t.d} s</td><td>{t.coin.n}</td>
        <td>{fmt(t.coin.brier, 4)}</td><td>{fmt(t.F1.brier, 4)}</td><td>{fmt(t.F2.brier, 4)}</td><td>{fmt(t.F3.brier, 4)}</td>
        <td>{fmt(t.F1.vs_coin.p_holm, 3)}</td></tr>)}</tbody>
    </table></div>}
  </>;
};

export const EventContractsIntel = () => {
  const { data, error } = usePoll<{ status: Status | null; study: Study | null }>("/fixed-time/event-contracts", 5000);
  const st = data?.status;
  const p5 = st?.progress?.["5MIN"], p15 = st?.progress?.["15MIN"];
  return <Card title="Event Contracts Intelligence · OKX Up/Down, shadow only, no orders"
    actions={<Badge tone="muted">Live off</Badge>}>
    <ErrorLine error={error} />
    {!st ? <Empty>The stage 42 agent has not written a status yet.</Empty> : <>
      <div className="stats">
        <Stat label="Confirmation sample 5 min" value={`${p5?.confirmation_contracts ?? 0} / ${p5?.required ?? "—"}`}
          sub={`quote coverage ${pct(p5?.quote_coverage, 0)}`} />
        <Stat label="Confirmation sample 15 min" value={`${p15?.confirmation_contracts ?? 0} / ${p15?.required ?? "—"}`}
          sub={`quote coverage ${pct(p15?.quote_coverage, 0)}`} />
        <Stat label="Independent check" value={st.validation} sub={st.degradation.status} />
        <Stat label="Virtual shadow ledger" value={`${fmt(st.ledger.capital, 2)} USDT`} sub="not a profit: unconfirmed, virtual" />
        <Stat label="Feed quality" value={`${st.progress?.ws_quality?.reconnects ?? 0} reconnects`}
          sub={`${st.progress?.ws_quality?.out_of_order ?? 0} out of order · ${st.progress?.ws_quality?.errors ?? 0} errors`} />
      </div>
      <p className="muted small">Decisions: {Object.entries(st.counts).map(([k, v]) => `${k} ${v}`).join(" · ") || "none yet"}.
        Updated {new Date(st.generated_ms).toLocaleTimeString()}.</p>
      {st.latest.length ? <Live st={st} /> : <Empty>No live contract window right now.</Empty>}
      {!!st.errors.length && <p className="error small">Agent error: {st.errors.at(-1)?.error}</p>}
    </>}
    {data?.study && <StudyView s={data.study} />}
  </Card>;
};
