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
  consumers_pending: boolean; applies_to?: string; panel_state?: string;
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
  item_type: string; role_id: string | number | null; required_level: number;
  retired?: boolean; rep_price?: number | null;
}
export interface Minigame {
  id: string; command_name?: string; name: string; description: string;
  category: string; difficulty: string; min_bet: number; max_bet: number;
  multiplier: number; is_pvp: boolean; is_pve: boolean; is_active: boolean;
  rules_version?: string; g3_min_bet?: number; g3_max_bet?: number;
  gross_percent?: number; rtp?: number; retired?: boolean;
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
  serverStatistics: () => get<import("./components/ServerStatistics").ServerStatisticsReport>("/api/server-statistics"),
  dashboard: () => get<Dashboard>("/api/dashboard"),
  diagnostics: () => get<import("./diagnosticsTypes").DiagnosticsReport>("/api/diagnostics"),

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
    get<{ items: ShopItem[]; total: number; can_manage: boolean }>(`/api/shop/items?include_inactive=${all}`),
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

// ---------- quiz library (read-only, organizer+) ----------
export interface QLRevisionBrief {
  id: number; revision: number; source_format: string;
  parser_version: string; ir_schema_version: string;
  source_digest: string; compat_status: string;
  compat_levels: Record<string, { status: string; codes: string[] }>;
  compat_reason_codes: Record<string, number>;
  created_by: number | null; created_at: string;
  pinned_sessions: number; pinned_active_sessions: number;
}
export interface QLPrepareJob {
  id: number; status: string; attempts: number; max_attempts: number;
  revision_id: number | null; last_error: string;
  result: Record<string, unknown>;
  created_at: string; updated_at: string;
  started_at: string; finished_at: string;
}
export interface QLAdmissionSummary {
  status: string | null; questions_total: number | null;
  counts: Record<string, number>; reason_counts: Record<string, number>;
  revision_id?: number;
}
export interface QLPack {
  id: number; name: string; version: number | null;
  language: string; status: string; approved_at: string;
  difficulty: number | null; publisher: string; tags: string[];
  active_questions: number; total_questions: number;
  media_available: boolean; created_at: string;
  revisions: QLRevisionBrief[]; latest_revision_id: number | null;
  prepare_job: QLPrepareJob | null; admission: QLAdmissionSummary | null;
}
export interface QLQuestionItem {
  question_key?: string; id?: number; ordinal: number;
  round_name: string; theme_name: string; question_type: string;
  text_preview: string; cost: number | null;
  status: string; exclude_reason: string | null;
  enabled?: boolean; shown_count?: number;
  answer_count?: number; wrong_count?: number;
  has_media: boolean; media_kinds: string[];
  answer_kind?: string | null;
  smart?: QLSmartSummary | null;
  admission?: { status: string; playable: boolean;
    primary_reason: string; primary_stage?: string;
    answer_kind?: string; media_kinds?: string[]; ux_class?: string;
    technical_reason?: string; runtime_reason?: string };
}
export interface QLSmartSummary {
  coverage_status: string; answer_class: string; answer_kind: string;
  accepted_count: number; rejected_count: number;
  regex_count: number; regex_budget: number;
  compiler_fingerprint: string;
}
export interface QLSmartAlias {
  text: string | null; layer: string | null; source: string | null;
  rule: string | null; approved_by: string | null;
  generated: boolean; answer_class: string | null; display: boolean;
}
export interface QLSmartPreview {
  schema: string; shadow_only: boolean;
  question_key: string; revision_id: number;
  canonical: string; answer_kind: string; answer_class: string;
  negation_sensitive: boolean; matching_mode: string;
  compiler_fingerprint: string; spec_version: string;
  original_aliases: QLSmartAlias[]; generated_aliases: QLSmartAlias[];
  rejected_candidates: { candidate: string | null; reason: string | null;
    layer: string | null }[];
  display_aliases: string[];
  coverage: { status: string; accepted_alias_count: number;
    covered_alias_count: number; regex_count: number;
    regex_budget: number; pattern_lengths: number[];
    uncovered: string[]; overflow_candidates: string[];
    patterns: string[] };
  extra: Record<string, unknown>;
}
export interface QLAcceptanceTest {
  engine: string; question_key: string; revision_id: number;
  shadow_only: boolean; experimental: boolean;
  smart: { accepted: boolean; matched_alias: string | null;
    matched_layer: string | null; normalized_key: string;
    normalized_surface: string; matching_mode: string;
    compiler_fingerprint: string; error?: string };
  legacy: { matched: boolean; matched_answer: string | null;
    playable_kind?: boolean; error?: string } | null;
}
export interface QLCompareResult {
  pack_id: number;
  from: QLRevisionBrief; to: QLRevisionBrief;
  summary: { from_total: number; to_total: number;
    only_in_from: number; only_in_to: number;
    changed: number; unchanged: number };
  only_in_from: { question_key: string; text_preview: string }[];
  only_in_to: { question_key: string; text_preview: string }[];
  changed: { question_key: string; ordinal: number;
    text_preview: string; fields: string[] }[];
  changed_truncated: boolean;
}
export interface QLQuestionDetail {
  engine: string;
  pack: { id: number; name: string };
  revision?: QLRevisionBrief | null;
  smart?: QLSmartPreview | null;
  question: Record<string, unknown> & {
    question_key?: string; id?: number; text?: string;
    right_answers?: string[]; wrong_answers?: string[];
    answer?: { kind: string; aliases?: string[]; composite?: string[];
      choices?: { id: string; text: string; correct: boolean;
        asset_key: string | null }[]; numeric?: Record<string, unknown> | null;
      display?: string; case_sensitive?: boolean };
    question_media?: { kind: string; asset_key: string | null;
      value: string; placement: string; duration_ms?: number | null;
      parallel_group?: string | null; seq?: boolean;
      au_cover?: boolean }[];
    answer_media?: { kind: string; asset_key: string | null;
      value: string; placement: string; duration_ms?: number | null;
      parallel_group?: string | null; seq?: boolean;
      au_cover?: boolean }[];
    explanation_text?: string; explanation_items?: {
      kind: string; value: string; asset_key: string | null }[];
    answer_phase_text?: string;
    media_asset_keys?: string[];
    admission?: QLQuestionItem["admission"];
  };
  media?: Record<string, QLAssetPublic | { missing_manifest?: boolean }>;
  composed?: QLComposedAsset[];
}
export interface QLComposedAsset {
  key: string; kind: string; mime: string; size: number;
  sha256: string; status: string; policy: number | null;
  phase: string; group: string; member_keys: string[];
  duration_ms?: number | null; prepared_path: string;
  servable?: boolean; content_url: string | null;
}
export interface QLAssetPublic {
  key: string; kind: string; mime: string; size: number;
  status: string; source_ref: string;
  has_source: boolean; has_prepared: boolean; servable?: boolean;
  content_url: string; source_url: string | null; prepared_url: string | null;
}
export interface QLPackDetail {
  pack: Record<string, unknown> & { id: number; name: string;
    status: string; version: number | null };
  revisions: QLRevisionBrief[];
  selected_revision: QLRevisionBrief | null;
  prepare_job: QLPrepareJob | null;
  v1_questions: { total: number; by_status: Record<string, number>;
    themes: { name: string; questions: number }[] };
  v2: null | {
    questions_total: number;
    admission: { status: string | null; questions_total: number | null;
      counts: Record<string, number>;
      reason_counts: Record<string, number> };
    rounds_themes: { rounds: { name: string; questions: number;
      themes: { name: string; questions: number }[] }[] };
    media: { questions_with_media: number;
      media_kind_questions: Record<string, number>;
      media_items_total: number };
  };
}

const qlParams = (p: Record<string, string | number | boolean | undefined>) => {
  const q = new URLSearchParams();
  Object.entries(p).forEach(([k, v]) => {
    if (v !== undefined && v !== "") q.set(k, String(v));
  });
  return q.toString();
};

export const quizLibraryApi = {
  packs: () => get<{ packs: QLPack[]; total: number }>(
    "/api/quiz-library/packs"),
  pack: (id: number, revisionId?: number) =>
    get<QLPackDetail>(`/api/quiz-library/packs/${id}` +
      (revisionId ? `?revision_id=${revisionId}` : "")),
  questions: (packId: number,
               p: Record<string, string | number | boolean | undefined>) =>
    get<{ engine: string; pack_id: number; revision: QLRevisionBrief | null;
      items: QLQuestionItem[]; total: number; limit: number;
      offset: number }>(
      `/api/quiz-library/packs/${packId}/questions?${qlParams(p)}`),
  questionV2: (packId: number, key: string, revisionId?: number) =>
    get<QLQuestionDetail>(
      `/api/quiz-library/packs/${packId}/questions/` +
      `${encodeURIComponent(key)}` +
      (revisionId ? `?revision_id=${revisionId}` : "")),
  questionV1: (packId: number, id: number) =>
    get<QLQuestionDetail>(
      `/api/quiz-library/packs/${packId}/v1/questions/${id}`),
  acceptanceTest: (packId: number, key: string, message: string,
                    revisionId?: number, fingerprint?: string) =>
    get<QLAcceptanceTest>(
      `/api/quiz-library/packs/${packId}/questions/` +
      `${encodeURIComponent(key)}/acceptance-test?` +
      qlParams({ message, revision_id: revisionId,
                 fingerprint })),
  compareRevisions: (packId: number, a: number, b: number) =>
    get<QLCompareResult>(
      `/api/quiz-library/packs/${packId}/revisions/compare?a=${a}&b=${b}`),
};

// ---------- Quiz Review Center ----------
export interface QRPack {
  id: number; content_ref: string; pack_key: string; name: string;
  author: string; source_url: string; source_kind: string;
  status: string; questions_total: number; indexed_questions: number;
  playable: number; unsupported: number; duplicate: number;
  rejected: number; compat_pct: number | null; size_bytes: number;
  relevance: number; meta: Record<string, unknown>;
  indexed_at: string;
}
export interface QRTaxonomy {
  classified?: boolean; primary_category?: string | null;
  primary_topic?: string | null; topics?: string[];
  secondary_tags?: string[]; format?: string; subject?: string | null;
  difficulty?: string; language?: string; confidence?: string;
  source?: string;
}
export interface QRQuestionItem {
  id: number; pack_row_id: number; content_ref: string;
  question_key: string; ordinal: number; round_name: string;
  theme_name: string; question_type: string; text_preview: string;
  answer_kind: string; answer_display: string; aliases: string[];
  media_kinds: string[]; has_media: boolean; playable: boolean;
  admission_status: string; primary_reason: string;
  is_duplicate: boolean; review_status: string;
  pack_name: string | null; pack_source_url: string | null;
  pack_author: string | null; taxonomy?: QRTaxonomy;
}
export interface QRMediaItem {
  key: string; kind: string; value: string; url: string;
  servable: boolean; source: string;
}
export interface QRQuestionDetail extends QRQuestionItem {
  text: string;
  question: Array<Record<string, unknown>>;
  answer_phase: Array<Record<string, unknown>>;
  explanation: unknown;
  explanation_text: string;
  answer: { kind: string | null; display: string | null;
    aliases: string[]; composite: unknown; choices: unknown;
    original: boolean };
  wm2_variants: { generated: Array<{ alias: string; variants: string[] }>;
    original_aliases: string[] };
  media: Record<string, QRMediaItem>;
  admission: { status: string; primary_reason: string };
  pack: { name: string | null; author: string | null;
    source_url: string | null; content_ref: string };
  taxonomy?: QRTaxonomy;
  taxonomy_review?: Record<string, unknown>;
}
export interface QRCollection {
  id: number; name: string; slug: string; items: number;
}
const qrParams = (p: Record<string, string | number | boolean | undefined>) => {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(p))
    if (v !== undefined && v !== "" && v !== null) sp.set(k, String(v));
  return sp.toString();
};
export const quizReviewApi = {
  views: () =>
    get<{ views: Record<string, { questions: number;
      playable: number; packs?: number }> }>(
      "/api/quiz-review/views"),
  packs: (q = "", status = "", sourceKind = "") =>
    get<{ packs: QRPack[]; total: number }>(
      `/api/quiz-review/packs?${qrParams({ q, status, source_kind: sourceKind })}`),
  questions: (p: Record<string, string | number | boolean | undefined>) =>
    get<{ items: QRQuestionItem[]; total: number; limit: number;
      offset: number }>(`/api/quiz-review/questions?${qrParams(p)}`),
  question: (id: number) =>
    get<QRQuestionDetail>(`/api/quiz-review/questions/${id}`),
  setStatus: (ids: number[], status: string) =>
    post<{ updated: number }>("/api/quiz-review/questions/status",
      { ids, status }),
  setStatusBulk: (body: Record<string, unknown>) =>
    post<{ updated: number }>("/api/quiz-review/questions/status-bulk", body),
  collections: () =>
    get<{ collections: QRCollection[] }>("/api/quiz-review/collections"),
  createCollection: (name: string, slug = "") =>
    post<QRCollection>("/api/quiz-review/collections", { name, slug }),
  deleteCollection: (id: number) =>
    del<{ deleted: boolean }>(`/api/quiz-review/collections/${id}`),
  setCollectionItems: (id: number, questionIds: number[], mode = "add") =>
    put<{ items: number }>(`/api/quiz-review/collections/${id}/items`,
      { question_ids: questionIds, mode }),
  syncProd: () =>
    post<{ indexed: string[]; errors: unknown[] }>(
      "/api/quiz-review/sync-prod"),
  indexBundle: (bundleId: string) =>
    post<{ pack_row_id: number; questions: number }>(
      `/api/quiz-review/index-bundle/${bundleId}`),
  taxonomyStats: () =>
    get<Record<string, unknown> & {
      topics_ranked: Array<{ topic: string; label: string;
        category: string; category_label: string;
        playable_count: number; total_count: number }>;
      topics_meta: Record<string, { name: string; category: string;
        format?: string }>;
      categories_meta: Record<string, string>;
      by_category: Record<string, number>;
      by_format: Record<string, number>;
      by_confidence: Record<string, number>;
      total: number; classified: number; unclassified: number;
      playable: number; playable_classified: number;
    }>("/api/quiz-review/taxonomy/stats"),
  taxonomyTopic: (topic: string, limit = 50, offset = 0) =>
    get<{ topic: string; label: string; meta: Record<string, unknown>;
      total: number; questions: QRQuestionItem[] }>(
      `/api/quiz-review/taxonomy/topic/${encodeURIComponent(topic)}` +
      `?limit=${limit}&offset=${offset}`),
  taxonomyReviewQueue: (p: Record<string, string | number | boolean |
    undefined>) =>
    get<{ total: number; questions: Array<Record<string, unknown>> }>(
      `/api/quiz-review/taxonomy/review-queue?${qrParams(p)}`),
  taxonomyCorrect: (questionIds: number[], fields: Record<string,
    unknown>) =>
    post<{ updated: number }>("/api/quiz-review/taxonomy/correct",
      { question_ids: questionIds, fields }),
  taxonomyCorrectBulk: (body: Record<string, unknown>) =>
    post<{ updated: number }>(
      "/api/quiz-review/taxonomy/correct-bulk", body),
};
