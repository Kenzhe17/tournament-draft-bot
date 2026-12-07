import { useEffect, useState } from "react";
import { api } from "../api";
import { SectionCard, StatCard, ErrorState, LoadingState } from "./ui";

type Counts = Record<string, number | null>;
export type ServerStatisticsReport = {
  guild_id: string; observed_at: string;
  live: { status: string; observed_at: string | null; values: Counts };
  database: Counts;
  rep_daily: { day: string; earned: number }[] | null;
  rep_window: { from: string; until_exclusive: string; timezone: string };
  messages_7d: number | null; voice_seconds_7d: number | null; member_history: null;
};
const liveLabels: Record<string,string> = {members_total:"Участники (включая ботов)", human_members:"Люди", bot_members:"Боты", boosters:"Бустеры", boost_count:"Количество бустов", voice_connected:"В голосовых / Stage (включая ботов)", voice_occupied_channels:"Занятые голосовые каналы", classic_active:"Активные Classic", br_active:"Активные BR"};
const dbLabels: Record<string,string> = {players:"Профили игроков в БД",teams:"Команды",team_members:"Игроки в составах",rep_holders:"Профили с положительным REP"};
const fmt = (n: number | null | undefined) => n == null ? "Нет данных" : n.toLocaleString("ru-RU");
export default function ServerStatistics() {
  const [data,setData] = useState<ServerStatisticsReport|null>(null);
  const [err,setErr] = useState("");
  const [retry,setRetry] = useState(0);
  useEffect(() => {
    let alive = true, running = false;
    const load = async () => {
      if (!alive || running) return;
      running = true;
      try { const result = await api.serverStatistics(); if(alive){setData(result);setErr("");} }
      catch { if(alive){setData(null);setErr("Статистика сервера недоступна");} }
      finally { running = false; }
    };
    void load(); const timer = setInterval(load,60_000);
    return () => { alive=false; clearInterval(timer); };
  },[retry]);
  if (err) return <SectionCard title="Статистика сервера"><ErrorState message={err} onRetry={()=>setRetry(n=>n+1)} /></SectionCard>;
  if (!data) return <SectionCard title="Статистика сервера"><LoadingState /></SectionCard>;
  const live = data.live.status === "fresh" ? data.live.values : {};
  const peak = Math.max(1,...(data.rep_daily??[]).map(d=>d.earned));
  return <>
    <SectionCard title="◜ статистика сервера" subtitle={data.live.status === "fresh" ? "Снимок Discord · " + (data.live.observed_at ?? "") : "Снимок Discord недоступен или устарел"}>
      <div className="cc-stats">{Object.entries(liveLabels).map(([k,label])=><StatCard key={k} label={label} value={fmt(live[k])}/>)}</div>
      <div className="cc-stats">{Object.entries(dbLabels).map(([k,label])=><StatCard key={k} label={label} value={fmt(data.database[k])}/>)}</div>
    </SectionCard>
    <SectionCard title="◜ динамика REP" subtitle="7 завершённых календарных дней · Asia/Almaty · только положительные операции журнала, не баланс">
      {data.rep_daily == null ? <p className="cc-muted">Нет данных</p> : <>
        <StatCard label="Получено REP за период" value={fmt(data.rep_daily.reduce((s,d)=>s+d.earned,0))}/>
        {data.rep_daily.map(d=><div key={d.day} style={{display:"grid",gridTemplateColumns:"95px 1fr 85px",gap:8,alignItems:"center",marginTop:10}}>
          <span className="cc-small">{d.day}</span><div style={{height:8,background:"#444",borderRadius:4}}><div style={{height:8,width:`${d.earned/peak*100}%`,background:"#ddd",borderRadius:4}}/></div><span className="mono">{fmt(d.earned)}</span>
        </div>)}
      </>}
    </SectionCard>
    <SectionCard title="◜ активность">
      <div className="cc-stats"><StatCard label="Сообщения за 7 дней" value={fmt(data.messages_7d)}/><StatCard label="Время в голосовых за 7 дней" value={fmt(data.voice_seconds_7d)}/><StatCard label="Динамика участников" value="Нет данных"/></div>
      <p className="cc-muted cc-small">Исторические источники активности пока не подключены. Текущая голосовая активность не заменяет историю.</p>
    </SectionCard>
  </>;
}
