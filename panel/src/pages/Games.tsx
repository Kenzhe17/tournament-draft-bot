import { useEffect, useState } from "react";
import { api, type Minigame } from "../api";
import {
  Badge, DataTable, EmptyState, ErrorState, LoadingState, Modal,
  PageHeader, SectionCard, Toast,
} from "../components/ui";
import { t } from "../i18n/ru";

export default function Games() {
  const [games, setGames] = useState<Minigame[]>([]);
  const [all, setAll] = useState(false);
  const [editing, setEditing] = useState<Minigame | null>(null);
  const [err, setErr] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = () => {
    setLoading(true); setErr("");
    api.games(all).then(r => setGames(r.games))
      .catch(e => setErr(String(e))).finally(() => setLoading(false));
  };
  useEffect(load, [all]); // eslint-disable-line react-hooks/exhaustive-deps

  const save = async () => {
    if (!editing) return;
    setErr("");
    try {
      await api.gameUpdate(editing.id, {
        name: editing.name, description: editing.description,
        category: editing.category, difficulty: editing.difficulty,
        min_bet: editing.min_bet, max_bet: editing.max_bet,
        multiplier: editing.multiplier, is_pvp: editing.is_pvp,
        is_pve: editing.is_pve, is_active: editing.is_active,
      });
      setToast(`Обновлено: ${editing.id}`);
      setEditing(null);
      load();
    } catch (e) { setErr(String(e)); }
  };

  const f = (k: keyof Minigame) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setEditing(ed => ed ? { ...ed, [k]: e.target.type === "checkbox" ? (e.target as HTMLInputElement).checked
      : e.target.type === "number" ? +e.target.value : e.target.value } as Minigame : ed);

  const activeCount = games.filter(g => g.is_active).length;

  return (
    <>
      <PageHeader title={t("nav.games")}
        subtitle="Мини-игры: лимиты, множители, активность"
        actions={
          <label className="cc-muted cc-small">
            <input type="checkbox" checked={all}
              onChange={e => setAll(e.target.checked)} /> показать неактивные
          </label>
        } />
      {err && <div className="error-box">{err}</div>}
      <SectionCard title={`Игр: ${games.length}`}
        subtitle={`Активных: ${activeCount}`} padded={false}>
        {loading ? <LoadingState /> : err ? <ErrorState message={err} onRetry={load} /> : (
          <DataTable rows={games} keyOf={g => g.id} onRowClick={g => setEditing({ ...g })}
            empty={<EmptyState title="Нет игр" />}
            columns={[
              { key: "name", label: "Игра", render: g => (
                <span><strong>{g.name}</strong>
                  <div className="mono cc-muted" style={{ fontSize: 11 }}>{g.id}</div></span>) },
              { key: "category", label: "Категория" },
              { key: "difficulty", label: "Сложность" },
              { key: "bets", label: "Ставки", align: "right",
                render: g => <span className="mono">{g.min_bet}–{g.max_bet}</span> },
              { key: "mult", label: "Множитель", align: "right",
                render: g => <span className="mono">×{g.multiplier}</span> },
              { key: "type", label: "Тип",
                render: g => <span className="cc-muted cc-small">
                  {[g.is_pvp && "PvP", g.is_pve && "PvE"].filter(Boolean).join(" ") || "—"}</span> },
              { key: "active", label: "Статус",
                render: g => g.is_active
                  ? <Badge tone="ok">активна</Badge>
                  : <Badge tone="muted">выкл</Badge> },
            ]} />
        )}
      </SectionCard>
      <Modal open={!!editing} onClose={() => setEditing(null)}
        title={editing ? `Редактирование: ${editing.id}` : ""}
        footer={<>
          <button className="btn secondary" onClick={() => setEditing(null)}>{t("common.cancel")}</button>
          <button className="btn" onClick={save}>{t("common.save")}</button>
        </>} wide>
        {editing && (
          <div className="cc-form-grid">
            <label className="cc-field">Название
              <input className="cc-input" value={editing.name} onChange={f("name")} /></label>
            <label className="cc-field">Категория
              <input className="cc-input" value={editing.category} onChange={f("category")} /></label>
            <label className="cc-field">Сложность
              <input className="cc-input" value={editing.difficulty} onChange={f("difficulty")} /></label>
            <label className="cc-field">Мин. ставка
              <input className="cc-input" type="number" value={editing.min_bet} onChange={f("min_bet")} /></label>
            <label className="cc-field">Макс. ставка
              <input className="cc-input" type="number" value={editing.max_bet} onChange={f("max_bet")} /></label>
            <label className="cc-field">Множитель
              <input className="cc-input" type="number" step="any" value={editing.multiplier} onChange={f("multiplier")} /></label>
            <label className="cc-field cc-span">Описание
              <input className="cc-input" value={editing.description} onChange={f("description")} /></label>
            <div className="cc-row cc-span">
              <label className="cc-muted cc-small"><input type="checkbox" checked={editing.is_pvp} onChange={f("is_pvp")} /> PvP</label>
              <label className="cc-muted cc-small"><input type="checkbox" checked={editing.is_pve} onChange={f("is_pve")} /> PvE</label>
              <label className="cc-muted cc-small"><input type="checkbox" checked={editing.is_active} onChange={f("is_active")} /> активна</label>
            </div>
          </div>
        )}
      </Modal>
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
