// Configuration model for the Rich Presence editor.
// Kept free of UI concerns so it can be sent to the FastAPI Presence Service later.

export const ACTIVITY_TYPES = [
  { value: "playing", discord: 0, label: "Играет", header: "Играет", verb: "Играет в" },
  { value: "streaming", discord: 1, label: "Стримит", header: "В эфире", verb: "Стримит" },
  { value: "listening", discord: 2, label: "Слушает", header: "Слушает", verb: "Слушает" },
  { value: "watching", discord: 3, label: "Смотрит", header: "Смотрит", verb: "Смотрит" },
  {
    value: "competing",
    discord: 5,
    label: "Соревнуется",
    header: "Соревнуется",
    verb: "Соревнуется в",
  },
] as const;
export type ActivityType = (typeof ACTIVITY_TYPES)[number]["value"];

export const PLATFORMS = [
  { value: "desktop", label: "Компьютер" },
  { value: "ios", label: "iOS" },
  { value: "android", label: "Android" },
  { value: "xbox", label: "Xbox" },
  { value: "ps5", label: "PlayStation 5" },
  { value: "ps4", label: "PlayStation 4" },
] as const;
export type Platform = (typeof PLATFORMS)[number]["value"];

export const TIMER_MODES = [
  { value: "count_up", label: "Отсчёт вверх" },
  { value: "custom_elapsed", label: "Своё прошедшее время" },
  { value: "countdown", label: "Обратный отсчёт" },
  { value: "date_countdown", label: "Отсчёт до даты" },
  { value: "progress_bar", label: "Полоса прогресса" },
  { value: "local_time", label: "Местное время" },
  { value: "off", label: "Выключен" },
] as const;
export type TimerMode = (typeof TIMER_MODES)[number]["value"];

export const STATUS_DISPLAYS = [
  { value: "name", discord: 0, label: "Название (по умолчанию)" },
  { value: "state", discord: 1, label: "Статус" },
  { value: "details", discord: 2, label: "Детали" },
] as const;
export type StatusDisplay = (typeof STATUS_DISPLAYS)[number]["value"];

/** Activity types on which Discord can render a progress bar. */
export const PROGRESS_BAR_TYPES: readonly ActivityType[] = ["listening", "watching"];

export interface TimerConfig {
  mode: TimerMode;
  /** Seconds already elapsed (custom_elapsed, progress_bar). */
  elapsedSeconds: number;
  /** Total length in seconds (countdown, progress_bar). */
  durationSeconds: number;
  /** ISO 8601 для date_countdown (offset-aware; legacy naive → UTC), или "". */
  endAt: string;
}

export interface UploadedImage {
  dataUrl: string;
  fileName: string;
}

export interface ImageRef {
  /** External HTTPS URL, or "". Ignored while an upload is attached. */
  url: string;
  /** Locally prepared 1:1 image. Needs backend hosting before Discord can show it. */
  upload: UploadedImage | null;
}

/** Label only: every button leads to the Райз server invite (see server.ts). */
export interface PresenceButton {
  label: string;
}

export interface PresenceConfig {
  activityType: ActivityType;
  platform: Platform;
  timer: TimerConfig;
  name: string;
  details: string;
  state: string;
  partyCurrent: number | null;
  partyMax: number | null;
  statusDisplay: StatusDisplay;
  largeImage: ImageRef;
  largeText: string;
  smallImage: ImageRef;
  smallText: string;
  buttons: [PresenceButton, PresenceButton];
}

export interface EditorSettings {
  hideWhenOffline: boolean;
  /** IANA timezone браузера — для local_time (полночь пользователя). */
  timezone: string;
}

export interface EditorState {
  config: PresenceConfig;
  settings: EditorSettings;
}

/** Видимость серверного пресета: private — только владелец,
 *  public — доступен всем участникам сервера (каталог «Кастомки»). */
export type PresetVisibility = "private" | "public";

export interface Preset {
  id: string;
  name: string;
  config: PresenceConfig;
  updatedAt: number;
  /** Серверные пресеты; локальные/прототипные могут не иметь поля. */
  visibility?: PresetVisibility;
}

export const MAX_PRESETS = 20;

export function defaultConfig(): PresenceConfig {
  return {
    activityType: "playing",
    platform: "desktop",
    timer: { mode: "count_up", elapsedSeconds: 0, durationSeconds: 0, endAt: "" },
    name: "",
    details: "",
    state: "",
    partyCurrent: null,
    partyMax: null,
    statusDisplay: "name",
    largeImage: { url: "", upload: null },
    largeText: "",
    smallImage: { url: "", upload: null },
    smallText: "",
    buttons: [{ label: "" }, { label: "" }],
  };
}

export function defaultSettings(): EditorSettings {
  return { hideWhenOffline: false, timezone: "" };
}

export function activityMeta(type: ActivityType) {
  return ACTIVITY_TYPES.find((a) => a.value === type) ?? ACTIVITY_TYPES[0];
}

export function imageSrc(ref: ImageRef): string {
  if (ref.upload) return ref.upload.dataUrl;
  return /^https:\/\/\S+$/i.test(ref.url.trim()) ? ref.url.trim() : "";
}

/** The Discord account signed in through the Presence Service. */
export interface DiscordUser {
  id: string;
  username: string;
  displayName: string;
  avatarUrl: string | null;
  bannerUrl: string | null;
  /** CSS color used when the user has no banner image. */
  bannerColor: string | null;
}

/** A preset shared by a server member, as returned by the Presence Service. */
export interface MemberPreset {
  id: string;
  name: string;
  author: string;
  config: PresenceConfig;
}
