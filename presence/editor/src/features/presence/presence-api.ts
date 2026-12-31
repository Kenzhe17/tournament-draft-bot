// Integration layer for the r!z3 Presence Service (FastAPI + Discord OAuth).
//
// Same-origin: the editor is served by the presence service itself under
// /editor, so API calls go to /api/editor/* relative to the mount prefix.
// OAuth tokens never reach the browser — only the HttpOnly session cookie.
import { normalizeConfig, normalizeSettings } from "./normalize";
import type {
  DiscordUser,
  EditorSettings,
  MemberPreset,
  PresenceConfig,
  PresetVisibility,
} from "./types";

export type PresenceStateName =
  "idle" | "publishing" | "active" | "failed" | "boost_lost" | "paused_offline";

export interface PresenceStatus {
  state: PresenceStateName;
  version: number;
  publishedVersion: number | null;
  lastError: string | null;
  sessionAt: string | null;
  updatedAt: string | null;
  boostStatus: string | null;
}

export type PublishFailReason =
  | "unauthorized"
  | "no_boost"
  | "reauthorization_required"
  | "invalid_config"
  | "empty_name"
  | "name_too_long"
  | "payload_too_large"
  | "discord_unavailable"
  | "db_error"
  | "rate_limited"
  | "kill_switch"
  | "network"
  | "failed";

export type PublishResult =
  | { ok: true; state: PresenceStateName }
  | { ok: false; reason: PublishFailReason; message: string };

const PUBLISH_MESSAGES: Record<PublishFailReason, string> = {
  unauthorized: "Сессия истекла — войдите через Discord заново",
  no_boost: "Публикация доступна участникам сервера r!z3",
  reauthorization_required: "Нужно повторно войти через Discord — обновились права доступа",
  invalid_config: "Discord отклонил активность — проверьте поля карточки",
  empty_name: "Укажите название активности",
  name_too_long: "Название не длиннее 128 символов",
  payload_too_large: "Конфигурация слишком большая",
  discord_unavailable: "Discord сейчас недоступен — попробуйте позже",
  db_error: "Ошибка сервера — попробуйте позже",
  rate_limited: "Слишком много запросов — подождите минуту",
  kill_switch: "Публикация временно отключена администратором",
  network: "Нет соединения с сервисом Райз",
  failed: "Не удалось обновить статус",
};

function publishFailReason(detail: unknown): PublishFailReason {
  return typeof detail === "string" && detail in PUBLISH_MESSAGES
    ? (detail as PublishFailReason)
    : "failed";
}

function parsePresenceStatus(data: unknown): PresenceStatus | null {
  if (!isRec(data) || typeof data["state"] !== "string") return null;
  const states: PresenceStateName[] = [
    "idle",
    "publishing",
    "active",
    "failed",
    "boost_lost",
    "paused_offline",
  ];
  const state = states.find((s) => s === data["state"]) ?? "idle";
  return {
    state,
    version: typeof data["version"] === "number" ? data["version"] : 0,
    publishedVersion:
      typeof data["published_version"] === "number" ? data["published_version"] : null,
    lastError: typeof data["last_error"] === "string" ? data["last_error"] : null,
    sessionAt: typeof data["session_at"] === "string" ? data["session_at"] : null,
    updatedAt: typeof data["updated_at"] === "string" ? data["updated_at"] : null,
    boostStatus: typeof data["boost_status"] === "string" ? data["boost_status"] : null,
  };
}

/** Текущее состояние Custom Presence. null — нет сессии/ошибка. */
export async function getPresenceState(): Promise<PresenceStatus | null> {
  try {
    const res = await fetch(`${apiBase()}/presence`, { credentials: "include" });
    if (!res.ok) return null;
    return parsePresenceStatus(await res.json());
  } catch {
    return null;
  }
}

/** IANA timezone браузера (для local_time на бэкенде). "" при сбое. */
export function browserTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  } catch {
    return "";
  }
}

/** Применить конфигурацию и опубликовать Rich Presence в Discord.
 *  settings.timezone всегда берётся из браузера — local_time считает
 *  полночь в timezone пользователя, а не там, где сохранён пресет. */
export async function publishPresence(
  config: PresenceConfig,
  settings: EditorSettings,
  sourcePresetId?: string,
): Promise<PublishResult> {
  try {
    const res = await fetch(`${apiBase()}/presence`, {
      method: "PUT",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        config,
        settings: { ...settings, timezone: browserTimezone() },
        ...(sourcePresetId ? { source_preset_id: sourcePresetId } : {}),
      }),
    });
    const data: unknown = await res.json().catch(() => null);
    if (res.ok) {
      const parsed = parsePresenceStatus(data);
      return { ok: true, state: parsed?.state ?? "active" };
    }
    const reason = publishFailReason(isRec(data) ? data["detail"] : null);
    return { ok: false, reason, message: PUBLISH_MESSAGES[reason] };
  } catch {
    return { ok: false, reason: "network", message: PUBLISH_MESSAGES.network };
  }
}

/** Остановить Custom Presence (headless-сессия удаляется, конфиг остаётся). */
export async function stopPresence(): Promise<PublishResult> {
  try {
    const res = await fetch(`${apiBase()}/presence`, {
      method: "DELETE",
      credentials: "include",
    });
    const data: unknown = await res.json().catch(() => null);
    if (res.ok) {
      const parsed = parsePresenceStatus(data);
      return { ok: true, state: parsed?.state ?? "idle" };
    }
    const reason = publishFailReason(isRec(data) ? data["detail"] : null);
    return { ok: false, reason, message: PUBLISH_MESSAGES[reason] };
  } catch {
    return { ok: false, reason: "network", message: PUBLISH_MESSAGES.network };
  }
}

// ------------------------------------------------------------- images

export interface EditorImage {
  id: string;
  url: string;
  fileName: string;
  mimeType: string;
  size: number;
  width: number;
  height: number;
  createdAt: string | null;
}

export type ImageFailReason =
  | "file_too_large"
  | "image_too_large"
  | "unsupported_format"
  | "invalid_image"
  | "too_many_images"
  | "image_in_use"
  | "unauthorized"
  | "no_boost"
  | "reauthorization_required"
  | "rate_limited"
  | "network"
  | "failed";

export const IMAGE_MESSAGES: Record<ImageFailReason, string> = {
  file_too_large: "Файл больше 5 МБ",
  image_too_large: "Изображение слишком большое (максимум 4096×4096)",
  unsupported_format: "Поддерживаются только PNG, JPEG и WebP",
  invalid_image: "Файл повреждён или не является изображением",
  too_many_images: "Достигнут лимит изображений — удалите ненужные",
  image_in_use: "Изображение используется в статусе или пресете",
  unauthorized: "Сессия истекла — войдите через Discord заново",
  no_boost: "Загрузка доступна участникам сервера r!z3",
  reauthorization_required: "Нужно повторно войти через Discord",
  rate_limited: "Слишком много запросов — подождите минуту",
  network: "Нет соединения с сервисом Райз",
  failed: "Не удалось обработать изображение",
};

export type ImageUploadResult =
  { ok: true; image: EditorImage } | { ok: false; reason: ImageFailReason; message: string };

function imageFailReason(detail: unknown): ImageFailReason {
  return typeof detail === "string" && detail in IMAGE_MESSAGES
    ? (detail as ImageFailReason)
    : "failed";
}

function parseEditorImage(data: unknown): EditorImage | null {
  if (!isRec(data) || typeof data["id"] !== "string") return null;
  return {
    id: data["id"],
    url: typeof data["url"] === "string" ? data["url"] : "",
    fileName: typeof data["file_name"] === "string" ? data["file_name"] : "",
    mimeType: typeof data["mime_type"] === "string" ? data["mime_type"] : "",
    size: typeof data["size"] === "number" ? data["size"] : 0,
    width: typeof data["width"] === "number" ? data["width"] : 0,
    height: typeof data["height"] === "number" ? data["height"] : 0,
    createdAt: typeof data["created_at"] === "string" ? data["created_at"] : null,
  };
}

/** Загрузить изображение (multipart). onProgress — 0..1 по байтам. */
export function uploadImage(
  blob: Blob,
  fileName: string,
  onProgress?: (fraction: number) => void,
): Promise<ImageUploadResult> {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${apiBase()}/images`);
    xhr.withCredentials = true;
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      let data: unknown = null;
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        // не-JSON ответ
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        const image = parseEditorImage(data);
        if (image) {
          resolve({ ok: true, image });
          return;
        }
      }
      const reason = imageFailReason(isRec(data) ? data["detail"] : null);
      resolve({ ok: false, reason, message: IMAGE_MESSAGES[reason] });
    };
    xhr.onerror = () => resolve({ ok: false, reason: "network", message: IMAGE_MESSAGES.network });
    const form = new FormData();
    form.append("file", blob, fileName);
    xhr.send(form);
  });
}

/** Список собственных изображений пользователя. */
export async function listImages(): Promise<EditorImage[]> {
  try {
    const res = await fetch(`${apiBase()}/images`, { credentials: "include" });
    if (!res.ok) return [];
    const data: unknown = await res.json();
    if (!isRec(data) || !Array.isArray(data["images"])) return [];
    return data["images"].map(parseEditorImage).filter((i): i is EditorImage => i !== null);
  } catch {
    return [];
  }
}

/** Удалить собственное изображение. false — ошибка/используется. */
export async function deleteImage(id: string): Promise<ImageFailReason | null> {
  try {
    const res = await fetch(`${apiBase()}/images/${encodeURIComponent(id)}`, {
      method: "DELETE",
      credentials: "include",
    });
    if (res.ok) return null;
    const data: unknown = await res.json().catch(() => null);
    return imageFailReason(isRec(data) ? data["detail"] : null);
  } catch {
    return "network";
  }
}

export type AccessReason = "ok" | "not_member" | "no_boost" | "check_failed" | "unauthenticated";

export type Membership = "member" | "none" | "unknown";

export interface EditorSession {
  status: "anonymous" | "ready" | "error";
  user: DiscordUser | null;
  canEdit: boolean;
  reason: AccessReason;
  membership: Membership | null;
  /** Populated only for status "error" (network/HTTP failure). */
  error?: string;
}

const ANONYMOUS: EditorSession = {
  status: "anonymous",
  user: null,
  canEdit: false,
  reason: "unauthenticated",
  membership: null,
};

/** API root derived from the page URL: /editor -> /api/editor,
 *  /presence/editor -> /presence/api/editor (prod mount prefix). */
export function apiBase(): string {
  if (typeof window === "undefined") return "/api/editor";
  const m = window.location.pathname.match(/^(.*)\/editor\/?$/);
  return `${m?.[1] ?? ""}/api/editor`;
}

/** Where the "sign in with Discord" button should send the user. */
export function getDiscordLoginUrl(): string {
  return `${apiBase()}/auth/discord`;
}

export async function logout(): Promise<void> {
  try {
    await fetch(`${apiBase()}/auth/logout`, {
      method: "POST",
      credentials: "include",
    });
  } catch {
    // Logout is best-effort; the cookie may already be gone.
  }
}

type Rec = Record<string, unknown>;
const isRec = (v: unknown): v is Rec => typeof v === "object" && v !== null && !Array.isArray(v);

const REASONS: AccessReason[] = ["ok", "not_member", "no_boost", "check_failed"];
const MEMBERSHIPS: Membership[] = ["member", "none", "unknown"];

function parseSession(data: unknown): EditorSession | null {
  if (!isRec(data) || data["authenticated"] !== true) return null;
  const u = isRec(data["user"]) ? data["user"] : {};
  const reason = REASONS.find((r) => r === data["reason"]) ?? "check_failed";
  const membership = MEMBERSHIPS.find((m) => m === data["membership"]) ?? null;
  const username = typeof u["username"] === "string" ? u["username"] : "";
  const display = u["display_name"];
  const avatar = u["avatar_url"];
  return {
    status: "ready",
    user: {
      id: String(u["id"] ?? ""),
      username,
      displayName: typeof display === "string" && display.trim() ? display : username,
      avatarUrl: typeof avatar === "string" && avatar ? avatar : null,
      bannerUrl: null,
      bannerColor: null,
    },
    canEdit: data["can_edit"] === true && reason === "ok",
    reason,
    membership,
  };
}

/** Current editor session: profile + backend-verified member access. */
export async function getEditorSession(): Promise<EditorSession> {
  try {
    const res = await fetch(`${apiBase()}/auth/me`, { credentials: "include" });
    if (res.status === 401) return ANONYMOUS;
    if (!res.ok) {
      return { ...ANONYMOUS, status: "error", error: `HTTP ${res.status}` };
    }
    const parsed = parseSession(await res.json());
    return parsed ?? { ...ANONYMOUS, status: "error", error: "bad_response" };
  } catch {
    return { ...ANONYMOUS, status: "error", error: "network" };
  }
}

/** Fresh access check (e.g. before applying settings). */
export async function checkAccess(): Promise<{
  canEdit: boolean;
  reason: AccessReason;
} | null> {
  try {
    const res = await fetch(`${apiBase()}/access`, { credentials: "include" });
    if (!res.ok) return null;
    const data: unknown = await res.json();
    if (!isRec(data)) return null;
    const reason = REASONS.find((r) => r === data["reason"]) ?? "check_failed";
    return { canEdit: data["can_edit"] === true && reason === "ok", reason };
  } catch {
    return null;
  }
}

export type MemberPresetsResult =
  | { ok: true; presets: MemberPreset[] }
  | { ok: false; reason: "not_connected" | "unauthorized" | "failed" };

/** Пресеты всех editor-пользователей сервера (диалог «Пресеты участников»). */
export async function listMemberPresets(): Promise<MemberPresetsResult> {
  try {
    const res = await fetch(`${apiBase()}/member-presets`, { credentials: "include" });
    if (res.status === 401) {
      return { ok: false, reason: "unauthorized" };
    }
    if (!res.ok) return { ok: false, reason: "failed" };
    const data: unknown = await res.json();
    const list = isRec(data) && Array.isArray(data["presets"]) ? data["presets"] : [];
    const presets: MemberPreset[] = [];
    for (const item of list) {
      if (!isRec(item) || typeof item["name"] !== "string") continue;
      presets.push({
        id: String(item["id"] ?? presets.length),
        name: item["name"],
        author: typeof item["author"] === "string" ? item["author"] : "",
        config: normalizeConfig(item["config"]),
      });
    }
    return { ok: true, presets };
  } catch {
    return { ok: false, reason: "failed" };
  }
}

// ------------------------------------------------------------- presets API

export interface RemotePreset {
  id: string;
  name: string;
  config: PresenceConfig;
  settings: EditorSettings | null;
  createdAt: number;
  updatedAt: number;
  author?: string | undefined;
  visibility: PresetVisibility;
}

export type PresetErrorCode =
  | "unauthorized"
  | "no_boost"
  | "not_member"
  | "check_failed"
  | "not_found"
  | "limit_reached"
  | "invalid_name"
  | "empty_name"
  | "name_too_long"
  | "invalid_config"
  | "payload_too_large"
  | "invalid_visibility"
  | "image_clone_failed"
  | "too_many_images"
  | "nothing_to_update"
  | "invalid_timezone"
  | "invalid_rule"
  | "invalid_settings"
  | "unknown_preset"
  | "rate_limited"
  | "db_error"
  | "network"
  | "failed";

export type PresetListResult =
  | { ok: true; presets: RemotePreset[]; count: number; max: number }
  | { ok: false; error: PresetErrorCode; message: string };

export type PresetOpResult =
  { ok: true; preset: RemotePreset } | { ok: false; error: PresetErrorCode; message: string };

export type PresetDeleteResult =
  { ok: true } | { ok: false; error: PresetErrorCode; message: string };

const PRESET_MESSAGES: Record<PresetErrorCode, string> = {
  unauthorized: "Сессия истекла — войдите через Discord заново",
  no_boost: "Редактирование доступно участникам сервера r!z3",
  not_member: "Вы не состоите на сервере r!z3",
  check_failed: "Не удалось проверить доступ — попробуйте позже",
  not_found: "Пресет не найден",
  limit_reached: "Достигнут лимит: не больше 20 пресетов",
  invalid_name: "Некорректное название пресета",
  empty_name: "Введите название пресета",
  name_too_long: "Название не длиннее 60 символов",
  invalid_config: "Некорректная конфигурация пресета",
  payload_too_large: "Пресет слишком большой — уменьшите картинки",
  invalid_visibility: "Некорректная видимость пресета",
  image_clone_failed: "Не удалось скопировать изображение пресета — оригинал мог быть удалён",
  too_many_images: "Достигнут лимит изображений — удалите ненужные",
  nothing_to_update: "Нечего обновлять",
  invalid_timezone: "Некорректный часовой пояс",
  invalid_rule: "Некорректное правило автопереключения",
  invalid_settings: "Некорректные настройки автопереключения",
  unknown_preset: "Правило ссылается на несуществующий пресет",
  rate_limited: "Слишком много запросов — подождите минуту",
  db_error: "Ошибка сервера — попробуйте позже",
  network: "Нет соединения с сервисом Райз",
  failed: "Не удалось выполнить операцию",
};

function presetErrorCode(detail: unknown): PresetErrorCode {
  return typeof detail === "string" && detail in PRESET_MESSAGES
    ? (detail as PresetErrorCode)
    : "failed";
}

async function presetFail(res: Response): Promise<{
  error: PresetErrorCode;
  message: string;
}> {
  let detail: unknown = null;
  try {
    const body: unknown = await res.json();
    if (isRec(body)) detail = body["detail"];
  } catch {
    // ignore
  }
  const error = presetErrorCode(detail);
  return { error, message: PRESET_MESSAGES[error] };
}

function toMs(iso: unknown): number {
  if (typeof iso !== "string") return 0;
  const t = Date.parse(iso);
  return Number.isNaN(t) ? 0 : t;
}

function parsePreset(item: unknown): RemotePreset | null {
  if (!isRec(item) || typeof item["id"] !== "string" || typeof item["name"] !== "string") {
    return null;
  }
  const settings = normalizeSettings(item["settings"]);
  return {
    id: item["id"],
    name: item["name"],
    config: normalizeConfig(item["config"]),
    settings: item["settings"] === undefined ? null : settings,
    createdAt: toMs(item["created_at"]),
    updatedAt: toMs(item["updated_at"]),
    author: typeof item["author"] === "string" ? item["author"] : undefined,
    visibility: item["visibility"] === "public" ? "public" : "private",
  };
}

/** Список своих пресетов + счётчик лимита. Чтение — сессия, member-check не нужен. */
export async function listPresets(): Promise<PresetListResult> {
  try {
    const res = await fetch(`${apiBase()}/presets`, { credentials: "include" });
    if (!res.ok) {
      const fail = await presetFail(res);
      return { ok: false, ...fail };
    }
    const data: unknown = await res.json();
    if (!isRec(data) || !Array.isArray(data["presets"])) {
      return { ok: false, error: "failed", message: PRESET_MESSAGES.failed };
    }
    const presets = data["presets"].map(parsePreset).filter((p): p is RemotePreset => p !== null);
    return {
      ok: true,
      presets,
      count: typeof data["count"] === "number" ? data["count"] : presets.length,
      max: typeof data["max"] === "number" ? data["max"] : 20,
    };
  } catch {
    return { ok: false, error: "network", message: PRESET_MESSAGES.network };
  }
}

/** Полная конфигурация одного пресета. */
export async function getPreset(id: string): Promise<PresetOpResult> {
  try {
    const res = await fetch(`${apiBase()}/presets/${encodeURIComponent(id)}`, {
      credentials: "include",
    });
    if (!res.ok) {
      const fail = await presetFail(res);
      return { ok: false, ...fail };
    }
    const preset = parsePreset(await res.json());
    if (!preset) {
      return { ok: false, error: "failed", message: PRESET_MESSAGES.failed };
    }
    return { ok: true, preset };
  } catch {
    return { ok: false, error: "network", message: PRESET_MESSAGES.network };
  }
}

/** Создать пресет из текущей конфигурации. Требует member-доступ.
 *  visibility="public" публикует пресет в каталоге «Кастомки». */
export async function createPreset(
  name: string,
  config: PresenceConfig,
  settings: EditorSettings,
  visibility: PresetVisibility = "private",
): Promise<PresetOpResult> {
  try {
    const res = await fetch(`${apiBase()}/presets`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, config, settings, visibility }),
    });
    if (!res.ok) {
      const fail = await presetFail(res);
      return { ok: false, ...fail };
    }
    const preset = parsePreset(await res.json());
    if (!preset) {
      return { ok: false, error: "failed", message: PRESET_MESSAGES.failed };
    }
    return { ok: true, preset };
  } catch {
    return { ok: false, error: "network", message: PRESET_MESSAGES.network };
  }
}

export interface PresetUpdate {
  name?: string;
  config?: PresenceConfig;
  settings?: EditorSettings;
  visibility?: PresetVisibility;
}

/** Переименовать и/или перезаписать конфигурацию/видимость пресета.
 *  Нужен member-доступ. */
export async function updatePreset(id: string, update: PresetUpdate): Promise<PresetOpResult> {
  try {
    const res = await fetch(`${apiBase()}/presets/${encodeURIComponent(id)}`, {
      method: "PUT",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(update),
    });
    if (!res.ok) {
      const fail = await presetFail(res);
      return { ok: false, ...fail };
    }
    const preset = parsePreset(await res.json());
    if (!preset) {
      return { ok: false, error: "failed", message: PRESET_MESSAGES.failed };
    }
    return { ok: true, preset };
  } catch {
    return { ok: false, error: "network", message: PRESET_MESSAGES.network };
  }
}

/** Удалить пресет. Нужен member-доступ; чужой/несуществующий → not_found. */
export async function deletePreset(id: string): Promise<PresetDeleteResult> {
  try {
    const res = await fetch(`${apiBase()}/presets/${encodeURIComponent(id)}`, {
      method: "DELETE",
      credentials: "include",
    });
    if (!res.ok) {
      const fail = await presetFail(res);
      return { ok: false, ...fail };
    }
    return { ok: true };
  } catch {
    return { ok: false, error: "network", message: PRESET_MESSAGES.network };
  }
}

// ------------------------------------------------- public catalog (6.3)

/** Элемент публичного каталога «Кастомки»: только метаданные
 *  и preview-поля для карточки — полный config отдаёт detail-endpoint. */
export interface PublicPresetItem {
  id: string;
  name: string;
  author: string;
  /** Сколько пользователей сейчас применили этот пресет как статус. */
  usageCount: number;
  createdAt: number;
  updatedAt: number;
  preview: {
    activityType: string;
    name: string;
    details: string;
    state: string;
  };
}

export type PublicPresetListResult =
  | { ok: true; presets: PublicPresetItem[] }
  | { ok: false; error: PresetErrorCode; message: string };

function parsePublicPreset(item: unknown): PublicPresetItem | null {
  if (!isRec(item) || typeof item["id"] !== "string" || typeof item["name"] !== "string") {
    return null;
  }
  const pv = isRec(item["preview"]) ? item["preview"] : {};
  const str = (v: unknown) => (typeof v === "string" ? v : "");
  return {
    id: item["id"],
    name: item["name"],
    author: typeof item["author"] === "string" ? item["author"] : "",
    usageCount:
      typeof item["usage_count"] === "number" && Number.isFinite(item["usage_count"])
        ? item["usage_count"]
        : 0,
    createdAt: toMs(item["created_at"]),
    updatedAt: toMs(item["updated_at"]),
    preview: {
      activityType: str(pv["activityType"]),
      name: str(pv["name"]),
      details: str(pv["details"]),
      state: str(pv["state"]),
    },
  };
}

/** Каталог публичных кастомок всех участников. Member-check на backend. */
export async function listPublicPresets(): Promise<PublicPresetListResult> {
  try {
    const res = await fetch(`${apiBase()}/presets/public`, { credentials: "include" });
    if (!res.ok) {
      const fail = await presetFail(res);
      return { ok: false, ...fail };
    }
    const data: unknown = await res.json();
    if (!isRec(data) || !Array.isArray(data["presets"])) {
      return { ok: false, error: "failed", message: PRESET_MESSAGES.failed };
    }
    return {
      ok: true,
      presets: data["presets"]
        .map(parsePublicPreset)
        .filter((p): p is PublicPresetItem => p !== null),
    };
  } catch {
    return { ok: false, error: "network", message: PRESET_MESSAGES.network };
  }
}

/** Полная публичная кастомка (config+settings) — превью/копирование.
 *  Private и несуществующие id неотличимы → not_found. */
export async function getPublicPreset(id: string): Promise<PresetOpResult> {
  try {
    const res = await fetch(`${apiBase()}/presets/public/${encodeURIComponent(id)}`, {
      credentials: "include",
    });
    if (!res.ok) {
      const fail = await presetFail(res);
      return { ok: false, ...fail };
    }
    const preset = parsePreset(await res.json());
    if (!preset) {
      return { ok: false, error: "failed", message: PRESET_MESSAGES.failed };
    }
    return { ok: true, preset };
  } catch {
    return { ok: false, error: "network", message: PRESET_MESSAGES.network };
  }
}

/** Скопировать публичную кастомку в «Созданное тобой»: независимая
 *  приватная запись. Копирование НЕ применяет пресет к статусу —
 *  пользователь сам решает, когда загрузить/применить копию. */
export async function copyPreset(id: string): Promise<PresetOpResult> {
  try {
    const res = await fetch(`${apiBase()}/presets/${encodeURIComponent(id)}/copy`, {
      method: "POST",
      credentials: "include",
    });
    if (!res.ok) {
      const fail = await presetFail(res);
      return { ok: false, ...fail };
    }
    const preset = parsePreset(await res.json());
    if (!preset) {
      return { ok: false, error: "failed", message: PRESET_MESSAGES.failed };
    }
    return { ok: true, preset };
  } catch {
    return { ok: false, error: "network", message: PRESET_MESSAGES.network };
  }
}

// ------------------------------------------------- official templates

/** Официальный шаблон «Шаблоны»: готовый PresenceConfig от сервиса.
 *  Загрузка в редактор не создаёт пользовательский пресет. */
export interface EditorTemplate {
  id: string;
  name: string;
  config: PresenceConfig;
}

export type TemplateListResult =
  | { ok: true; templates: EditorTemplate[] }
  | { ok: false; error: PresetErrorCode; message: string };

/** 16 официальных шаблонов каталога. Только сессия. */
export async function listEditorTemplates(): Promise<TemplateListResult> {
  try {
    const res = await fetch(`${apiBase()}/templates`, { credentials: "include" });
    if (!res.ok) {
      const fail = await presetFail(res);
      return { ok: false, ...fail };
    }
    const data: unknown = await res.json();
    if (!isRec(data) || !Array.isArray(data["templates"])) {
      return { ok: false, error: "failed", message: PRESET_MESSAGES.failed };
    }
    const templates: EditorTemplate[] = [];
    for (const item of data["templates"]) {
      if (!isRec(item) || typeof item["id"] !== "string") continue;
      templates.push({
        id: item["id"],
        name: typeof item["name"] === "string" ? item["name"] : item["id"],
        config: normalizeConfig(item["config"]),
      });
    }
    return { ok: true, templates };
  } catch {
    return { ok: false, error: "network", message: PRESET_MESSAGES.network };
  }
}

// -------------------------------------------------------- autoswitch API

export interface AutoSwitchRule {
  preset_id: string;
  /** "HH:MM" локального времени; start>end — интервал через полночь. */
  start: string;
  end: string;
  /** Дни недели: 0=Пн … 6=Вс. Интервал через полночь относится к дню начала. */
  days: number[];
}

export interface AutoSwitchSettings {
  enabled: boolean;
  timezone: string;
  rules: AutoSwitchRule[];
  fallback_preset_id: string | null;
  /** Какой пресет сейчас применён автоматикой (для UI). */
  active_preset_id: string | null;
  /** Ручной Apply/Stop приостановил автоматизацию до пересохранения. */
  manual_override: boolean;
}

export type AutoSwitchResult =
  | { ok: true; settings: AutoSwitchSettings }
  | { ok: false; error: PresetErrorCode; message: string };

function parseAutoSwitch(data: unknown): AutoSwitchSettings | null {
  if (!isRec(data) || typeof data["enabled"] !== "boolean") return null;
  const rawRules = Array.isArray(data["rules"]) ? data["rules"] : [];
  const rules: AutoSwitchRule[] = [];
  for (const item of rawRules) {
    if (!isRec(item) || typeof item["preset_id"] !== "string") continue;
    rules.push({
      preset_id: item["preset_id"],
      start: typeof item["start"] === "string" ? item["start"] : "00:00",
      end: typeof item["end"] === "string" ? item["end"] : "00:00",
      days: Array.isArray(item["days"])
        ? item["days"].filter((d): d is number => typeof d === "number")
        : [],
    });
  }
  return {
    enabled: data["enabled"],
    timezone: typeof data["timezone"] === "string" ? data["timezone"] : "UTC",
    rules,
    fallback_preset_id:
      typeof data["fallback_preset_id"] === "string" ? data["fallback_preset_id"] : null,
    active_preset_id:
      typeof data["active_preset_id"] === "string" ? data["active_preset_id"] : null,
    manual_override: data["manual_override"] === true,
  };
}

/** Настройки Auto-switch. Чтение — сессия, member-check не нужен. */
export async function getAutoSwitch(): Promise<AutoSwitchResult> {
  try {
    const res = await fetch(`${apiBase()}/autoswitch`, { credentials: "include" });
    if (!res.ok) {
      const fail = await presetFail(res);
      return { ok: false, ...fail };
    }
    const settings = parseAutoSwitch(await res.json());
    if (!settings) {
      return { ok: false, error: "failed", message: PRESET_MESSAGES.failed };
    }
    return { ok: true, settings };
  } catch {
    return { ok: false, error: "network", message: PRESET_MESSAGES.network };
  }
}

export interface AutoSwitchUpdate {
  enabled?: boolean;
  timezone?: string;
  rules?: AutoSwitchRule[];
  fallback_preset_id?: string | null;
}

/** Сохранить настройки Auto-switch. Требует member-доступ. */
export async function saveAutoSwitch(update: AutoSwitchUpdate): Promise<AutoSwitchResult> {
  try {
    const res = await fetch(`${apiBase()}/autoswitch`, {
      method: "PUT",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(update),
    });
    if (!res.ok) {
      const fail = await presetFail(res);
      return { ok: false, ...fail };
    }
    const settings = parseAutoSwitch(await res.json());
    if (!settings) {
      return { ok: false, error: "failed", message: PRESET_MESSAGES.failed };
    }
    return { ok: true, settings };
  } catch {
    return { ok: false, error: "network", message: PRESET_MESSAGES.network };
  }
}
