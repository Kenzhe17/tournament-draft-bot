import { useEffect, useState } from "react";
import { adminApi, type BotSnapshot, type MMQueueSnap } from "../api";
import {
  Badge, DataTable, EmptyState, ErrorState, IdText,
  LoadingState, PageHeader, SectionCard,
} from "../components/ui";
import { t } from "../i18n/ru";
import Settings from "./Settings";

type QRow = MMQueueSnap & { guild_id: string };

export default function Matchmaking() {
  const [snap, setSnap] = useState<BotSnapshot | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);

  const load = () => {
    setLoading(true);
    adminApi.snapshot().then(setSnap)
      .catch(e => setErr(String(e))).finally(() => setLoading(false));
  };
  useEffect(() => {
    load();
    const id = setInterval(load, 30_000);
    return () => clearInterval(id);
  }, []);

  const queues: QRow[] = Object.entries(snap?.matchmaking || {}).flatMap(
    ([gid, list]) => list.map((q: MMQueueSnap) => ({ ...q, guild_id: gid })));

  return (
    <>
      <PageHeader title={t("nav.matchmaking")}
        subtitle="Очереди матчмейкинга в реальном времени и настройки поиска"
        actions={<button className="btn secondary" onClick={load}>
          {t("common.refresh")}</button>} />
      {err && <div className="error-box">{err}</div>}
      {snap && !snap.available && (
        <SectionCard><ErrorState
          message={snap.reason ?? "Снимок бота недоступен"} onRetry={load} /></SectionCard>)}
      {loading && !snap ? <LoadingState /> : snap?.available ? (
        <SectionCard title={`Активные очереди: ${queues.length}`} padded={false}>
          <DataTable rows={queues}
            keyOf={q => `${q.guild_id}-${q.channel_id}-${q.format}-${q.match_num}`}
            empty={<EmptyState title="Активных очередей нет"
              hint="Очереди появятся, когда игроки присоединятся к поиску в Discord." />}
            columns={[
              { key: "guild_id", label: "Гильдия", render: q => <IdText value={q.guild_id} /> },
              { key: "channel_id", label: "Канал", render: q => <IdText value={q.channel_id} /> },
              { key: "format", label: "Формат" },
              { key: "state", label: "Состояние",
                render: q => <Badge tone={q.state === "open" ? "ok" : "warn"}>{q.state}</Badge> },
              { key: "players", label: "Игроки", align: "right",
                render: q => `${q.players}${q.required ? `/${q.required}` : ""}` },
              { key: "names", label: "Участники",
                render: q => <span className="cc-muted cc-small">
                  {q.player_names.slice(0, 6).join(", ")}{q.player_names.length > 6 ? "…" : ""}</span> },
              { key: "tournament_channel_id", label: "→ Турнир",
                render: q => q.tournament_channel_id
                  ? <IdText value={q.tournament_channel_id} /> : "—" },
            ]} />
          <p className="cc-muted cc-small" style={{ padding: "8px 16px", margin: 0 }}>
            Снимок бота: {snap.last_seen
              ? String(snap.last_seen).slice(0, 19).replace("T", " ") : "—"}.
            Управление очередями выполняется игроками в Discord; изменения
            параметров поиска — ниже через настройки.
          </p>
        </SectionCard>
      ) : null}
      <Settings module="matchmaking" embedded />
    </>
  );
}
