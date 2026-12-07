import { SectionCard, StatCard } from "../../components/ui";
import { fmt } from "./shared";

type Flow = { credits: number; debits: number; net: number; entries: number };
type Report = {
  from: string; to: string; coverage: string; baseline_at: string | null;
  flows: Record<string, Flow>; outgoing_transfers: number; net_account_change: number;
  distribution: {band:number;players:number;coins:number}[];
  supply_growth: {percent:number|null;reason:string|null}; price_inflation:null;
};
const labels: Record<string,string> = {
  emission:"Эмиссия (mint / grant)", destruction:"Сжигание, комиссии, decay",
  games:"Ставки, выплаты и возвраты (все источники)", transfers:"Переводы",
  bank_movements:"Внутри банка и кошелька", adjustments:"Корректировки / сбросы", other:"Прочее",
};
const bands = ["Отрицательный", "0", "1–999", "1 000–9 999", "10 000–99 999", "100 000+"];
const reasons: Record<string,string> = {no_baseline:"Нет базового снимка",partial_window:"Период покрыт не полностью",integrity_gaps:"Есть расхождения или пробелы журнала",supply_mismatch:"Масса не совпадает с балансами",nonpositive_opening:"Начальная масса не положительна"};
export default function MonetaryFlows({report:r}:{report?:Report}) {
  if (!r) return null;
  return <>
    <SectionCard title="Движение монет" subtitle={`${r.from.slice(0,10)} — ${r.to.slice(0,10)} · UTC`}>
      {r.coverage!=="post_cutover" && <p className="cc-muted">{r.coverage==="journal_only"?"Только зарегистрированные операции; базовый снимок отсутствует.":`Неполный период: базовый снимок ${r.baseline_at}.`}</p>}
      <div className="cc-stats">
        <StatCard label="Эмиссия" value={fmt(r.flows.emission.credits)} />
        <StatCard label="Явное сжигание" value={fmt(r.flows.destruction.debits)} />
        <StatCard label="Исходящие переводы" value={fmt(r.outgoing_transfers)} hint="Одна расходная сторона, без банковских операций" />
        <StatCard label="Нетто кошельков и банка" value={fmt(r.net_account_change)} />
        <StatCard label="Рост денежной массы" value={r.supply_growth.percent===null?"—":`${r.supply_growth.percent.toLocaleString("ru-RU")}%`} hint={r.supply_growth.reason?reasons[r.supply_growth.reason]:"По сверенной денежной массе"}/>
        <StatCard label="Инфляция цен" value="Нет данных" hint="Нет проверенного ценового индекса" />
      </div>
      <div className="cc-table-wrap"><table className="cc-table"><thead><tr><th>Тип</th><th>Начислено</th><th>Списано</th><th>Нетто</th></tr></thead><tbody>
        {Object.entries(r.flows).map(([k,v])=><tr key={k}><td>{labels[k]||k}</td><td>{fmt(v.credits)}</td><td>{fmt(v.debits)}</td><td>{fmt(v.net)}</td></tr>)}
      </tbody></table></div>
      <p className="cc-muted cc-small">Переводы и банковские операции показаны отдельно. Их нетто может отражать потери, ограничения или движение между серверами; не считается автоматически эмиссией. Ставки и возвраты не являются чистой эмиссией. Рост количества монет не измеряет рост цен.</p>
    </SectionCard>
    <SectionCard title="Распределение балансов" subtitle="Кошелёк + банк на уникального игрока; текущий снимок">
      <div className="cc-table-wrap"><table className="cc-table"><thead><tr><th>Баланс</th><th>Игроков</th><th>Монет</th></tr></thead><tbody>
        {r.distribution.map(b=><tr key={b.band}><td>{bands[b.band]}</td><td>{fmt(b.players)}</td><td>{fmt(b.coins)}</td></tr>)}
      </tbody></table></div>
    </SectionCard>
  </>;
}
