import { api, fmt, pct, signed, type Dashboard as D } from "../api";
import { LineChart } from "../components/charts";
import { ActionButton, Badge, Card, Empty, ErrorLine, PaperBanner, Stat, tone } from "../components/ui";
import { usePoll, type BusEvent } from "../hooks";

const stateTone = (s: string) => (s === "running" ? "ok" : s === "paused" ? "warn" : "bad");

export const Dashboard = ({ events }: { events: BusEvent[] }) => {
  const { data: d, error, reload } = usePoll<D>("/dashboard", 5000);
  if (!d) return <ErrorLine error={error ?? "loading…"} />;
  return (
    <>
      <PaperBanner paper={d.paper} mode={d.mode} />
      <ErrorLine error={error} />
      <div className="stats">
        <Stat label={d.paper ? "Equity (virtual)" : "Equity"} value={fmt(d.equity)} sub={`available ${fmt(d.available)}`} />
        <Stat label="Total P&L" value={signed(d.total_pnl)} tone={tone(d.total_pnl)} sub={`realized ${signed(d.realized_pnl)} · open ${signed(d.unrealized_pnl)}`} />
        <Stat label="Today" value={signed(d.today.pnl)} tone={tone(d.today.pnl)} sub={`${d.today.trades} trades · ${d.today.wins} wins`} />
        <Stat label="Drawdown" value={pct(d.drawdown)} tone={d.drawdown && d.drawdown > 0.05 ? "warn" : undefined} sub={`exposure ${fmt(d.exposure)}`} />
        <Stat label="Bot" value={<Badge tone={stateTone(d.bot_state)}>{d.bot_state}</Badge>}
              sub={`${d.mode} · ${d.exchange ?? "?"} ${d.market_type ?? ""} · hb ${d.heartbeat_age_s?.toFixed(0) ?? "—"}s`} />
        <Stat label="Closed trades" value={d.closed_trades} sub={`fees ${fmt(d.fees_paid)}`} />
      </div>

      <div className="grid-2">
        <Card title="Equity curve" className="span-2">
          {d.equity_curve.length > 1 ? <LineChart points={d.equity_curve} /> : <Empty>Equity history appears after the worker has run for a few minutes.</Empty>}
        </Card>

        <Card title={`Open positions (${d.positions.length})`} className="span-2">
          {d.positions.length === 0 ? <Empty>No open positions.</Empty> : (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Symbol</th><th>Side</th><th>Qty</th><th>Entry</th><th>Mark</th><th>Stop</th><th>Target</th><th>uP&L</th><th /></tr></thead>
                <tbody>
                  {d.positions.map((p) => (
                    <tr key={p.id}>
                      <td>{p.symbol}</td>
                      <td><Badge tone={p.direction === "long" ? "ok" : "bad"}>{p.direction}</Badge></td>
                      <td>{fmt(p.qty, 6)}</td><td>{fmt(p.entry_price)}</td><td>{fmt(p.mark_price)}</td>
                      <td>{fmt(p.stop_loss)}</td><td>{fmt(p.take_profit)}</td>
                      <td className={tone(p.unrealized_pnl)}>{signed(p.unrealized_pnl)}</td>
                      <td><ActionButton variant="ghost" confirm={`Close ${p.symbol} at market?`} onClick={async () => { await api.post(`/positions/${p.id}/close`); await reload(); }}>Close</ActionButton></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>

        <Card title="Controls">
          <div className="row wrap">
            <ActionButton onClick={async () => { await api.post("/control/pause"); await reload(); }}>Pause new trades</ActionButton>
            <ActionButton onClick={async () => { await api.post("/control/resume"); await reload(); }}>Resume</ActionButton>
            <ActionButton variant="danger" confirm="EMERGENCY STOP: close all positions and halt trading?"
              onClick={async () => { await api.post("/risk/kill", { reason: "panel emergency stop" }); await reload(); }}>Emergency stop</ActionButton>
          </div>
          {(d.risk_state.breaker || d.risk_state.kill_switch) && (
            <p className="error">Halted: {d.risk_state.kill_reason || d.risk_state.breaker_reason}. Reset on the Risk page.</p>
          )}
        </Card>

        <Card title="Live events">
          {events.length === 0 ? <Empty>Waiting for events…</Empty> : (
            <ul className="events">
              {events.slice(0, 12).map((e, i) => (
                <li key={i} className={e.level}><b>{e.kind}</b> <span className="muted">{Object.entries(e.data).slice(0, 3).map(([k, v]) => `${k}: ${String(v).slice(0, 60)}`).join(" · ")}</span></li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </>
  );
};
