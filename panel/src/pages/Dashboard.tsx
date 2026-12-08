import { useEffect, useState } from "react";
import { api, type Dashboard as Dash, type Health } from "../api";
import {
  Badge, EmptyState, ErrorState, LoadingState, PageHeader,
  SectionCard, StatCard,
} from "../components/ui";
import { t } from "../i18n/ru";
import ServerStatistics from "../components/ServerStatistics";

const COUNT_LABELS: Record<string, string> = {
  players: "Игроки (player_stats)",
  balances: "Балансы (user_balance)",
  mm_queues: "Открытые очереди MM",
  pending_actions: "Действия в очереди",
  audit_events: "События аудита",
};

const ts = (v?: string | null) => v ? String(v).slice(0, 19).replace("T", " ") : "—";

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

  const counts = Object.entries(dash.counts ?? {});

  return (
    <>
      <PageHeader title={t("nav.dashboard")}
        subtitle="Состояние сервисов и данных панели" />

      <div className="cc-stats">
        <StatCard label="Discord-бот"
          value={dash.bot?.online ? "online" : "offline"}
          tone={dash.bot?.online ? "ok" : "err"}
          hint={dash.bot?.last_seen ? `heartbeat ${ts(dash.bot.last_seen)}` : undefined} />
        <StatCard label="API панели"
          value={health?.status ?? t("common.unavailable")}
          tone={health?.status === "ok" ? "ok" : health ? "warn" : undefined} />
        <StatCard label="База данных"
          value={dash.database ?? health?.database ?? t("common.unavailable")}
          tone={dash.database === "up" ? "ok" : "err"} />
        <StatCard label="Сервисов в статусе"
          value={dash.services?.length ?? t("common.unavailable")} />
      </div>

      <ServerStatistics />
      <SectionCard title="Сервисы"
        subtitle="Heartbeat из admin_service_status">
        {!dash.services?.length ? <EmptyState title="Нет данных о сервисах"
          hint="Бот ещё не публиковал статус." /> : (
          <div className="cc-table-wrap">
            <table className="cc-table cc-table-dense">
              <thead><tr><th>Сервис</th><th>Статус</th><th>Heartbeat</th><th>Версия</th></tr></thead>
              <tbody>
                {dash.services.map(s => (
                  <tr key={s.service}>
                    <td className="mono cc-small">{s.service}</td>
                    <td>{s.stale
                      ? <Badge tone="warn">stale</Badge>
                      : <Badge tone="ok">fresh</Badge>}</td>
                    <td className="cc-muted cc-small">{ts(s.last_seen)}</td>
                    <td className="cc-muted cc-small">
                      {s.version_info && Object.keys(s.version_info).length
                        ? JSON.stringify(s.version_info) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </SectionCard>

      {counts.length > 0 && (
        <SectionCard title="Данные PostgreSQL">
          <div className="cc-stats">
            {counts.map(([k, v]) => (
              <StatCard key={k} label={COUNT_LABELS[k] ?? k} value={v} />
            ))}
          </div>
        </SectionCard>
      )}
    </>
  );
}
