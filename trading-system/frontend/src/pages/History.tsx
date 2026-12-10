import { useState } from "react";
import { fmt, signed, type Json, type Position } from "../api";
import { Badge, Card, Empty, ErrorLine, tone } from "../components/ui";
import { usePoll } from "../hooks";

type Order = { id: number; client_id: string; symbol: string; side: string; qty: number; status: string; filled: number; avg_price: number | null; fee: number; purpose: string; created_at: string; error: string | null; mode: string };
type DecisionRow = { id: number; ts: string; symbol: string; action: string; confidence: number; reasons: string[]; risk: Json | null; executed: boolean };

export const History = () => {
  const [tab, setTab] = useState<"trades" | "orders" | "decisions">("trades");
  const trades = usePoll<Position[]>(tab === "trades" ? "/trades?limit=200" : null, 15000);
  const orders = usePoll<Order[]>(tab === "orders" ? "/orders?limit=200" : null, 15000);
  const decisions = usePoll<DecisionRow[]>(tab === "decisions" ? "/decisions?limit=200" : null, 15000);
  const closed = (trades.data ?? []).filter((t) => t.status === "closed");
  const total = closed.reduce((a, t) => a + (t.pnl ?? 0), 0);
  const fees = closed.reduce((a, t) => a + t.fees, 0);

  return (
    <>
      <div className="tabs" role="tablist">
        {(["trades", "orders", "decisions"] as const).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>{t}</button>
        ))}
      </div>
      {tab === "trades" && (
        <Card title="Trades" actions={<span className="muted small">{closed.length} closed · net <b className={tone(total)}>{signed(total)}</b> · fees {fmt(fees)}</span>}>
          <ErrorLine error={trades.error} />
          {!trades.data?.length ? <Empty>No trades yet.</Empty> : (
            <div className="table-wrap"><table>
              <thead><tr><th>Opened</th><th>Closed</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>Fees</th><th>P&L</th><th>Why opened</th><th>Why closed</th></tr></thead>
              <tbody>{trades.data.map((t) => (
                <tr key={t.id}>
                  <td className="nowrap">{new Date(t.opened_at).toLocaleString()}</td>
                  <td className="nowrap">{t.closed_at ? new Date(t.closed_at).toLocaleString() : <Badge tone="info">open</Badge>}</td>
                  <td>{t.symbol}</td><td><Badge tone={t.direction === "long" ? "ok" : "bad"}>{t.direction}</Badge></td>
                  <td>{fmt(t.qty, 6)}</td><td>{fmt(t.entry_price)}</td><td>{fmt(t.exit_price)}</td><td>{fmt(t.fees, 4)}</td>
                  <td className={tone(t.pnl)}>{signed(t.pnl)}</td>
                  <td className="small clip" title={t.open_reason}>{t.open_reason}</td><td className="small">{t.close_reason ?? ""}</td>
                </tr>))}
              </tbody>
            </table></div>
          )}
        </Card>
      )}
      {tab === "orders" && (
        <Card title="Orders">
          {!orders.data?.length ? <Empty>No orders yet.</Empty> : (
            <div className="table-wrap"><table>
              <thead><tr><th>Time</th><th>Mode</th><th>Symbol</th><th>Side</th><th>Purpose</th><th>Qty</th><th>Filled</th><th>Avg</th><th>Fee</th><th>Status</th><th>Error</th></tr></thead>
              <tbody>{orders.data.map((o) => (
                <tr key={o.id}><td className="nowrap">{new Date(o.created_at).toLocaleString()}</td><td>{o.mode}</td><td>{o.symbol}</td><td>{o.side}</td><td>{o.purpose}</td>
                  <td>{fmt(o.qty, 6)}</td><td>{fmt(o.filled, 6)}</td><td>{fmt(o.avg_price)}</td><td>{fmt(o.fee, 4)}</td>
                  <td><Badge tone={o.status === "filled" ? "ok" : o.status === "rejected" ? "bad" : "warn"}>{o.status}</Badge></td><td className="small">{o.error ?? ""}</td></tr>))}
              </tbody>
            </table></div>
          )}
        </Card>
      )}
      {tab === "decisions" && (
        <Card title="Decision log (every evaluation, including HOLD)">
          {!decisions.data?.length ? <Empty>No decisions yet.</Empty> : (
            <div className="table-wrap"><table>
              <thead><tr><th>Time</th><th>Symbol</th><th>Action</th><th>Conf.</th><th>Executed</th><th>Explanation</th><th>Risk</th></tr></thead>
              <tbody>{decisions.data.map((d) => (
                <tr key={d.id}><td className="nowrap">{new Date(d.ts).toLocaleString()}</td><td>{d.symbol}</td>
                  <td><Badge tone={d.action === "LONG" ? "ok" : d.action === "SHORT" ? "bad" : "muted"}>{d.action}</Badge></td>
                  <td>{fmt(d.confidence)}</td><td>{d.executed ? "yes" : ""}</td>
                  <td className="small">{d.reasons.join(" | ")}</td>
                  <td className="small">{d.risk ? `${d.risk.approved ? "approved" : "rejected"}: ${(d.risk.reasons as string[]).join("; ")}` : ""}</td></tr>))}
              </tbody>
            </table></div>
          )}
        </Card>
      )}
    </>
  );
};
