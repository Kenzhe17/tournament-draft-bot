// Integration layer for the r!z3 Presence Service (FastAPI + Discord OAuth).
//
// Same-origin: the editor is served by the presence service itself under
// /editor, so API calls go to /api/editor/* relative to the mount prefix.
// OAuth tokens never reach the browser — only the HttpOnly session cookie.
import type { DiscordActivity } from "./activity";
import { normalizeConfig } from "./normalize";
import type { DiscordUser, EditorSettings, MemberPreset } from "./types";

export type PublishResult =
  | { ok: true }
  | { ok: false; reason: "not_connected" | "unauthorized" | "failed"; message: string };

export type AccessReason =
  | "ok"
  | "not_member"
  | "no_boost"
  | "check_failed"
  | "unauthenticated";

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

/** Current editor session: profile + backend-verified boost access. */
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

export async function publishPresence(_payload: {
  activity: DiscordActivity;
  settings: EditorSettings;
}): Promise<PublishResult> {
  // Публикация кастомных статусов — следующий этап (Presence lifecycle).
  return {
    ok: false,
    reason: "not_connected",
    message: "Публикация кастомных статусов ещё не подключена",
  };
}

export type MemberPresetsResult =
  | { ok: true; presets: MemberPreset[] }
  | { ok: false; reason: "not_connected" | "unauthorized" | "failed" };

/** Presets saved by all server members. Endpoint появится на этапе пресетов. */
export async function listMemberPresets(): Promise<MemberPresetsResult> {
  try {
    const res = await fetch(`${apiBase()}/presets`, { credentials: "include" });
    if (res.status === 401 || res.status === 403) {
      return { ok: false, reason: "unauthorized" };
    }
    if (!res.ok) return { ok: false, reason: "failed" };
    const data: unknown = await res.json();
    const list = Array.isArray(data) ? data : [];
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
