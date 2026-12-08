import { useEffect, useState } from "react";
import { econApi } from "../../api";
import { ErrorState, LoadingState, SectionCard, StatCard } from "../../components/ui";
import { KV, fmt } from "./shared";

export default function Overview() {
  const [d, setD] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => { econApi.overview().then(setD).catch(e => setErr(String(e))); }, []);
  if (err) return <SectionCard><ErrorState message={err} /></SectionCard>;
  if (!d) return <LoadingState />;
  const b = d.balances || {};
  const w = d.net_change?.["7d"] || {};
  const bucket = (name: string) => w[name]?.net ?? 0;
  return (
    <>
      <div className="cc-stats">
        <StatCard label="Оборотная масса (wallet+bank)" value={fmt(b.circulating)} />
        <StatCard label="Кошельки" value={fmt(b.wallet?.accounts)}
          hint={`${fmt(b.wallet?.total)} монет`} />
        <StatCard label="Банки" value={fmt(b.bank?.accounts)}
          hint={`${fmt(b.bank?.total)} монет`} />
        <StatCard label="Базовая эмиссия"
          value={d.baseline ? fmt(d.baseline.supply) : "—"}
          hint={d.baseline ? "по эпохе cutover" : "нет baseline"} />
      </div>
      <SectionCard title="Движение средств — последние 7 дней"
        subtitle="Открытия и внутренние перемещения исключены">
        <div className="cc-grid-2">
          <div>
            <KV k="Эмиссия (mint+grant)" v={fmt(bucket("emission"))} />
            <KV k="Выплаты (payout)" v={fmt(bucket("payout"))} />
            <KV k="Возвраты (refund)" v={fmt(bucket("refund"))} />
          </div>
          <div>
            <KV k="Ставки (wager)" v={fmt(bucket("wager"))} />
            <KV k="Уничтожение (burn+decay+fee)" v={fmt(bucket("destruction"))} />
            <KV k="Корректировки (adjust)" v={fmt(bucket("adjust"))} />
            <KV k="Внутренние (transfer/deposit/withdraw)" v={fmt(bucket("internal"))} />
          </div>
        </div>
      </SectionCard>
      <SectionCard title="Обязательства и целостность">
        <KV k="Внешние кредитные обязательства"
          v={d.obligations?.unknown ? "неизвестно" : fmt(d.obligations?.pending_credit)} />
        <KV k="Эскроу зарезервировано"
          v={d.obligations?.unknown ? "неизвестно" : fmt(d.obligations?.escrow_reserved)} />
        <KV k="Область метрик"
          v={d.metrics_scope === "post_cutover" ? "только post-cutover" : "весь журнал (нет baseline)"} />
        <KV k="Эпоха baseline" v={d.epoch?.baseline_epoch?.epoch_id || "нет"} />
        <KV k="Baseline зафиксирован" v={d.epoch?.baseline_epoch?.created_at || "—"} />
        <KV k="Последняя запись журнала" v={d.epoch?.latest_entry_at || "—"} />
        <p className="cc-muted cc-small" style={{ marginBottom: 0 }}>
          Сформировано {d.generated_at}. Opening-записи не считаются эмиссией;
          adjust/reset показываются отдельно.
        </p>
      </SectionCard>
    </>
  );
}
