import { useCallback, useEffect, useState } from "react";
import { api, type AuditRow } from "../api";
import {
  Badge, DataTable, Drawer, EmptyState, IdText, LoadingState,
  PageHeader, SectionCard, SearchInput, Timeline,
} from "../components/ui";
import { t } from "../i18n/ru";

export default function Audit() {
  const [rows, setRows] = useState<AuditRow[]>([]);
  const [action, setAction] = useState("");
  const [actor, setActor] = useState("");
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);
  const [sel, setSel] = useState<AuditRow | null>(null);

  const load = useCallback(() => {
    setLoading(true); setErr("");
    const params = new URLSearchParams({ limit: "200" });
    if (action.trim()) params.set("action", action.trim());
    if (actor.trim()) params.set("actor_id", actor.trim());
    api.audit(`&${params.toString().replace("limit=200&", "")}`)
      .then(r => setRows(r.items))
      .catch(e => setErr(String(e)))
      .finally(() => setLoading(false));
  }, [action, actor]);

  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const resultTone = (r: string) =>
    r === "success" || r === "ok" ? "ok" : r === "denied" ? "warn" : "err";

  return (
    <>
      <PageHeader title={t("nav.audit")}
        subtitle="Административные действия: актор, действие, результат" />
      <SectionCard>
        <div className="cc-row">
          <SearchInput value={action} onChange={setAction}
            placeholder="Фильтр по action…" onEnter={load} />
          <SearchInput value={actor} onChange={setActor}
            placeholder="Discord ID актора…" onEnter={load} />
          <button className="btn secondary" onClick={load}>{t("common.refresh")}</button>
        </div>
      </SectionCard>
      {err && <div className="error-box">{err}</div>}
      <SectionCard title={`Записей: ${rows.length}`} padded={false}>
        {loading ? <LoadingState /> : (
          <DataTable rows={rows} keyOf={r => String(r.id)}
            onRowClick={setSel}
            empty={<EmptyState title="Записей нет" />}
            columns={[
              { key: "created_at", label: "Время",
                render: r => <span className="cc-muted">{String(r.created_at).slice(0, 19).replace("T", " ")}</span> },
              { key: "action", label: "Действие",
                render: r => <span className="mono">{r.action}</span> },
              { key: "actor_id", label: "Актор",
                render: r => <IdText value={String(r.actor_id)} /> },
              { key: "object", label: "Сущность",
                render: r => <span className="cc-muted cc-small">
                  {r.object_type ?? ""} {r.object_id ?? ""}</span> },
              { key: "result", label: "Результат",
                render: r => <Badge tone={resultTone(r.result)}>{r.result || "—"}</Badge> },
            ]} />
        )}
      </SectionCard>
      <Drawer open={!!sel} onClose={() => setSel(null)} title="Запись аудита">
        {sel && (
          <>
            <Timeline items={[
              { id: "a", title: <span className="mono">{sel.action}</span>,
                subtitle: <>Актор <IdText value={String(sel.actor_id)} /></>,
                time: String(sel.created_at).slice(0, 19).replace("T", " "),
                tone: resultTone(sel.result) === "ok" ? "ok" : "warn" },
              { id: "b", title: "Сущность",
                subtitle: `${sel.object_type ?? "—"} ${sel.object_id ?? ""}` },
              { id: "c", title: "Результат", subtitle: sel.result },
            ]} />
            {(sel.old_value != null || sel.new_value != null) && (
              <>
                <h3 className="cc-h2" style={{ marginTop: 16 }}>Изменение</h3>
                <div className="cc-grid-2">
                  <div><div className="cc-muted cc-small">Было</div>
                    <pre className="mono cc-pre">{JSON.stringify(sel.old_value, null, 1)}</pre></div>
                  <div><div className="cc-muted cc-small">Стало</div>
                    <pre className="mono cc-pre">{JSON.stringify(sel.new_value, null, 1)}</pre></div>
                </div>
              </>
            )}
          </>
        )}
      </Drawer>
    </>
  );
}
