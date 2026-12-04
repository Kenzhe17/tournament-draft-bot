import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, econApi, type EconAlert, type EconCase, type EconEntry } from "../api";

const TABS = ["Overview", "Explorer", "Player", "Analytics", "Integrity", "Alerts", "Cases"] as const;
type Tab = typeof TABS[number];

const fmt = (n: unknown) => (typeof n === "number" ? n.toLocaleString("en-US") : String(n ?? "—"));
const sev = (s: string) => s === "critical" ? "🔴" : s === "warning" ? "🟡" : "⚪";

function KV({ k, v }: { k: string; v: React.ReactNode }) {
  return <div style={{ display: "flex", justifyContent: "space-between", padding: "3px 0", fontSize: 13 }}>
    <span className="muted">{k}</span><span>{v}</span></div>;
}

function Overview() {
  const [d, setD] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => { econApi.overview().then(setD).catch(e => setErr(String(e))); }, []);
  if (err) return <div className="card"><p className="muted">{err}</p></div>;
  if (!d) return <div className="card muted">Loading…</div>;
  const b = d.balances || {};
  const w = d.net_change?.["7d"] || {};
  const bucket = (name: string) => w[name]?.net ?? 0;
  return (
    <div className="card">
      <h3>Economy Overview</h3>
      <KV k="Circulating coins (wallet+bank)" v={<strong>{fmt(b.circulating)}</strong>} />
      <KV k="Wallet" v={`${fmt(b.wallet?.accounts)} accts · ${fmt(b.wallet?.total)} coins`} />
      <KV k="Bank" v={`${fmt(b.bank?.accounts)} accts · ${fmt(b.bank?.total)} coins`} />
      <hr />
      <div className="muted" style={{ fontSize: 12 }}>Net change — last 7 days (openings & internal moves excluded)</div>
      <KV k="Emission (mint+grant)" v={fmt(bucket("emission"))} />
      <KV k="Destruction (burn+decay+fee)" v={fmt(bucket("destruction"))} />
      <KV k="Wagers / payouts / refunds" v={`${fmt(bucket("wager"))} / ${fmt(bucket("payout"))} / ${fmt(bucket("refund"))}`} />
      <KV k="Adjust (ambiguous)" v={fmt(bucket("adjust"))} />
      <KV k="Internal (transfer/deposit/withdraw)" v={fmt(bucket("internal"))} />
      <hr />
      <KV k="Pending credit obligations" v={d.obligations?.unknown ? "unknown" : fmt(d.obligations?.pending_credit)} />
      <KV k="Escrow reserved" v={d.obligations?.unknown ? "unknown" : fmt(d.obligations?.escrow_reserved)} />
      <KV k="Baseline supply (openings)" v={d.baseline ? fmt(d.baseline.supply) : "no baseline"} />
      <KV k="Metrics scope" v={d.metrics_scope === "post_cutover" ? "post-cutover only" : "all journaled (no baseline)"} />
      <KV k="Baseline epoch" v={d.epoch?.baseline_epoch?.epoch_id || "none"} />
      <KV k="Baseline at" v={d.epoch?.baseline_epoch?.created_at || "—"} />
      <KV k="Latest ledger entry" v={d.epoch?.latest_entry_at || "—"} />
      <p className="muted" style={{ fontSize: 11 }}>Generated {d.generated_at}. Opening entries never count as emission; adjust/reset reported separately.</p>
    </div>
  );
}

function Explorer() {
  const [filters, setFilters] = useState({ user_id: "", op_type: "", tx_id: "", source: "", account: "", operation_id: "", entity_id: "", date_from: "", date_to: "", amount_min: "", amount_max: "" });
  const [items, setItems] = useState<EconEntry[]>([]);
  const [cursor, setCursor] = useState<number | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(async (cur?: number | null) => {
    setErr("");
    const params: Record<string, string | number | undefined> = { limit: 50 };
    for (const [k, v] of Object.entries(filters)) if (v) params[k] = v;
    if (cur) params.cursor = cur;
    try {
      const r = await econApi.explorer(params);
      setItems(prev => cur ? [...prev, ...r.items] : r.items);
      setCursor(r.next_cursor);
    } catch (e) { setErr(e instanceof ApiError ? String(e.detail) : String(e)); }
  }, [filters]);
  useEffect(() => { load(null); }, [load]);
  // Group legs by tx_id for display
  const groups = new Map<string, EconEntry[]>();
  for (const e of items) {
    const k = e.tx_id || `entry:${e.entry_id}`;
    groups.set(k, [...(groups.get(k) || []), e]);
  }
  const exportCsv = () => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(filters)) if (v) q.set(k, v);
    window.open(`/api/economy-center/explorer.csv?${q}`, "_blank");
  };
  return (
    <div className="card">
      <h3>Transaction Explorer</h3>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
        {(["user_id", "op_type", "tx_id", "source", "account", "operation_id", "entity_id", "date_from", "date_to", "amount_min", "amount_max"] as const).map(k => (
          <input key={k} placeholder={k} value={filters[k]}
            onChange={e => setFilters(f => ({ ...f, [k]: e.target.value }))}
            style={{ width: 105, padding: 6, background: "#1a1a2e", color: "#eee", border: "1px solid #333", borderRadius: 4 }} />
        ))}
        <button className="btn" onClick={() => load(null)}>Search</button>
        <button className="btn" onClick={exportCsv}>Export CSV</button>
      </div>
      {err && <p className="muted">{err}</p>}
      {[...groups.entries()].map(([tx, legs]) => (
        <div key={tx} style={{ border: "1px solid #2a2a3e", borderRadius: 6, padding: 8, marginBottom: 8 }}>
          <div className="muted" style={{ fontSize: 11 }}>{tx} · {legs.length} leg(s)</div>
          {legs.map(e => (
            <div key={e.entry_id} style={{ display: "flex", gap: 12, fontSize: 13, padding: "2px 0" }}>
              <span className="badge">{e.op_type}</span>
              <span>u{e.user_id}</span>
              <span className="muted">{e.account}</span>
              <strong style={{ color: e.amount >= 0 ? "#7ee787" : "#ff7b72" }}>{e.amount >= 0 ? "+" : ""}{fmt(e.amount)}</strong>
              <span className="muted">{e.balance_before}→{e.balance_after}</span>
              <span className="muted">{e.source}{e.actor_id ? ` · actor ${e.actor_id}` : ""}</span>
              <span className="muted">{e.created_at?.slice(0, 19)}</span>
            </div>
          ))}
        </div>
      ))}
      {!items.length && !err && <p className="muted">No entries.</p>}
      <p className="muted" style={{ fontSize: 11 }}>Legs grouped by tx_id across all loaded pages; a group may be incomplete until all pages load — filter by tx_id for a complete group.</p>
      {cursor && <button className="btn" onClick={() => load(cursor)}>Load more</button>}
    </div>
  );
}

function Player({ initialUid }: { initialUid?: string }) {
  const [uid, setUid] = useState(initialUid ?? "");
  const [d, setD] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState("");
  const lookup = async (id?: string) => {
    const uid2 = (id ?? uid).trim();
    if (!/^\d+$/.test(uid2)) { setErr("Enter numeric Discord user ID"); return; }
    setErr(""); setD(null);
    try { setD(await econApi.player(uid2)); }
    catch (e) { setErr(e instanceof ApiError ? String(e.detail) : String(e)); }
  };
  useEffect(() => {
    if (initialUid && /^\d+$/.test(initialUid)) lookup(initialUid);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialUid]);
  return (
    <div className="card">
      <h3>Player Finance</h3>
      <div style={{ display: "flex", gap: 8, marginBottom: 10 }}>
        <input placeholder="user_id" value={uid} onChange={e => setUid(e.target.value)}
          style={{ width: 160, padding: 6, background: "#1a1a2e", color: "#eee", border: "1px solid #333", borderRadius: 4 }} />
        <button className="btn" onClick={() => lookup()}>Lookup</button>
      </div>
      {err && <p className="muted">{err}</p>}
      {d && (
        <>
          {!d.player_found && <p className="muted">Player not found (no balance rows or journal entries).</p>}
          <KV k="Wallet / Bank" v={`${fmt(d.balances?.wallet)} / ${fmt(d.balances?.bank)}`} />
          <KV k="Opening balances" v={Object.entries(d.opening || {}).map(([k, v]) => `${k}=${v}`).join(", ") || "none"} />
          <KV k="Post-cutover net" v={fmt(d.post_cutover_net)} />
          <KV k="Reconciliation" v={d.reconciliation_status}
            />
          <KV k="Pre-cutover history" v={d.pre_cutover_history || "unavailable"} />
          <KV k="Post-cutover history complete" v={d.post_cutover_history_complete ? "yes" : "no"} />
          {d.reconciliation && (
            <div className="muted" style={{ fontSize: 12 }}>
              wallet: {d.reconciliation.wallet?.status}{d.reconciliation.wallet?.reason ? ` — ${d.reconciliation.wallet.reason}` : ""}
              {" · "}bank: {d.reconciliation.bank?.status}{d.reconciliation.bank?.reason ? ` — ${d.reconciliation.bank.reason}` : ""}
            </div>
          )}
          <h4>Categories</h4>
          {Object.entries(d.categories || {}).map(([k, v]: [string, any]) => (
            <KV key={k} k={k} v={`+${fmt(v.income)} / -${fmt(v.expense)} (${v.entries})`} />
          ))}
          <h4>Recent</h4>
          {(d.recent || []).slice(0, 15).map((e: EconEntry) => (
            <div key={e.entry_id} style={{ fontSize: 12, display: "flex", gap: 10 }}>
              <span className="badge">{e.op_type}</span>
              <span>{e.account}</span>
              <strong style={{ color: e.amount >= 0 ? "#7ee787" : "#ff7b72" }}>{e.amount >= 0 ? "+" : ""}{fmt(e.amount)}</strong>
              <span className="muted">{e.source} · {e.created_at?.slice(0, 19)}</span>
            </div>
          ))}
        </>
      )}
    </div>
  );
}

function Analytics() {
  const [d, setD] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => { econApi.analytics(90).then(setD).catch(e => setErr(String(e))); }, []);
  if (err) return <div className="card"><p className="muted">{err}</p></div>;
  if (!d) return <div className="card muted">Loading…</div>;
  const series = d.supply_series || [];
  const maxAbs = Math.max(1, ...series.map((s: any) => Math.abs(s.net_supply_change)));
  return (
    <div className="card">
      <h3>Economy Analytics (90d)</h3>
      <KV k="Circulating" v={fmt(d.balances?.circulating)} />
      <KV k="Concentration" v={Object.entries(d.concentration || {}).map(([k, v]) => `${k}: ${Math.round(Number(v) * 100)}%`).join(" · ")} />
      <h4>Net supply change / day</h4>
      {series.slice(-30).map((s: any) => (
        <div key={s.date} style={{ display: "flex", gap: 8, fontSize: 12, alignItems: "center" }}>
          <span className="muted" style={{ width: 80 }}>{s.date}</span>
          <div style={{ height: 8, width: `${Math.abs(s.net_supply_change) / maxAbs * 200}px`,
            background: s.net_supply_change >= 0 ? "#7ee787" : "#ff7b72", borderRadius: 2 }} />
          <span>{fmt(s.net_supply_change)}</span>
          <span className="muted">cum {fmt(s.cumulative_supply)}</span>
        </div>
      ))}
      <p className="muted" style={{ fontSize: 11 }}>{d.disclaimer}</p>
      <h4>Integrity counts</h4>
      <pre style={{ fontSize: 11 }}>{JSON.stringify(d.integrity_counts, null, 1)}</pre>
    </div>
  );
}

function Integrity() {
  const [d, setD] = useState<Record<string, any> | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => econApi.integrity().then(setD).catch(e => setErr(String(e))), []);
  useEffect(() => { load(); }, [load]);
  const run = async () => { await econApi.monitorRun(); load(); };
  if (err) return <div className="card"><p className="muted">{err}</p></div>;
  if (!d) return <div className="card muted">Loading…</div>;
  const c = d.counts || {};
  const buckets = ["discrepancies", "coverage_gaps", "sequence_breaks", "ledger_only"];
  return (
    <div className="card">
      <h3>Ledger Integrity</h3>
      <button className="btn" onClick={run} style={{ marginBottom: 10 }}>Run read-only check</button>
      <table style={{ fontSize: 13, width: "100%" }}>
        <thead><tr><th></th>{buckets.map(b => <th key={b}>{b}</th>)}</tr></thead>
        <tbody>
          {Object.entries(c).map(([acct, rep]: [string, any]) => (
            <tr key={acct}><td>{acct}</td>
              {buckets.map(b => <td key={b} style={{ color: rep[b] ? "#ff7b72" : "#7ee787" }}>{rep[b]}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
      <h4>Deferred accounts (derived, read-only)</h4>
      {(d.deferred_accounts || []).slice(0, 20).map((x: any, i: number) => (
        <div key={i} style={{ fontSize: 12 }}>
          {x.account} u{x.user_id} — {x.reason} <span className="muted">({x.evidence})</span>
        </div>
      ))}
      {!d.deferred_accounts?.length && <p className="muted">None.</p>}
      <p className="muted" style={{ fontSize: 11 }}>{d.deferred_note}</p>
      <h4>Epochs</h4>
      {(d.epochs || []).slice(0, 10).map((e: any) => (
        <div key={e.epoch_id} style={{ fontSize: 12 }}>
          {e.epoch_id} {e.is_baseline ? "· baseline" : ""} · g{e.guild_id ?? "global"} · {e.created_at?.slice(0, 19)}
        </div>
      ))}
      <h4>Monitor</h4>
      {d.monitor_stale && <p className="muted" style={{ color: "#d29922" }}>⚠ Last check is stale (older than 2× interval) or missing.</p>}
      {d.last_success && <div className="muted" style={{ fontSize: 12 }}>Last ok run: {d.last_success.ran_at?.slice(0, 19)}</div>}
      <h4>Last runs</h4>
      {(d.last_runs || []).map((r: any) => (
        <div key={r.id} style={{ fontSize: 12 }}>{r.kind} · {r.status} · {r.ran_at?.slice(0, 19)}</div>
      ))}
    </div>
  );
}

function Alerts() {
  const [items, setItems] = useState<EconAlert[]>([]);
  const [err, setErr] = useState("");
  const load = useCallback(() => econApi.alerts().then(r => setItems(r.items)).catch(e => setErr(String(e))), []);
  useEffect(() => { load(); }, [load]);
  const setStatus = async (fp: string, s: string) => { await econApi.alertStatus(fp, s); load(); };
  if (err) return <div className="card"><p className="muted">{err}</p></div>;
  return (
    <div className="card">
      <h3>Anti-Abuse Alerts <span className="muted" style={{ fontSize: 12 }}>— anomalies, not confirmed abuse</span></h3>
      {!items.length && <p className="muted">No alerts.</p>}
      {items.map(a => (
        <div key={a.fingerprint} style={{ border: "1px solid #2a2a3e", borderRadius: 6, padding: 8, marginBottom: 8 }}>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <span>{sev(a.severity)}</span>
            <strong>{a.rule_id}</strong>
            <span className="badge muted">{a.subject_type}:{a.subject_id}</span>
            <span className="muted">×{a.occurrences} · {a.status}</span>
            <span style={{ marginLeft: "auto" }}>
              {a.status === "open" && <button className="btn" onClick={() => setStatus(a.fingerprint, "acknowledged")}>Ack</button>}
              <button className="btn" onClick={() => setStatus(a.fingerprint, "dismissed")}>Dismiss</button>
            </span>
          </div>
          <div className="muted" style={{ fontSize: 12 }}>{a.explanation}</div>
          <div className="muted" style={{ fontSize: 11 }}>
            window {a.observation_start?.slice(0, 16)} → {a.observation_end?.slice(0, 16)} · {JSON.stringify(a.evidence)}
          </div>
        </div>
      ))}
    </div>
  );
}

function Cases({ initialId }: { initialId?: number }) {
  const [items, setItems] = useState<EconCase[]>([]);
  const [sel, setSel] = useState<number | null>(initialId ?? null);
  const [detail, setDetail] = useState<{ case: EconCase; events: any[] } | null>(null);
  const [title, setTitle] = useState("");
  const [err, setErr] = useState("");
  const load = useCallback(() => econApi.cases().then(r => setItems(r.items)).catch(e => setErr(String(e))), []);
  useEffect(() => { load(); }, [load]);
  const openedRef = useRef(false);
  useEffect(() => {
    if (initialId && !openedRef.current) { openedRef.current = true; open(initialId); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const open = async (id: number) => {
    setSel(id);
    setDetail(await econApi.caseDetail(id));
  };
  const create = async () => {
    if (!title.trim()) return;
    await econApi.caseCreate(title, "warning"); setTitle(""); load();
  };
  const setStatus = async (id: number, s: string) => {
    const res = s === "resolved" || s === "dismissed" ? prompt("Resolution note:") || "" : "";
    await econApi.caseStatus(id, s, res); open(id); load();
  };
  const addNote = async (id: number) => {
    const note = prompt("Note / evidence:");
    if (!note) return;
    const refs = prompt("Ledger refs (entry_ids comma-sep, optional):") || "";
    await econApi.caseNote(id, {
      note, evidence_class: "external",
      entry_ids: refs.split(",").map(x => parseInt(x.trim(), 10)).filter(Boolean),
    });
    open(id);
  };
  return (
    <div className="card">
      <h3>Investigation Cases</h3>
      <div style={{ display: "flex", gap: 8, marginBottom: 10 }}>
        <input placeholder="New case title" value={title} onChange={e => setTitle(e.target.value)}
          style={{ flex: 1, padding: 6, background: "#1a1a2e", color: "#eee", border: "1px solid #333", borderRadius: 4 }} />
        <button className="btn" onClick={create}>Create</button>
      </div>
      {err && <p className="muted">{err}</p>}
      <div style={{ display: "flex", gap: 16 }}>
        <div style={{ flex: 1 }}>
          {items.map(c => (
            <div key={c.id} onClick={() => open(c.id)}
              style={{ padding: 8, border: "1px solid #2a2a3e", borderRadius: 6, marginBottom: 6, cursor: "pointer",
                background: sel === c.id ? "#23233a" : "transparent" }}>
              <strong>#{c.id} {c.title}</strong>
              <span className="badge muted" style={{ marginLeft: 8 }}>{c.status}</span>
              <div className="muted" style={{ fontSize: 11 }}>{c.severity} · updated {c.updated_at?.slice(0, 16)}</div>
            </div>
          ))}
          {!items.length && <p className="muted">No cases.</p>}
        </div>
        {detail && (
          <div style={{ flex: 1 }}>
            <h4>#{detail.case.id} {detail.case.title} <span className="badge">{detail.case.status}</span></h4>
            <div style={{ display: "flex", gap: 6, marginBottom: 8 }}>
              {["reviewing", "resolved", "dismissed"].map(s => (
                <button key={s} className="btn" onClick={() => setStatus(detail.case.id, s)}>{s}</button>
              ))}
              <button className="btn" onClick={() => addNote(detail.case.id)}>Add note/evidence</button>
              <button className="btn" onClick={() => window.open(`/api/economy-center/cases/${detail.case.id}/export`, "_blank")}>Export</button>
            </div>
            {detail.events.map(e => {
              const p = typeof e.payload === "string" ? JSON.parse(e.payload) : e.payload;
              return (
                <div key={e.id} style={{ fontSize: 12, borderLeft: "2px solid #3a3a5e", paddingLeft: 8, marginBottom: 6 }}>
                  <span className="badge muted">{e.event_type}</span> {e.created_at?.slice(0, 16)}
                  {p?.note && <div>{p.note} <span className="muted">({p.evidence_class})</span></div>}
                  {p?.entry_ids?.length ? <div className="muted">entries: {p.entry_ids.join(",")}</div> : null}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

const ROUTE_TAB: Record<string, Tab> = {
  overview: "Overview", explorer: "Explorer", player: "Player",
  analytics: "Analytics", integrity: "Integrity", alerts: "Alerts",
  cases: "Cases",
};

export default function EconomyCenter({ route = [] }: { route?: string[] }) {
  const [tab, setTab] = useState<Tab>(
    ROUTE_TAB[(route[0] ?? "").toLowerCase()] ?? "Overview");
  const [playerUid, setPlayerUid] = useState<string | undefined>(undefined);
  const [caseId, setCaseId] = useState<number | undefined>(undefined);
  useEffect(() => {
    const key = (route[0] ?? "").toLowerCase();
    if (ROUTE_TAB[key]) setTab(ROUTE_TAB[key]);
    if (key === "player" && route[1]) setPlayerUid(route[1]);
    if (key === "cases" && route[1]) setCaseId(parseInt(route[1], 10) || undefined);
  }, [route.join("/")]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div>
      <div className="cc-tabs">
        {TABS.map(t => (
          <button key={t}
            className={`cc-tab ${tab === t ? "cc-tab-active" : ""}`}
            onClick={() => setTab(t)}>{t}</button>
        ))}
      </div>
      {tab === "Overview" && <Overview />}
      {tab === "Explorer" && <Explorer />}
      {tab === "Player" && <Player key={playerUid ?? "_"} initialUid={playerUid} />}
      {tab === "Analytics" && <Analytics />}
      {tab === "Integrity" && <Integrity />}
      {tab === "Alerts" && <Alerts />}
      {tab === "Cases" && <Cases key={caseId ?? "_"} initialId={caseId} />}
    </div>
  );
}
