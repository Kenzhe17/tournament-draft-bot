// Integration layer for the existing r!z3 Presence Service (FastAPI + Discord OAuth).
//
// The prototype ships with no backend. Until VITE_PRESENCE_API_URL is set, every call
// reports "not_connected" and the UI says so: nothing here ever pretends that a status
// was published to Discord. The endpoint paths below are placeholders to align with the
// real service when the frontend is moved into Kenzhe17/tournament-draft-bot.
import type { DiscordActivity } from "./activity";
import { normalizeConfig } from "./normalize";
import type { DiscordUser, EditorSettings, MemberPreset } from "./types";

export type PublishResult =
  | { ok: true }
  | { ok: false; reason: "not_connected" | "unauthorized" | "failed"; message: string };

function baseUrl(): string | null {
  const value: unknown = import.meta.env["VITE_PRESENCE_API_URL"];
  return typeof value === "string" && value.trim() ? value.trim().replace(/\/+$/, "") : null;
}

export function isBackendConfigured(): boolean {
  return baseUrl() !== null;
}

/** Where the "sign in with Discord" button should send the user, or null without a backend. */
export function getDiscordLoginUrl(): string | null {
  const base = baseUrl();
  return base ? `${base}/auth/discord/login` : null;
}

export async function publishPresence(payload: {
  activity: DiscordActivity;
  settings: EditorSettings;
}): Promise<PublishResult> {
  const base = baseUrl();
  if (!base) {
    return {
      ok: false,
      reason: "not_connected",
      message: "Сервис Presence не подключён",
    };
  }
  try {
    const res = await fetch(`${base}/presence`, {
      method: "PUT",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.status === 401 || res.status === 403) {
      return { ok: false, reason: "unauthorized", message: "Сначала войдите через Discord" };
    }
    if (!res.ok) {
      return { ok: false, reason: "failed", message: `Сервис ответил ошибкой ${res.status}` };
    }
    return { ok: true };
  } catch {
    return { ok: false, reason: "failed", message: "Не удалось связаться с сервисом" };
  }
}

type Rec = Record<string, unknown>;
const isRec = (v: unknown): v is Rec => typeof v === "object" && v !== null && !Array.isArray(v);
const httpsOrNull = (v: unknown) => (typeof v === "string" && /^https:\/\//i.test(v) ? v : null);

/** The signed-in Discord user, or null when nobody is signed in or there is no backend. */
export async function getCurrentUser(): Promise<DiscordUser | null> {
  const base = baseUrl();
  if (!base) return null;
  try {
    const res = await fetch(`${base}/auth/me`, { credentials: "include" });
    if (!res.ok) return null;
    const data: unknown = await res.json();
    if (!isRec(data) || typeof data["username"] !== "string") return null;
    const username = data["username"];
    const display = data["display_name"] ?? data["global_name"];
    const color = data["banner_color"];
    return {
      id: String(data["id"] ?? ""),
      username,
      displayName: typeof display === "string" && display.trim() ? display : username,
      avatarUrl: httpsOrNull(data["avatar_url"]),
      bannerUrl: httpsOrNull(data["banner_url"]),
      bannerColor: typeof color === "string" && /^#[0-9a-f]{6}$/i.test(color) ? color : null,
    };
  } catch {
    return null;
  }
}

export type MemberPresetsResult =
  | { ok: true; presets: MemberPreset[] }
  | { ok: false; reason: "not_connected" | "unauthorized" | "failed" };

/** Presets saved by all server members. Only the Presence Service has them. */
export async function listMemberPresets(): Promise<MemberPresetsResult> {
  const base = baseUrl();
  if (!base) return { ok: false, reason: "not_connected" };
  try {
    const res = await fetch(`${base}/presets`, { credentials: "include" });
    if (res.status === 401 || res.status === 403) return { ok: false, reason: "unauthorized" };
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
