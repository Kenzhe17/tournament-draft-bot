// Prototype persistence in localStorage. Production will use PostgreSQL via the Presence Service.
import { normalizeConfig, normalizeSettings } from "./normalize";
import {
  MAX_PRESETS,
  defaultConfig,
  defaultSettings,
  type EditorState,
  type Preset,
} from "./types";

const DRAFT_KEY = "riz3.presence.draft.v1";
const PRESETS_KEY = "riz3.presence.presets.v1";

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

export interface PresetStore {
  presets: Preset[];
  activeId: string | null;
}

export function loadPresets(): PresetStore {
  const raw = read(PRESETS_KEY);
  if (typeof raw !== "object" || raw === null) return { presets: [], activeId: null };
  const rec = raw as Record<string, unknown>;
  const list = Array.isArray(rec["presets"]) ? rec["presets"] : [];
  const presets: Preset[] = [];
  for (const item of list) {
    if (typeof item !== "object" || item === null) continue;
    const p = item as Record<string, unknown>;
    const id = p["id"];
    const name = p["name"];
    if (typeof id !== "string" || typeof name !== "string") continue;
    presets.push({
      id,
      name,
      config: normalizeConfig(p["config"]),
      updatedAt: typeof p["updatedAt"] === "number" ? p["updatedAt"] : 0,
    });
    if (presets.length >= MAX_PRESETS) break;
  }
  const activeId = rec["activeId"];
  return {
    presets,
    activeId:
      typeof activeId === "string" && presets.some((p) => p.id === activeId) ? activeId : null,
  };
}

export function savePresets(store: PresetStore): boolean {
  return write(PRESETS_KEY, store);
}
