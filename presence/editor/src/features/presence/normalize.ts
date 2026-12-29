// Turns untrusted data (localStorage, shared links) into a safe PresenceConfig.
import {
  ACTIVITY_TYPES,
  PLATFORMS,
  STATUS_DISPLAYS,
  TIMER_MODES,
  defaultConfig,
  defaultSettings,
  type EditorSettings,
  type ImageRef,
  type PresenceButton,
  type PresenceConfig,
} from "./types";

type Rec = Record<string, unknown>;
const isRec = (v: unknown): v is Rec => typeof v === "object" && v !== null && !Array.isArray(v);
const str = (v: unknown, max = 2000) => (typeof v === "string" ? v.slice(0, max) : "");
const int = (v: unknown, fallback: number, min = 0, max = Number.MAX_SAFE_INTEGER) =>
  typeof v === "number" && Number.isFinite(v)
    ? Math.min(max, Math.max(min, Math.round(v)))
    : fallback;
const intOrNull = (v: unknown) =>
  typeof v === "number" && Number.isFinite(v) ? Math.max(0, Math.round(v)) : null;

function oneOf<T extends string>(v: unknown, list: readonly { value: T }[], fallback: T): T {
  return list.find((i) => i.value === v)?.value ?? fallback;
}

function image(v: unknown): ImageRef {
  if (!isRec(v)) return { url: "", upload: null };
  const up = v["upload"];
  const dataUrl = isRec(up) ? up["dataUrl"] : null;
  return {
    url: str(v["url"]),
    upload:
      isRec(up) && typeof dataUrl === "string" && dataUrl.startsWith("data:image/")
        ? { dataUrl, fileName: str(up["fileName"], 200) || "image" }
        : null,
  };
}

function button(v: unknown): PresenceButton {
  return { label: isRec(v) ? str(v["label"]) : "" };
}

export function normalizeConfig(input: unknown): PresenceConfig {
  const d = defaultConfig();
  if (!isRec(input)) return d;
  const t = isRec(input["timer"]) ? input["timer"] : {};
  const b = Array.isArray(input["buttons"]) ? input["buttons"] : [];
  return {
    activityType: oneOf(input["activityType"], ACTIVITY_TYPES, d.activityType),
    platform: oneOf(input["platform"], PLATFORMS, d.platform),
    timer: {
      mode: oneOf(t["mode"], TIMER_MODES, d.timer.mode),
      elapsedSeconds: int(t["elapsedSeconds"], 0),
      durationSeconds: int(t["durationSeconds"], 0),
      endAt: str(t["endAt"], 40),
    },
    name: str(input["name"]),
    details: str(input["details"]),
    state: str(input["state"]),
    partyCurrent: intOrNull(input["partyCurrent"]),
    partyMax: intOrNull(input["partyMax"]),
    statusDisplay: oneOf(input["statusDisplay"], STATUS_DISPLAYS, d.statusDisplay),
    largeImage: image(input["largeImage"]),
    largeText: str(input["largeText"]),
    smallImage: image(input["smallImage"]),
    smallText: str(input["smallText"]),
    buttons: [button(b[0]), button(b[1])],
  };
}

export function normalizeSettings(input: unknown): EditorSettings {
  if (!isRec(input)) return defaultSettings();
  return {
    hideWhenOffline: input["hideWhenOffline"] === true,
    timezone: str(input["timezone"], 64),
  };
}
