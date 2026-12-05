import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, econApi, type EconEntry } from "../../api";
import {
  Avatar, Badge, CopyButton, EmptyState, ErrorState, IdText,
  LoadingState, PageHeader, SearchInput, SectionCard, Select,
} from "../../components/ui";
import { fmt, ts } from "./shared";

const OP_TYPES = ["", "opening", "mint", "grant", "wager", "payout",
  "refund", "burn", "decay", "fee", "transfer", "deposit", "withdraw",
  "adjust", "reset", "purchase", "sale"];
const ACCOUNTS = ["", "wallet", "bank", "escrow"];

interface Filters {
  user_id: string; op_type: string; tx_id: string; source: string;
  account: string; operation_id: string; entity_id: string;
  date_from: string; date_to: string; amount_min: string; amount_max: string;
}
const EMPTY_F: Filters = {
  user_id: "", op_type: "", tx_id: "", source: "", account: "",
  operation_id: "", entity_id: "", date_from: "", date_to: "",
  amount_min: "", amount_max: "",
};

const who = (e: EconEntry) =>
  e.display_name || (e.user_id ? `u${e.user_id}` : "system");

function TxCard({ tx, legs, complete }: {
  tx: string; legs: EconEntry[]; complete: boolean;
}) {
  const [open, setOpen] = useState(false);
  const total = legs.reduce((a, e) => a + (e.amount || 0), 0);
  // Sender = leg(s) with negative amount; recipient = positive.
  const senders = [...new Map(legs.filter(l => l.amount < 0)
    .map(l => [l.user_id, l])).values()];
  const recips = [...new Map(legs.filter(l => l.amount > 0)
    .map(l => [l.user_id, l])).values()];
  const participants = [...new Map(legs.map(l => [l.user_id, l])).values()];
  return (
    <div className="cc-tx">
      <button className="cc-tx-head" onClick={() => setOpen(o => !o)}
        aria-expanded={open}>
        <span className="cc-muted cc-small">{open ? "▾" : "▸"}</span>
        <IdText value={tx} />
        <Badge tone={complete ? "info" : "warn"}>
          {complete ? "полная группа" : "частичная выборка"}</Badge>
        <span className="cc-tx-total cc-small cc-muted">
          {participants.slice(0, 3).map(p => who(p)).join(", ")}
          {participants.length > 3 ? ` +${participants.length - 3}` : ""}
        </span>
        <span className={`cc-tx-amt ${total >= 0 ? "cc-tone-ok" : "cc-tone-err"}`}>
          {total >= 0 ? "+" : ""}{fmt(total)}
        </span>
        <span className="cc-muted cc-small">{ts(legs[0]?.created_at)}</span>
      </button>
      {senders.length > 0 && recips.length > 0 && (
        <div className="cc-tx-route cc-small">
          От: {senders.map(s => who(s)).join(", ")}
          {" → "}Кому: {recips.map(r => who(r)).join(", ")}
        </div>
      )}
      {open && (
        <div className="cc-tx-legs">
          {legs.map(e => (
            <div key={e.entry_id} className="cc-tx-leg">
              <Avatar name={who(e)} size={20} />
              <span className="cc-small">{who(e)}</span>
              <IdText value={e.user_id} />
              <Badge tone="muted">{e.op_type}</Badge>
              <span className="mono cc-small cc-muted">{e.account}</span>
              <strong className={e.amount >= 0 ? "cc-tone-ok" : "cc-tone-err"}>
                {e.amount >= 0 ? "+" : ""}{fmt(e.amount)}
              </strong>
              <span className="cc-muted cc-small mono">
                {fmt(e.balance_before)}→{fmt(e.balance_after)}
              </span>
              <span className="cc-muted cc-small">{e.source}</span>
              {e.reason && <span className="cc-muted cc-small">{e.reason}</span>}
              {e.actor_id && e.actor_id !== e.user_id && (
                <span className="cc-muted cc-small">actor <IdText value={e.actor_id} /></span>)}
              <IdText value={String(e.entry_id)} />
              <CopyButton value={String(e.operation_id ?? "")} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export default function Explorer({ initialUser, initialSource }: {
  initialUser?: string; initialSource?: string;
} = {}) {
  const [filters, setFilters] = useState<Filters>(() => ({
    ...EMPTY_F,
    user_id: initialUser && /^\d{15,25}$/.test(initialUser) ? initialUser : "",
    source: initialSource ?? "",
  }));
  const [applied, setApplied] = useState<Filters>(() => ({
    ...EMPTY_F,
    user_id: initialUser && /^\d{15,25}$/.test(initialUser) ? initialUser : "",
    source: initialSource ?? "",
  }));
  const [items, setItems] = useState<EconEntry[]>([]);
  const [cursor, setCursor] = useState<number | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const seq = useMemo(() => ({ current: 0 }), []);

  const load = useCallback(async (cur?: number | null) => {
    const my = ++seq.current;
    setErr(""); setLoading(true);
    const params: Record<string, string | number | undefined> = { limit: 50 };
    for (const [k, v] of Object.entries(applied)) if (v) params[k] = v;
    if (cur) params.cursor = cur;
    try {
      const r = await econApi.explorer(params);
      if (my !== seq.current) return; // stale response guard
      setItems(prev => cur ? [...prev, ...r.items] : r.items);
      setCursor(r.next_cursor);
    } catch (e) {
      if (my === seq.current)
        setErr(e instanceof ApiError ? String(e.detail) : String(e));
    } finally {
      if (my === seq.current) setLoading(false);
    }
  }, [applied, seq]);

  useEffect(() => { void load(null); }, [load]);

  const groups = useMemo(() => {
    const m = new Map<string, EconEntry[]>();
    for (const e of items) {
      const k = e.tx_id || `entry:${e.entry_id}`;
      m.set(k, [...(m.get(k) || []), e]);
    }
    return [...m.entries()];
  }, [items]);

  // Source options = actual values observed in loaded data (the ledger
  // source vocabulary is data-driven, not a fixed enum).
  const sourceOptions = useMemo(() =>
    [...new Set(items.map(e => e.source).filter(Boolean))].sort(), [items]);

  const exportCsv = () => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(applied)) if (v) q.set(k, v);
    window.open(`/api/economy-center/explorer.csv?${q}`, "_blank");
  };

  const setF = (k: keyof Filters) => (v: string) =>
    setFilters(f => ({ ...f, [k]: v }));

  // A group is "complete" only when tx_id is the SOLE active filter AND
  // there is no next page — every other filter (user/account/op/date/
  // amount/…) can exclude sibling legs of the same transaction, and a
  // non-null cursor means more legs may exist beyond this page.
  const txFiltered = !!applied.tx_id;
  const otherFilters = Object.entries(applied).some(
    ([k, v]) => k !== "tx_id" && !!v);
  const completeGroups = txFiltered && !otherFilters && cursor === null;

  return (
    <>
      <PageHeader title="Проводник транзакций"
        subtitle="Журнал Economy Ledger — только чтение"
        actions={<button className="btn secondary" onClick={exportCsv}>
          Экспорт CSV</button>} />
      <SectionCard>
        <div className="cc-explorer-filters">
          <SearchInput value={filters.user_id} onChange={setF("user_id")}
            placeholder="Discord ID…" />
          <SearchInput value={filters.tx_id} onChange={setF("tx_id")}
            placeholder="tx_id…" />
          <Select value={filters.op_type} onChange={setF("op_type")}
            placeholder="op_type"
            options={OP_TYPES.filter(Boolean).map(o => ({ value: o, label: o }))} />
          <Select value={filters.source} onChange={setF("source")}
            placeholder="source"
            options={sourceOptions.map(o => ({ value: o, label: o }))} />
          <Select value={filters.account} onChange={setF("account")}
            placeholder="account"
            options={ACCOUNTS.filter(Boolean).map(o => ({ value: o, label: o }))} />
          <SearchInput value={filters.entity_id} onChange={setF("entity_id")}
            placeholder="entity_id…" />
          <SearchInput value={filters.operation_id} onChange={setF("operation_id")}
            placeholder="operation_id…" />
          <input className="cc-input" type="date" value={filters.date_from}
            onChange={e => setF("date_from")(e.target.value)} />
          <input className="cc-input" type="date" value={filters.date_to}
            onChange={e => setF("date_to")(e.target.value)} />
          <input className="cc-input" type="number" placeholder="amount ≥"
            value={filters.amount_min} onChange={e => setF("amount_min")(e.target.value)} />
          <input className="cc-input" type="number" placeholder="amount ≤"
            value={filters.amount_max} onChange={e => setF("amount_max")(e.target.value)} />
          <button className="btn" onClick={() => setApplied({ ...filters })}>Найти</button>
          <button className="btn secondary" onClick={() => {
            setFilters(EMPTY_F); setApplied(EMPTY_F);
          }}>Сброс</button>
        </div>
      </SectionCard>
      {err && <div className="error-box">{err}</div>}
      <SectionCard padded={false}>
        {loading && !items.length ? <LoadingState /> : (
          <>
            <p className="cc-muted cc-small" style={{ padding: "8px 16px", margin: 0 }}>
              Записей журнала: {items.length}
              {groups.length !== items.length && ` · групп по tx_id: ${groups.length}`}
              {" — "}группы полны только при фильтре по tx_id без других фильтров.
            </p>
            {groups.map(([tx, legs]) => (
              <TxCard key={tx} tx={tx} legs={legs}
                complete={completeGroups || tx.startsWith("entry:")} />))}
            {!groups.length && !err && (
              <EmptyState title="Нет записей" hint="Измените фильтры." />)}
            {cursor && (
              <div style={{ padding: "0 16px 12px" }}>
                <button className="btn secondary" disabled={loading}
                  onClick={() => void load(cursor)}>Загрузить ещё</button>
              </div>
            )}
          </>
        )}
      </SectionCard>
    </>
  );
}
