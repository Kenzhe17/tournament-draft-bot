import BackupStatus from "../components/BackupStatus";
import { useEffect, useState } from "react";
import { api } from "../api";
import { Badge, ErrorState, LoadingState, PageHeader, SectionCard, StatCard } from "../components/ui";

import type { Metric, Heartbeat, Process, DiagnosticsReport as Report } from "../diagnosticsTypes";
const statusText: Record<string, string> = { ok: "Доступен", fresh: "Свежий", stale: "Устарел", unknown: "Нет данных", unavailable: "Недоступен", not_configured: "Не настроен" };
const n = (v: number | null, suffix: string) => v == null ? "—" : `${v.toLocaleString("ru-RU", {maximumFractionDigits: 1})} ${suffix}`;
function Probe({label, metric}: {label: string; metric: Metric}) {
  return <StatCard label={label} value={statusText[metric.status] ?? "Нет данных"} hint={n(metric.latency_ms,"мс")} tone={metric.status === "ok" ? "ok" : "warn"}/>;
}
function ProcessStats({title, value}: {title: string; value: Process}) {
  return <SectionCard title={title} subtitle="CPU одного ядра (может превышать 100%), RSS процесса, время работы процесса">
    <div className="cc-stats">
      <StatCard label="RAM (RSS)" value={n(value.rss_bytes == null ? null : value.rss_bytes / 1048576,"МиБ")}/>
      <StatCard label="CPU" value={n(value.cpu_percent_one_core,"%")}/>
      <StatCard label="Uptime процесса" value={n(value.process_uptime_seconds,"с")}/>
    </div>
  </SectionCard>;
}
export default function StatusPage({title, description}: {title: string; description: string; health?: string}) {
  const [report,setReport] = useState<Report|null>(null);
  const [error,setError] = useState("");
  const [retry,setRetry] = useState(0);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const data = await api.diagnostics();
        if (alive) { setReport(data); setError(""); }
      } catch(e) { if(alive) {setReport(null);setError(String(e));} }
      finally { if(alive) timer = setTimeout(load, 30000); }
    };
    void load();
    return () => { alive=false; clearTimeout(timer); };
  },[retry]);
  if(error) return <ErrorState message={error} onRetry={()=>setRetry(x=>x+1)}/>;
  if(!report) return <LoadingState/>;
  const hbs = [["Диагностика бота",report.bot.heartbeat], ["Настройки / poll",report.tasks["discord-bot"]], ["Снимок состояния",report.tasks["bot_state"]], ["Presence / начало цикла",report.presence]] as [string, Heartbeat][];
  return <>
    <PageHeader title={title} subtitle={description || "Диагностика ・ обновление каждые 30 секунд"}/>
    <p className="cc-muted cc-small">Снимок : {new Date(report.observed_at).toLocaleString("ru-RU")}</p>
    <SectionCard title="Подключения"><div className="cc-stats">
      <Probe label="PostgreSQL (панель)" metric={report.postgres}/><Probe label="Redis (бот)" metric={report.bot.redis}/>
      <Probe label="Discord Gateway" metric={report.bot.gateway}/><Probe label="Discord REST API" metric={report.discord_rest}/>
    </div></SectionCard>
    <ProcessStats title="Процесс бота" value={report.bot.process}/><ProcessStats title="Процесс панели" value={report.panel}/>
    <SectionCard title="Фоновые задачи" subtitle="Heartbeat не гарантирует успешное завершение всех операций">
      <table className="cc-table"><thead><tr><th>Источник</th><th>Статус</th><th>Возраст</th></tr></thead><tbody>
      {hbs.map(([label,h])=><tr key={label}><td>{label}</td><td><Badge tone={h.status === "fresh" ? "ok" : "warn"}>{statusText[h.status] ?? "Нет данных"}</Badge></td><td>{n(h.age_seconds,"с")}</td></tr>)}
      </tbody></table>
    </SectionCard>
    <BackupStatus/>
    <p className="cc-muted cc-small">Метрики устаревшего снимка бота скрываются. Discord REST не опрашивается. Presence показывает начало цикла, а не успешность публикации.</p>
  </>;
}
