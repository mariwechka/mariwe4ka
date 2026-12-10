import { useState, type ReactNode } from "react";

export const Card = ({ title, children, actions, className = "" }: { title?: ReactNode; children: ReactNode; actions?: ReactNode; className?: string }) => (
  <section className={`card ${className}`}>
    {(title || actions) && (
      <header className="card-head">
        {title && <h2>{title}</h2>}
        {actions && <div className="card-actions">{actions}</div>}
      </header>
    )}
    {children}
  </section>
);

export const Stat = ({ label, value, tone, sub }: { label: string; value: ReactNode; tone?: "pos" | "neg" | "warn"; sub?: ReactNode }) => (
  <div className="stat">
    <div className="stat-label">{label}</div>
    <div className={`stat-value ${tone ?? ""}`}>{value}</div>
    {sub && <div className="stat-sub">{sub}</div>}
  </div>
);

export const Badge = ({ children, tone = "muted" }: { children: ReactNode; tone?: "ok" | "warn" | "bad" | "muted" | "info" }) => (
  <span className={`badge ${tone}`}>{children}</span>
);

export const tone = (v: number | null | undefined): "pos" | "neg" | undefined =>
  v === null || v === undefined || v === 0 ? undefined : v > 0 ? "pos" : "neg";

export const ErrorLine = ({ error }: { error: string | null }) => (error ? <p className="error" role="alert">{error}</p> : null);

/** Button that runs an async action, shows progress and the server's error. */
export const ActionButton = ({ onClick, children, variant = "", confirm, disabled }: {
  onClick: () => Promise<unknown>; children: ReactNode; variant?: "" | "danger" | "primary" | "ghost"; confirm?: string; disabled?: boolean;
}) => {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  return (
    <span className="action">
      <button
        className={`btn ${variant}`}
        disabled={busy || disabled}
        onClick={async () => {
          if (confirm && !window.confirm(confirm)) return;
          setBusy(true);
          setErr(null);
          try {
            await onClick();
          } catch (e) {
            setErr((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? "…" : children}
      </button>
      {err && <span className="error small">{err}</span>}
    </span>
  );
};

export const Empty = ({ children }: { children: ReactNode }) => <p className="empty">{children}</p>;

export const PaperBanner = ({ paper, mode }: { paper: boolean; mode: string }) =>
  paper ? (
    <div className="banner paper">PAPER TRADING — virtual balance with real market prices. No real money is used.</div>
  ) : mode === "testnet" ? (
    <div className="banner testnet">TESTNET — exchange test environment, test funds only.</div>
  ) : (
    <div className="banner live">LIVE TRADING — real funds at risk.</div>
  );
