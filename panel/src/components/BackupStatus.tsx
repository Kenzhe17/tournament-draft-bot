import { useEffect, useState } from "react";
import { SectionCard } from "./ui";
import { getPanelMe } from "../nav";

type Report = {status: string; created_at?: string; verified_at?: string; file_count?: number; total_bytes?: number; age_seconds?: number};
export default function BackupStatus() {
  const owner = getPanelMe()?.role === "owner";
  const [data, setData] = useState<Report|null>(null);
  const [retry,setRetry] = useState(0);
  useEffect(() => {
    if (!owner) return;
    const controller = new AbortController();
    setData(null);
    fetch("/api/backups/status", {credentials: "include", signal: controller.signal})
      .then(r => {if (!r.ok) throw Error("unavailable"); return r.json();})
      .then(r => {if (!controller.signal.aborted) setData(r);})
      .catch(() => {if (!controller.signal.aborted) setData({status:"unavailable"});});
    return () => controller.abort();
  }, [owner,retry]);
  if (!owner) return null;
  return <SectionCard title="Резервные копии" subtitle="Только чтение ・ опубликованный оператором отчёт">
    <p>{!data ? "Загрузка…" : data.status === "reported" ? "Отчёт о проверке получен" : data.status === "not_configured" ? "Источник отчёта не настроен" : "Отчёт недоступен"}</p>
    {data?.status === "reported" && <div className="cc-row" style={{flexWrap:"wrap"}}>
      <span>Создана : {new Date(data.created_at!).toLocaleString("ru-RU")}</span>
      <span>Проверена : {new Date(data.verified_at!).toLocaleString("ru-RU")}</span>
      <span>Файлов : {data.file_count}</span>
      <span>Возраст при чтении : {Math.floor((data.age_seconds ?? 0)/3600)} ч.</span>
    </div>}
    <p className="cc-muted cc-small">Проверка контрольных сумм и списка архива не подтверждает успешное восстановление. Восстановление выполняется вне панели на отдельном стенде.</p>
    <button className="btn secondary" onClick={()=>setRetry(v=>v+1)}>Обновить отчёт</button>
  </SectionCard>;
}
