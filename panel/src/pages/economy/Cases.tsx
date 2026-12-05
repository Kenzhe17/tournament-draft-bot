import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, econApi, type EconCase, type EconCaseEvent } from "../../api";
import {
  Badge, DataTable, Drawer, EmptyState,
  IdText, LoadingState, Modal, PageHeader, SectionCard, Select, Toast,
} from "../../components/ui";
import { ts } from "./shared";

const STATUS_LABEL: Record<string, string> = {
  new: "Новый", reviewing: "На проверке", resolved: "Решено",
  dismissed: "Отклонено",
};
const STATUS_TONE: Record<string, "warn" | "info" | "ok" | "muted" | "accent"> = {
  new: "accent", reviewing: "info", resolved: "ok", dismissed: "muted",
};
const ALL_STATUSES = ["new", "reviewing", "resolved", "dismissed"];
const SEVERITY_OPTIONS = [
  { value: "info", label: "info" }, { value: "warning", label: "warning" },
  { value: "critical", label: "critical" },
];

interface NoteForm {
  note: string;
  evidence_class: "external" | "ledger";
  entry_ids: string;
  tx_ids: string;
  operation_ids: string;
  external_ref: string;
}
const EMPTY_NOTE: NoteForm = {
  note: "", evidence_class: "external", entry_ids: "",
  tx_ids: "", operation_ids: "", external_ref: "",
};

const csvIds = (s: string) =>
  s.split(",").map(x => x.trim()).filter(Boolean);

export default function Cases({ initialId }: { initialId?: number }) {
  const [items, setItems] = useState<EconCase[]>([]);
  const [detail, setDetail] = useState<{ case: EconCase; events: EconCaseEvent[] } | null>(null);
  const [title, setTitle] = useState("");
  const [sevNew, setSevNew] = useState("warning");
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<{ id: number; to: string } | null>(null);
  const [noteOpen, setNoteOpen] = useState(false);
  const [noteForm, setNoteForm] = useState<NoteForm>(EMPTY_NOTE);
  const [noteErr, setNoteErr] = useState("");
  const [resolution, setResolution] = useState("");
  const openedRef = useRef(false);

  const load = useCallback(async () => {
    try {
      const r = await econApi.cases();
      setItems(r.items);
    } catch (e) {
      setErr(e instanceof ApiError ? String(e.detail) : String(e));
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const open = async (id: number) => {
    setLoading(true);
    try { setDetail(await econApi.caseDetail(id)); }
    catch (e) { setErr(e instanceof ApiError ? String(e.detail) : String(e)); }
    finally { setLoading(false); }
  };
  useEffect(() => {
    if (initialId && !openedRef.current) {
      openedRef.current = true; void open(initialId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialId]);

  const create = async () => {
    if (!title.trim() || busy) return;
    setBusy(true); setErr("");
    try {
      await econApi.caseCreate(title.trim(), sevNew);
      setTitle(""); setToast("Дело создано"); void load();
    } catch (e) { setErr(e instanceof ApiError ? String(e.detail) : String(e)); }
    finally { setBusy(false); }
  };

  const doStatus = async (id: number, to: string) => {
    if (busy) return;
    setBusy(true); setErr("");
    try {
      await econApi.caseStatus(id, to, resolution.trim());
      setToast(`Статус → ${STATUS_LABEL[to] || to}`);
      await open(id); void load();
    } catch (e) { setErr(e instanceof ApiError ? String(e.detail) : String(e)); }
    finally { setBusy(false); setConfirm(null); setResolution(""); }
  };

  const submitNote = async () => {
    if (!detail || busy) return;
    const entryIds = csvIds(noteForm.entry_ids).map(Number).filter(Number.isFinite);
    const txIds = csvIds(noteForm.tx_ids);
    const opIds = csvIds(noteForm.operation_ids);
    const hasRefs = entryIds.length + txIds.length + opIds.length > 0;
    if (noteForm.evidence_class === "ledger" && !hasRefs) {
      setNoteErr("Класс «ledger» требует хотя бы одну ссылку на запись журнала");
      return;
    }
    if (noteForm.evidence_class === "external" && hasRefs) {
      setNoteErr("Ссылки на журнал требуют класс «ledger»");
      return;
    }
    if (!noteForm.note.trim()) { setNoteErr("Текст заметки обязателен"); return; }
    setBusy(true); setNoteErr("");
    try {
      await econApi.caseNote(detail.case.id, {
        note: noteForm.note.trim(),
        evidence_class: noteForm.evidence_class,
        entry_ids: entryIds,
        tx_ids: txIds,
        operation_ids: opIds,
        external_ref: noteForm.external_ref.trim(),
      });
      setToast("Заметка добавлена");
      setNoteOpen(false); setNoteForm(EMPTY_NOTE);
      await open(detail.case.id); void load();
    } catch (e) {
      setNoteErr(e instanceof ApiError ? String(e.detail) : String(e));
    } finally { setBusy(false); }
  };

  const exportCase = (id: number) =>
    window.open(`/api/economy-center/cases/${id}/export`, "_blank");

  const targets = detail
    ? ALL_STATUSES.filter(s => s !== detail.case.status) : [];

  return (
    <>
      <PageHeader title="Дела по экономике"
        subtitle="Расследования и доказательства — без автоматических санкций" />
      <SectionCard>
        <div className="cc-row" style={{ gap: 8 }}>
          <input className="cc-input" style={{ flex: 1 }} placeholder="Название дела"
            value={title} onChange={e => setTitle(e.target.value)}
            onKeyDown={e => e.key === "Enter" && void create()} />
          <Select value={sevNew} onChange={setSevNew} options={SEVERITY_OPTIONS} />
          <button className="btn" disabled={!title.trim() || busy} onClick={create}>
            {busy ? "Создание…" : "Создать"}</button>
        </div>
      </SectionCard>
      {err && <div className="error-box">{err}</div>}
      <div className="cc-grid-2">
        <SectionCard padded={false} title={`Дела (${items.length})`}>
          {loading && !items.length ? <LoadingState /> : (
            <DataTable rows={items} keyOf={c => c.id}
              empty={<EmptyState title="Дел нет" />}
              onRowClick={c => void open(c.id)}
              columns={[
                { key: "id", label: "#",
                  render: c => <IdText value={String(c.id)} /> },
                { key: "title", label: "Название",
                  render: c => <strong className="cc-small">{c.title}</strong> },
                { key: "status", label: "Статус",
                  render: c => <Badge tone={STATUS_TONE[c.status] || "muted"}>
                    {STATUS_LABEL[c.status] || c.status}</Badge> },
                { key: "severity", label: "Важн." },
                { key: "updated_at", label: "Обновлено",
                  render: c => <span className="cc-muted cc-small">{ts(c.updated_at)}</span> },
              ]} />
          )}
        </SectionCard>
        <SectionCard
          title={detail ? `Дело #${detail.case.id} — ${detail.case.title}` : "Детали дела"}>
          {loading && <LoadingState />}
          {!detail && !loading && (
            <EmptyState title="Дело не выбрано"
              hint="Выберите дело слева для просмотра событий и заметок." />)}
          {detail && (
            <>
              <div className="cc-kv">
                <span className="cc-muted">Статус</span>
                <Badge tone={STATUS_TONE[detail.case.status] || "muted"}>
                  {STATUS_LABEL[detail.case.status] || detail.case.status}</Badge>
                <span className="cc-muted">· важность {detail.case.severity}</span>
              </div>
              <div className="cc-row" style={{ gap: 6, marginTop: 10, flexWrap: "wrap" }}>
                {targets.map(s => (
                  <button key={s} className="btn secondary sm" disabled={busy}
                    onClick={() => setConfirm({ id: detail.case.id, to: s })}>
                    → {STATUS_LABEL[s] || s}</button>))}
                <button className="btn secondary sm" disabled={busy}
                  onClick={() => { setNoteForm(EMPTY_NOTE); setNoteErr(""); setNoteOpen(true); }}>
                  Заметка/доказательство</button>
                <button className="btn secondary sm"
                  onClick={() => exportCase(detail.case.id)}>
                  Экспорт</button>
              </div>
              <h3 className="cc-h3" style={{ marginTop: 14 }}>Хронология</h3>
              {detail.events.map(e => {
                const p = typeof e.payload === "string"
                  ? JSON.parse(e.payload) : e.payload;
                return (
                  <div key={e.id} className="cc-note">
                    <span className="cc-muted cc-small">
                      <Badge tone={e.event_type === "status_change" ? "info" : "muted"}>
                        {e.event_type}</Badge> {ts(e.created_at)}
                      {e.actor_id ? ` · ${e.actor_id}` : ""}</span>
                    {p?.from && p?.to && (
                      <div className="cc-small">
                        {STATUS_LABEL[p.from] || p.from} → {STATUS_LABEL[p.to] || p.to}
                        {p.resolution ? <span className="cc-muted"> — {p.resolution}</span> : null}
                      </div>)}
                    {p?.note && <p className="cc-small" style={{ margin: "2px 0 0" }}>
                      {p.note} <span className="cc-muted">
                        ({p.evidence_class === "ledger" ? "журнал" : "внешнее"})</span></p>}
                    {(p?.entry_ids?.length || p?.tx_ids?.length
                      || p?.operation_ids?.length) ? (
                      <div className="cc-muted cc-small cc-row" style={{ gap: 6, flexWrap: "wrap" }}>
                        {p.entry_ids?.map((x: number) =>
                          <span key={`e${x}`}>entry <IdText value={String(x)} /></span>)}
                        {p.tx_ids?.map((x: string) =>
                          <span key={`t${x}`}>tx <IdText value={x} /></span>)}
                        {p.operation_ids?.map((x: string) =>
                          <span key={`o${x}`}>op <IdText value={x} /></span>)}
                      </div>
                    ) : null}
                    {p?.external_ref ? (
                      <div className="cc-muted cc-small">ref: {p.external_ref}</div>
                    ) : null}
                  </div>
                );
              })}
              {!detail.events.length && (
                <p className="cc-muted cc-small">Событий пока нет.</p>)}
            </>
          )}
        </SectionCard>
      </div>

      <Modal open={noteOpen} onClose={() => !busy && setNoteOpen(false)}
        title="Заметка / доказательство" wide
        footer={<>
          <button className="btn secondary" disabled={busy}
            onClick={() => setNoteOpen(false)}>Отмена</button>
          <button className="btn" disabled={busy} onClick={() => void submitNote()}>
            {busy ? "Сохранение…" : "Добавить"}</button>
        </>}>
        <div className="cc-form-grid">
          <label className="cc-field cc-span">Текст заметки
            <textarea className="cc-input" rows={3} value={noteForm.note}
              onChange={e => setNoteForm(f => ({ ...f, note: e.target.value }))} /></label>
          <label className="cc-field">Класс доказательства
            <Select value={noteForm.evidence_class}
              onChange={v => setNoteForm(f => ({ ...f, evidence_class: v as NoteForm["evidence_class"] }))}
              options={[
                { value: "external", label: "external — внешнее доказательство" },
                { value: "ledger", label: "ledger — ссылки на журнал" },
              ]} /></label>
          <label className="cc-field">Внешняя ссылка (URL/ID)
            <input className="cc-input" value={noteForm.external_ref}
              onChange={e => setNoteForm(f => ({ ...f, external_ref: e.target.value }))} /></label>
          {noteForm.evidence_class === "ledger" && (<>
            <label className="cc-field">entry_id (через запятую)
              <input className="cc-input" value={noteForm.entry_ids}
                onChange={e => setNoteForm(f => ({ ...f, entry_ids: e.target.value }))} /></label>
            <label className="cc-field">tx_id (через запятую)
              <input className="cc-input" value={noteForm.tx_ids}
                onChange={e => setNoteForm(f => ({ ...f, tx_ids: e.target.value }))} /></label>
            <label className="cc-field">operation_id (через запятую)
              <input className="cc-input" value={noteForm.operation_ids}
                onChange={e => setNoteForm(f => ({ ...f, operation_ids: e.target.value }))} /></label>
          </>)}
        </div>
        {noteErr && <div className="error-box" style={{ marginTop: 8 }}>{noteErr}</div>}
      </Modal>

      {confirm && (
        <Modal open onClose={() => { if (!busy) { setConfirm(null); setResolution(""); } }}
          title={`Перевести дело #${confirm.id} → ${STATUS_LABEL[confirm.to] || confirm.to}?`}
          footer={<>
            <button className="btn secondary" disabled={busy}
              onClick={() => { setConfirm(null); setResolution(""); }}>Отмена</button>
            <button className="btn" disabled={busy}
              onClick={() => void doStatus(confirm.id, confirm.to)}>
              {busy ? "Сохранение…" : "Подтвердить"}</button>
          </>}>
          {(confirm.to === "resolved" || confirm.to === "dismissed") && (
            <label className="cc-field">Комментарий к решению
              <textarea className="cc-input" rows={3} value={resolution}
                onChange={e => setResolution(e.target.value)}
                placeholder="Итог расследования (сохраняется в деле)" /></label>
          )}
          {confirm.to === "reviewing" && (
            <p className="cc-muted cc-small" style={{ margin: 0 }}>
              Дело будет переведено на проверку.</p>
          )}
        </Modal>)}
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
