// Черновик редактора — localStorage. Пресеты живут на сервере
// (PostgreSQL через /api/editor/presets), localStorage — не источник истины.
import { normalizeConfig, normalizeSettings } from "./normalize";
import { defaultConfig, defaultSettings, type EditorState } from "./types";

const DRAFT_KEY = "riz3.presence.draft.v1";

function read(key: string): unknown {
  try {
    const raw = window.localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as unknown) : null;
  } catch {
    return null;
  }
}

/** Returns false when the browser refused the write (for example, storage is full). */
function write(key: string, value: unknown): boolean {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

export function loadDraft(): EditorState {
  const raw = read(DRAFT_KEY);
  if (typeof raw !== "object" || raw === null) {
    return { config: defaultConfig(), settings: defaultSettings() };
  }
  const rec = raw as Record<string, unknown>;
  return {
    config: normalizeConfig(rec["config"]),
    settings: normalizeSettings(rec["settings"]),
  };
}

export function saveDraft(state: EditorState): boolean {
  return write(DRAFT_KEY, state);
}
