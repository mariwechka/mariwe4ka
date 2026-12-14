import { fmt, pct, signed } from "../api";
import { Badge, Card, Empty, ErrorLine, Stat } from "../components/ui";
import { usePoll } from "../hooks";
import { CapitalExperiment, type Experiment46 } from "./CapitalExperiment";

type Psi = { avg10: number; avg60: number; avg300: number } | null;
type Disk = { name: string; busy_pct: number; queue: number; read_ms: number; write_ms: number; read_iops: number; write_iops: number };
type Container = { status: string; health: string | null; restarts: number; cpu_pct: number | null; mem_mb: number | null;
  image?: string; image_id?: string; image_created?: number; git_revision?: string; image_mismatch?: boolean };
type Coverage = { coverage: number; book_coverage: number; expected: number; recorded: number; books: number; stale_books: number };
type ResearchCheck = { state: string; db_ok: boolean | null; last_ok_age_s: number | null; reason?: string };
type Alert = { level: "critical" | "warning" | "info"; text: string };
type Health = {
  generated_ms: number;
  experiment46_1?: Experiment46 | null;
  vm: { load: number[]; io_full: Psi; memory_full: Psi; mem_total_mb: number; mem_available_mb: number };
  host: { age_s: number | null; boot_utc: string | null; ram_total_gb: number | null; ram_free_gb: number | null;
    disks: Disk[] | null; free_d_gb: number | null; free_c_gb: number | null };
  containers: Record<string, Container>; totals: { cpu_pct: number; mem_mb: number };
  freshness: Record<string, number | string | null>;
  backups: { same_disk_warning: string; postgres?: { file: string; age_h: number; count: number };
    predictive_sqlite?: { age_h: number; count: number }; lab_sqlite?: { age_h: number | null; integrity?: string; error?: string } };
  disk_forecast: { status: string; growth_gb_per_day?: number; free_after_gb?: Record<string, number>;
    days_until_critical?: number | null; note?: string };
  alerts: Alert[]; incidents_24h: { ts: number; what: string }[];
  research_job: { name: string; state: string; reason: string; utc: string } | null;
  autorun: { task: string; state: string; utc: string } | null;
  research: { e34: { ready: boolean; days_left: number; required_days: number; leakage_probe_ok: unknown;
    symbols: Record<string, { days: number; coverage: number; stale_share: number; days_with_long_gaps: number }> };
    ec42: { validation: string | null }; ec43: { validation: string | null }; ec44: { validation: string | null } };
  checkpoints: { at: string; what: string; days_left: number }[];
  data_quality?: { micro?: { symbols?: Record<string, Record<string, Coverage>> };
    accumulated_micro?: { observed_ms: number; symbols: Record<string, { book_coverage: number | null }> };
    predictive?: { tracks?: Record<string, { expected: number; recorded: number; missing: number }> };
    research_checks?: Record<string, ResearchCheck> };
  windows_diagnostics?: { utc: string; cpu_pct: number | null; ram_used_pct: number | null; acpi_c: number[];
    events: Record<string, { id: number; utc: string; provider: string; BugcheckCode?: string }[]> };
};
type Lab = { decisions: number; decisive: number; wins: number; losses: number; accuracy: number | null; void: number;
  skipped: number; net_virtual_usdt: number; max_drawdown_virtual_usdt: number; profit_factor: number | null;
  refusal_reasons: Record<string, number> };
type Track = { decisions: number; hold: number; wins: number; losses: number; void: number; accuracy: number | null };
type Window = { coverage: number; complete: boolean; note: string | null;
  infra: Record<string, number | null>; lab: Lab; shadow_tracks: Record<string, Track> };
type Reports = { generated_ms: number; label: string; windows: Record<string, Window> };

const LEVEL = { critical: "bad", warning: "warn", info: "info" } as const;
const age = (ms: number) => `${Math.round((Date.now() - ms) / 1000)} s ago`;
const n = (v: number | null | undefined, d = 1) => (v == null ? "—" : fmt(v, d));

export const SystemHealth = () => {
  const { data, error } = usePoll<{ status: Health | null; reports: Reports | null }>("/fixed-time/health", 15000);
  const h = data?.status;
  const r = data?.reports;
  return <><CapitalExperiment state={h?.experiment46_1} /><Card title="System Health & Research Progress" actions={<Badge tone="muted">Live off · read-only</Badge>}>
    <ErrorLine error={error} />
    {!h ? <Empty>The health monitor (diag42) has not written a status yet.</Empty> : <>
      <p className="muted small">Updated {age(h.generated_ms)}. Thresholds and actions are in OPERATIONS_RUNBOOK (stage 45):
        only research jobs are deferred or paused automatically; trading and data collection are never stopped by this monitor.</p>
      {h.alerts.length > 0 && <ul className="small">{h.alerts.map((a, i) =>
        <li key={i}><Badge tone={LEVEL[a.level]}>{a.level}</Badge> {a.text}</li>)}</ul>}
      <div className="stats">
        <Stat label="D: free" value={`${n(h.host.free_d_gb)} GB`} tone={(h.host.free_d_gb ?? 999) < 100 ? "warn" : undefined}
          sub={h.disk_forecast.status === "ok" ? `−${n(h.disk_forecast.growth_gb_per_day, 2)} GB/day · 30 d: ${n(h.disk_forecast.free_after_gb?.["30d"])} GB`
            : h.disk_forecast.note} />
        <Stat label="C: free" value={`${n(h.host.free_c_gb)} GB`} sub="system disk; no project data" />
        <Stat label="VM load (1/5/15)" value={h.vm.load.map((x) => fmt(x, 1)).join(" / ")} sub={`CPU in containers ${n(h.totals.cpu_pct)} %`} />
        <Stat label="IO pressure (5 min)" value={`${n(h.vm.io_full?.avg300)} %`} sub="share of time all VM tasks waited for disk" />
        <Stat label="VM memory" value={`${n(h.vm.mem_available_mb / 1024)} GB free`} sub={`host RAM free ${n(h.host.ram_free_gb)} GB`} />
      </div>
      <div className="table-wrap"><table>
        <thead><tr><th>Disk</th><th>Busy</th><th>Queue</th><th>Read ms</th><th>Write ms</th><th>Read IOPS</th><th>Write IOPS</th></tr></thead>
        <tbody>{(h.host.disks ?? []).map((d) => <tr key={d.name}><td>{d.name}</td><td>{n(d.busy_pct, 0)} %</td><td>{d.queue}</td>
          <td>{n(d.read_ms)}</td><td>{n(d.write_ms)}</td><td>{n(d.read_iops, 0)}</td><td>{n(d.write_iops, 0)}</td></tr>)}</tbody>
      </table></div>
      <p className="muted small">Host metrics {h.host.age_s != null ? `${h.host.age_s} s old` : "missing"} (watchdog, every 3 min) ·
        boot {h.host.boot_utc ?? "—"}</p>
      {h.windows_diagnostics && <div className="stats">
        <Stat label="Windows CPU / RAM" value={`${n(h.windows_diagnostics.cpu_pct)}% / ${n(h.windows_diagnostics.ram_used_pct)}%`}
          sub={`Sample ${age(Date.parse(h.windows_diagnostics.utc))}`} />
        <Stat label="ACPI thermal zones" value={h.windows_diagnostics.acpi_c.map((v) => `${n(v)} °C`).join(" / ") || "Unavailable"} />
        <Stat label="Windows events · 7 d" value={`${h.windows_diagnostics.events.shutdown?.length ?? 0} unexpected shutdowns`}
          sub={`WHEA ${h.windows_diagnostics.events.whea?.length ?? 0} · BugCheck ${h.windows_diagnostics.events.bugcheck?.length ?? 0}`} />
      </div>}
      <div className="table-wrap"><table>
        <thead><tr><th>Container</th><th>State</th><th>Restarts</th><th>CPU %</th><th>RAM MB</th><th>Image</th><th>Git</th><th>Built (UTC)</th></tr></thead>
        <tbody>{Object.entries(h.containers).map(([k, c]) => <tr key={k}><td>{k.replace("ats-stage20-", "")}</td>
          <td><Badge tone={c.status === "running" && (c.health ?? "healthy") === "healthy" ? "ok" : "bad"}>{c.health ?? c.status}</Badge></td>
          <td>{c.restarts}</td><td>{n(c.cpu_pct)}</td><td>{n(c.mem_mb, 0)}</td>
          <td title={c.image_id}>{c.image ?? "—"} {c.image_id?.replace("sha256:", "").slice(0, 12)}
            {c.image_mismatch && <Badge tone="warn">tag differs</Badge>}</td>
          <td title={c.git_revision}>{c.git_revision?.slice(0, 12) ?? "—"}</td>
          <td>{c.image_created ? new Date(c.image_created * 1000).toISOString().slice(0, 16).replace("T", " ") : "—"}</td></tr>)}</tbody>
      </table></div>
      <div className="stats">
        {Object.entries(h.freshness).map(([k, v]) => <Stat key={k} label={k} value={typeof v === "number" ? `${fmt(Math.max(0, v), 0)} s` : String(v)}
          tone={typeof v !== "number" || v > 120 ? "warn" : undefined} sub="since newest row" />)}
      </div>
      <div className="stats">
        <Stat label="Lab SQLite backup" value={h.backups.lab_sqlite?.age_h != null ? `${n(h.backups.lab_sqlite.age_h, 2)} h` : "—"}
          sub={h.backups.lab_sqlite?.error ?? `integrity ${h.backups.lab_sqlite?.integrity ?? "—"} · hourly`} />
        <Stat label="PostgreSQL dump" value={h.backups.postgres ? `${n(h.backups.postgres.age_h)} h` : "—"} sub={`${h.backups.postgres?.count ?? 0} kept · daily`} />
        <Stat label="Predictive snapshot" value={h.backups.predictive_sqlite ? `${n(h.backups.predictive_sqlite.age_h)} h` : "—"}
          sub={`${h.backups.predictive_sqlite?.count ?? 0} kept`} />
        <Stat label="Research job" value={h.research_job ? `${h.research_job.name}: ${h.research_job.state}` : "none yet"}
          sub={h.autorun ? `autorun ${h.autorun.task}: ${h.autorun.state}` : "autorun not run yet"} />
      </div>
      <p className="muted small">{h.backups.same_disk_warning}</p>
      <h4>Research progress</h4>
      <div className="stats">
        <Stat label="E3/E4 order-book data" value={h.research.e34.ready ? "ready" : `${n(h.research.e34.days_left)} days left`}
          sub={Object.entries(h.research.e34.symbols).map(([s, v]) => `${s.split("-")[0]} ${n(v.days)} d, ${pct(v.coverage)}`).join(" · ")} />
        <Stat label="ec42" value={h.research.ec42.validation ?? "—"} />
        <Stat label="ec43" value={h.research.ec43.validation ?? "—"} />
        <Stat label="ec44" value={h.research.ec44.validation ?? "—"} />
      </div>
      {h.data_quality?.micro?.symbols && <div className="table-wrap"><table>
        <thead><tr><th>E3/E4 coverage</th><th>15 min</th><th>1 h</th><th>6 h</th><th>24 h</th><th>Accumulated</th></tr></thead>
        <tbody>{Object.entries(h.data_quality.micro.symbols).map(([symbol, windows]) => <tr key={symbol}>
          <td>{symbol}</td>{["15m", "1h", "6h", "24h"].map((w) => <td key={w} title="Recorded seconds / observed book seconds">
            {pct(windows[w]?.coverage)} / {pct(windows[w]?.book_coverage)}</td>)}
          <td title="Accumulated book coverage, sampled hourly">
            {pct(h.data_quality?.accumulated_micro?.symbols[symbol]?.book_coverage)}</td></tr>)}</tbody>
      </table></div>}
      {h.data_quality?.predictive?.tracks && <div className="stats">
        {Object.entries(h.data_quality.predictive.tracks).map(([track, counts]) =>
          <Stat key={track} label={`Predictive ${track} · 1 h`} value={`${counts.recorded} / ${counts.expected}`}
            sub={`${counts.missing} missing minutes`} tone={counts.missing >= 2 ? "warn" : undefined} />)}
      </div>}
      {h.data_quality?.research_checks && <div className="table-wrap"><table>
        <thead><tr><th>Research service</th><th>Functional check</th><th>Last successful operation</th></tr></thead>
        <tbody>{Object.entries(h.data_quality.research_checks).map(([service, check]) => <tr key={service}>
          <td>{service}</td><td>{check.reason ?? check.state}</td><td>{n(check.last_ok_age_s, 0)} s</td></tr>)}</tbody>
      </table></div>}
      <ul className="small">{h.checkpoints.map((c) => <li key={c.at}>{c.at.slice(0, 10)} · {c.what}
        {c.days_left > 0 ? ` (in ${n(c.days_left)} d)` : " (reached)"}</li>)}</ul>
      {h.incidents_24h.length > 0 && <><h4>Incidents, 24 h</h4><ul className="small">{h.incidents_24h.slice(-10).map((i, k) =>
        <li key={k}>{new Date(i.ts).toISOString().slice(11, 19)} · {i.what}</li>)}</ul></>}
    </>}
    {r && <>
      <h4>Periodic reports <Badge tone="muted">{r.label}</Badge></h4>
      <div className="table-wrap"><table>
        <thead><tr><th>Window</th><th>Coverage</th><th>Decisive</th><th>Accuracy</th><th>VOID</th><th>Skipped</th>
          <th>Net (virtual)</th><th>PF</th><th>Max DD</th><th>RF/adaptive/meta HOLD</th><th>D: busy</th><th>Load max</th></tr></thead>
        <tbody>{Object.entries(r.windows).map(([k, w]) => <tr key={k}>
          <td>{k}</td><td>{w.complete ? pct(w.coverage) : <Badge tone="warn">incomplete {pct(w.coverage)}</Badge>}</td>
          <td>{w.lab.decisive}</td><td>{w.lab.accuracy != null ? pct(w.lab.accuracy) : "—"}</td><td>{w.lab.void}</td><td>{w.lab.skipped}</td>
          <td>{signed(w.lab.net_virtual_usdt, 2)}</td><td>{n(w.lab.profit_factor, 2)}</td><td>{n(w.lab.max_drawdown_virtual_usdt, 2)}</td>
          <td>{["control", "adaptive", "meta"].map((t) => w.shadow_tracks[t]?.hold ?? "—").join(" / ")}</td>
          <td>{n(w.infra.d_busy_avg, 0)} %</td><td>{n(w.infra.load1_max)}</td></tr>)}</tbody>
      </table></div>
      <p className="muted small">An incomplete window covers less monitoring history than its length; it is shown, not presented as complete.
        Lab figures are 26 virtual accounts; no real money is involved.</p>
    </>}
  </Card></>;
};
