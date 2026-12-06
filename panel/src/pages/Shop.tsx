import { useEffect, useMemo, useState } from "react";
import { api, type ShopItem } from "../api";
import {
  Badge, ConfirmDialog, DataTable, EmptyState, ErrorState,
  LoadingState, Modal, PageHeader, SearchInput, SectionCard, Select,
  Toast,
} from "../components/ui";
import { t } from "../i18n/ru";

const CATEGORIES = ["icons", "tags", "services", "roles", "access", "cases"];
const RARITIES = ["basic", "premium", "elite", "special"];
const COSMETIC_TYPES = ["color", "icon", "tag", "frame"];
const ITEM_TYPES = ["cosmetic", "role", "service"];

const EMPTY: Partial<ShopItem> = {
  name: "", description: "", price: 0, category: "icons",
  rarity: "basic", is_sellable: true, is_active: true,
  cosmetic_type: "icon", value: "", item_type: "cosmetic",
  role_id: null, required_level: 0,
};

const RARITY_TONE: Record<string, "muted" | "info" | "accent" | "warn"> = {
  basic: "muted", premium: "info", elite: "accent", special: "warn",
};

export default function Shop() {
  const [items, setItems] = useState<ShopItem[]>([]);
  const [showInactive, setShowInactive] = useState(false);
  const [editing, setEditing] = useState<Partial<ShopItem> | null>(null);
  const [del, setDel] = useState<ShopItem | null>(null);
  const [err, setErr] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState("");
  const [cat, setCat] = useState("");
  const [rar, setRar] = useState("");

  const load = () => {
    setLoading(true); setErr("");
    api.shopItems(showInactive).then(r => setItems(r.items))
      .catch(e => setErr(String(e))).finally(() => setLoading(false));
  };
  useEffect(load, [showInactive]); // eslint-disable-line react-hooks/exhaustive-deps

  const filtered = useMemo(() => items.filter(it => {
    if (cat && it.category !== cat) return false;
    if (rar && it.rarity !== rar) return false;
    if (q) {
      const s = q.toLowerCase();
      return it.name.toLowerCase().includes(s) || it.id.toLowerCase().includes(s);
    }
    return true;
  }), [items, q, cat, rar]);

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setErr("");
    try { await fn(); setToast(ok); load(); }
    catch (e) { setErr(String(e)); }
  };

  const save = () => {
    if (!editing) return;
    const isNew = !items.some(i => i.id === editing.id) && !editing.id;
    const body = { ...editing };
    if (isNew) {
      body.id = (body.name || "item").toLowerCase().replace(/[^a-z0-9]+/g, "_");
    }
    run(() => isNew ? api.shopCreate(body) : api.shopUpdate(editing.id!, body),
      isNew ? "Создано" : "Обновлено");
    setEditing(null);
  };

  const isNew = editing ? !items.some(i => i.id === editing.id) && !editing.id : false;

  return (
    <>
      <PageHeader title={t("nav.shop")} subtitle="Каталог товаров магазина"
        actions={<button className="btn" onClick={() => setEditing({ ...EMPTY })}>+ Товар</button>} />
      <SectionCard>
        <div className="cc-row">
          <SearchInput value={q} onChange={setQ} placeholder="Название или ID…" />
          <Select value={cat} onChange={setCat} placeholder="Категория"
            options={CATEGORIES.map(c => ({ value: c, label: c }))} />
          <Select value={rar} onChange={setRar} placeholder="Редкость"
            options={RARITIES.map(r => ({ value: r, label: r }))} />
          <label className="cc-muted cc-small">
            <input type="checkbox" checked={showInactive}
              onChange={e => setShowInactive(e.target.checked)} /> скрытые
          </label>
        </div>
      </SectionCard>
      {err && <div className="error-box">{err}</div>}
      <SectionCard title={`Товаров: ${filtered.length}`} padded={false}>
        {loading ? <LoadingState /> : err ? <ErrorState message={err} onRetry={load} /> : (
          <DataTable rows={filtered} keyOf={i => i.id} onRowClick={i => setEditing({ ...i })}
            empty={<EmptyState title="Нет товаров" hint="Измените фильтры или создайте товар." />}
            columns={[
              { key: "name", label: "Товар", render: i => (
                <span><strong>{i.name}</strong>
                  <div className="cc-muted cc-small">{i.description?.slice(0, 70)}</div></span>) },
              { key: "id", label: "ID", render: i => <span className="mono cc-muted cc-small">{i.id}</span> },
              { key: "category", label: "Категория" },
              { key: "price", label: "Цена", align: "right",
                render: i => <span className="mono">{i.price}</span> },
              { key: "rarity", label: "Редкость",
                render: i => <Badge tone={RARITY_TONE[i.rarity] ?? "muted"}>{i.rarity}</Badge> },
              { key: "active", label: "Статус",
                render: i => i.is_active
                  ? <Badge tone="ok">активен</Badge>
                  : <Badge tone="muted">скрыт</Badge> },
              { key: "actions", label: "", render: i => (
                <span className="cc-row" onClick={e => e.stopPropagation()}>
                  <button className="btn secondary" style={{ padding: "3px 9px", fontSize: 12 }}
                    onClick={() => setEditing({ ...i })}>Изм.</button>
                  <button className="btn secondary" style={{ padding: "3px 9px", fontSize: 12 }}
                    onClick={() => run(() => i.is_active ? api.shopHide(i.id) : api.shopShow(i.id),
                      i.is_active ? "Скрыто" : "Показано")}>{i.is_active ? "Скрыть" : "Показать"}</button>
                  <button className="btn danger" style={{ padding: "3px 9px", fontSize: 12 }}
                    onClick={() => setDel(i)}>✕</button>
                </span>) },
            ]} />
        )}
      </SectionCard>
      <Modal open={!!editing} onClose={() => setEditing(null)}
        title={isNew ? "Новый товар" : `Редактирование: ${editing?.id ?? ""}`}
        footer={<>
          <button className="btn secondary" onClick={() => setEditing(null)}>{t("common.cancel")}</button>
          <button className="btn" onClick={save}>{t("common.save")}</button>
        </>}
        wide>
        {editing && (
          <div className="cc-form-grid">
            <label className="cc-field">Название
              <input className="cc-input" value={editing.name ?? ""}
                onChange={e => setEditing({ ...editing, name: e.target.value })} /></label>
            <label className="cc-field">Категория
              <select className="cc-input" value={editing.category}
                onChange={e => setEditing({ ...editing, category: e.target.value })}>
                {CATEGORIES.map(c => <option key={c}>{c}</option>)}</select></label>
            <label className="cc-field">Цена
              <input className="cc-input" type="number" value={editing.price ?? 0}
                onChange={e => setEditing({ ...editing, price: +e.target.value })} /></label>
            <label className="cc-field">Редкость
              <select className="cc-input" value={editing.rarity}
                onChange={e => setEditing({ ...editing, rarity: e.target.value })}>
                {RARITIES.map(r => <option key={r}>{r}</option>)}</select></label>
            <label className="cc-field">Тип
              <select className="cc-input" value={editing.item_type}
                onChange={e => setEditing({ ...editing, item_type: e.target.value })}>
                {ITEM_TYPES.map(x => <option key={x}>{x}</option>)}</select></label>
            <label className="cc-field">Cosmetic type
              <select className="cc-input" value={editing.cosmetic_type}
                onChange={e => setEditing({ ...editing, cosmetic_type: e.target.value })}>
                {COSMETIC_TYPES.map(x => <option key={x}>{x}</option>)}</select></label>
            <label className="cc-field">Значение
              <input className="cc-input" value={editing.value ?? ""}
                onChange={e => setEditing({ ...editing, value: e.target.value })} /></label>
            <label className="cc-field">Мин. уровень
              <input className="cc-input" type="number" value={editing.required_level ?? 0}
                onChange={e => setEditing({ ...editing, required_level: +e.target.value })} /></label>
            <label className="cc-field cc-span">Описание
              <input className="cc-input" value={editing.description ?? ""}
                onChange={e => setEditing({ ...editing, description: e.target.value })} /></label>
            {editing.item_type === "role" && (
              <label className="cc-field">Role ID
                <input className="cc-input" type="number" value={editing.role_id ?? ""}
                  onChange={e => setEditing({ ...editing, role_id: +e.target.value })} /></label>
            )}
            <div className="cc-row cc-span">
              <label className="cc-muted cc-small"><input type="checkbox" checked={!!editing.is_active}
                onChange={e => setEditing({ ...editing, is_active: e.target.checked })} /> активен</label>
              <label className="cc-muted cc-small"><input type="checkbox" checked={!!editing.is_sellable}
                onChange={e => setEditing({ ...editing, is_sellable: e.target.checked })} /> продаваемый</label>
            </div>
          </div>
        )}
      </Modal>
      <ConfirmDialog open={!!del} onClose={() => setDel(null)} danger
        title={`Удалить ${del?.id ?? ""}?`}
        message="Действие необратимо. Товар будет удалён из каталога."
        confirmLabel="Удалить"
        onConfirm={() => del && run(() => api.shopDelete(del.id), "Удалено")} />
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
