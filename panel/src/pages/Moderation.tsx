import { useCallback, useEffect, useState } from "react";
import { adminApi, adminApi2, api, type VacRow } from "../api";
import {
  Badge, ConfirmDialog, DataTable, EmptyState, IdText, LoadingState,
  PageHeader, SearchInput, SectionCard, Tabs, Toast,
} from "../components/ui";
import { t } from "../i18n/ru";

const ts = (v: unknown) => String(v ?? "").slice(0, 19).replace("T", " ");

export default function Moderation() {
  const [tab, setTab] = useState("vac");
  const [active, setActive] = useState<VacRow[]>([]);
  const [history, setHistory] = useState<VacRow[]>([]);
  const [cases, setCases] = useState<Record<string, unknown>[]>([]);
  const [reports, setReports] = useState<Record<string, unknown>[]>([]);
  const [uid, setUid] = useState("");
  const [form, setForm] = useState({ user_id: "", duration: "7d", reason: "" });
  const [err, setErr] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [revokeTarget, setRevokeTarget] = useState<string | null>(null);

  const load = useCallback(() => {
    adminApi.vacActive().then(r => setActive(r.items)).catch(e => setErr(String(e)));
    adminApi.vacHistory().then(r => setHistory(r.items)).catch(() => {});
    adminApi2.modCases().then(r => setCases(r.items)).catch(() => {});
    adminApi2.modReports().then(r => setReports(r.items)).catch(() => {});
  }, []);
  useEffect(load, [load]);

  const act = async (action: string, params: Record<string, unknown>, ok: string) => {
    setBusy(true); setErr("");
    try {
      await api.actions(action, params, `${action}:${JSON.stringify(params)}:${Date.now()}`);
      setToast(ok);
      setTimeout(load, 4000);
    } catch (e) { setErr(String(e)); }
    finally { setBusy(false); }
  };

  const issue = () => {
    const user_id = form.user_id.trim();
    if (!/^\d{15,25}$/.test(user_id) || !form.duration) { setErr("Укажите user_id и срок"); return; }
    act("vac.issue", { user_id, duration: form.duration, reason: form.reason },
      `VAC выдан пользователю — бот применит блокировку`);
  };

  const revoke = (user_id: string) => {
    act("vac.revoke", { user_id }, `Запрос на снятие VAC отправлен боту`);
  };

  const searchHistory = () => {
    const id = uid.trim();
    adminApi.vacHistory(/^\d{15,25}$/.test(id) ? id : undefined).then(r => setHistory(r.items))
      .catch(e => setErr(String(e)));
  };

  return (
    <>
      <PageHeader title={t("nav.moderation")} subtitle="VAC, кейсы и жалобы" />
      <Tabs active={tab} onChange={setTab} tabs={[
        { id: "vac", label: `VAC (${active.length})` },
        { id: "cases", label: `Кейсы (${cases.length})` },
        { id: "reports", label: `Жалобы (${reports.length})` },
      ]} />
      {err && <div className="error-box">{err}</div>}

      {tab === "vac" && (
        <>
          <SectionCard title="Выдать VAC">
            <div className="cc-row">
              <input className="cc-input" placeholder="Discord user ID" value={form.user_id}
                onChange={e => setForm({ ...form, user_id: e.target.value })} style={{ width: 170 }} />
              <input className="cc-input" placeholder="Срок (7d / 12h / 30m)" value={form.duration}
                onChange={e => setForm({ ...form, duration: e.target.value })} style={{ width: 150 }} />
              <input className="cc-input" placeholder="Причина" value={form.reason}
                style={{ flex: 1, minWidth: 160 }}
                onChange={e => setForm({ ...form, reason: e.target.value })} />
              <button className="btn" disabled={busy} onClick={issue}>Выдать</button>
            </div>
            <p className="cc-muted cc-small" style={{ marginBottom: 0, marginTop: 10 }}>
              Операция выполняется ботом через vac_service (проверка активного VAC,
              лимит vac.max_days, аудит). Статус — в Admin Actions / Audit Log.
            </p>
          </SectionCard>
          <SectionCard title={`Действующие VAC: ${active.length}`} padded={false}>
            <DataTable rows={active} keyOf={v => `${v.user_id}-${v.issued_at}-${v.expires_at}`}
              empty={<EmptyState title="Нет активных VAC" />}
              columns={[
                { key: "user_id", label: "User", render: v => <IdText value={String(v.user_id)} /> },
                { key: "issued_at", label: "Выдан", render: v => <span className="cc-muted">{ts(v.issued_at)}</span> },
                { key: "expires_at", label: "Истекает", render: v => <span className="mono">{ts(v.expires_at)}</span> },
                { key: "level", label: "Уровень", render: v => <span className="mono">{String(v.level ?? "—")}</span> },
                { key: "reason", label: "Причина", render: v => <span className="cc-muted cc-small">{String(v.reason ?? "")}</span> },
                { key: "act", label: "", render: v => (
                  <button className="btn secondary" style={{ padding: "3px 9px", fontSize: 12 }}
                    disabled={busy} onClick={() => setRevokeTarget(String(v.user_id))}>Снять</button>) },
              ]} />
          </SectionCard>
          <SectionCard title="История VAC"
            actions={<div className="cc-row">
              <SearchInput value={uid} onChange={setUid} placeholder="user_id…" onEnter={searchHistory} />
              <button className="btn secondary" onClick={searchHistory}>Найти</button>
            </div>} padded={false}>
            <DataTable rows={history} keyOf={v => `${v.user_id}-${v.issued_at}-${v.expires_at}`}
              empty={<EmptyState title="Нет записей" />}
              columns={[
                { key: "user_id", label: "User", render: v => <IdText value={String(v.user_id)} /> },
                { key: "issued_at", label: "Выдан", render: v => <span className="cc-muted">{ts(v.issued_at)}</span> },
                { key: "duration", label: "Срок",
                  render: v => <span className="mono">{String(v.duration ?? v.expires_at ?? "")}</span> },
                { key: "status", label: "Статус",
                  render: v => v.revoked_at
                    ? <Badge tone="muted">revoked</Badge>
                    : <Badge tone="ok">active/expired</Badge> },
                { key: "revoked_at", label: "Отозван", render: v => <span className="cc-muted">{ts(v.revoked_at)}</span> },
              ]} />
          </SectionCard>
        </>
      )}

      {tab === "cases" && (
        <SectionCard title={`Кейсы модерации: ${cases.length}`} padded={false}>
          <DataTable rows={cases} keyOf={c => String(c.id)}
            empty={<EmptyState title="Нет кейсов" />}
            columns={[
              { key: "id", label: "ID", render: c => <span className="mono">{String(c.id)}</span> },
              { key: "target_id", label: "Target", render: c => <IdText value={String(c.target_id)} /> },
              { key: "kind", label: "Тип" },
              { key: "reason", label: "Причина",
                render: c => <span className="cc-muted cc-small">{String(c.reason ?? "").slice(0, 60)}</span> },
              { key: "status", label: "Статус", render: c => (
                <span className="cc-row">
                  <Badge tone={c.status === "active" ? "warn" : "muted"}>{String(c.status)}</Badge>
                  {c.status === "active" && <>
                    <button className="btn secondary" style={{ padding: "2px 8px", fontSize: 11 }}
                      onClick={() => act("moderation.case_status",
                        { case_id: c.id, status: "completed", details: { note: "resolved via panel" } },
                        `case ${c.id} complete`)}>Завершить</button>
                    <button className="btn danger" style={{ padding: "2px 8px", fontSize: 11 }}
                      onClick={() => act("moderation.case_status",
                        { case_id: c.id, status: "revoked", details: { note: "revoked via panel" } },
                        `case ${c.id} revoke`)}>Отменить</button>
                  </>}
                </span>) },
              { key: "created_at", label: "Создан", render: c => <span className="cc-muted">{ts(c.created_at)}</span> },
            ]} />
        </SectionCard>
      )}

      {tab === "reports" && (
        <SectionCard title={`Жалобы: ${reports.length}`} padded={false}>
          <DataTable rows={reports} keyOf={r => String(r.id)}
            empty={<EmptyState title="Нет жалоб" />}
            columns={[
              { key: "id", label: "ID", render: r => <span className="mono">{String(r.id)}</span> },
              { key: "reporter_id", label: "Reporter", render: r => <IdText value={String(r.reporter_id)} /> },
              { key: "target_id", label: "Target", render: r => <IdText value={String(r.target_id)} /> },
              { key: "reason", label: "Причина",
                render: r => <span className="cc-muted cc-small">{String(r.reason ?? "").slice(0, 60)}</span> },
              { key: "status", label: "Статус", render: r => (
                <span className="cc-row">
                  <Badge tone={r.status === "open" ? "warn" : "muted"}>{String(r.status)}</Badge>
                  {r.status === "open" &&
                    <button className="btn secondary" style={{ padding: "2px 8px", fontSize: 11 }}
                      onClick={() => act("moderation.report_action",
                        { report_id: r.id, action: "claim", note: "" },
                        `claim report ${r.id}`)}>Взять</button>}
                  {["open", "claimed", "escalated"].includes(String(r.status)) && <>
                    <button className="btn secondary" style={{ padding: "2px 8px", fontSize: 11 }}
                      onClick={() => act("moderation.report_action",
                        { report_id: r.id, action: "resolve", note: "resolved via panel" },
                        `resolve report ${r.id}`)}>Решить</button>
                    <button className="btn danger" style={{ padding: "2px 8px", fontSize: 11 }}
                      onClick={() => act("moderation.report_action",
                        { report_id: r.id, action: "dismiss", note: "dismissed via panel" },
                        `dismiss report ${r.id}`)}>Отклонить</button>
                  </>}
                </span>) },
            ]} />
        </SectionCard>
      )}
      <ConfirmDialog open={revokeTarget != null} onClose={() => setRevokeTarget(null)} danger
        title={`Снять VAC у ${revokeTarget}?`}
        message="Бот обработает запрос через vac_service."
        confirmLabel="Снять VAC"
        onConfirm={() => revokeTarget != null && revoke(revokeTarget)} />
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
