import { useEffect, useRef, useState } from "react";
import { ApiError, api, econApi, type EconEntry, type PlayerRow } from "../../api";
import {
  Avatar, Badge, DataTable, EmptyState, ErrorState, IdText,
  LoadingState, PageHeader, SearchInput, SectionCard,
} from "../../components/ui";
import { fmt, ts, KV } from "./shared";

interface Candidate { id: string; name: string }

export default function PlayerFinance({ initialUid }: { initialUid?: string }) {
  const [q, setQ] = useState("");
  const [cands, setCands] = useState<Candidate[]>([]);
  const [uid, setUid] = useState(initialUid ?? "");
  const [d, setD] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const seq = useRef(0);

  // user picker: resolve nickname -> exact Discord ID via players search
  useEffect(() => {
    const my = ++seq.current;
    const query = q.trim();
    if (!query) { setCands([]); return; }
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
    const uid2 = (id ?? uid).trim();
    if (!/^\d{15,25}$/.test(uid2)) { setErr("Введите Discord ID или выберите игрока"); return; }
    setErr(""); setD(null); setLoading(true);
    try { setD(await econApi.player(uid2)); }
    catch (e) { setErr(e instanceof ApiError ? String(e.detail) : String(e)); }
    finally { setLoading(false); }
  };

  useEffect(() => {
    if (initialUid && /^\d{15,25}$/.test(initialUid)) {
      setUid(initialUid); lookup(initialUid);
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
              placeholder="Ник или Discord ID…" />
            {cands.length > 0 && (
              <div className="cc-picker-list">
                {cands.map(c => (
                  <button key={c.id} className="cc-picker-item"
                    onClick={() => { setUid(c.id); setQ(c.name); setCands([]); lookup(c.id); }}>
                    <Avatar name={c.name} size={22} />
                    <span>{c.name}</span>
                    <IdText value={c.id} />
                  </button>
                ))}
              </div>
            )}
          </div>
          <button className="btn" disabled={loading} onClick={() => lookup()}>Найти</button>
        </div>
        {uid && (
          <div className="cc-kv" style={{ marginTop: 10 }}>
            <span className="cc-muted cc-small">Discord ID</span>
            <IdText value={uid} />
          </div>
        )}
      </SectionCard>
      {err && <div className="error-box">{err}</div>}
      {loading && <LoadingState />}
      {d && !loading && <FinanceBody d={d} />}
    </>
  );
}

function FinanceBody({ d }: { d: Record<string, any> }) {
  const recon = d.reconciliation;
  const reconTone = recon?.status === "ok" ? "ok" : recon?.status === "unknown" ? "warn" : "err";
  return (
    <>
      {!d.player_found && (
        <SectionCard><EmptyState title="Игрок не найден"
          hint="Нет строк баланса и записей журнала для этого ID." /></SectionCard>
      )}
      <div className="cc-stats">
        <StatCard label="Кошелёк" value={fmt(d.balances?.wallet)} />
        <StatCard label="Банк" value={fmt(d.balances?.bank)} />
        <StatCard label="Net post-cutover" value={fmt(d.post_cutover_net)} />
        <StatCard label="Сверка" value={recon?.status ?? "—"} tone={reconTone as any}
          hint={recon?.reason} />
      </div>
      <SectionCard title="Сверка и история">
        <KV k="Открывающие балансы"
          v={Object.entries(d.opening || {}).map(([k, v]) => `${k}=${v}`).join(", ") || "нет"} />
        <KV k="Pre-cutover история" v={d.pre_cutover_history || "недоступна"} />
        <KV k="Post-cutover история полная"
          v={d.post_cutover_history_complete ? "да" : "нет"} />
        {recon && (
          <div className="cc-muted cc-small" style={{ marginTop: 8 }}>
            wallet: {recon.wallet?.status}{recon.wallet?.reason ? ` — ${recon.wallet.reason}` : ""}
            {" · "}bank: {recon.bank?.status}{recon.bank?.reason ? ` — ${recon.bank.reason}` : ""}
          </div>
        )}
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
