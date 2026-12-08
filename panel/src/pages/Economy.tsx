import { useRef, useState } from "react";
import { adminApi, api, type EconomyPlayer } from "../api";
import { getPanelMe, meHasPerm } from "../nav";
import { DataTable, EmptyState, PageHeader, SearchInput, SectionCard, StatCard } from "../components/ui";

type Intent = { user_id: string; amount: number; reason: string; key: string; actionId?: string };
type Action = Record<string, unknown>;
const validId = (s: string) => /^[1-9][0-9]{14,18}$/.test(s) && (s.length < 19 || s <= "9223372036854775807");
const validAmount = (s: string) => /^-?[0-9]+$/.test(s) && Number.isSafeInteger(Number(s)) && Number(s) !== 0 && Number(s) >= -2147483648 && Number(s) <= 2147483647;
const validIntent = (v: Intent) => v && validId(v.user_id) && validAmount(String(v.amount)) && typeof v.reason === "string" && v.reason.trim().length > 0 && v.reason.length <= 500 && typeof v.key === "string" && /^econ:[0-9a-f-]{36}$/.test(v.key) && (v.actionId === undefined || /^[0-9a-f-]{36}$/.test(v.actionId));
const terminal = (a: Action | null) => ["success", "failed", "cancelled"].includes(String(a?.status));
const ts = (v: unknown) => String(v ?? "").slice(0, 19).replace("T", " ");

export default function Economy() {
  const me = getPanelMe();
  const storageKey = `cc.economy.intent:${me?.guild_id ?? "none"}:${me?.id ?? "none"}`;
  const canAdjust = meHasPerm("actions.execute") && meHasPerm("economy.finance");
  const [uid, setUid] = useState("");
  const [player, setPlayer] = useState<EconomyPlayer | null>(null);
  const [form, setForm] = useState({ amount: "", reason: "" });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState<Intent | null>(null);
  const [intent, setIntent] = useState<Intent | null>(() => {
    try { const raw = sessionStorage.getItem(storageKey); if (!raw) return null;
      const v = JSON.parse(raw) as Intent; return validIntent(v) ? v : null; }
    catch { return null; }
  });
  const [action, setAction] = useState<Action | null>(null);
  const lock = useRef(false);
  const lookupSeq = useRef(0);
  const persist = (v: Intent) => { sessionStorage.setItem(storageKey, JSON.stringify(v)); setIntent(v); };
  const lookup = async (id = uid.trim()) => {
    if (!validId(id)) { setErr("Введите корректный Discord ID"); return; }
    const n = ++lookupSeq.current; setErr(""); setPlayer(null);
    try { const p = await adminApi.economyPlayer(id); if (n === lookupSeq.current) setPlayer(p); }
    catch (e) { if (n === lookupSeq.current) setErr(String(e)); }
  };
  const prepare = () => {
    if (!canAdjust || intent || !player || player.user_id !== uid.trim()) return;
    if (!validAmount(form.amount) || !form.reason.trim() || form.reason.trim().length > 500) {
      setErr("Укажите целую ненулевую сумму и причину (до 500 символов)"); return;
    }
    try { setConfirm({ user_id: player.user_id, amount: Number(form.amount), reason: form.reason.trim(), key: `econ:${crypto.randomUUID()}` }); }
    catch { setErr("Не удалось создать уникальный ключ операции. Отправка запрещена."); }
  };
  const send = async (v: Intent) => {
    if (!canAdjust || lock.current || !validIntent(v) || v.actionId) return;
    lock.current = true; setBusy(true); setErr("");
    try {
      // Save the same immutable request before network I/O. No fresh key on retry.
      persist(v); setConfirm(null);
      const r = await api.actions("economy.adjust", { user_id: v.user_id, amount: v.amount, reason: v.reason }, v.key);
      const id = String(r.action.id ?? "");
      if (!/^[0-9a-f-]{36}$/.test(id)) throw new Error("Не получен ID операции");
      persist({ ...v, actionId: id }); setAction(r.action);
    } catch (e) { setErr(`Результат отправки не подтверждён. Не создавайте новую операцию. ${String(e)}`); }
    finally { lock.current = false; setBusy(false); }
  };
  const check = async () => {
    if (!intent?.actionId || lock.current) return;
    lock.current = true; setBusy(true); setErr("");
    try {
      const r = await api.actionStatus(intent.actionId);
      const a = r.action as Action | undefined;
      if (!a || String(a.id) !== intent.actionId) throw new Error("Неверный ответ статуса");
      setAction(a);
      if (a.status === "success") { setUid(intent.user_id); await lookup(intent.user_id); }
    } catch (e) { setErr(String(e)); }
    finally { lock.current = false; setBusy(false); }
  };
  const finish = () => {
    if (!terminal(action) || lock.current) return;
    try { sessionStorage.removeItem(storageKey); setIntent(null); setAction(null); setForm({amount:"",reason:""}); }
    catch (e) { setErr(String(e)); }
  };
  const result = action?.result as Record<string, unknown> | undefined;
  const grants = player?.recent_grants ?? [];
  return <>
    <PageHeader title="Экономика" subtitle="Балансы и корректировки через существующую очередь бота" />
    {err && <div className="error-box" role="alert">{err}</div>}
    <SectionCard title="Кошелёк игрока">
      <div className="cc-row"><SearchInput value={uid} onChange={v => {setUid(v); setPlayer(null); ++lookupSeq.current;}} placeholder="Discord ID" onEnter={() => void lookup()} />
        <button className="btn" onClick={() => void lookup()}>Найти</button></div>
      {player && <div className="cc-stats"><StatCard label="Баланс" value={player.balance ?? "—"} /></div>}
      {player && canAdjust && !intent && <div className="cc-row">
        <input className="cc-input" aria-label="Сумма" placeholder="Сумма (+ / −)" value={form.amount} onChange={e=>setForm({...form,amount:e.target.value})} />
        <input className="cc-input" aria-label="Причина" placeholder="Причина" maxLength={500} value={form.reason} onChange={e=>setForm({...form,reason:e.target.value})} />
        <button className="btn" onClick={prepare} disabled={busy}>Проверить</button></div>}
      {!canAdjust && <p className="cc-muted">Просмотр без права корректировки.</p>}
      {confirm && <div className="cc-card"><strong>Подтверждение операции</strong><p>Игрок : {confirm.user_id} ・ Сумма : {confirm.amount} ・ Причина : {confirm.reason}</p><div className="cc-row"><button className="btn secondary" onClick={()=>setConfirm(null)} disabled={busy}>Отмена</button><button className="btn" disabled={busy} onClick={()=>void send(confirm)}>Подтвердить</button></div></div>}
    </SectionCard>
    {intent && <SectionCard title="Текущая операция">
      <p>Игрок : {intent.user_id} ・ Запрошено : {intent.amount}</p><p>Причина : {intent.reason}</p>
      <p>Ключ : <code>{intent.key}</code></p><p>ID : {intent.actionId ?? "не подтверждён"}</p>
      <p>Статус : {String(action?.status ?? "не проверен")}</p>
      {action?.status === "success" && result && <p>Фактически применено : {String(result.applied ?? "—")} ・ Баланс после операции : {String(result.new_balance ?? "—")}</p>}
      {action?.status === "failed" && <p>Ошибка : {String(action.error ?? "неизвестна")}. Проверьте журнал финансовых операций перед новой корректировкой.</p>}
      <div className="cc-row">
        {!intent.actionId && canAdjust && <button className="btn" disabled={busy} onClick={()=>void send(intent)}>Повторить тот же запрос</button>}
        {intent.actionId && <button className="btn secondary" disabled={busy} onClick={()=>void check()}>Проверить статус</button>}
        {terminal(action) && <button className="btn secondary" disabled={busy} onClick={finish}>Закрыть после сверки</button>}
      </div>
    </SectionCard>}
    {player && <SectionCard title="Последние начисления за матчи" padded={false}>
      <DataTable rows={grants} keyOf={g=>g.match_id} empty={<EmptyState title="Нет записей" />} columns={[
        {key:"match_id",label:"Match ID"},{key:"amount",label:"Сумма",render:g=>String(g.amount)}, {key:"granted_at",label:"Время",render:g=>ts(g.granted_at)}]} />
    </SectionCard>}
  </>;
}
