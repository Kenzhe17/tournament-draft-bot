import { useEffect, useMemo, useRef, useState } from "react";
import { econApi } from "../../api";
import {
  Avatar, Badge, DataTable, EmptyState, ErrorState, IdText,
  LoadingState, PageHeader, SectionCard, Select, StatCard,
} from "../../components/ui";
import { fmt } from "./shared";
import MonetaryFlows from "./MonetaryFlows";
import GameAnalytics from "./GameAnalytics";
import ShopAnalytics from "./ShopAnalytics";

const PERIODS = [
  { days: 1, label: "24ч" }, { days: 7, label: "7 дней" },
  { days: 30, label: "30 дней" }, { days: 90, label: "90 дней" },
];

const ADJUST_OPS = new Set(["adjust", "reset"]);

export default function Analytics() {
  const [days, setDays] = useState(30);
  const [d, setD] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState("");
  const seq = useRef(0);

  useEffect(() => {
    const my = ++seq.current;
    setD(null); setErr("");
    econApi.analytics(days)
      .then(r => { if (my === seq.current) setD(r); })
      .catch(e => { if (my === seq.current) setErr(String(e)); });
  }, [days]);

  const series = useMemo(() => d?.supply_series || [], [d]);
  const maxNet = useMemo(() =>
    Math.max(1, ...series.map((s: any) => Math.abs(s.net_supply_change ?? 0))),
    [series]);
  const maxCum = useMemo(() =>
    Math.max(1, ...series.map((s: any) => Math.abs(s.cumulative_supply ?? 0))),
    [series]);
  const conc = d?.concentration || {};
  const topPlayers = d?.top_players || [];
  const topSources = d?.top_sources || [];
  const gameFlows = d?.game_flows || [];
  const adjustSources = useMemo(() =>
    topSources.filter((s: any) => ADJUST_OPS.has(s.op_type)), [topSources]);

  return (
    <>
      <PageHeader title="Экономическая аналитика"
        subtitle="Post-cutover движение денег — реальные данные журнала"
        actions={<Select value={String(days)} onChange={v => setDays(+v)}
          options={PERIODS.map(p => ({ value: String(p.days), label: p.label }))} />} />
      {err && <SectionCard><ErrorState message={err} /></SectionCard>}
      {!d && !err && <LoadingState />}
      {d && (
        <>
          <div className="cc-stats">
            <StatCard label="Оборотная масса" value={fmt(d.balances?.circulating)} />
            <StatCard label="Кошельки" value={fmt(d.balances?.wallet?.accounts)}
              hint={`${fmt(d.balances?.wallet?.total)} монет`} />
            <StatCard label="Банки" value={fmt(d.balances?.bank?.accounts)}
              hint={`${fmt(d.balances?.bank?.total)} монет`} />
            {d.baseline && (
              <StatCard label="Начальная денежная масса"
                value={fmt(d.baseline.supply)} hint="по эпохе cutover" />)}
          </div>

          <MonetaryFlows report={d.monetary_flows} />
          <GameAnalytics report={d.game_analytics} />
          <ShopAnalytics report={d.shop_analytics} />

          <SectionCard title="Денежная масса (накопительно)"
            subtitle="Baseline supply + кумулятивные post-cutover дельты">
            {!series.length ? <EmptyState title="Нет данных за период" /> : (
              <>
                <div className="cc-chart">
                  {series.map((s: any) => (
                    <div key={s.date} className="cc-chart-col"
                      title={`${s.date}: supply ${fmt(s.cumulative_supply)} · Δ ${fmt(s.net_supply_change)}`}>
                      <div className="cc-chart-bar-wrap">
                        <div className="cc-chart-bar cc-bar-cum"
                          style={{ height: `${Math.max(2, Math.abs(s.cumulative_supply) / maxCum * 120)}px` }} />
                      </div>
                      <span className="cc-chart-label">{String(s.date).slice(5)}</span>
                    </div>
                  ))}
                </div>
                <div className="cc-chart-axis">
                  <span>{series[0]?.date}</span>
                  <span>max {fmt(Math.max(...series.map((s: any) => s.cumulative_supply)))}</span>
                  <span>{series[series.length - 1]?.date}</span>
                </div>
              </>
            )}
          </SectionCard>

          <SectionCard title="Изменение supply по дням"
            subtitle="Нетто всех фактических изменений по журналу, включая непогашенные стороны внутренних движений">
            {!series.length ? <EmptyState title="Нет данных за период" /> : (
              <>
                <div className="cc-chart">
                  {series.map((s: any) => (
                    <div key={s.date} className="cc-chart-col"
                      title={`${s.date}: Δ ${fmt(s.net_supply_change)}`}>
                      <div className="cc-chart-bar-wrap">
                        <div className={`cc-chart-bar ${s.net_supply_change >= 0 ? "cc-bar-pos" : "cc-bar-neg"}`}
                          style={{ height: `${Math.max(2, Math.abs(s.net_supply_change) / maxNet * 120)}px` }} />
                      </div>
                      <span className="cc-chart-label">{String(s.date).slice(5)}</span>
                    </div>
                  ))}
                </div>
                <div className="cc-chart-axis">
                  <span>{series[0]?.date}</span>
                  <span>max |Δ| {fmt(maxNet)}</span>
                  <span>{series[series.length - 1]?.date}</span>
                </div>
              </>
            )}
            <p className="cc-muted cc-small" style={{ marginBottom: 0 }}>{d.disclaimer}</p>
          </SectionCard>

          <SectionCard title="Топ игроков по балансу (wallet+bank)" padded={false}>
            <DataTable
              rows={topPlayers.map((p: any, i: number) => ({ ...p, _rank: i + 1 }))}
              keyOf={(p: any) => String(p.user_id)}
              empty={<EmptyState title="Нет данных" />}
              columns={[
                { key: "rank", label: "#", render: (p: any) => p._rank },
                { key: "name", label: "Игрок",
                  render: p => (
                    <a className="cc-row" style={{ gap: 6 }}
                      href={`#/economy-center/player/${p.user_id}`}>
                      <Avatar name={p.name || String(p.user_id)} size={20} />
                      <span>{p.name || "—"}</span>
                      <IdText value={p.user_id} /></a>) },
                { key: "total", label: "Баланс", align: "right",
                  render: p => <strong>{fmt(p.total)}</strong> },
                { key: "share", label: "Доля",
                  render: p => <Badge tone="info">
                    {Math.round(p.total / Math.max(1, d.balances?.circulating) * 100)}%</Badge> },
              ]} />
          </SectionCard>

          <div className="cc-grid-2">
            <SectionCard title="Концентрация богатства" padded={false}>
              <DataTable
                rows={Object.entries(conc).map(([k, v]) => ({ k, v }))}
                keyOf={r => r.k}
                columns={[
                  { key: "k", label: "Группа" },
                  { key: "v", label: "Доля", align: "right",
                    render: r => <Badge tone="info">{Math.round(Number(r.v) * 100)}%</Badge> },
                ]} />
            </SectionCard>
            <SectionCard title="Игровые потоки" subtitle="wager / payout / refund из игровых источников" padded={false}>
              <DataTable rows={gameFlows} keyOf={g => g.op_type}
                empty={<EmptyState title="Нет данных" />}
                columns={[
                  { key: "op_type", label: "Операция",
                    render: g => <Badge tone="muted">{g.op_type}</Badge> },
                  { key: "net", label: "Нетто", align: "right",
                    render: g => <strong className={g.net >= 0 ? "cc-tone-ok" : "cc-tone-err"}>
                      {g.net >= 0 ? "+" : ""}{fmt(g.net)}</strong> },
                  { key: "n", label: "Записей", align: "right", render: g => fmt(g.n) },
                ]} />
            </SectionCard>
          </div>

          <SectionCard title="Источники движения" subtitle="Post-cutover, по |net|"
            padded={false}>
            <DataTable rows={topSources} keyOf={(s: any) => `${s.source}|${s.op_type}`}
              empty={<EmptyState title="Нет данных" />}
              columns={[
                { key: "source", label: "Источник",
                  render: s => (
                    <a className="cc-small mono"
                      href={`#/economy-center/explorer/source/${encodeURIComponent(s.source)}`}
                      title="Открыть в проводнике транзакций">{s.source}</a>) },
                { key: "op_type", label: "Тип",
                  render: s => <Badge tone="muted">{s.op_type}</Badge> },
                { key: "net", label: "Нетто", align: "right",
                  render: s => <strong className={s.net >= 0 ? "cc-tone-ok" : "cc-tone-err"}>
                    {s.net >= 0 ? "+" : ""}{fmt(s.net)}</strong> },
                { key: "n", label: "Записей", align: "right", render: s => fmt(s.n) },
              ]} />
          </SectionCard>

          {adjustSources.length > 0 && (
            <SectionCard title="Корректировки по источникам"
              subtitle="adjust/reset — отдельно, не смешиваются с эмиссией. Частичная выборка: построено по top_sources (топ-30 по |net|), а не по полному журналу.">
              <DataTable rows={adjustSources}
                keyOf={(s: any) => `${s.source}|${s.op_type}`}
                columns={[
                  { key: "source", label: "Источник",
                    render: s => <span className="cc-small mono">{s.source}</span> },
                  { key: "op_type", label: "Тип",
                    render: s => <Badge tone="warn">{s.op_type}</Badge> },
                  { key: "net", label: "Нетто", align: "right",
                    render: s => fmt(s.net) },
                  { key: "n", label: "Записей", align: "right", render: s => fmt(s.n) },
                ]} />
            </SectionCard>
          )}
        </>
      )}
    </>
  );
}
