import { useEffect, useMemo, useState } from "react";
import { econApi } from "../../api";
import {
  Badge, DataTable, EmptyState, ErrorState, LoadingState,
  PageHeader, SectionCard, Select, StatCard,
} from "../../components/ui";
import { fmt } from "./shared";

const PERIODS = [
  { days: 1, label: "24ч" }, { days: 7, label: "7 дней" },
  { days: 30, label: "30 дней" }, { days: 90, label: "90 дней" },
];

export default function Analytics() {
  const [days, setDays] = useState(30);
  const [d, setD] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    setD(null); setErr("");
    econApi.analytics(days).then(setD).catch(e => setErr(String(e)));
  }, [days]);

  const series = useMemo(() => d?.supply_series || [], [d]);
  const maxAbs = useMemo(() =>
    Math.max(1, ...series.map((s: any) => Math.abs(s.net_supply_change ?? 0))), [series]);
  const conc = d?.concentration || {};
  const integrity = d?.integrity_counts || {};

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
            <StatCard label="Точек supply_series" value={series.length} />
            {Object.entries(conc).slice(0, 3).map(([k, v]) => (
              <StatCard key={k} label={`Концентрация ${k}`}
                value={`${Math.round(Number(v) * 100)}%`} />
            ))}
          </div>
          <SectionCard title="Изменение supply по дням"
            subtitle="Нетто-изменение денежной массы (эмиссия − уничтожение, без внутренних перемещений)">
            {series.length === 0 ? <EmptyState title="Нет данных за период" /> : (
              <div className="cc-chart">
                {series.map((s: any) => (
                  <div key={s.date} className="cc-chart-col"
                    title={`${s.date}: Δ ${fmt(s.net_supply_change)} · cum ${fmt(s.cumulative_supply)}`}>
                    <div className="cc-chart-bar-wrap">
                      <div className={`cc-chart-bar ${s.net_supply_change >= 0 ? "cc-bar-pos" : "cc-bar-neg"}`}
                        style={{ height: `${Math.max(2, Math.abs(s.net_supply_change) / maxAbs * 120)}px` }} />
                    </div>
                    <span className="cc-chart-label">{String(s.date).slice(5)}</span>
                  </div>
                ))}
              </div>
            )}
            <p className="cc-muted cc-small" style={{ marginBottom: 0 }}>{d.disclaimer}</p>
          </SectionCard>
          {Object.keys(conc).length > 0 && (
            <SectionCard title="Концентрация богатства">
              <DataTable
                rows={Object.entries(conc).map(([k, v]) => ({ k, v }))}
                keyOf={r => r.k}
                columns={[
                  { key: "k", label: "Группа" },
                  { key: "v", label: "Доля", align: "right",
                    render: r => <Badge tone="info">{Math.round(Number(r.v) * 100)}%</Badge> },
                ]} />
            </SectionCard>
          )}
          {Object.keys(integrity).length > 0 && (
            <SectionCard title="Счётчики целостности">
              <pre className="mono cc-pre">{JSON.stringify(integrity, null, 1)}</pre>
            </SectionCard>
          )}
        </>
      )}
    </>
  );
}
