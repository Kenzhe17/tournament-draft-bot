import { useEffect, useState } from "react";
import { adminApi, api, type BotSnapshot, type TournamentSnap, type MMQueueSnap } from "../api";
import {
  Badge, ConfirmDialog, DataTable, EmptyState, ErrorState, IdText,
  LoadingState, PageHeader, SectionCard, Toast,
} from "../components/ui";
import { t } from "../i18n/ru";

type TRow = TournamentSnap & { guild_id: string };
type QRow = MMQueueSnap & { guild_id: string };

const PHASE_TONE: Record<string, "ok" | "warn" | "err" | "muted" | "info"> = {
  COMPLETE: "muted", REGISTRATION: "info", DRAFT: "info",
  ACTIVE: "ok", FINISHED: "muted",
};

export default function Tournaments() {
  const [snap, setSnap] = useState<BotSnapshot | null>(null);
  const [err, setErr] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const [cancelTarget, setCancelTarget] = useState<TRow | null>(null);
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

  const cancel = async (t: TRow) => {
    setErr("");
    try {
      const r = await api.actions("tournament.cancel",
        { channel_id: t.channel_id }, `tcancel:${t.id}:${Date.now()}`);
      setToast("Запрос отмены отправлен боту — обновление Discord через state-machine.");
      setTimeout(load, 5000);
    } catch (e) { setErr(String(e)); }
    finally { setCancelTarget(null); }
  };

  const tournaments: TRow[] = Object.entries(snap?.tournaments || {}).flatMap(
    ([gid, list]) => list.map(t => ({ ...t, guild_id: gid })));
  const queues: QRow[] = Object.entries(snap?.matchmaking || {}).flatMap(
    ([gid, list]) => list.map((q: MMQueueSnap) => ({ ...q, guild_id: gid })));

  return (
    <>
      <PageHeader title={t("nav.tournaments")}
        subtitle="Активные турниры и очереди матчмейкинга"
        actions={<button className="btn secondary" onClick={load}>{t("common.refresh")}</button>} />
      {err && <div className="error-box">{err}</div>}
      {snap && !snap.available && (
        <SectionCard><ErrorState message={snap.reason ?? "Снимок бота недоступен"} onRetry={load} /></SectionCard>
      )}
      {loading && !snap ? <LoadingState /> : snap?.available ? (
        <>
          <p className="cc-muted cc-small">
            Снимок бота: {snap.last_seen ? String(snap.last_seen).slice(0, 19).replace("T", " ") : "—"}.
            Мутации выполняет бот через Admin Actions.
          </p>
          <SectionCard title={`Активные турниры: ${tournaments.length}`} padded={false}>
            <DataTable rows={tournaments} keyOf={t => t.id}
              empty={<EmptyState title="Активных турниров нет" />}
              columns={[
                { key: "id", label: "ID", render: t => (
                  <span className="mono cc-muted cc-small" title={t.id}>{t.id.slice(0, 12)}…</span>) },
                { key: "channel_id", label: "Канал",
                  render: t => <IdText value={t.channel_id} /> },
                { key: "size", label: "Размер" },
                { key: "phase", label: "Фаза",
                  render: t => <Badge tone={PHASE_TONE[t.phase] ?? "muted"}>{t.phase}</Badge> },
                { key: "registration", label: "Регистрация" },
                { key: "formation_mode", label: "Режим" },
                { key: "players", label: "Игроки", align: "right",
                  render: t => Object.values((t.players || {}) as Record<string, number>)
                    .reduce<number>((a, b) => a + b, 0) },
                { key: "is_test", label: "", render: t =>
                  t.is_test ? <Badge tone="warn">test</Badge> : null },
                { key: "actions", label: "", render: t => (
                  <span className="cc-row">
                    <button className="btn secondary" style={{ padding: "3px 9px", fontSize: 12 }}
                      onClick={() => setCancelTarget(t)}>Отменить</button>
                  </span>) },
              ]} />
          </SectionCard>
          <SectionCard title={`Очереди Matchmaking: ${queues.length}`} padded={false}>
            <DataTable rows={queues}
              keyOf={q => `${q.channel_id}-${q.format}-${q.match_num}`}
              empty={<EmptyState title="Активных очередей нет" />}
              columns={[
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
                  render: q => q.tournament_channel_id ? <IdText value={q.tournament_channel_id} /> : "—" },
              ]} />
          </SectionCard>
        </>
      ) : null}
      <ConfirmDialog open={!!cancelTarget} onClose={() => setCancelTarget(null)} danger
        title={`Отменить турнир (канал ${cancelTarget?.channel_id})?`}
        message={`Фаза: ${cancelTarget?.phase}. Бот удалит турнир и обновит Discord через свою state-machine.`}
        confirmLabel="Отменить турнир"
        onConfirm={() => cancelTarget && cancel(cancelTarget)} />
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
