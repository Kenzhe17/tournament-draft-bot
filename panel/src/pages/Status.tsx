import { useEffect, useState } from "react";
import { api, type Dashboard, type Health, type ServiceStatus } from "../api";
import {
  Badge, EmptyState, ErrorState, LoadingState,
  PageHeader, SectionCard, StatCard,
} from "../components/ui";
import { t } from "../i18n/ru";

function ts(v?: string | null) {
  return v ? String(v).slice(0, 19).replace("T", " ") : "—";
}

export default function StatusPage({ title, description, health: healthProp }: {
  title: string; description: string; health?: string;
}) {
  const [dash, setDash] = useState<Dashboard | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    const load = () => {
      Promise.allSettled([api.dashboard(), api.health()]).then(([d, h]) => {
        if (!alive) return;
        if (d.status === "fulfilled") setDash(d.value);
        if (h.status === "fulfilled") setHealth(h.value);
        if (d.status === "rejected" && h.status === "rejected")
          setErr(String(d.reason));
        setLoading(false);
      });
    };
    load();
    const id = setInterval(load, 60_000); // bounded refresh
    return () => { alive = false; clearInterval(id); };
  }, []);

  if (loading && !dash) return <LoadingState />;
  if (err && !dash) {
    return (
      <>
        <PageHeader title={title} subtitle={description} />
        <SectionCard><ErrorState message={err} onRetry={() => window.location.reload()} /></SectionCard>
      </>);
  }

  const bot = dash?.bot;
  const services = dash?.services ?? [];
  const hStatus = healthProp ?? (health?.status === "ok" ? "ok"
    : health ? "degraded" : "unknown");

  return (
    <>
      <PageHeader title={title} subtitle={description ||
        "Статус сервисов, базы данных и фоновых задач"}
        actions={<Badge tone={hStatus === "ok" ? "ok" : hStatus === "down" ? "err" : "warn"}>
          {hStatus === "ok" ? t("state.ok") : hStatus}</Badge>} />
      <div className="cc-stats">
        <StatCard label="Discord-бот"
          value={bot ? (bot.online ? "онлайн" : "офлайн") : "—"}
          tone={bot?.online ? "ok" : bot ? "err" : "muted"}
          hint={bot?.last_seen ? ts(bot.last_seen) : undefined} />
        <StatCard label="Панель" value={health?.service ?? "—"}
          hint={health?.status ?? undefined}
          tone={health?.status === "ok" ? "ok" : health ? "warn" : "muted"} />
        <StatCard label="База данных" value={health?.database ?? dash?.database ?? "—"}
          tone={health?.database === "up" || dash?.database === "up" ? "ok" : "warn"} />
        <StatCard label="Конфигурация" value={health?.config ?? "—"}
          tone={health?.config === "ok" ? "ok" : health?.config ? "warn" : "muted"} />
      </div>
      <SectionCard title="Сервисы" subtitle="Heartbeat-статусы, сообщаемые сервисами"
        padded={false}>
        {!services.length ? (
          <EmptyState title="Нет данных о сервисах"
            hint="Сервисы ещё не отправили heartbeat." />
        ) : (
          <table className="cc-table">
            <thead><tr>
              <th>Сервис</th><th>Статус</th><th>Версия</th>
              <th>Последний heartbeat</th>
            </tr></thead>
            <tbody>
              {services.map((s: ServiceStatus) => (
                <tr key={s.service}>
                  <td><strong>{s.service}</strong></td>
                  <td><Badge tone={s.stale ? "warn" : "ok"}>
                    {s.stale ? "устарел" : "активен"}</Badge></td>
                  <td className="cc-muted cc-small mono">
                    {s.version_info?.version
                      ? String(s.version_info.version)
                      : JSON.stringify(s.version_info ?? {})}</td>
                  <td className="cc-muted cc-small">{ts(s.last_seen)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </SectionCard>
      {dash?.counts && Object.keys(dash.counts).length > 0 && (
        <SectionCard title="Счётчики">
          <div className="cc-stats">
            {Object.entries(dash.counts).slice(0, 8).map(([k, v]) => (
              <StatCard key={k} label={k} value={v} />
            ))}
          </div>
        </SectionCard>
      )}
      <p className="cc-muted cc-small">
        Метрики CPU/RAM не отображаются: панель не собирает их без реальных
        источников. Обновление — раз в 60 секунд.
      </p>
    </>
  );
}
