import { SectionCard, StatCard } from "../../components/ui";
import { fmt } from "./shared";

const groups: Record<string,string> = {
  blackjack: "Blackjack", minigame_sessions: "Мини-игры (общий журнал)",
  arcade: "Arcade", tournament_betting: "Турнирные ставки", unclassified: "Неатрибутированные операции",
};
const reasons: Record<string,string> = {
  incomplete_ledger_window: "Неполный или несверенный журнал",
  no_verified_paid_stakes: "Нет проверенных платных ставок",
  unverified_rounds: "Есть непроверенные раунды",
};
export default function GameAnalytics({ report }: { report?: Record<string, any> }) {
  if (!report) return <SectionCard title="Игровая аналитика">Нет данных</SectionCard>;
  const cash = report.cash_flows ?? [];
  const cohorts = report.cohorts ?? [];
  return <>
    <SectionCard title="Игровые денежные потоки" subtitle="Фактические проводки кошельков за период; не прибыль по завершённым играм">
      <div className="cc-table-wrap"><table className="cc-table">
        <thead><tr><th>Источник</th><th>Ставки</th><th>Выплаты</th><th>Возвраты</th><th>Нетто игрокам</th></tr></thead>
        <tbody>{cash.map((r: any) => <tr key={r.group}><td>{groups[r.group] ?? r.group}</td><td>{fmt(r.stakes)}</td><td>{fmt(r.payouts)}</td><td>{fmt(r.refunds)}</td><td>{fmt(r.wallet_net)}</td></tr>)}</tbody>
      </table></div>
      {!cash.length && <p className="cc-muted">{report.cash_status === "unavailable" ? "Журнал денежных потоков недоступен" : "Нет проводок в выбранном периоде."}</p>}
      <p className="cc-muted cc-small">Arcade и неатрибутированные операции не включены в расчёт RTP по отдельным играм. Незавершённые ставки и выплаты прошлых раундов могут входить в денежный поток.</p>
    </SectionCard>
    <SectionCard title="Завершённые игры ・ фактический RTP" subtitle="По числу завершённых записей; отмены и возвраты исключаются из RTP">
      <div className="cc-stats"><StatCard label="Покрытие журнала" value={report.coverage === "post_cutover_consistent" ? "Сверен" : "Неполное"}/></div>
      {(report.sources ?? []).filter((s: any) => s.status !== "available").map((s: any) => <p key={s.source} className="cc-muted">{s.source} : источник недоступен</p>)}
      <div className="cc-table-wrap"><table className="cc-table">
        <thead><tr><th>Игра</th><th>Завершённые записи</th><th>Платные отмены / возвраты</th><th>Проверено / платных</th><th>Ставки*</th><th>Выплаты*</th><th>Нетто игрокам*</th><th>RTP</th></tr></thead>
        <tbody>{cohorts.map((r: any) => <tr key={`${r.source}:${r.game_id}`}>
          <td>{r.game_id}</td><td>{fmt(r.terminal)}</td><td>{fmt(r.refunded)}</td><td>{fmt(r.verified)} / {fmt(r.paid_candidates)}</td>
          <td>{fmt(r.stakes)}</td><td>{fmt(r.payouts)}</td><td>{fmt(r.verified_net_to_players)}</td>
          <td>{r.rtp_percent == null ? <span title={reasons[r.rtp_reason] ?? "Нет данных"}>—</span> : `${r.rtp_percent.toFixed(2)}%`}</td>
        </tr>)}</tbody>
      </table></div>
      {!cohorts.length && <p className="cc-muted">Нет доступных завершённых записей за период.</p>}
      <p className="cc-muted cc-small">* Только подтверждённые платные раунды. RTP = фактически зачисленная полная выплата / фактически списанная ставка. Это наблюдаемый результат, не вероятность победы и не прогноз. Популярность оценивается только по доступным завершённым записям, включая бесплатные; это не число уникальных игроков. При неполном покрытии процент скрыт.</p>
    </SectionCard>
  </>;
}
