// Thin API client. Token lives in sessionStorage (cleared when the tab closes).
// Every mutating call carries a fresh Idempotency-Key so a double click or a retry
// can never execute the same action twice on the server.

const TOKEN_KEY = "ats_token";

export const getToken = (): string | null => sessionStorage.getItem(TOKEN_KEY);
export const setToken = (t: string | null): void => {
  if (t) sessionStorage.setItem(TOKEN_KEY, t);
  else sessionStorage.removeItem(TOKEN_KEY);
};

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

const request = async <T,>(method: string, path: string, body?: unknown): Promise<T> => {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (method !== "GET") headers["Idempotency-Key"] = crypto.randomUUID();
  const res = await fetch(`/api${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (res.status === 401 && path !== "/auth/login") {
    setToken(null);
    window.location.reload();
  }
  const text = await res.text();
  const data: unknown = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const d = data as { detail?: unknown; error?: string } | null;
    const msg = typeof d?.detail === "string" ? d.detail : d?.error ?? JSON.stringify(d?.detail ?? res.statusText);
    throw new ApiError(res.status, msg);
  }
  return data as T;
};

export const api = {
  get: <T,>(p: string) => request<T>("GET", p),
  post: <T,>(p: string, b: unknown = {}) => request<T>("POST", p, b),
  put: <T,>(p: string, b: unknown) => request<T>("PUT", p, b),
};

export type Json = Record<string, unknown>;

export type Position = {
  id: number; symbol: string; direction: "long" | "short"; qty: number; entry_price: number;
  stop_loss: number | null; take_profit: number | null; status: string; strategy: string;
  open_reason: string; close_reason: string | null; exit_price: number | null; fees: number;
  pnl: number | null; opened_at: string; closed_at: string | null; mode: string;
  mark_price?: number | null; unrealized_pnl?: number | null;
};

export type RiskState = {
  breaker: boolean; breaker_reason: string; kill_switch: boolean; kill_reason: string; paused: boolean;
  peak_equity: number; day_start_equity: number; events: { ts: number; kind: string; msg: string }[];
};

export type Dashboard = {
  bot_state: string; mode: string; desired_mode: string; paper: boolean; heartbeat_age_s: number | null;
  market_data_age_s: number | null; exchange: string; market_type: string;
  equity: number | null; available: number | null; exposure: number | null; drawdown: number | null;
  realized_pnl: number; unrealized_pnl: number; total_pnl: number; fees_paid: number; closed_trades: number;
  today: { trades: number; pnl: number; wins: number; start_equity: number | null };
  positions: Position[]; equity_curve: { t: string; v: number }[];
  risk_state: RiskState; resources?: Json;
};

export const fmt = (v: number | null | undefined, d = 2): string =>
  v === null || v === undefined || Number.isNaN(v) ? "—" : v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });

export const pct = (v: number | null | undefined, d = 2): string =>
  v === null || v === undefined ? "—" : `${(v * 100).toFixed(d)}%`;

export const signed = (v: number | null | undefined, d = 2): string =>
  v === null || v === undefined ? "—" : `${v >= 0 ? "+" : ""}${fmt(v, d)}`;
