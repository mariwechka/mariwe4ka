import { useEffect, useState } from "react";
import { api, type Json } from "../api";
import { ActionButton, Badge, Card, ErrorLine } from "../components/ui";
import { usePoll } from "../hooks";

type KeyStatus = { configured: boolean; hint?: string };
type SettingsResp = {
  market: { exchange_id: string; market_type: string; symbols: string[]; timeframes: string[]; decision_timeframe: string };
  available_timeframes: string[]; supported_exchanges: string[];
  keys: Record<"live" | "testnet", Record<string, KeyStatus>>; keys_note: string;
  telegram: { bot_configured: boolean; env_allowed_ids: number[]; panel_allowed_ids: number[]; notify: Record<string, boolean> };
  live_trading_allowed_env: boolean;
};
type Preflight = { ok: boolean; checks: { check: string; ok: boolean; detail: string }[] };
const PHRASE = "I UNDERSTAND THAT REAL MONEY IS AT RISK";

export const Settings = () => {
  const { data: s, error, reload } = usePoll<SettingsResp>("/settings", 60000);
  const status = usePoll<{ mode: string; desired_mode: string; live_permission: Json }>("/status", 5000);
  const [m, setM] = useState<SettingsResp["market"] | null>(null);
  const [tg, setTg] = useState<{ ids: string; notify: Record<string, boolean> } | null>(null);
  const [pf, setPf] = useState<Preflight | null>(null);
  const [keyCheck, setKeyCheck] = useState<Json | null>(null);
  const [modeForm, setModeForm] = useState({ password: "", confirmation: "" });
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => {
    if (s && !m) setM(s.market);
    if (s && !tg) setTg({ ids: s.telegram.panel_allowed_ids.join(", "), notify: s.telegram.notify });
  }, [s, m, tg]);
  if (!s || !m || !tg) return <ErrorLine error={error ?? "loading…"} />;

  const switchMode = async (mode: string) => {
    setMsg(null);
    try {
      await api.post("/mode", { mode, ...modeForm });
      setMsg(`Mode change to ${mode} requested; the worker applies it after re-running all checks.`);
    } catch (e) {
      const t = (e as Error).message;
      try { setPf(JSON.parse(t) as Preflight); setMsg("Refused: pre-flight checks failed (see list)."); } catch { setMsg(t); }
    }
    setModeForm({ password: "", confirmation: "" });
    await status.reload();
  };

  return (
    <>
      <Card title="Trading mode" actions={<span>current <Badge tone={status.data?.mode === "live" ? "bad" : status.data?.mode === "testnet" ? "warn" : "info"}>{status.data?.mode ?? "?"}</Badge></span>}>
        <p className="small muted">Paper is the default and the fallback. Testnet and live require confirmed risk limits, keys in the server .env without withdrawal permission, and your password. Live additionally requires LIVE_TRADING_ALLOWED=true on the server ({s.live_trading_allowed_env ? "set" : "NOT set"}), 10+ closed paper trades and the typed phrase. A restart never re-enables live trading unless all checks pass again.</p>
        <div className="form-grid">
          <label>Password<input type="password" value={modeForm.password} onChange={(e) => setModeForm({ ...modeForm, password: e.target.value })} /></label>
          <label>Live confirmation phrase<input placeholder={PHRASE} value={modeForm.confirmation} onChange={(e) => setModeForm({ ...modeForm, confirmation: e.target.value })} /></label>
        </div>
        <div className="row wrap">
          <ActionButton onClick={() => switchMode("paper")}>Paper</ActionButton>
          <ActionButton onClick={() => switchMode("testnet")}>OKX Demo / Testnet</ActionButton>
          <ActionButton variant="danger" confirm="Request LIVE trading with real funds?" onClick={() => switchMode("live")}>Live</ActionButton>
          <ActionButton variant="ghost" onClick={async () => setPf(await api.get<Preflight>("/mode/preflight?mode=live"))}>Check live readiness</ActionButton>
          <ActionButton variant="ghost" onClick={async () => setPf(await api.get<Preflight>("/mode/preflight?mode=testnet"))}>Check testnet readiness</ActionButton>
          {status.data?.mode === "live" && <ActionButton variant="danger" onClick={async () => { await api.post("/mode/revoke-live"); await status.reload(); }}>Revoke live permission</ActionButton>}
        </div>
        {msg && <p className="small">{msg}</p>}
        {pf && (
          <ul className="checks">{pf.checks.map((c) => <li key={c.check} className={c.ok ? "pos" : "neg"}>{c.ok ? "✓" : "✗"} {c.check} <span className="muted small">{c.detail}</span></li>)}</ul>
        )}
      </Card>

      <Card title="Exchange & instruments">
        <div className="form-grid">
          <label>Exchange<select value={m.exchange_id} onChange={(e) => setM({ ...m, exchange_id: e.target.value })}>{s.supported_exchanges.map((x) => <option key={x}>{x}</option>)}</select></label>
          <label>Market<select value={m.market_type} onChange={(e) => setM({ ...m, market_type: e.target.value })}><option value="spot">spot (long only)</option><option value="swap">perpetual swap</option></select></label>
          <label>Symbols (comma separated)<input value={m.symbols.join(", ")} onChange={(e) => setM({ ...m, symbols: e.target.value.split(",").map((x) => x.trim()).filter(Boolean) })} /></label>
          <label>Decision timeframe<select value={m.decision_timeframe} onChange={(e) => setM({ ...m, decision_timeframe: e.target.value })}>{s.available_timeframes.map((t) => <option key={t}>{t}</option>)}</select></label>
        </div>
        <div className="row wrap">{s.available_timeframes.map((t) => (
          <label key={t} className="check"><input type="checkbox" checked={m.timeframes.includes(t)} onChange={(e) => setM({ ...m, timeframes: e.target.checked ? [...m.timeframes, t] : m.timeframes.filter((x) => x !== t) })} />{t}</label>))}
        </div>
        <p className="small muted">Perpetual symbols use the form BTC/USDT:USDT. Symbols are validated against the exchange before saving; changes apply when no position is open.</p>
        <ActionButton variant="primary" onClick={async () => { await api.put("/settings", m); setMsg("Market settings saved."); await reload(); }}>Save</ActionButton>
      </Card>

      <Card title="API keys">
        <p className="small muted">{s.keys_note}</p>
        <table className="kv"><tbody>
          {(["testnet", "live"] as const).map((env) => Object.entries(s.keys[env]).map(([k, v]) => (
            <tr key={env + k}><td>{env} {k}</td><td>{v.configured ? <Badge tone="ok">configured {v.hint}</Badge> : <Badge>not set</Badge>}</td></tr>)))}
        </tbody></table>
        <div className="row wrap">
          <ActionButton onClick={async () => setKeyCheck(await api.post<Json>("/settings/keys/check", { mode: "testnet" }))}>Check testnet key</ActionButton>
          <ActionButton onClick={async () => setKeyCheck(await api.post<Json>("/settings/keys/check", { mode: "live" }))}>Check live key</ActionButton>
        </div>
        {keyCheck && <p className={keyCheck.ok ? "pos small" : "neg small"}>{String(keyCheck.detail)}</p>}
      </Card>

      <Card title="Telegram">
        <p className="small">Bot token: {s.telegram.bot_configured ? <Badge tone="ok">configured</Badge> : <Badge tone="warn">not set (TELEGRAM_BOT_TOKEN in .env)</Badge>} · ids from .env: {s.telegram.env_allowed_ids.join(", ") || "none"}</p>
        <div className="form-grid">
          <label>Extra allowed Telegram user ids<input value={tg.ids} onChange={(e) => setTg({ ...tg, ids: e.target.value })} placeholder="123456789, 987654321" /></label>
        </div>
        <div className="row wrap">{["trades", "errors", "risk", "decisions"].map((k) => (
          <label key={k} className="check"><input type="checkbox" checked={tg.notify[k] ?? false} onChange={(e) => setTg({ ...tg, notify: { ...tg.notify, [k]: e.target.checked } })} />notify {k}</label>))}
        </div>
        <ActionButton variant="primary" onClick={async () => {
          await api.put("/settings/telegram", { allowed_ids: tg.ids.split(",").map((x) => x.trim()).filter(Boolean).map(Number), notify: tg.notify });
          setMsg("Telegram settings saved."); await reload();
        }}>Save</ActionButton>
      </Card>
      <AuditLog />
    </>
  );
};

const AuditLog = () => {
  const { data } = usePoll<{ id: number; ts: string; actor: string; source: string; action: string; ip: string | null }[]>("/audit?limit=50", 15000);
  return (
    <Card title="Audit log">
      <div className="table-wrap"><table>
        <thead><tr><th>Time</th><th>Who</th><th>Source</th><th>Action</th><th>IP</th></tr></thead>
        <tbody>{(data ?? []).map((a) => <tr key={a.id}><td className="nowrap">{new Date(a.ts).toLocaleString()}</td><td>{a.actor}</td><td>{a.source}</td><td>{a.action}</td><td>{a.ip ?? ""}</td></tr>)}</tbody>
      </table></div>
    </Card>
  );
};
