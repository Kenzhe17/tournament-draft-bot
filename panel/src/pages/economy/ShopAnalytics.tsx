import { SectionCard, StatCard, EmptyState } from "../../components/ui";
import { fmt } from "./shared";

type Row = Record<string, any>;
export default function ShopAnalytics({ report }: { report?: Row }) {
  if (!report || report.status !== "available") return (
    <SectionCard title="Магазин и кейсы"><EmptyState title="Нет подтверждённых данных"
      hint="Источник операций недоступен или ещё не подключён." /></SectionCard>);
  const t = report.totals;
  const c = report.by_kind.case;
  return <>
    <SectionCard title="Магазин и кейсы" subtitle="Операции, созданные за период; состояние на момент отчёта">
      <div className="cc-stats">
        <StatCard label="Покупки завершены" value={fmt(report.by_kind.purchase.completed)} />
        <StatCard label="Кейсы открыты" value={fmt(c.completed)} />
        <StatCard label="Подтверждённые списания" value={fmt(t.charged_coins)} />
        <StatCard label="Связанные возвраты монет" value={fmt(t.linked_refund_coins)} />
        <StatCard label="Подтверждённый расход REP" value={fmt(t.charged_rep)} />
        <StatCard label="Связанные возвраты REP" value={fmt(t.linked_refund_rep)} />
        <StatCard label="Незавершённые" value={fmt(t.pending)} />
        <StatCard label="Без подтверждения списания" value={fmt(t.unverified_completed)} />
      </div>
      <p className="cc-muted cc-small">Суммы отражают только связанные записи PG. Не выручка и не прибыль за календарный период.
        {report.scope === "journaled_charges_no_baseline" ? " Начальная сверка журнала отсутствует." : " Списания после cutover."}
        {!t.rep_charge_complete ? " Учёт REP частичный." : ""}
        {t.unmatched_refunds || t.excess_refunds ? " Обнаружены возвраты без подтверждения списания или сверх него." : ""}
      </p>
    </SectionCard>
    {(["purchase", "case"] as const).map(kind => <SectionCard key={kind}
      title={kind === "purchase" ? "Популярные товары" : "Популярные кейсы"}
      subtitle="До 30 позиций по числу завершённых операций; исторические ID">
      {!report.items[kind].length ? <EmptyState title="Нет операций за период" /> : <div className="cc-table-wrap"><table className="cc-table">
        <thead><tr><th>ID</th><th>Завершено</th><th>Покупатели</th><th>Списано (монеты)</th><th>Возвраты</th></tr></thead>
        <tbody>{report.items[kind].map((r: Row) => <tr key={r.item_id}>
          <td>{r.item_id}</td><td>{fmt(r.completed)}</td><td>{fmt(r.buyers)}</td>
          <td>{fmt(r.charged_coins)}</td><td>{fmt(r.linked_refund_coins)}</td></tr>)}</tbody>
      </table></div>}
    </SectionCard>)}
    <SectionCard title="Исходы кейсов" subtitle="Только завершённые операции; по сохранённому описанию награды">
      <div className="cc-stats">
        <StatCard label="Монеты" value={fmt(c.coin_outcomes)} />
        <StatCard label="Предметы" value={fmt(c.item_outcomes)} />
        <StatCard label="Ничего" value={fmt(c.nothing_outcomes)} />
        <StatCard label="Неизвестно" value={fmt(c.unknown_outcomes)} />
        <StatCard label="Связанные монетные награды" value={fmt(c.linked_case_coins)} />
        <StatCard label="Монетный исход без гранта" value={fmt(c.missing_reward_grants)} />
      </div>
      <p className="cc-muted cc-small">Не номинальная стоимость наград. Несвязанные дополнительные бонусы не учитываются; шансы не пересчитываются.</p>
    </SectionCard>
  </>;
}
