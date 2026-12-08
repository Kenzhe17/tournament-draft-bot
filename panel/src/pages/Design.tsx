import { useEffect, useState } from "react";
import { adminApi, type TemplateRow } from "../api";
import {
  DataTable, EmptyState, ErrorState, IdText, LoadingState, Modal,
  PageHeader, SectionCard, Toast,
} from "../components/ui";
import { t } from "../i18n/ru";

export default function Design() {
  const [templates, setTemplates] = useState<TemplateRow[]>([]);
  const [selected, setSelected] = useState<TemplateRow | null>(null);
  const [payloadText, setPayloadText] = useState("");
  const [newKey, setNewKey] = useState("");
  const [err, setErr] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = () => {
    setLoading(true);
    adminApi.templates().then(r => setTemplates(r.items))
      .catch(e => setErr(String(e))).finally(() => setLoading(false));
  };
  useEffect(load, []);

  const open = (tpl: TemplateRow) => {
    setSelected(tpl);
    setPayloadText(JSON.stringify(tpl.payload, null, 2));
    setNewKey(tpl.key);
  };

  const save = async () => {
    setErr("");
    let payload: Record<string, unknown>;
    try { payload = JSON.parse(payloadText); }
    catch { setErr("Невалидный JSON"); return; }
    try {
      const r = await adminApi.putTemplate(newKey.trim(), payload);
      setToast(`Сохранено: ${newKey} v${r.version}`);
      load();
    } catch (e) { setErr(String(e)); }
  };

  return (
    <>
      <PageHeader title={t("nav.design")} subtitle="CV2 шаблоны сообщений"
        actions={<button className="btn" onClick={() => { setSelected(null); setNewKey(""); setPayloadText("{}"); }}>+ Шаблон</button>} />
      {err && <div className="error-box">{err}</div>}
      <SectionCard title={`Шаблоны: ${templates.length}`} padded={false}>
        {loading ? <LoadingState /> : err ? <ErrorState message={err} onRetry={load} /> : (
          <DataTable rows={templates} keyOf={x => `${x.guild_id}:${x.key}`}
            onRowClick={open}
            empty={<EmptyState title="Шаблонов нет" hint="Откройте редактор и создайте первый." />}
            columns={[
              { key: "key", label: "Ключ", render: x => <span className="mono">{x.key}</span> },
              { key: "version", label: "Версия", render: x => <span className="mono">v{x.version}</span> },
              { key: "updated_at", label: "Обновлён",
                render: x => <span className="cc-muted">{String(x.updated_at).slice(0, 19).replace("T", " ")}</span> },
              { key: "updated_by", label: "Кем", render: x => <IdText value={String(x.updated_by)} /> },
            ]} />
        )}
      </SectionCard>
      <Modal open={!!selected || newKey !== "" || payloadText !== ""}
        onClose={() => { setSelected(null); setPayloadText(""); setNewKey(""); }}
        title={selected ? `Редактирование: ${selected.key}` : "Новый шаблон"}
        footer={<>
          <button className="btn secondary" onClick={() => { setSelected(null); setPayloadText(""); setNewKey(""); }}>{t("common.cancel")}</button>
          <button className="btn" onClick={save}>Опубликовать</button>
        </>} wide>
        <div className="cc-field" style={{ marginBottom: 10 }}>
          <span className="cc-muted cc-small">template.key</span>
          <input className="cc-input" placeholder="welcome.card" value={newKey}
            onChange={e => setNewKey(e.target.value)} />
        </div>
        <textarea className="cc-input" rows={14} style={{ width: "100%", fontFamily: "var(--font-mono)", fontSize: 12 }}
          value={payloadText} onChange={e => setPayloadText(e.target.value)}
          placeholder='{"title": "...", "text": "...", "color": 5814783}' />
        <p className="cc-muted cc-small" style={{ marginBottom: 0, marginTop: 10 }}>
          payload — JSON-описание шаблона. custom_id и обработчики кнопок
          заданы кодом бота. Каждое сохранение — новая версия + Audit Log.
        </p>
      </Modal>
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
