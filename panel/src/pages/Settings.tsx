import { useEffect, useMemo, useState } from "react";
import { api, ApiError, type SettingDef, type SettingValue } from "../api";
import {
  Badge, ConfirmDialog, Drawer, EmptyState, ErrorState, IdText,
  LoadingState, PageHeader, SearchInput, SectionCard, Select, Toast,
} from "../components/ui";
import { t } from "../i18n/ru";
import { meHasPerm } from "../nav";

const MODULE_LABELS: Record<string, string> = {
  feature: "Feature Flags",
  elo: "ELO (ultimatum/SR)",
  rating: "Rating (CLASSIC ELO)",
  matchmaking: "Matchmaking",
  economy: "Economy",
  reputation: "Reputation (REP)",
  tournament: "Tournament",
  vac: "VAC / Модерация",
  discord: "Discord",
};

function ValueEditor({ def, value, onSave, saving }:
  { def: SettingDef; value: unknown; onSave: (v: unknown) => void; saving: boolean }) {
  const canEdit = def.runtime_editable && meHasPerm("settings.manage") && meHasPerm(def.permission);
  const [local, setLocal] = useState<unknown>(value);
  useEffect(() => setLocal(value), [value]);

  const input = (() => {
    if (def.type === "bool") {
      return (
        <select className="cc-input" value={String(local)}
          onChange={e => setLocal(e.target.value === "true")}
          disabled={!canEdit}>
          <option value="true">true</option>
          <option value="false">false</option>
        </select>
      );
    }
    if (def.type === "json") {
      return (
        <textarea className="cc-input" rows={3} style={{ width: "100%", fontFamily: "var(--font-mono)", fontSize: 12 }}
          value={typeof local === "string" ? local : JSON.stringify(local)}
          disabled={!canEdit}
          onChange={e => setLocal(e.target.value)} />
      );
    }
    return (
      <input className="cc-input"
        type={def.type === "float" ? "number" : "text"}
        step={def.type === "float" ? "any" : undefined}
        value={local === null || local === undefined ? "" : String(local)}
        disabled={!canEdit}
        onChange={e => {
          const v = e.target.value;
          if (def.type === "int") setLocal(v === "" ? "" : parseInt(v, 10));
          else if (def.type === "float") setLocal(v === "" ? "" : parseFloat(v));
          else setLocal(v);
        }} />
    );
  })();

  return (
    <div className="cc-row" style={{ justifyContent: "space-between", width: "100%" }}>
      <div style={{ flex: 1, minWidth: 200 }}>{input}</div>
      <button className="btn" disabled={!canEdit || saving}
        onClick={() => {
          if (!canEdit) return;
          let v = local;
          if (def.type === "json" && typeof v === "string") {
            try { v = JSON.parse(v); } catch { return; }
          }
          onSave(v);
        }}>{saving ? "…" : t("common.save")}</button>
    </div>
  );
}

export default function Settings({ module, embedded }: {
  module: string | null; embedded?: boolean;
}) {
  const [defs, setDefs] = useState<SettingDef[]>([]);
  const [values, setValues] = useState<Record<string, SettingValue>>({});
  const [modules, setModules] = useState<string[]>([]);
  const [activeModule, setActiveModule] = useState<string | null>(module);
  const [q, setQ] = useState("");
  const [err, setErr] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const [saving, setSaving] = useState("");
  const [historyFor, setHistoryFor] = useState<string | null>(null);
  const historyDef = defs.find(d => d.key === historyFor);
  const canRollback = !!historyDef && historyDef.runtime_editable && meHasPerm("settings.manage") && meHasPerm(historyDef.permission);
  const [history, setHistory] = useState<Record<string, unknown>[]>([]);
  const [rollbackTarget, setRollbackTarget] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);

  const load = async (mod: string | null) => {
    setErr(""); setLoading(true);
    try {
      const [s, v] = await Promise.all([
        api.listSettings(mod ?? undefined),
        api.listValues(),
      ]);
      setDefs(s.settings);
      setModules(s.modules);
      setValues(Object.fromEntries(v.values.map(x => [x.key, x])));
    } catch (e) { setErr(String(e)); }
    finally { setLoading(false); }
  };

  useEffect(() => { load(activeModule); }, [activeModule]);
  useEffect(() => { if (module) setActiveModule(module); }, [module]);

  const filtered = useMemo(() => {
    const s = q.trim().toLowerCase();
    if (!s) return defs;
    return defs.filter(d => d.key.toLowerCase().includes(s)
      || d.description.toLowerCase().includes(s));
  }, [defs, q]);

  const grouped = useMemo(() => {
    const m = new Map<string, SettingDef[]>();
    for (const d of filtered) {
      const arr = m.get(d.module) || [];
      arr.push(d); m.set(d.module, arr);
    }
    return m;
  }, [filtered]);

  const save = async (key: string, value: unknown, version?: number) => {
    setSaving(key); setErr("");
    try {
      await api.setSetting(key, value, version);
      setToast(`Записано в PG: ${key}. Применение ботом не подтверждено.`);
      await load(activeModule);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setErr(`Конфликт версий для ${key} — значение изменено извне. Обновите страницу.`);
      } else setErr(String(e));
    } finally { setSaving(""); }
  };

  const showHistory = async (key: string) => {
    setHistory([]);
    setHistoryFor(key);
    try {
      const h = await api.settingHistory(key);
      setHistory(h.history as Record<string, unknown>[]);
    } catch (e) { setErr(String(e)); }
  };

  const doRollback = async (v: number) => {
    if (!historyFor || !canRollback) return;
    try {
      await api.rollbackSetting(historyFor, v);
      setToast(`Откачено: ${historyFor} → v${v}`);
      setHistoryFor(null);
      await load(activeModule);
    } catch (e) { setErr(String(e)); }
  };

  return (
    <>
      {!embedded && (
        <PageHeader title={module ? (MODULE_LABELS[module] || module) : t("nav.settings")}
          subtitle="Настройки PG. Сохранение не подтверждает применение ботом; подключённые флаги синхронизируются без перезапуска." />)}
      <SectionCard>
        <div className="cc-row">
          <Select value={activeModule ?? ""} onChange={v => setActiveModule(v || null)}
            placeholder="Все модули"
            options={modules.map(m => ({ value: m, label: MODULE_LABELS[m] || m }))} />
          <SearchInput value={q} onChange={setQ} placeholder="Ключ или описание…" />
          <button className="btn secondary" onClick={() => load(activeModule)}>{t("common.refresh")}</button>
        </div>
      </SectionCard>
      {err && <div className="error-box">{err}</div>}
      {loading ? <LoadingState /> : grouped.size === 0 ? (
        <EmptyState title="Нет настроек" />
      ) : [...grouped.entries()].map(([mod, list]) => (
        <SectionCard key={mod} title={MODULE_LABELS[mod] || mod}
          subtitle={`${list.length} параметров`} padded={false}>
          <table className="cc-table">
            <thead><tr><th>Ключ</th><th>Значение</th><th>Тип</th><th></th></tr></thead>
            <tbody>
              {list.map(d => {
                const val = values[d.key];
                const changed = val && !val.is_default;
                return (
                  <tr key={d.key}>
                    <td style={{ maxWidth: 300 }}>
                      <div className="mono cc-small">{d.key}</div>
                      <div className="cc-muted cc-small">{d.description}</div>
                      <span className="cc-row" style={{ marginTop: 4 }}>
                        {changed && <Badge tone="accent">изменено</Badge>}
                        {val?.is_default && <Badge tone="muted">по умолчанию</Badge>}
                        {d.panel_state === "connected" && <Badge tone="ok">Подключено</Badge>}
                        {d.panel_state === "retired" && <Badge tone="muted">Выводится из эксплуатации</Badge>}
                        {d.panel_state === "protected" && <Badge tone="muted">Условия зафиксированы</Badge>}
                        {d.consumers_pending && <Badge tone="warn">Не полностью подключено</Badge>}
                        {!d.runtime_editable && <Badge tone="muted">Только просмотр</Badge>}
                        {d.panel_state === "connected" && val?.is_default && <div className="cc-muted cc-small">Нет записи PG; возможен legacy fallback.</div>}
                      </span>
                    </td>
                    <td style={{ minWidth: 240 }}>
                      <ValueEditor def={d} value={val?.value ?? d.default}
                        saving={!!saving || !val}
                        onSave={v => save(d.key, v, val?.version)} />
                    </td>
                    <td className="cc-muted cc-small">{d.type}</td>
                    <td>
                      <button className="btn secondary" style={{ padding: "4px 9px", fontSize: 12 }}
                        onClick={() => showHistory(d.key)}>История</button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </SectionCard>
      ))}
      <Drawer open={!!historyFor} onClose={() => setHistoryFor(null)}
        title={`История: ${historyFor ?? ""}`}>
        <table className="cc-table">
          <thead><tr><th>Версия</th><th>Значение</th><th>Когда</th><th>Кем</th><th></th></tr></thead>
          <tbody>
            {history.map((h, i) => (
              <tr key={i}>
                <td className="mono">v{String(h.version ?? "?")}</td>
                <td className="mono cc-small" style={{ maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis" }}>
                  {JSON.stringify(h.value ?? h.new_value ?? "")}</td>
                <td className="cc-muted cc-small">{String(h.created_at ?? "").slice(0, 19).replace("T", " ")}</td>
                <td><IdText value={String(h.actor_id ?? "")} /></td>
                <td><button className="btn secondary" style={{ padding: "3px 8px", fontSize: 11 }}
                  disabled={!canRollback} onClick={() => setRollbackTarget(Number(h.version))}>Откат</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </Drawer>
      <ConfirmDialog open={rollbackTarget != null} onClose={() => setRollbackTarget(null)} danger
        title={`Откатить ${historyFor ?? ""}?`}
        message={`Вернуться к версии v${rollbackTarget}. Действие записывается в аудит.`}
        confirmLabel="Откатить"
        onConfirm={() => rollbackTarget != null && doRollback(rollbackTarget)} />
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
