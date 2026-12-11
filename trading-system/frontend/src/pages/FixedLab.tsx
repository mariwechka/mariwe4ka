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
        <tbody>{data.accounts.map((r) => <tr key={r.id}><td>{label(r.id)}{r.stopped ? " · stopped" : ""}</td>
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
  </>;
}
