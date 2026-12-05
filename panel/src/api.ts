// API-клиент Control Center. Все запросы same-origin (Vite proxy /
// Railway same-domain), сессионная кука httpOnly, CSRF-заголовок
// на все мутирующие запросы.

const CSRF = { "X-CC-Request": "1" };

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown) {
    super(typeof detail === "string" ? detail : JSON.stringify(detail));
    this.status = status;
    this.detail = detail;
  }
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...CSRF, ...(init?.headers || {}) },
    ...init,
  });
  if (r.status === 401) {
    window.location.href = "/auth/login";
    throw new ApiError(401, "unauthorized");
  }
  if (!r.ok) {
    let detail: unknown = r.statusText;
    try { detail = (await r.json()).detail ?? detail; } catch { /* noop */ }
    throw new ApiError(r.status, detail);
  }
  return r.json() as Promise<T>;
}

const get = <T>(p: string) => req<T>(p);
const post = <T>(p: string, body?: unknown) =>
  req<T>(p, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
const put = <T>(p: string, body: unknown) =>
  req<T>(p, { method: "PUT", body: JSON.stringify(body) });
const del = <T>(p: string) => req<T>(p, { method: "DELETE" });

// ---------- types ----------
export interface Me {
  id: string; username: string; avatar: string | null;
  guild_id: string | null; role: string; permissions: string[];
}
export interface Health {
  service: string; status: string; database: string;
  config?: string;
}
export interface ServiceStatus {
  service: string; version_info?: Record<string, unknown>;
  extra?: Record<string, unknown>; last_seen?: string | null;
  stale: boolean;
}
export interface Dashboard {
  database: string;
  services: ServiceStatus[];
  bot: { online: boolean; last_seen?: string | null;
         version_info?: Record<string, unknown> };
  counts: Record<string, number>;
}
export interface SettingDef {
  key: string; type: string; module: string; description: string;
  scope: string; default: unknown; min: number | null; max: number | null;
  permission: string; runtime_editable: boolean;
  consumers_pending: boolean; applies_to?: string;
}
export interface SettingValue {
  key: string; module: string; value: unknown; version: number;
  is_default: boolean; updated_at: string | null; updated_by: number | null;
}
export interface SettingDetail extends SettingDef {
  value: unknown; version: number; is_default: boolean;
  updated_at: string | null; updated_by: number | null;
}
export interface AuditRow {
  id: number; guild_id: string; actor_id: string; action: string;
  object_type: string | null; object_id: string | null;
  old_value: unknown; new_value: unknown; result: string;
  created_at: string;
}
export interface ShopItem {
  id: string; name: string; description: string; price: number;
  category: string; rarity: string; is_sellable: boolean;
  is_active: boolean; cosmetic_type: string; value: string;
  item_type: string; role_id: number | null; required_level: number;
}
export interface Minigame {
  id: string; command_name?: string; name: string; description: string;
  category: string; difficulty: string; min_bet: number; max_bet: number;
  multiplier: number; is_pvp: boolean; is_pve: boolean; is_active: boolean;
}
export interface PlayerDetail {
  player: Record<string, unknown> & { user_id?: string; name?: string };
  elo_history: {
    match_id: string; played_at: string; elo_change: number | null;
    result: string | null; opponent_elo: number | null;
  }[];
}
export interface PlayerRow {
  user_id: string; name: string; elo: number | null; wins: number | null;
  finals: number | null; games: number | null; level: number | null;
  xp: number | null; total_earnings: number | null; reputation: number | null;
}

// ---------- endpoints ----------
export const api = {
  health: () => get<Health>("/api/health"),
  me: () => get<Me>("/api/me"),
  dashboard: () => get<Dashboard>("/api/dashboard"),

  listSettings: (module?: string) =>
    get<{ modules: string[]; settings: SettingDef[] }>(
      "/api/settings" + (module ? `?module=${module}` : "")),
  listValues: () =>
    get<{ guild_id: number; values: SettingValue[] }>("/api/settings/values"),
  getSetting: (key: string) => get<SettingDetail>(`/api/settings/${encodeURIComponent(key)}`),
  setSetting: (key: string, value: unknown, expected_version?: number, guild_id?: number) =>
    put<{ key: string; value: unknown; version: number }>(
      `/api/settings/${encodeURIComponent(key)}`,
      { value, expected_version, guild_id }),
  settingHistory: (key: string) =>
    get<{ history: Record<string, unknown>[] }>(
      `/api/settings/${encodeURIComponent(key)}/history?limit=50`),
  rollbackSetting: (key: string, target_version: number) =>
    post<{ key: string; version: number }>(
      `/api/settings/${encodeURIComponent(key)}/rollback`,
      { target_version }),

  audit: (params = "") =>
    get<{ items: AuditRow[] }>(`/api/audit?limit=200${params}`),

  shopItems: (all = false) =>
    get<{ items: ShopItem[]; total: number }>(`/api/shop/items?include_inactive=${all}`),
  shopCreate: (item: Partial<ShopItem>) => post("/api/shop/items", item),
  shopUpdate: (id: string, item: Partial<ShopItem>) =>
    put(`/api/shop/items/${encodeURIComponent(id)}`, item),
  shopHide: (id: string) => post(`/api/shop/items/${encodeURIComponent(id)}/hide`),
  shopShow: (id: string) => post(`/api/shop/items/${encodeURIComponent(id)}/show`),
  shopDelete: (id: string) => del(`/api/shop/items/${encodeURIComponent(id)}`),

  games: (all = false) =>
    get<{ games: Minigame[] }>(`/api/games/minigames?include_inactive=${all}`),
  gameUpdate: (id: string, patch: Partial<Minigame>) =>
    put(`/api/games/minigames/${encodeURIComponent(id)}`, patch),

  playersSearch: (q: string) =>
    get<{ items: PlayerRow[]; count: number }>(
      `/api/players/search?q=${encodeURIComponent(q)}`),
  playersLeaderboard: () =>
    get<{ items: PlayerRow[]; count: number }>("/api/players/leaderboard?limit=50"),
  playerDetail: (id: string | number) => get<PlayerDetail>(`/api/players/${id}`),

  actions: (action: string, parameters: Record<string, unknown> = {}, idempotency_key?: string) =>
    post<{ deduplicated: boolean; action: Record<string, unknown> }>("/api/actions", {
      action, parameters,
      idempotency_key: idempotency_key ?? `${action}:${Date.now()}:${Math.random().toString(36).slice(2)}`,
    }),
  actionStatus: (id: string) => get<Record<string, unknown>>(`/api/actions/${id}`),
};

// ---------- event content (owner only) ----------
export interface ContentGameStat {
  game: string; content_version: string; source: string;
  imported_at: string; total: number; enabled: number;
  by_difficulty: Record<string, { total: number; enabled: number }>;
  bundled_entries: number; bundled_version: string;
}
export interface ContentEntry {
  id: string; enabled: boolean; difficulty: string;
  category: string; word?: string; answer?: string;
  clue?: string; accepted?: string[]; question?: string;
  explanation?: string; source_refs?: string[];
}
export const eventContentApi = {
  games: () => get<{ games: ContentGameStat[] }>("/api/event-content/games"),
  entries: (game: string, params: Record<string, string | number | boolean | undefined>) => {
    const q = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== "") q.set(k, String(v));
    });
    return get<{ items: ContentEntry[]; total: number }>(
      `/api/event-content/${game}/entries?${q}`);
  },
  categories: (game: string) =>
    get<{ categories: string[] }>(`/api/event-content/${game}/categories`),
  entry: (game: string, id: string) =>
    get<ContentEntry>(`/api/event-content/${game}/entries/${encodeURIComponent(id)}`),
  upsert: (game: string, body: Record<string, unknown>) =>
    post<{ id: string; status: string }>(`/api/event-content/${game}/entries`, body),
  patch: (game: string, id: string, patch: Record<string, unknown>) =>
    req<{ id: string; status: string }>(
      `/api/event-content/${game}/entries/${encodeURIComponent(id)}`,
      { method: "PATCH", body: JSON.stringify(patch) }),
  toggle: (game: string, id: string) =>
    post<{ id: string; enabled: boolean }>(
      `/api/event-content/${game}/entries/${encodeURIComponent(id)}/toggle`),
  remove: (game: string, id: string) =>
    del<{ id: string; status: string }>(
      `/api/event-content/${game}/entries/${encodeURIComponent(id)}`),
  export: (game: string) =>
    get<Record<string, unknown>>(`/api/event-content/${game}/export`),
  importJson: (game: string, body: Record<string, unknown>) =>
    post<Record<string, unknown>>(`/api/event-content/${game}/import`, body),
  state: (game: string) =>
    get<{ state: Record<string, unknown>; recent_draws: Record<string, unknown>[] }>(
      `/api/event-content/${game}/state`),
};

export const loginUrl = "/auth/login";
export const logoutUrl = "/auth/logout";

// ---------- admin modules ----------
export interface BotSnapshot {
  available: boolean;
  reason?: string;
  last_seen?: string;
  tournaments?: Record<string, TournamentSnap[]>;
  matchmaking?: Record<string, MMQueueSnap[]>;
  vac_active_count?: Record<string, number>;
  guilds?: Record<string, GuildResources>;
}
export interface TournamentSnap {
  id: string; channel_id: string; size: string; phase: string;
  registration: string; formation_mode: string; organizer_id: string;
  is_test: boolean; created_at: string;
  players: Record<string, number>;
}
export interface MMQueueSnap {
  channel_id: string; format: string; state: string; players: number;
  player_names: string[]; required: number | null; timer_started: boolean;
  tournament_channel_id: string; match_num: number;
}
export interface GuildResources {
  name: string;
  channels: { id: string; name: string; type: string }[];
  roles: { id: string; name: string }[];
}
export interface VacRow {
  user_id: string; guild_id: string; reason?: string;
  expires_at?: string; issued_at?: string; level?: number;
  revoked_at?: string; revoked_by?: string; duration?: string;
  [k: string]: unknown;
}
export interface EconomyPlayer {
  user_id: string; guild_id: string; balance: number | null;
  recent_grants: { match_id: string; amount: number; granted_at: string }[];
}
export interface GrantRow {
  match_id: string; user_id: string; amount: number; granted_at: string;
}
export interface TemplateRow {
  guild_id: string; key: string; payload: Record<string, unknown>;
  version: number; updated_by: string; updated_at: string;
}

export const adminApi = {
  snapshot: () => get<BotSnapshot>("/api/admin/snapshot"),
  economyPlayer: (uid: string | number) => get<EconomyPlayer>(`/api/admin/economy/player/${uid}`),
  economyGrants: () => get<{ items: GrantRow[] }>("/api/admin/economy/grants?limit=100"),
  vacActive: () => get<{ items: VacRow[] }>("/api/admin/moderation/vac/active"),
  vacHistory: (uid?: string | number) =>
    get<{ items: VacRow[] }>(`/api/admin/moderation/vac/history${uid ? `?user_id=${uid}` : ""}`),
  templates: () => get<{ items: TemplateRow[] }>("/api/admin/templates"),
  template: (key: string) => get<TemplateRow>(`/api/admin/templates/${encodeURIComponent(key)}`),
  putTemplate: (key: string, payload: Record<string, unknown>) =>
    put<{ key: string; version: number }>(`/api/admin/templates/${encodeURIComponent(key)}`, { payload }),
};

export const adminApi2 = {
  modCases: (target?: number) =>
    get<{ items: Record<string, unknown>[] }>(
      `/api/admin/moderation/cases${target ? `?target_id=${target}` : ""}`),
  modReports: () =>
    get<{ items: Record<string, unknown>[] }>("/api/admin/moderation/reports"),
};

// ---------- economy control center (owner only) ----------
const econGet = <T>(p: string) => get<T>(`/api/economy-center${p}`);
const econPost = <T>(p: string, body?: unknown) =>
  req<T>(`/api/economy-center${p}`, {
    method: "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
const econPut = <T>(p: string, body: unknown) =>
  req<T>(`/api/economy-center${p}`, { method: "PUT", body: JSON.stringify(body) });

export interface EconEntry {
  entry_id: number; operation_id: string; tx_id: string | null;
  // Discord snowflakes — strings end-to-end, never parseInt/Number.
  user_id: string; account: string; amount: number;
  balance_before: number; balance_after: number; op_type: string;
  source: string; entity_id: string | null; actor_id: string | null;
  reason: string; created_at: string;
  display_name?: string | null;
}
export interface EconAlert {
  fingerprint: string; rule_id: string; kind: string;
  subject_type: string; subject_id: string; severity: string;
  explanation: string; evidence: Record<string, unknown>;
  observation_start: string; observation_end: string;
  first_seen: string; last_seen: string; occurrences: number;
  status: string;
}
export interface EconCase {
  id: number; guild_id: string; title: string; status: string;
  severity: string; created_by: string; created_at: string;
  updated_at: string; resolved_by: string | null;
  resolved_at: string | null; resolution: string;
}
export interface EconCaseEvent {
  id: number; case_id: number; event_type: string;
  actor_id: string | null; payload: Record<string, unknown> | null;
  created_at: string;
}

export const econApi = {
  overview: () => econGet<Record<string, any>>("/overview"),
  explorer: (params: Record<string, string | number | undefined>) => {
    const q = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== "") q.set(k, String(v));
    });
    return econGet<{ items: EconEntry[]; next_cursor: number | null }>(
      `/explorer?${q}`);
  },
  player: (uid: string) =>
    econGet<Record<string, any>>(`/player/${uid}`),
  analytics: (days = 90) =>
    econGet<Record<string, any>>(`/analytics?days=${days}`),
  integrity: () => econGet<Record<string, any>>("/integrity"),
  monitorRuns: () =>
    econGet<{ items: Record<string, any>[] }>("/monitor/runs"),
  monitorRun: () => econPost<Record<string, any>>("/monitor/run"),
  alerts: (status?: string) =>
    econGet<{ items: EconAlert[] }>(`/alerts${status ? `?status=${status}` : ""}`),
  alertStatus: (fp: string, status: string) =>
    econPost<EconAlert>(`/alerts/${encodeURIComponent(fp)}/status`, { status }),
  rules: () => econGet<{ defaults: Record<string, any>; overrides: Record<string, any> }>("/rules"),
  cases: (status?: string) =>
    econGet<{ items: EconCase[] }>(`/cases${status ? `?status=${status}` : ""}`),
  caseDetail: (id: number) =>
    econGet<{ case: EconCase; events: EconCaseEvent[] }>(`/cases/${id}`),
  caseCreate: (title: string, severity: string) =>
    econPost<EconCase>("/cases", { title, severity }),
  caseStatus: (id: number, status: string, resolution = "") =>
    econPost<EconCase>(`/cases/${id}/status`, { status, resolution }),
  caseNote: (id: number, body: Record<string, unknown>) =>
    econPost<EconCaseEvent>(`/cases/${id}/notes`, body),
  caseExport: (id: number) => econGet<Record<string, any>>(`/cases/${id}/export`),
};
