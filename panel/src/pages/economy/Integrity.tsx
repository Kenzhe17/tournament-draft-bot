import { useCallback, useEffect, useState } from "react";
import { econApi } from "../../api";
import {
  Badge, DataTable, EmptyState, ErrorState, LoadingState,
  PageHeader, SectionCard, Toast,
} from "../../components/ui";
import { fmt, ts } from "./shared";

const BUCKETS = ["discrepancies", "coverage_gaps", "sequence_breaks", "ledger_only"];
const BUCKET_LABELS: Record<string, string> = {
  discrepancies: "Расхождения", coverage_gaps: "Пробелы покрытия",
  sequence_breaks: "Разрывы sequence", ledger_only: "Только в журнале",
};

export default function Integrity() {
  const [d, setD] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const load = useCallback(() =>
    econApi.integrity().then(setD).catch(e => setErr(String(e))), []);
  useEffect(() => { load(); }, [load]);

  const run = async () => {
    setBusy(true);
    try { await econApi.monitorRun(); setToast("Проверка выполнена"); load(); }
    catch (e) { setErr(String(e)); }
    finally { setBusy(false); }
  };

  if (err && !d) return <SectionCard><ErrorState message={err} onRetry={load} /></SectionCard>;
  if (!d) return <LoadingState />;
  const c = d.counts || {};
  const accounts = Object.entries(c) as [string, Record<string, number>][];
  const totalIssues = accounts.reduce((a, [, r]) =>
    a + BUCKETS.reduce((x, b) => x + (r[b] || 0), 0), 0);

  return (
    <>
      <PageHeader title="Целостность журнала"
        subtitle="Сверка expected vs actual по счетам — read-only"
        actions={<button className="btn" disabled={busy} onClick={run}>
          {busy ? "Проверка…" : "Запустить проверку"}</button>} />
      {d.monitor_stale && (
        <SectionCard><Badge tone="warn">Монитор устарел</Badge>
          <span className="cc-muted cc-small"> — последняя проверка старше 2× интервала или отсутствует.</span>
        </SectionCard>
      )}
      <div className="cc-stats">
        <Stat label="Счетов проверено" value={accounts.length} />
        <Stat label="Всего расхождений" value={totalIssues}
          tone={totalIssues ? "err" : "ok"} />
        <Stat label="Последний ok-run"
          value={d.last_success ? ts(d.last_success.ran_at) : "—"} />
      </div>
      <SectionCard title="По счетам" padded={false}>
        <DataTable rows={accounts} keyOf={([acct]) => acct}
          empty={<EmptyState title="Нет данных сверки" />}
          columns={[
            { key: "acct", label: "Счёт",
              render: ([acct, r]) => (
                <span><strong>{acct}</strong>
                  {r.user_id ? <span className="cc-muted cc-small mono"> · u{r.user_id}</span> : null}</span>) },
            ...BUCKETS.map(b => ({
              key: b, label: BUCKET_LABELS[b], align: "right" as const,
              render: ([, r]: [string, any]) => (r[b]
                ? <Badge tone="err">{r[b]}</Badge>
                : <span className="cc-tone-ok">0</span>),
            })),
          ]} />
      </SectionCard>
      {d.deferred_accounts?.length > 0 && (
        <SectionCard title="Отложенные счета (derived, read-only)">
          <DataTable rows={d.deferred_accounts as any[]} keyOf={x => String(x.account)}
            columns={[
              { key: "account", label: "Счёт" },
              { key: "user_id", label: "User" },
              { key: "reason", label: "Причина" },
              { key: "evidence", label: "Доказательство",
                render: x => <span className="cc-muted cc-small">{x.evidence}</span> },
            ]} />
          <p className="cc-muted cc-small" style={{ marginBottom: 0 }}>{d.deferred_note}</p>
        </SectionCard>
      )}
      <SectionCard title="Эпохи и запуски монитора">
        {(d.epochs || []).slice(0, 10).map((e: any) => (
          <div key={e.epoch_id} className="cc-small" style={{ padding: "2px 0" }}>
            <span className="mono">{e.epoch_id}</span>
            {e.is_baseline && <Badge tone="accent">baseline</Badge>}
            <span className="cc-muted"> · g{e.guild_id ?? "global"} · {ts(e.created_at)}</span>
          </div>
        ))}
        <h3 className="cc-h2" style={{ marginTop: 14 }}>Последние запуски</h3>
        {(d.last_runs || []).map((r: any) => (
          <div key={r.id} className="cc-small" style={{ padding: "2px 0" }}>
            {r.kind} · <Badge tone={r.status === "ok" ? "ok" : r.status === "skipped_locked" ? "info" : "err"}>{r.status}</Badge>
            <span className="cc-muted"> · {ts(r.ran_at)}</span>
          </div>
        ))}
      </SectionCard>
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}

function Stat({ label, value, tone }: {
  label: string; value: React.ReactNode;
  tone?: "ok" | "warn" | "err" | "info" | "muted";
}) {
  return (
    <div className="cc-stat">
      <span className="cc-stat-label">{label}</span>
      <span className={`cc-stat-value ${tone ? `cc-tone-${tone}` : ""}`}>{value ?? "—"}</span>
    </div>
  );
}
