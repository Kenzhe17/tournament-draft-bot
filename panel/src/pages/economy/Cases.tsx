import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, econApi, type EconCase, type EconCaseEvent } from "../../api";
import {
  Badge, ConfirmDialog, DataTable, EmptyState, ErrorState,
  IdText, LoadingState, PageHeader, SectionCard, Select, Toast,
} from "../../components/ui";
import { ts } from "./shared";

const STATUS_LABEL: Record<string, string> = {
  open: "Открыто", reviewing: "На проверке", resolved: "Решено",
  dismissed: "Отклонено",
};
const STATUS_TONE: Record<string, "warn" | "info" | "ok" | "muted"> = {
  open: "warn", reviewing: "info", resolved: "ok", dismissed: "muted",
};
const NEXT_STATUS: Record<string, string[]> = {
  open: ["reviewing", "dismissed"],
  reviewing: ["resolved", "dismissed"],
};

export default function Cases({ initialId }: { initialId?: number }) {
  const [items, setItems] = useState<EconCase[]>([]);
  const [detail, setDetail] = useState<{ case: EconCase; events: EconCaseEvent[] } | null>(null);
  const [title, setTitle] = useState("");
  const [sevNew, setSevNew] = useState("warning");
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<{ id: number; to: string } | null>(null);
  const openedRef = useRef(false);

  const load = useCallback(async () => {
    try {
      const r = await econApi.cases();
      setItems(r.items);
    } catch (e) {
      setErr(e instanceof ApiError ? String(e.detail) : String(e));
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  const open = async (id: number) => {
    setLoading(true);
    try { setDetail(await econApi.caseDetail(id)); }
    catch (e) { setErr(e instanceof ApiError ? String(e.detail) : String(e)); }
    finally { setLoading(false); }
  };
  useEffect(() => {
    if (initialId && !openedRef.current) {
      openedRef.current = true; open(initialId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialId]);

  const create = async () => {
    if (!title.trim()) return;
    try {
      await econApi.caseCreate(title.trim(), sevNew);
      setTitle(""); setToast("Дело создано"); load();
    } catch (e) { setErr(e instanceof ApiError ? String(e.detail) : String(e)); }
  };

  const doStatus = async (id: number, to: string) => {
    const resolution = (to === "resolved" || to === "dismissed")
      ? (window.prompt("Комментарий к решению:") ?? "") : "";
    try {
      await econApi.caseStatus(id, to, resolution);
      setToast(`Статус → ${STATUS_LABEL[to] || to}`);
      open(id); load();
    } catch (e) { setErr(e instanceof ApiError ? String(e.detail) : String(e)); }
    setConfirm(null);
  };

  const addNote = async (id: number) => {
    const note = window.prompt("Заметка / описание доказательства:");
    if (!note) return;
    const refs = window.prompt("ID записей журнала (через запятую, необязательно):") || "";
    try {
      await econApi.caseNote(id, {
        note,
        evidence_class: "external",
        entry_ids: refs.split(",").map(x => parseInt(x.trim(), 10)).filter(Boolean),
      });
      setToast("Заметка добавлена"); open(id);
    } catch (e) { setErr(e instanceof ApiError ? String(e.detail) : String(e)); }
  };

  const exportCase = (id: number) =>
    window.open(`/api/economy-center/cases/${id}/export`, "_blank");

  return (
    <>
      <PageHeader title="Дела по экономике"
        subtitle="Расследования и доказательства — без автоматических санкций" />
      <SectionCard>
        <div className="cc-row" style={{ gap: 8 }}>
          <input className="cc-input" style={{ flex: 1 }} placeholder="Название дела"
            value={title} onChange={e => setTitle(e.target.value)} />
          <Select value={sevNew} onChange={setSevNew}
            options={[
              { value: "info", label: "info" }, { value: "warning", label: "warning" },
              { value: "critical", label: "critical" },
            ]} />
          <button className="btn" disabled={!title.trim()} onClick={create}>Создать</button>
        </div>
      </SectionCard>
      {err && <div className="error-box">{err}</div>}
      <div className="cc-grid-2">
        <SectionCard padded={false} title={`Дела (${items.length})`}>
          {loading && !items.length ? <LoadingState /> : (
            <DataTable rows={items} keyOf={c => c.id}
              empty={<EmptyState title="Дел нет" />}
              onRowClick={c => open(c.id)}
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
                {(NEXT_STATUS[detail.case.status] || []).map(s => (
                  <button key={s} className="btn secondary sm"
                    onClick={() => setConfirm({ id: detail.case.id, to: s })}>
                    → {STATUS_LABEL[s] || s}</button>))}
                <button className="btn secondary sm" onClick={() => addNote(detail.case.id)}>
                  Заметка/доказательство</button>
                <button className="btn secondary sm" onClick={() => exportCase(detail.case.id)}>
                  Экспорт</button>
              </div>
              <h3 className="cc-h3" style={{ marginTop: 14 }}>Хронология</h3>
              {detail.events.map(e => {
                const p = typeof e.payload === "string"
                  ? JSON.parse(e.payload) : e.payload;
                return (
                  <div key={e.id} className="cc-note">
                    <span className="cc-muted cc-small">
                      <Badge tone="muted">{e.event_type}</Badge> {ts(e.created_at)}
                      {e.actor_id ? ` · ${e.actor_id}` : ""}</span>
                    {p?.note && <p className="cc-small" style={{ margin: "2px 0 0" }}>
                      {p.note} <span className="cc-muted">({p.evidence_class || "—"})</span></p>}
                    {p?.entry_ids?.length ? (
                      <div className="cc-muted cc-small">
                        записи: {p.entry_ids.map((x: number) =>
                          <IdText key={x} value={String(x)} />)}
                      </div>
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
      {confirm && (
        <ConfirmDialog
          open
          title={`Перевести дело #${confirm.id} → ${STATUS_LABEL[confirm.to] || confirm.to}?`}
          confirmLabel="Подтвердить"
          onConfirm={() => void doStatus(confirm.id, confirm.to)}
          onClose={() => setConfirm(null)} />)}
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
