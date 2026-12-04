import { useEffect, useState } from "react";
import { api, type Dashboard as Dash, type Health } from "../api";
import {
  Badge, EmptyState, ErrorState, LoadingState, PageHeader,
  SectionCard, StatCard,
} from "../components/ui";
import { t } from "../i18n/ru";

const STATUS_TONE: Record<string, "ok" | "warn" | "err" | "muted"> = {
  up: "ok", ok: "ok", online: "ok", running: "ok",
  degraded: "warn", stale: "warn", unknown: "warn",
  down: "err", offline: "err", error: "err",
};

export default function Dashboard() {
  const [dash, setDash] = useState<Dash | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [err, setErr] = useState("");
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let alive = true;
    const load = () => {
      api.dashboard().then(d => alive && setDash(d)).catch(e => alive && setErr(String(e)));
      api.health().then(h => alive && setHealth(h)).catch(() => alive && setHealth(null));
    };
    load();
    const id = setInterval(load, 30_000); // bounded refresh
    return () => { alive = false; clearInterval(id); };
  }, [tick]);

  if (err && !dash) return <ErrorState message={err} onRetry={() => { setErr(""); setTick(t => t + 1); }} />;
  if (!dash) return <LoadingState />;

  const services = (dash.services || []) as { name: string; status: string; extra?: Record<string, unknown> }[];
  const counts = (dash.counts || {}) as Record<string, number>;
  const countEntries = Object.entries(counts);

  return (
    <>
      <PageHeader title={t("nav.dashboard")}
        subtitle="Сводка состояния сервисов и данных" />

      <div className="cc-stats">
        <StatCard label="API панели"
          value={health ? health.status : t("common.unavailable")}
          tone={health?.status === "ok" ? "ok" : health ? "err" : undefined} />
        <StatCard label="База данных"
          value={health?.database ?? t("common.unavailable")}
          tone={health?.database === "up" ? "ok" : health ? "err" : undefined} />
        {services.map(s => (
          <StatCard key={s.name} label={s.name} value={s.status}
            tone={STATUS_TONE[s.status] ?? "muted"} />
        ))}
      </div>

      {countEntries.length > 0 && (
        <SectionCard title="Данные PostgreSQL">
          <div className="cc-table-wrap">
            <table className="cc-table cc-table-dense">
              <tbody>
                {countEntries.map(([k, v]) => (
                  <tr key={k}><td>{k}</td>
                    <td className="mono" style={{ textAlign: "right" }}>{v}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </SectionCard>
      )}

      {services.some(s => s.extra && Object.keys(s.extra).length > 0) && (
        <SectionCard title="Технические детали"
          subtitle="Сырые heartbeat-поля сервисов — для диагностики">
          {services.filter(s => s.extra && Object.keys(s.extra).length).map(s => (
            <details key={s.name} className="cc-details">
              <summary>{s.name} — {s.status}</summary>
              <pre className="mono cc-pre">{JSON.stringify(s.extra, null, 1)}</pre>
            </details>
          ))}
        </SectionCard>
      )}

      {!services.length && !countEntries.length && (
        <EmptyState title="Нет данных о сервисах"
          hint="Heartbeat сервисов ещё не поступал." />
      )}
    </>
  );
}
