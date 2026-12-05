import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, econApi, type EconAlert } from "../../api";
import {
  Badge, EmptyState, ErrorState, IdText, LoadingState,
  PageHeader, SearchInput, SectionCard, StatCard, Toast,
} from "../../components/ui";
import { ts } from "./shared";

const SEV_TONE: Record<string, "err" | "warn" | "info" | "muted"> = {
  critical: "err", high: "err", warning: "warn", medium: "warn",
  low: "info", info: "muted",
};
const SEV_LABEL: Record<string, string> = {
  critical: "Критично", high: "Высокая", warning: "Предупреждение",
  medium: "Средняя", low: "Низкая", info: "Инфо",
};
const STATUS_LABEL: Record<string, string> = {
  open: "Открыт", acknowledged: "Подтверждён", dismissed: "Отклонён",
  resolved: "Решён",
};

export default function Alerts() {
  const [items, setItems] = useState<EconAlert[]>([]);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const [q, setQ] = useState("");
  const [statusF, setStatusF] = useState("all");
  const [toast, setToast] = useState<string | null>(null);
  const seq = useState(() => ({ current: 0 }))[0];

  const load = useCallback(async () => {
    const my = ++seq.current;
    setErr(""); setLoading(true);
    try {
      const r = await econApi.alerts();
      if (my !== seq.current) return;
      setItems(r.items);
    } catch (e) {
      if (my === seq.current)
        setErr(e instanceof ApiError ? String(e.detail) : String(e));
    } finally {
      if (my === seq.current) setLoading(false);
    }
  }, [seq]);
  useEffect(() => { load(); }, [load]);

  const setStatus = async (fp: string, s: string) => {
    try {
      await econApi.alertStatus(fp, s);
      setToast(s === "acknowledged" ? "Подтверждено" : "Отклонено");
      load();
    } catch (e) {
      setErr(e instanceof ApiError ? String(e.detail) : String(e));
    }
  };

  const shown = useMemo(() => items.filter(a => {
    if (statusF !== "all" && a.status !== statusF) return false;
    if (q && !`${a.rule_id} ${a.subject_id} ${a.explanation}`.toLowerCase()
      .includes(q.toLowerCase())) return false;
    return true;
  }), [items, q, statusF]);

  const openCount = items.filter(a => a.status === "open").length;
  return (
    <>
      <PageHeader title="Алерты экономики"
        subtitle="Аномалии журнала — не подтверждённое злоупотребление"
        actions={<>
          <SearchInput value={q} onChange={setQ} placeholder="Правило, субъект…" />
          <select className="cc-input" value={statusF}
            onChange={e => setStatusF(e.target.value)}>
            <option value="all">Все статусы</option>
            <option value="open">Открытые</option>
            <option value="acknowledged">Подтверждённые</option>
            <option value="dismissed">Отклонённые</option>
          </select>
        </>} />
      <div className="cc-stats">
        <StatCard label="Всего" value={items.length} />
        <StatCard label="Открытых" value={openCount}
          tone={openCount ? "warn" : "ok"} />
      </div>
      {err && <div className="error-box">{err}</div>}
      <SectionCard padded={false}>
        {loading && !items.length ? <LoadingState /> : (
          <>
            {shown.map(a => (
              <div key={a.fingerprint} className="cc-alert">
                <div className="cc-row">
                  <Badge tone={SEV_TONE[a.severity] || "muted"}>
                    {SEV_LABEL[a.severity] || a.severity}</Badge>
                  <strong className="cc-small">{a.rule_id}</strong>
                  <span className="badge muted cc-small">
                    {a.subject_type}:{a.subject_id}</span>
                  <span className="muted cc-small">
                    ×{a.occurrences} · {STATUS_LABEL[a.status] || a.status}</span>
                  <span style={{ marginLeft: "auto" }} className="cc-row">
                    {a.status === "open" && (
                      <button className="btn sm" onClick={() => setStatus(a.fingerprint, "acknowledged")}>
                        Подтвердить</button>)}
                    {a.status !== "dismissed" && (
                      <button className="btn secondary sm" onClick={() => setStatus(a.fingerprint, "dismissed")}>
                        Отклонить</button>)}
                  </span>
                </div>
                <div className="muted cc-small">{a.explanation}</div>
                <div className="muted cc-small">
                  окно {ts(a.observation_start)} → {ts(a.observation_end)}
                  {" · "}first {ts(a.first_seen)}
                </div>
                <details className="cc-details" style={{ marginTop: 6 }}>
                  <summary className="cc-muted cc-small">Доказательства</summary>
                  <pre className="mono cc-pre">{JSON.stringify(a.evidence, null, 1)}</pre>
                  <div className="cc-muted cc-small">
                    fingerprint <IdText value={a.fingerprint} />
                  </div>
                </details>
              </div>
            ))}
            {!shown.length && !loading && (
              <EmptyState title="Алертов нет"
                hint="Все проверки в норме или фильтры слишком узки." />)}
          </>
        )}
      </SectionCard>
      <p className="cc-muted cc-small">
        Подтверждение/отклонение — отметка для разбора. Автоматических санкций нет.
      </p>
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
