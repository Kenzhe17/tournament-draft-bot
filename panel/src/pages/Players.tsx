import { useEffect, useState } from "react";
import { api, type PlayerRow } from "../api";
import {
  DataTable, Drawer, IdText, LoadingState, PageHeader,
  SearchInput, SectionCard, Tabs, EmptyState,
} from "../components/ui";
import { t } from "../i18n/ru";

const num = (v: unknown) => (typeof v === "number" ? v.toLocaleString("en-US") : "—");

function KV({ k, v }: { k: string; v: React.ReactNode }) {
  return (
    <div className="cc-kv">
      <span className="cc-muted cc-small">{k}</span>
      <span className="cc-small">{v ?? "—"}</span>
    </div>
  );
}

export default function Players({ sub }: { sub?: string[] }) {
  const [q, setQ] = useState("");
  const [items, setItems] = useState<PlayerRow[] | null>(null);
  const [detail, setDetail] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);

  const search = async (query: string) => {
    setErr(""); setLoading(true);
    try {
      const r = query.trim()
        ? await api.playersSearch(query.trim())
        : await api.playersLeaderboard();
      setItems(r.items);
    } catch (e) { setErr(String(e)); setItems([]); }
    finally { setLoading(false); }
  };

  const open = async (uid: number | string) => {
    setErr("");
    try { setDetail(await api.playerDetail(uid as number)); }
    catch (e) { setErr(String(e)); }
  };

  useEffect(() => { search(""); /* eslint-disable-next-line */ }, []);
  useEffect(() => {
    const id = sub?.[0];
    if (id && /^\d{15,25}$/.test(id)) open(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sub?.[0]]);

  return (
    <>
      <PageHeader title={t("nav.players")}
        subtitle="Поиск по нику, Discord ID и статистике" />
      <SectionCard>
        <div className="cc-row">
          <SearchInput value={q} onChange={setQ}
            placeholder="Ник или точный Discord ID…"
            onEnter={() => search(q)} />
          <button className="btn" onClick={() => search(q)}>Найти</button>
          <button className="btn secondary" onClick={() => { setQ(""); search(""); }}>
            Лидерборд</button>
        </div>
      </SectionCard>
      {err && <div className="error-box">{err}</div>}
      <SectionCard title="Результаты" padded={false}>
        {loading ? <LoadingState /> : (
          <DataTable
            rows={items ?? []}
            keyOf={r => String(r.user_id)}
            onRowClick={r => open(r.user_id)}
            empty={<EmptyState title="Нет игроков"
              hint="Выполните поиск или откройте лидерборд." />}
            columns={[
              { key: "name", label: "Игрок", render: r => (
                <span><strong>{r.name}</strong>
                  <div className="mono cc-muted" style={{ fontSize: 11 }}>
                    <IdText value={String(r.user_id)} /></div></span>) },
              { key: "elo", label: "ELO", align: "right", render: r => num(r.elo) },
              { key: "wl", label: "W / фин.", align: "right",
                render: r => `${num(r.wins)} / ${num(r.finals)}` },
              { key: "games", label: "Игры", align: "right", render: r => num(r.games) },
              { key: "level", label: "Ур.", align: "right", render: r => num(r.level) },
              { key: "earn", label: "Заработано", align: "right",
                render: r => num(r.total_earnings) },
              { key: "rep", label: "REP", align: "right", render: r => num(r.reputation) },
            ]} />
        )}
      </SectionCard>
      <Drawer open={!!detail} onClose={() => setDetail(null)}
        title={detail ? `Игрок ${detail.name ?? detail.user_id ?? ""}` : ""}>
        {detail && <PlayerDetail d={detail} />}
      </Drawer>
    </>
  );
}

function PlayerDetail({ d }: { d: Record<string, any> }) {
  const [tab, setTab] = useState("stats");
  const scalar = (o: Record<string, any> | undefined) =>
    Object.entries(o ?? {}).filter(([, v]) => typeof v !== "object" || v === null);
  const sections: Record<string, [string, any][]> = {
    stats: scalar(d.stats ?? d.profile ?? d),
    economy: scalar(d.economy ?? d.economy_profile ?? {}),
    moderation: scalar(d.moderation ?? d.vac ?? {}),
  };
  const tabs = Object.keys(sections).filter(k => sections[k].length);
  const active = tabs.includes(tab) ? tab : tabs[0] ?? "stats";
  return (
    <>
      <div className="cc-kv"><span className="cc-muted cc-small">Discord ID</span>
        <IdText value={String(d.user_id ?? "")} /></div>
      {tabs.length > 1 && (
        <Tabs active={active} onChange={setTab}
          tabs={tabs.map(k => ({ id: k, label: k }))} />
      )}
      {sections[active]?.length ? (
        <div className="cc-card-body" style={{ padding: 0 }}>
          {sections[active].map(([k, v]) => (
            <KV key={k} k={k} v={typeof v === "object" ? JSON.stringify(v) : String(v)} />
          ))}
        </div>
      ) : (
        <pre className="mono cc-pre">{JSON.stringify(d, null, 1)}</pre>
      )}
    </>
  );
}
