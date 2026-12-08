import { useEffect, useRef, useState } from "react";
import { ApiError, api, econApi, type EconEntry, type PlayerRow } from "../../api";
import {
  Avatar, Badge, DataTable, EmptyState, IdText,
  LoadingState, PageHeader, SearchInput, SectionCard,
} from "../../components/ui";
import { fmt, ts } from "./shared";

interface Candidate { id: string; name: string }

const ID_RE = /^\d{15,25}$/;

export default function PlayerFinance({ initialUid }: { initialUid?: string }) {
  const [q, setQ] = useState("");
  const [uid, setUid] = useState(initialUid ?? "");
  const [cands, setCands] = useState<Candidate[]>([]);
  const [d, setD] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const seq = useRef(0);

  // Nickname → candidate list (exact Discord ID resolution on select).
  useEffect(() => {
    const my = ++seq.current;
    const query = q.trim();
    if (!query || ID_RE.test(query)) { setCands([]); return; }
    const id = setTimeout(async () => {
      try {
        const r = await api.playersSearch(query);
        if (my !== seq.current) return;
        setCands(r.items.map((p: PlayerRow) => ({
          id: String(p.user_id), name: p.name || String(p.user_id),
        })).slice(0, 8));
      } catch { if (my === seq.current) setCands([]); }
    }, 250);
    return () => clearTimeout(id);
  }, [q]);

  const lookup = async (id?: string) => {
    // Direct Discord ID wins; otherwise use the typed query or the
    // explicitly chosen candidate id.
    const raw = (id ?? (ID_RE.test(q.trim()) ? q.trim() : uid)).trim();
    if (!ID_RE.test(raw)) {
      setErr("Введите 15–25-значный Discord ID или выберите игрока из подсказок");
      return;
    }
    const my = ++seq.current;
    setErr(""); setD(null); setLoading(true); setUid(raw);
    try {
      const r = await econApi.player(raw);
      if (my === seq.current) setD(r);
    } catch (e) {
      if (my === seq.current)
        setErr(e instanceof ApiError ? String(e.detail) : String(e));
    } finally {
      if (my === seq.current) setLoading(false);
    }
  };

  useEffect(() => {
    if (initialUid && ID_RE.test(initialUid)) {
      setUid(initialUid); void lookup(initialUid);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialUid]);

  return (
    <>
      <PageHeader title="Финансы игрока"
        subtitle="Профиль Economy Ledger: балансы, сверка, категории, история" />
      <SectionCard>
        <div className="cc-player-picker">
          <div className="cc-player-picker-field">
            <SearchInput value={q} onChange={setQ}
              placeholder="Ник или Discord ID…"
              onEnter={() => void lookup()} />
            {cands.length > 0 && (
              <div className="cc-picker-list">
                {cands.map(c => (
                  <button key={c.id} className="cc-picker-item"
                    onClick={() => {
                      setUid(c.id); setQ(c.name); setCands([]);
                      void lookup(c.id);
                    }}>
                    <Avatar name={c.name} size={22} />
                    <span>{c.name}</span>
                    <IdText value={c.id} />
                  </button>
                ))}
              </div>
            )}
          </div>
          <button className="btn" disabled={loading}
            onClick={() => void lookup()}>
            {loading ? "Поиск…" : "Найти"}</button>
        </div>
        {uid && (
          <div className="cc-kv" style={{ marginTop: 10 }}>
            <span className="cc-muted cc-small">Discord ID</span>
            <IdText value={uid} />
            {d?.player_name && (
              <span className="cc-small">· {d.player_name}</span>)}
          </div>
        )}
      </SectionCard>
      {err && <div className="error-box">{err}</div>}
      {loading && <LoadingState />}
      {d && !loading && <FinanceBody d={d} />}
    </>
  );
}

function ReconRow({ label, r }: { label: string; r: any }) {
  const tone = r?.status === "ok" ? "ok"
    : r?.status === "no_activity" ? "muted"
    : r?.status === "unavailable" ? "muted" : "err";
  return (
    <div className="cc-kv">
      <span className="cc-muted cc-small">{label}</span>
      <span className="cc-small">
        <Badge tone={tone as any}>{r?.status ?? "—"}</Badge>
        {r?.expected != null && (
          <span className="cc-muted"> expected {fmt(r.expected)}</span>)}
        {r?.current != null && (
          <span className="cc-muted"> actual {fmt(r.current)}</span>)}
        {r?.diff != null && r.diff !== 0 && (
          <span className="cc-tone-err"> diff {fmt(r.diff)}</span>)}
        {r?.reason && <span className="cc-muted"> — {r.reason}</span>}
      </span>
    </div>
  );
}

function FinanceBody({ d }: { d: Record<string, any> }) {
  const recon = d.reconciliation || {};
  return (
    <>
      {!d.player_found && (
        <SectionCard><EmptyState title="Игрок не найден"
          hint="Нет строк баланса и записей журнала для этого ID — аккаунт может быть новым или не существовать." /></SectionCard>
      )}
      <div className="cc-stats">
        <StatCard label="Кошелёк" value={fmt(d.balances?.wallet)} />
        <StatCard label="Банк" value={fmt(d.balances?.bank)} />
        <StatCard label="Net post-cutover" value={fmt(d.post_cutover_net)} />
        <StatCard label="Сверка"
          value={d.reconciliation_status ?? "—"}
          tone={d.reconciliation_status === "ok" ? "ok"
            : d.reconciliation_status === "no_activity" ? "muted" : "err"}
          hint={recon.wallet?.reason || recon.bank?.reason} />
      </div>
      <SectionCard title="Балансы и сверка">
        <div className="cc-kv">
          <span className="cc-muted cc-small">Открывающие балансы</span>
          <span className="cc-small">
            {Object.entries(d.opening || {}).map(([k, v]) => `${k}=${v}`).join(", ") || "нет"}
          </span>
        </div>
        <ReconRow label="Кошелёк (wallet)" r={recon.wallet} />
        <ReconRow label="Банк (bank)" r={recon.bank} />
        <div className="cc-kv">
          <span className="cc-muted cc-small">Pre-cutover история</span>
          <span className="cc-small">{d.pre_cutover_history || "недоступна"}</span>
        </div>
        <div className="cc-kv">
          <span className="cc-muted cc-small">Post-cutover история полная</span>
          <span className="cc-small">{d.post_cutover_history_complete ? "да" : "нет"}</span>
        </div>
      </SectionCard>
      {Object.keys(d.categories || {}).length > 0 && (
        <SectionCard title="Категории движения">
          <DataTable
            rows={Object.entries(d.categories).map(([k, v]: [string, any]) => ({ k, v }))}
            keyOf={r => r.k}
            columns={[
              { key: "k", label: "Категория" },
              { key: "income", label: "Доход", align: "right",
                render: r => <span className="cc-tone-ok">+{fmt(r.v.income)}</span> },
              { key: "expense", label: "Расход", align: "right",
                render: r => <span className="cc-tone-err">−{fmt(r.v.expense)}</span> },
              { key: "entries", label: "Записей", align: "right",
                render: r => fmt(r.v.entries) },
            ]} />
        </SectionCard>
      )}
      <SectionCard title="Последние операции" padded={false}>
        <DataTable
          rows={(d.recent || []).slice(0, 30)}
          keyOf={(e: EconEntry) => String(e.entry_id)}
          empty={<EmptyState title="Нет операций" />}
          columns={[
            { key: "created_at", label: "Время",
              render: (e: EconEntry) => <span className="cc-muted">{ts(e.created_at)}</span> },
            { key: "op_type", label: "Тип",
              render: (e: EconEntry) => <Badge tone="muted">{e.op_type}</Badge> },
            { key: "account", label: "Счёт" },
            { key: "amount", label: "Сумма", align: "right",
              render: (e: EconEntry) => (
                <strong className={e.amount >= 0 ? "cc-tone-ok" : "cc-tone-err"}>
                  {e.amount >= 0 ? "+" : ""}{fmt(e.amount)}</strong>) },
            { key: "source", label: "Источник", render: (e: EconEntry) => e.source },
          ]} />
      </SectionCard>
    </>
  );
}

function StatCard({ label, value, hint, tone }: {
  label: string; value: React.ReactNode; hint?: string;
  tone?: "ok" | "warn" | "err" | "info" | "muted";
}) {
  return (
    <div className="cc-stat">
      <span className="cc-stat-label">{label}</span>
      <span className={`cc-stat-value ${tone ? `cc-tone-${tone}` : ""}`}>{value ?? "—"}</span>
      {hint && <span className="cc-muted cc-small">{hint}</span>}
    </div>
  );
}
