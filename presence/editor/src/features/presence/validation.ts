// Discord Rich Presence limits, expressed as field-level validation messages.
import {
  PROGRESS_BAR_TYPES,
  type ImageRef,
  type PresenceConfig,
} from "./types";
import { parseEndAtMs } from "./timestamps";

export const LIMITS = {
  nameMin: 2,
  nameMax: 128,
  text: 128,
  buttonLabel: 32,
  url: 256,
} as const;

export type FieldKey =
  | "name"
  | "details"
  | "state"
  | "party"
  | "timer"
  | "largeImage"
  | "largeText"
  | "smallImage"
  | "smallText"
  | "button0Label"
  | "button1Label";

export type Errors = Partial<Record<FieldKey, string>>;

export function isHttpsUrl(value: string): boolean {
  try {
    const u = new URL(value);
    return u.protocol === "https:" && u.hostname.includes(".");
  } catch {
    return false;
  }
}

function imageError(ref: ImageRef): string | null {
  if (ref.upload) return null;
  const url = ref.url.trim();
  if (!url) return null;
  if (!isHttpsUrl(url)) return "Нужна ссылка, которая начинается с https://";
  if (url.length > LIMITS.url) return `Не длиннее ${LIMITS.url} символов`;
  return null;
}

export function validateConfig(config: PresenceConfig): Errors {
  const e: Errors = {};
  const name = config.name.trim();
  if (!name) e.name = "Укажите название";
  else if (name.length < LIMITS.nameMin) e.name = `Минимум ${LIMITS.nameMin} символа`;
  else if (name.length > LIMITS.nameMax) e.name = `Не длиннее ${LIMITS.nameMax} символов`;

  const tooLong = `Не длиннее ${LIMITS.text} символов`;
  if (config.details.trim().length > LIMITS.text) e.details = tooLong;
  if (config.state.trim().length > LIMITS.text) e.state = tooLong;
  if (config.largeText.trim().length > LIMITS.text) e.largeText = tooLong;
  if (config.smallText.trim().length > LIMITS.text) e.smallText = tooLong;

  const cur = config.partyCurrent;
  const max = config.partyMax;
  if (cur !== null || max !== null) {
    if (cur === null || max === null) e.party = "Заполните оба поля группы или очистите оба";
    else if (cur < 1 || max < 1) e.party = "Размер группы — от 1";
    else if (cur > max) e.party = "Сейчас в группе не может быть больше максимума";
  }

  const t = config.timer;
  if (t.mode === "progress_bar") {
    if (!PROGRESS_BAR_TYPES.includes(config.activityType))
      e.timer = "Полоса прогресса работает только для «Слушает» и «Смотрит»";
    else if (t.durationSeconds <= 0) e.timer = "Укажите длительность";
    else if (t.elapsedSeconds > t.durationSeconds)
      e.timer = "Прошедшее время больше длительности";
  } else if (t.mode === "countdown" && t.durationSeconds <= 0) {
    e.timer = "Укажите длительность";
  } else if (t.mode === "date_countdown") {
    if (!t.endAt || Number.isNaN(parseEndAtMs(t.endAt))) e.timer = "Выберите дату и время";
  }

  const li = imageError(config.largeImage);
  if (li) e.largeImage = li;
  const si = imageError(config.smallImage);
  if (si) e.smallImage = si;

  config.buttons.forEach((b, i) => {
    if (b.label.trim().length > LIMITS.buttonLabel) {
      e[i === 0 ? "button0Label" : "button1Label"] =
        `Не длиннее ${LIMITS.buttonLabel} символов`;
    }
  });

  return e;
}

export function hasErrors(errors: Errors): boolean {
  return Object.keys(errors).length > 0;
}
