import { useEffect, useState } from "react";
import Settings from "./Settings";
import { adminApi, type BotSnapshot } from "../api";
import { EmptyState, IdText, LoadingState, PageHeader, SectionCard } from "../components/ui";
import { t } from "../i18n/ru";

export default function DiscordSettings() {
  const [snap, setSnap] = useState<BotSnapshot | null>(null);
  useEffect(() => { adminApi.snapshot().then(setSnap).catch(() => {}); }, []);

  const guild = snap?.guilds ? Object.values(snap.guilds)[0] : null;

  return (
    <>
      <PageHeader title={t("nav.discord")}
        subtitle="Ресурсы сервера и Discord-настройки" />
      <SectionCard title="Ресурсы сервера (от бота)"
        subtitle={snap?.last_seen ? `Снимок: ${String(snap.last_seen).slice(0, 19).replace("T", " ")}` : undefined}>
        {!snap ? <LoadingState /> : !guild ? (
          <EmptyState title="Снимок недоступен"
            hint="Каналы/роли публикуются ботом ~каждые 60 сек. ID можно вводить вручную." />
        ) : (
          <div className="cc-grid-2">
            <div>
              <h3 className="cc-h2" style={{ marginBottom: 8 }}>Каналы ({guild.channels.length})</h3>
              <div style={{ maxHeight: 320, overflow: "auto" }}>
                {guild.channels.map(c => (
                  <div key={c.id} className="cc-small" style={{ padding: "3px 0", display: "flex", justifyContent: "space-between", gap: 8 }}>
                    <span>#{c.name}</span><IdText value={c.id} />
                  </div>
                ))}
              </div>
            </div>
            <div>
              <h3 className="cc-h2" style={{ marginBottom: 8 }}>Роли ({guild.roles.length})</h3>
              <div style={{ maxHeight: 320, overflow: "auto" }}>
                {guild.roles.map(r => (
                  <div key={r.id} className="cc-small" style={{ padding: "3px 0", display: "flex", justifyContent: "space-between", gap: 8 }}>
                    <span>{r.name}</span><IdText value={r.id} />
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
        <p className="cc-muted cc-small" style={{ marginBottom: 0, marginTop: 12 }}>
          Значения применяются через runtime-настройки ниже; часть ключей
          помечена consumer pending.
        </p>
      </SectionCard>
      <Settings module="discord" />
    </>
  );
}
