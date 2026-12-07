import { useEffect, useRef, useState } from "react";
import { api, type Minigame } from "../api";
import { meHasPerm } from "../nav";
import {
  Badge, DataTable, EmptyState, ErrorState, LoadingState, Modal,
  PageHeader, SectionCard, Toast,
} from "../components/ui";
import { t } from "../i18n/ru";

export default function Games() {
  const [games, setGames] = useState<Minigame[]>([]);
  const [all, setAll] = useState(true);
  const [editing, setEditing] = useState<Minigame | null>(null);
  const [err, setErr] = useState("");
  const [mutationError, setMutationError] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [revision, setRevision] = useState(0);
  const canManage = meHasPerm("games.manage");

  useEffect(() => {
    let live = true;
    setLoading(true); setErr("");
    api.games(all).then(r => { if (live) setGames(r.games); })
      .catch(e => { if (live) setErr(String(e)); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [all, revision]);

  const reload = () => setRevision(v => v + 1);
  const close = () => { if (!busyRef.current) { setEditing(null); setMutationError(""); } };
  const save = async () => {
    if (!editing || !canManage || busyRef.current) return;
    busyRef.current = true; setBusy(true); setMutationError("");
    try {
      await api.gameUpdate(editing.id, { is_active: !editing.is_active });
      setToast(`Доступность обновлена: ${editing.name}`);
      setEditing(null);
      reload();
    } catch (e) {
      // Unknown network outcome: close confirmation and fetch actual state;
      // never retry a financial/administrative operation automatically.
      setEditing(null);
      setMutationError(`Не удалось подтвердить изменение: ${String(e)}. Проверьте актуальный статус.`);
      reload();
    } finally {
      busyRef.current = false; setBusy(false);
    }
  };

  const activeCount = games.filter(g => g.is_active).length;

  return (
    <>
      <PageHeader title={t("nav.games")}
        subtitle="Доступность мини-игр ・ ставки и множители только для просмотра"
        actions={<div className="cc-row">
          <label className="cc-muted cc-small">
            <input type="checkbox" checked={all} disabled={busy || !!editing}
              onChange={e => setAll(e.target.checked)} /> показать неактивные
          </label>
          <button className="btn secondary" disabled={loading || busy || !!editing} onClick={reload}>Обновить</button>
        </div>} />
      {!canManage && <p className="cc-muted">Режим просмотра. Изменение доступности требует разрешения games.manage.</p>}
      {mutationError && <div className="error-box" role="alert">{mutationError}</div>}
      <SectionCard title={`Игр : ${games.length}`}
        subtitle={`Активных : ${activeCount}`} padded={false}>
        {loading ? <LoadingState /> : err ? <ErrorState message={err} onRetry={reload} /> : (
          <DataTable rows={games} keyOf={g => g.id}
            empty={<EmptyState title="Нет игр" />}
            columns={[
              { key: "name", label: "Игра", render: g => (
                <span><strong>{g.name}</strong><div className="mono cc-muted" style={{ fontSize: 11 }}>{g.id}</div></span>) },
              { key: "bets", label: "Ставки", align: "right", render: g => (
                <span className="mono">{g.g3_min_bet ?? g.min_bet}–{g.g3_max_bet ?? g.max_bet}</span>) },
              { key: "mult", label: "Кэф (RTP)", align: "right", render: g => g.gross_percent != null ? (
                <span className="mono">×{(g.gross_percent / 100).toFixed(2)}{g.rtp != null ? ` · ${g.rtp}` : ""}</span>
              ) : <span className="mono cc-muted">×{g.multiplier}</span> },
              { key: "type", label: "Тип", render: g => <span className="cc-muted cc-small">
                  {[g.is_pvp && "PvP", g.is_pve && "PvE"].filter(Boolean).join(" ") || "—"}</span> },
              { key: "active", label: "Статус", render: g => g.retired
                ? <Badge tone="muted">выведена</Badge>
                : g.is_active ? <Badge tone="ok">активна</Badge> : <Badge tone="muted">выкл</Badge> },
              { key: "action", label: "Действие", render: g => canManage && !g.retired ? (
                <button className="btn secondary" disabled={busy || !!editing} onClick={() => { setMutationError(""); setEditing({ ...g }); }}>
                  {g.is_active ? "Отключить" : "Включить"}
                </button>) : <span className="cc-muted">—</span> },
            ]} />
        )}
      </SectionCard>
      <Modal open={!!editing} onClose={close}
        title={editing ? `${editing.is_active ? "Отключить" : "Включить"} ・ ${editing.name}` : ""}
        footer={<>
          <button className="btn secondary" disabled={busy} onClick={close}>{t("common.cancel")}</button>
          <button className="btn" disabled={busy || !canManage} onClick={save}>{busy ? "Сохранение…" : "Подтвердить"}</button>
        </>}>
        <p>Изменяется только доступность игры в каталоге. Ставки, множители и правила не меняются.</p>
        <p className="cc-muted">Переключатель не запускает отмену операций. Влияние на уже начатые игры требует проверки перед выпуском.</p>
      </Modal>
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
