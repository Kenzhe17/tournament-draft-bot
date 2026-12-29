// Builds the Discord-shaped activity payload and the exported JSON document.
import {
  ACTIVITY_TYPES,
  PROGRESS_BAR_TYPES,
  STATUS_DISPLAYS,
  type EditorSettings,
  type ImageRef,
  type PresenceConfig,
} from "./types";
import { serverInviteUrl } from "./server";
import { parseEndAtMs } from "./timestamps";
import { isHttpsUrl } from "./validation";

export interface ResolvedTimestamps {
  start?: number;
  end?: number;
}

/** Timestamps in Unix milliseconds, relative to `anchor` (the moment the status starts). */
export function resolveTimestamps(config: PresenceConfig, anchor: number): ResolvedTimestamps {
  const t = config.timer;
  switch (t.mode) {
    case "count_up":
      return { start: anchor };
    case "custom_elapsed":
      return { start: anchor - t.elapsedSeconds * 1000 };
    case "countdown":
      return t.durationSeconds > 0
        ? { start: anchor, end: anchor + t.durationSeconds * 1000 }
        : {};
    case "date_countdown": {
      const end = parseEndAtMs(t.endAt);
      return Number.isNaN(end) ? {} : { start: anchor, end };
    }
    case "progress_bar": {
      if (!PROGRESS_BAR_TYPES.includes(config.activityType) || t.durationSeconds <= 0) return {};
      const start = anchor - t.elapsedSeconds * 1000;
      return { start, end: start + t.durationSeconds * 1000 };
    }
    case "local_time": {
      const d = new Date(anchor);
      d.setHours(0, 0, 0, 0);
      return { start: d.getTime() };
    }
    case "off":
      return {};
  }
}

export interface DiscordActivity {
  name: string;
  type: number;
  platform: string;
  status_display_type: number;
  buttons?: { label: string; url: string }[];
  details?: string;
  state?: string;
  timestamps?: ResolvedTimestamps;
  party?: { size: [number, number] };
  assets?: {
    large_image?: string;
    large_text?: string;
    small_image?: string;
    small_text?: string;
  };
}

function assetUrl(ref: ImageRef): string | null {
  if (ref.upload) return null;
  const url = ref.url.trim();
  return isHttpsUrl(url) ? url : null;
}

export function toDiscordActivity(config: PresenceConfig, anchor: number): DiscordActivity {
  const type = ACTIVITY_TYPES.find((a) => a.value === config.activityType)?.discord ?? 0;
  const display = STATUS_DISPLAYS.find((s) => s.value === config.statusDisplay)?.discord ?? 0;
  const activity: DiscordActivity = {
    name: config.name.trim(),
    type,
    platform: config.platform,
    status_display_type: display,
  };
  const details = config.details.trim();
  const state = config.state.trim();
  if (details) activity.details = details;
  if (state) activity.state = state;

  const ts = resolveTimestamps(config, anchor);
  if (ts.start !== undefined || ts.end !== undefined) activity.timestamps = ts;

  if (config.partyCurrent !== null && config.partyMax !== null) {
    activity.party = { size: [config.partyCurrent, config.partyMax] };
  }

  const assets: NonNullable<DiscordActivity["assets"]> = {};
  const large = assetUrl(config.largeImage);
  const small = assetUrl(config.smallImage);
  if (large) {
    assets.large_image = large;
    if (config.largeText.trim()) assets.large_text = config.largeText.trim();
  }
  if (small) {
    assets.small_image = small;
    if (config.smallText.trim()) assets.small_text = config.smallText.trim();
  }
  if (Object.keys(assets).length > 0) activity.assets = assets;

  // Members type labels only; every button leads to the server invite. Without an invite
  // link Discord cannot show a button, so buttons are omitted.
  const invite = serverInviteUrl();
  const labels = buttonLabels(config);
  if (invite && labels.length > 0) {
    activity.buttons = labels.map((label) => ({ label, url: invite }));
  }

  return activity;
}

/** Config without embedded image data, safe to copy or put in a link. */
export function portableConfig(config: PresenceConfig) {
  const strip = (ref: ImageRef) => ({
    url: ref.upload ? "" : ref.url.trim(),
    upload: null,
    ...(ref.upload ? { pendingUpload: ref.upload.fileName } : {}),
  });
  return {
    ...config,
    largeImage: strip(config.largeImage),
    smallImage: strip(config.smallImage),
  };
}

/** Non-empty button labels, in order. */
export function buttonLabels(config: PresenceConfig): string[] {
  return config.buttons.map((b) => b.label.trim()).filter(Boolean);
}

export function buildExport(config: PresenceConfig, settings: EditorSettings, anchor: number) {
  const warnings: string[] = [];
  if (config.largeImage.upload || config.smallImage.upload) {
    warnings.push(
      "Uploaded images are stored only in this browser. They must be hosted by the backend before Discord can display them, so they are omitted from `activity.assets`.",
    );
  }
  const labels = buttonLabels(config);
  if (labels.length > 0 && !serverInviteUrl()) {
    warnings.push(
      "The server invite link is not set yet (SERVER_INVITE_URL). Discord requires an HTTPS URL per button, so buttons are omitted from `activity`.",
    );
  }
  return {
    schemaVersion: 2,
    config: portableConfig(config),
    settings,
    activity: toDiscordActivity(config, anchor),
    buttonLabels: labels,
    warnings,
  };
}
