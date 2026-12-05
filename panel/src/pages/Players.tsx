import { useEffect, useRef, useState } from "react";
import { api, type PlayerDetail as PDetail, type PlayerRow } from "../api";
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
  const [detail, setDetail] = useState<PDetail | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const seq = useRef(0);

  const search = async (query: string) => {
    const my = ++seq.current;
    setErr(""); setLoading(true);
    try {
      const r = query.trim()
        ? await api.playersSearch(query.trim())
        : await api.playersLeaderboard();
      if (my === seq.current) setItems(r.items);
    } catch (e) {
      if (my === seq.current) { setErr(String(e)); setItems([]); }
    }
    finally { if (my === seq.current) setLoading(false); }
  };

  const open = async (uid: string | number) => {
    setErr("");
    try { setDetail(await api.playerDetail(String(uid))); }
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
        title={detail?.player?.name ? `Игрок ${detail.player.name}` : "Игрок"}>
        {detail && <PlayerDetail d={detail} />}
      </Drawer>
    </>
  );
}

const PLAYER_FIELDS: [string, string][] = [
  ["elo", "ELO"], ["wins", "Победы"], ["finals", "Финалы"],
  ["games", "Игры"], ["current_streak", "Серия (тек.)"],
  ["best_win_streak", "Лучшая серия"], ["total_kills", "Убийства"],
  ["total_deaths", "Смерти"], ["level", "Уровень"], ["xp", "XP"],
  ["xp_to_next_level", "XP до уровня"], ["total_earnings", "Заработано"],
  ["reputation", "Репутация"], ["tournament_participations", "Турниров"],
  ["total_elo_change", "Δ ELO всего"], ["last_elo_change", "Δ ELO посл."],
];

function PlayerDetail({ d }: { d: PDetail }) {
  const [tab, setTab] = useState("stats");
  const p = d.player ?? {};
  const hist = d.elo_history ?? [];
  const shown = PLAYER_FIELDS.filter(([k]) => p[k] !== undefined && p[k] !== null);
  return (
    <>
      <div className="cc-kv"><span className="cc-muted cc-small">Discord ID</span>
        <IdText value={String(p.user_id ?? "")} /></div>
      {p.spouse_id != null && (
        <div className="cc-kv"><span className="cc-muted cc-small">Пара</span>
          <IdText value={String(p.spouse_id)} /></div>
      )}
      <Tabs active={tab} onChange={setTab} tabs={[
        { id: "stats", label: "Статистика" },
        { id: "elo", label: `ELO-история (${hist.length})` },
        { id: "bio", label: "Профиль" },
      ]} />
      {tab === "stats" && (
        <div>
          {shown.map(([k, label]) => (
            <KV key={k} k={label} v={num(p[k])} />
          ))}
          {!shown.length && <EmptyState title="Нет статистики" />}
        </div>
      )}
      {tab === "elo" && (
        <DataTable rows={hist} keyOf={h => h.match_id}
          empty={<EmptyState title="Нет записей ELO" />}
          columns={[
            { key: "played_at", label: "Дата",
              render: h => <span className="cc-muted">{String(h.played_at).slice(0, 16).replace("T", " ")}</span> },
            { key: "match_id", label: "Матч",
              render: h => <span className="mono cc-small">{h.match_id}</span> },
            { key: "result", label: "Результат" },
            { key: "elo_change", label: "Δ ELO", align: "right",
              render: h => <span className="mono"
                style={{ color: (h.elo_change ?? 0) >= 0 ? "var(--ok)" : "var(--err)" }}>
                {h.elo_change != null ? (h.elo_change > 0 ? "+" : "") + h.elo_change : "—"}</span> },
            { key: "opponent_elo", label: "ELO соперника", align: "right",
              render: h => num(h.opponent_elo) },
          ]} />
      )}
      {tab === "bio" && (
        <div>
          {(["description", "birthday"] as const).map(k =>
            p[k] != null && <KV key={k} k={k} v={String(p[k])} />)}
          {!p.description && !p.birthday && <EmptyState title="Нет данных профиля" />}
        </div>
      )}
    </>
  );
}
