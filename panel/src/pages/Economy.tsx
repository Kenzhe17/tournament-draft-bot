import { useState } from "react";
import { adminApi, api, type EconomyPlayer, type GrantRow } from "../api";
import {
  Badge, ConfirmDialog, DataTable, EmptyState, IdText, PageHeader,
  SearchInput, SectionCard, StatCard, Toast,
} from "../components/ui";
import { t } from "../i18n/ru";

const ts = (v: unknown) => String(v ?? "").slice(0, 19).replace("T", " ");

export default function Economy() {
  const [uid, setUid] = useState("");
  const [player, setPlayer] = useState<EconomyPlayer | null>(null);
  const [grants, setGrants] = useState<GrantRow[]>([]);
  const [form, setForm] = useState({ amount: "", reason: "" });
  const [err, setErr] = useState("");
  const [toast, setToast] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<{ id: string; amount: number } | null>(null);

  const lookup = async () => {
    const id = uid.trim();
    if (!/^\d{15,25}$/.test(id)) { setErr("Введите Discord user ID"); return; }
    setErr(""); setPlayer(null);
    try {
      setPlayer(await adminApi.economyPlayer(id));
      const g = await adminApi.economyGrants();
      setGrants(g.items.filter(x => String(x.user_id) === id));
    } catch (e) { setErr(String(e)); }
  };

  const submit = () => {
    const id = uid.trim();
    const amount = parseInt(form.amount, 10);
    if (!/^\d{15,25}$/.test(id) || !amount) { setErr("Укажите user_id и сумму"); return; }
    const big = Math.abs(amount) >= 10000;
    if (big) { setPending({ id, amount }); return; }
    doAdjust(id, amount);
  };

  const doAdjust = async (id: string, amount: number) => {
    setBusy(true); setErr("");
    try {
      const r = await api.actions("economy.adjust",
        { user_id: id, amount, reason: form.reason },
        `econ:${id}:${amount}:${Date.now()}`);
      const act = r.action as Record<string, unknown>;
      setToast(`Операция в очереди (action ${act.id}) — бот выполнит через транзакционный store.`);
      setForm({ amount: "", reason: "" });
      setTimeout(lookup, 5000);
    } catch (e) { setErr(String(e)); }
    finally { setBusy(false); setPending(null); }
  };

  return (
    <>
      <PageHeader title={t("nav.economy")} subtitle="Балансы и корректировки (через очередь бота)" />
      {err && <div className="error-box">{err}</div>}
      <SectionCard>
        <div className="cc-row">
          <SearchInput value={uid} onChange={setUid} placeholder="Discord user ID…"
            onEnter={lookup} />
          <button className="btn" onClick={lookup}>Найти</button>
        </div>
        {player && (
          <div style={{ marginTop: 16 }}>
            <div className="cc-stats" style={{ marginBottom: 14 }}>
              <StatCard label="Баланс" value={player.balance ?? "—"}
                tone={player.balance != null && player.balance >= 100000 ? "warn" : undefined}
                hint={player.balance != null && player.balance >= 100000 ? "у лимита cap" : undefined} />
            </div>
            <div className="cc-row">
              <input className="cc-input" placeholder="Сумма (+ / −)" value={form.amount}
                onChange={e => setForm({ ...form, amount: e.target.value })} style={{ width: 200 }} />
              <input className="cc-input" placeholder="Причина (audit)" value={form.reason}
                style={{ flex: 1, minWidth: 160 }}
                onChange={e => setForm({ ...form, reason: e.target.value })} />
              <button className="btn" disabled={busy} onClick={submit}>Выполнить</button>
            </div>
            <p className="cc-muted cc-small" style={{ marginTop: 10, marginBottom: 0 }}>
              Списание ограничено балансом; начисление — economy.max_balance.
              Идемпотентность — по action id. Прямых изменений БД из панели нет.
            </p>
          </div>
        )}
      </SectionCard>
      {player && (
        <SectionCard title={`Последние начисления: ${grants.length}`} padded={false}>
          <DataTable rows={grants} keyOf={g => g.match_id}
            empty={<EmptyState title="Нет записей" />}
            columns={[
              { key: "match_id", label: "Match ID",
                render: g => <span className="mono cc-small">{g.match_id}</span> },
              { key: "amount", label: "Сумма", align: "right",
                render: g => <span className="mono">+{g.amount}</span> },
              { key: "granted_at", label: "Время",
                render: g => <span className="cc-muted">{ts(g.granted_at)}</span> },
            ]} />
        </SectionCard>
      )}
      <ConfirmDialog open={!!pending} onClose={() => setPending(null)} danger
        title="Крупная корректировка"
        message={pending ? `Начислить/списать ${pending.amount > 0 ? "+" : ""}${pending.amount} монет для ${pending.id}?` : ""}
        confirmLabel="Выполнить"
        onConfirm={() => pending && doAdjust(pending.id, pending.amount)} />
      <Toast message={toast} onDone={() => setToast(null)} />
    </>
  );
}
