import { useEffect, useState } from "react";
import { fmt, pct, signed } from "../api";
import { LineChart } from "../components/charts";
import { Card, Empty, ErrorLine, Stat } from "../components/ui";
import { usePoll } from "../hooks";
import { FixedLab } from "./FixedLab";
import { Predictive } from "./Predictive";

const SCALE = 1_000_000;
const PAYOUTS = [70, 75, 80, 85, 90, 95];

type Forecast = {
  id: number; issued_ms: number; entry_ms: number; expires_ms: number; entry: number; exit: number | null;
  outcome: string | null; direction: string; probabilities: { UP: number; DOWN: number; FLAT: number } | null;
};
type TimeData = {
  enabled: boolean; symbols: string[]; horizons: number[]; symbol?: string; horizon?: number;
  rows?: Forecast[]; figures?: { issued: number; settled: number; scored: number; correct: number; void: number };
  accounts?: { payout: number; balance: number; pnl: number; reserved: number; wins: number; losses: number }[];
  ledger?: { payout: number; forecast_id: number; direction: string; entry: number; exit: number | null;
    expires_ms: number; result: string | null; balance_after: number | null }[];
  feed?: { state: string; heartbeat_ms: number };
  model?: { version: string; train: number; holdout: number };
};

const time = (ms: number) => new Date(ms).toLocaleTimeString();
const price = (value?: number | null) => fmt(value, 4);

export function FixedTime() {
  const [symbol, setSymbol] = useState("BTC-USDT");
  const [horizon, setHorizon] = useState(60);
  const [payout, setPayout] = useState(85);
  const [mode, setMode] = useState<"lab" | "protected" | "predictive">("lab");
  const [now, setNow] = useState(Date.now);
  const { data, error } = usePoll<TimeData>(`/fixed-time?symbol=${symbol}&horizon=${horizon}`, 2000);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const active = data?.symbol === symbol && data.horizon === horizon ? data : null;
  const rows = active?.rows ?? [];
  const latest = rows[0];
  const book = active?.accounts?.find((a) => a.payout === payout);
  const ledger = (active?.ledger ?? []).filter((entry) => entry.payout === payout);
  const probabilities = latest?.probabilities;
  const uncertainty = probabilities ? -Object.values(probabilities).reduce((sum, p) => sum + (p ? p * Math.log(p) : 0), 0) / Math.log(3) : null;
  const opened = ledger.some((entry) => entry.forecast_id === latest?.id);
  const expected = probabilities && latest.direction !== "HOLD"
    ? probabilities[latest.direction as "UP" | "DOWN"] * payout / 100
      - probabilities[latest.direction === "UP" ? "DOWN" : "UP"] : null;
  const cutoff = active?.figures;
  const feed = active?.feed;
  const ready = feed && now - feed.heartbeat_ms < 15_000 && feed.state === "connected";
  const current = ready ? latest?.entry : null;
  const points = [...rows].reverse().map((r) => ({ t: new Date(r.issued_ms).toISOString(), v: r.entry }));
  const equity = [...ledger].reverse().flatMap((r) => r.balance_after != null
    ? [{ t: new Date(r.expires_ms).toISOString(), v: r.balance_after / SCALE }] : []);

  return <section className="stack">
    <h2>Fixed Time Trading · Paper</h2>
    <nav className="fixed-modes" aria-label="Fixed time modes">
      <button className="btn" aria-pressed={mode === "lab"} onClick={() => setMode("lab")}>Active Paper lab</button>
      <button className="btn" aria-pressed={mode === "protected"} onClick={() => setMode("protected")}>Protected Fixed Time</button>
      <button className="btn" aria-pressed={mode === "predictive"} onClick={() => setMode("predictive")}>Predictive Intelligence</button>
      {mode === "lab" && <label>Asset <select value={symbol} onChange={(e) => setSymbol(e.target.value)}>
        {["BTC-USDT", "ETH-USDT", "SOL-USDT"].map((asset) => <option key={asset}>{asset}</option>)}
      </select></label>}
    </nav>
    {mode === "predictive" ? <Predictive now={now} /> : mode === "lab" ? <FixedLab symbol={symbol} now={now} /> : <>
    <ErrorLine error={error} />
    <Card title="OKX spot · public transaction prices">
      <div className="stats">
        <label>Asset<select value={symbol} onChange={(e) => setSymbol(e.target.value)}>
          {(data?.symbols ?? ["BTC-USDT", "ETH-USDT", "SOL-USDT"]).map((s) => <option key={s}>{s}</option>)}
        </select></label>
        <label>Horizon<select value={horizon} onChange={(e) => setHorizon(Number(e.target.value))}>
          {(data?.horizons ?? [5, 10, 15, 30, 60, 120, 180, 300, 600, 900]).map((h) =>
            <option key={h} value={h}>{h}s</option>)}
        </select></label>
        <label>Payout<select value={payout} onChange={(e) => setPayout(Number(e.target.value))}>
          {PAYOUTS.map((p) => <option key={p} value={p}>{p}%</option>)}
        </select></label>
        <Stat label="Feed" value={ready ? "Connected" : feed?.state ?? "Waiting for worker"} />
        <Stat label="Latest observed price" value={price(current)} />
      </div>
      {points.length > 1 ? <LineChart points={points} height={265} /> :
        <Empty>{data?.enabled === false ? "The fixed-time Docker profile is stopped." : "Waiting for observed prices."}</Empty>}
    </Card>
    <Card title="Latest forecast">
      <div className="stats">
        <Stat label="Direction" value={latest?.direction ?? "—"} sub={probabilities ? "Calibrated tape model" : "Shadow signal · calibration pending"} />
        <Stat label="Virtual wager" value={opened ? latest?.direction ?? "—" : "HOLD"} />
        <Stat label="UP" value={pct(probabilities?.UP)} /><Stat label="DOWN" value={pct(probabilities?.DOWN)} />
        <Stat label="FLAT · exact tie" value={pct(probabilities?.FLAT)} />
        <Stat label="Forecast uncertainty" value={pct(uncertainty)} />
        <Stat label="Expected result / stake" value={pct(expected)} sub={`Break-even ${pct(1 / (1 + payout / 100))} excluding ties`} />
        <Stat label="Expiry" value={latest ? `${Math.max(0, Math.ceil((latest.expires_ms - now) / 1000))}s` : "—"}
          sub={latest ? time(latest.expires_ms) : undefined} />
        <Stat label="Reference entry" value={price(latest?.entry)} />
        <Stat label="Directional accuracy" value={cutoff?.scored ? pct(cutoff.correct / cutoff.scored) : "—"}
          sub={cutoff ? `${cutoff.correct} / ${cutoff.scored} settled directional forecasts` : undefined} />
        <Stat label="Research model" value={active?.model?.version ?? "Collecting evidence"}
          sub={active?.model ? `${active.model.train} train · ${active.model.holdout} holdout` : undefined} />
      </div>
      {!!rows.length && <div className="table-wrap"><table>
        <thead><tr><th>Issued</th><th>Direction</th><th>Reference entry</th><th>Expiry</th><th>Settlement</th><th>Result</th></tr></thead>
        <tbody>{rows.slice(0, 24).map((r) => <tr key={r.id}><td>{time(r.issued_ms)}</td><td>{r.direction}</td>
          <td>{price(r.entry)}</td><td>{time(r.expires_ms)}</td><td>{price(r.exit)}</td><td>{r.outcome ?? "Pending"}</td></tr>)}</tbody>
      </table></div>}
    </Card>
    <Card title={`Virtual payout account · ${payout}%`}>
      <div className="stats">
        <Stat label="Available balance" value={fmt(book ? book.balance / SCALE : null, 4)} />
        <Stat label="Reserved stake" value={fmt(book ? book.reserved / SCALE : null, 4)} />
        <Stat label="Realized P&L" value={book ? signed(book.pnl / SCALE, 4) : "—"} />
        <Stat label="Wins / losses" value={book ? `${book.wins} / ${book.losses}` : "—"} />
      </div>
      {equity.length > 1 && <LineChart points={equity} height={160} />}
      {!!ledger.length && <div className="table-wrap"><table>
        <thead><tr><th>Direction</th><th>Entry</th><th>Settlement</th><th>Result</th></tr></thead>
        <tbody>{ledger.slice(0, 24).map((r) => <tr key={r.forecast_id}><td>{r.direction}</td><td>{price(r.entry)}</td>
          <td>{price(r.exit)}</td><td>{r.result ?? "Pending"}</td></tr>)}</tbody>
      </table></div>}
    </Card>
    </>}
  </section>;
}
