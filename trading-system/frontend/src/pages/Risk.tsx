import { useEffect, useState } from "react";
import { api, fmt, pct, type RiskState } from "../api";
import { ActionButton, Badge, Card, Empty, ErrorLine, Stat } from "../components/ui";
import { usePoll } from "../hooks";

type Limits = Record<string, number | boolean>;
type RiskResp = { limits: Limits; hard_caps: Record<string, number>; confirmed: boolean; confirmed_info: { by: string; at: string } | null; state: RiskState; equity: number; drawdown: number | null; exposure: number | null; exposure_pct: number | null; warnings: { ts: number; kind: string; msg: string }[] };

const LABELS: Record<string, string> = {
  max_risk_per_trade: "Max risk per trade (fraction of equity)", max_daily_loss: "Max daily loss", max_weekly_loss: "Max weekly loss",
  max_drawdown: "Max drawdown from peak", max_open_positions: "Max open positions", max_position_pct: "Max position size (fraction of equity)",
  max_total_exposure: "Max total exposure (fraction of equity)", max_leverage: "Leverage (1 = off)", max_slippage_bps: "Max slippage (bps)",
  max_spread_bps: "Max spread (bps)", max_data_age_s: "Max quote age (s)", max_orders_per_hour: "Max orders per hour (anomaly)",
  max_consecutive_errors: "Max consecutive errors", max_disconnect_s: "Max exchange disconnect (s)", trailing_stop: "Trailing stop",
};

export const Risk = () => {
  const { data: r, error, reload } = usePoll<RiskResp>("/risk", 5000);
  const [edit, setEdit] = useState<Limits | null>(null);
  const [pw, setPw] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { if (r && !edit) setEdit(r.limits); }, [r, edit]);
  if (!r || !edit) return <ErrorLine error={error ?? "loading…"} />;
  const s = r.state;
  const halted = s.kill_switch || s.breaker;

  const save = async (confirmLoosen: boolean) => {
    try {
      const res = await api.put<{ loosened: string[] }>("/risk/limits", { limits: edit, password: pw, confirm_loosen: confirmLoosen });
      setMsg(res.loosened.length ? `Saved. Loosened: ${res.loosened.join(", ")}` : "Saved.");
      setPw("");
      await reload();
    } catch (e) {
      const m = (e as Error).message;
      if (m.includes("increase risk") && window.confirm(`${m}\n\nThese changes INCREASE risk. Continue? (password required below)`)) {
        if (!pw) { setMsg("Enter your password to confirm loosening limits."); return; }
        await save(true);
      } else setMsg(m);
    }
  };

  return (
    <>
      <div className="stats">
        <Stat label="State" value={<Badge tone={halted ? "bad" : s.paused ? "warn" : "ok"}>{s.kill_switch ? "KILL SWITCH" : s.breaker ? "CIRCUIT BREAKER" : s.paused ? "paused" : "normal"}</Badge>} sub={s.kill_reason || s.breaker_reason} />
        <Stat label="Drawdown" value={pct(r.drawdown)} sub={`limit ${pct(r.limits.max_drawdown as number, 0)}`} tone={(r.drawdown ?? 0) > (r.limits.max_drawdown as number) / 2 ? "warn" : undefined} />
        <Stat label="Today vs start" value={s.day_start_equity ? pct(r.equity / s.day_start_equity - 1) : "—"} sub={`limit -${pct(r.limits.max_daily_loss as number, 0)}`} />
        <Stat label="Exposure" value={fmt(r.exposure)} sub={`${pct(r.exposure_pct)} of equity (limit ${pct(r.limits.max_total_exposure as number, 0)})`} />
        <Stat label="Peak equity" value={fmt(s.peak_equity)} />
      </div>

      <Card title="Emergency">
        <div className="row wrap">
          <ActionButton variant="danger" confirm="Close ALL positions and halt trading?" onClick={async () => { await api.post("/risk/kill", { reason: "risk page emergency stop" }); await reload(); }}>Emergency kill switch</ActionButton>
          {halted && (
            <>
              <input type="password" placeholder="password to reset" value={pw} onChange={(e) => setPw(e.target.value)} aria-label="Password" />
              <ActionButton confirm="Reset the halt? Trading stays paused until you press Resume on the dashboard."
                onClick={async () => { await api.post("/risk/reset", { password: pw }); setPw(""); await api.post("/control/pause"); await reload(); }}>Reset halt</ActionButton>
            </>
          )}
        </div>
        <p className="small muted">Halts never lift by themselves. A reset needs your password and leaves trading paused.</p>
      </Card>

      <Card title="Limits" actions={<Badge tone={r.confirmed ? "ok" : "warn"}>{r.confirmed ? `confirmed by ${r.confirmed_info?.by}` : "not confirmed (required for testnet/live)"}</Badge>}>
        <div className="form-grid">
          {Object.entries(edit).map(([k, v]) => (
            <label key={k}>{LABELS[k] ?? k}
              {typeof v === "boolean"
                ? <input type="checkbox" checked={v} onChange={(e) => setEdit({ ...edit, [k]: e.target.checked })} />
                : <input type="number" step="any" value={v} onChange={(e) => setEdit({ ...edit, [k]: Number(e.target.value) })} />}
            </label>
          ))}
        </div>
        <p className="small muted">Hard caps from server environment: leverage ≤ {r.hard_caps.max_leverage}, risk per trade ≤ {pct(r.hard_caps.max_risk_per_trade)}. Tightening is immediate; loosening needs your password and is audited.</p>
        <div className="row wrap">
          <input type="password" placeholder="password (for loosening / confirming)" value={pw} onChange={(e) => setPw(e.target.value)} aria-label="Password" />
          <ActionButton variant="primary" onClick={() => save(false)}>Save limits</ActionButton>
          <ActionButton onClick={async () => { await api.post("/risk/confirm", { password: pw }); setPw(""); setMsg("Limits confirmed."); await reload(); }}>Confirm current limits</ActionButton>
        </div>
        {msg && <p className="small">{msg}</p>}
      </Card>

      <Card title="Warnings & events">
        {r.warnings.length === 0 ? <Empty>No risk events.</Empty> : (
          <ul className="events">{r.warnings.slice().reverse().map((w, i) => <li key={i} className="warning"><b>{w.kind}</b> {new Date(w.ts * 1000).toLocaleString()} — {w.msg}</li>)}</ul>
        )}
      </Card>
    </>
  );
};
