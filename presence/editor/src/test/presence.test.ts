import { describe, expect, it } from "vitest";
import { resolveTimestamps, toDiscordActivity, buildExport } from "@/features/presence/activity";
import { decodeTemplate, encodeTemplate } from "@/features/presence/share";
import { defaultConfig, defaultSettings, type PresenceConfig } from "@/features/presence/types";
import { SERVER_INVITE_URL } from "@/features/presence/server";
import { validateConfig } from "@/features/presence/validation";
import { endAtToLocalInput, localInputToIso, parseEndAtMs } from "@/features/presence/timestamps";

const base = (patch: Partial<PresenceConfig> = {}): PresenceConfig => ({
  ...defaultConfig(),
  name: "r!z3 Tournament",
  ...patch,
});

describe("Discord limits", () => {
  it("requires an activity name of 2-128 characters", () => {
    expect(validateConfig(base({ name: "" })).name).toBeDefined();
    expect(validateConfig(base({ name: "a" })).name).toBeDefined();
    expect(validateConfig(base({ name: "ab" })).name).toBeUndefined();
    expect(validateConfig(base({ name: "a".repeat(128) })).name).toBeUndefined();
    expect(validateConfig(base({ name: "a".repeat(129) })).name).toBeDefined();
  });

  it("limits details, state and hover text to 128 characters", () => {
    const long = "x".repeat(129);
    const e = validateConfig(
      base({ details: long, state: long, largeText: long, smallText: long }),
    );
    expect(e.details && e.state && e.largeText && e.smallText).toBeTruthy();
    const ok = validateConfig(base({ details: "x".repeat(128) }));
    expect(ok.details).toBeUndefined();
  });

  it("limits button labels to 32 characters", () => {
    expect(
      validateConfig(base({ buttons: [{ label: "a".repeat(33) }, { label: "" }] })).button0Label,
    ).toBeDefined();
    expect(
      validateConfig(base({ buttons: [{ label: "a".repeat(32) }, { label: "" }] })).button0Label,
    ).toBeUndefined();
  });

  it("needs party current and max together, with current not above max", () => {
    expect(validateConfig(base({ partyCurrent: 2, partyMax: null })).party).toBeDefined();
    expect(validateConfig(base({ partyCurrent: 6, partyMax: 5 })).party).toBeDefined();
    expect(validateConfig(base({ partyCurrent: 2, partyMax: 5 })).party).toBeUndefined();
  });

  it("allows the progress bar only for Listening and Watching", () => {
    const timer = {
      mode: "progress_bar" as const,
      elapsedSeconds: 10,
      durationSeconds: 60,
      endAt: "",
    };
    expect(validateConfig(base({ activityType: "playing", timer })).timer).toBeDefined();
    expect(validateConfig(base({ activityType: "listening", timer })).timer).toBeUndefined();
    expect(validateConfig(base({ activityType: "watching", timer })).timer).toBeUndefined();
    expect(resolveTimestamps(base({ activityType: "playing", timer }), 1000)).toEqual({});
  });
});

describe("Discord activity payload", () => {
  it("omits empty buttons and empty optional fields", () => {
    const a = toDiscordActivity(base(), 1_700_000_000_000);
    expect(a.buttons).toBeUndefined();
    expect(a.details).toBeUndefined();
    expect(a.party).toBeUndefined();
    expect(a.assets).toBeUndefined();
  });

  it("sends every filled button to the Райз server invite", () => {
    const a = toDiscordActivity(base({ buttons: [{ label: "" }, { label: "Заходи" }] }), 0);
    expect(a.buttons).toEqual([{ label: "Заходи", url: SERVER_INVITE_URL }]);
    expect(SERVER_INVITE_URL).toBe("https://discord.gg/r-z3-1196165488565289012");
    const both = toDiscordActivity(base({ buttons: [{ label: "Раз" }, { label: "Два" }] }), 0);
    expect(both.buttons?.map((b) => b.url)).toEqual([SERVER_INVITE_URL, SERVER_INVITE_URL]);
  });

  it("uses current/max party size and millisecond timestamps", () => {
    const anchor = 1_700_000_000_000;
    const a = toDiscordActivity(
      base({
        partyCurrent: 3,
        partyMax: 5,
        timer: { mode: "countdown", elapsedSeconds: 0, durationSeconds: 900, endAt: "" },
      }),
      anchor,
    );
    expect(a.party).toEqual({ size: [3, 5] });
    expect(a.timestamps).toEqual({ start: anchor, end: anchor + 900_000 });
  });

  it("never exports an uploaded image as a Discord asset", () => {
    const cfg = base({
      largeImage: { url: "", upload: { dataUrl: "data:image/png;base64,AAAA", fileName: "a.png" } },
    });
    const out = buildExport(cfg, defaultSettings(), 0);
    expect(out.activity.assets).toBeUndefined();
    expect(out.warnings.length).toBe(1);
    expect(JSON.stringify(out)).not.toContain("data:image");
  });
});

describe("date_countdown timezone (5.8.1)", () => {
  it("stores endAt as offset-aware ISO from datetime-local", () => {
    const iso = localInputToIso("2030-06-15T18:30");
    expect(iso).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/);
    // Обратно в input — то же локальное время (независимо от tz машины).
    expect(endAtToLocalInput(iso)).toBe("2030-06-15T18:30");
    expect(localInputToIso("")).toBe("");
    expect(endAtToLocalInput("")).toBe("");
  });

  it("parses naive legacy endAt as UTC, not browser-local", () => {
    // "2030-06-15T12:00" без offset → UTC (как backend _parse_end_at).
    expect(parseEndAtMs("2030-06-15T12:00")).toBe(Date.parse("2030-06-15T12:00:00Z"));
    // Offset-aware — абсолютный момент.
    expect(parseEndAtMs("2030-06-15T12:00:00+05:00")).toBe(Date.parse("2030-06-15T07:00:00Z"));
    expect(parseEndAtMs("2030-06-15T12:00:00Z")).toBe(Date.parse("2030-06-15T12:00:00Z"));
  });

  it("preview timestamps match published absolute instant", () => {
    const cfg = base({
      timer: {
        mode: "date_countdown",
        elapsedSeconds: 0,
        durationSeconds: 0,
        endAt: "2030-06-15T12:00:00+05:00",
      },
    });
    const ts = resolveTimestamps(cfg, 1_700_000_000_000);
    expect(ts.end).toBe(Date.parse("2030-06-15T07:00:00Z"));
    // Legacy naive — тоже UTC, консистентно с backend.
    const legacy = base({
      timer: {
        mode: "date_countdown",
        elapsedSeconds: 0,
        durationSeconds: 0,
        endAt: "2030-06-15T12:00",
      },
    });
    expect(resolveTimestamps(legacy, 0).end).toBe(Date.parse("2030-06-15T12:00:00Z"));
  });
});

describe("share links", () => {
  it("round-trips a template with Cyrillic and symbols", () => {
    const cfg = base({ details: "⚔︎ Раунд 2", state: "В команде", partyCurrent: 1, partyMax: 4 });
    expect(decodeTemplate(encodeTemplate(cfg))).toEqual(cfg);
    expect(decodeTemplate("not-valid!!")).toBeNull();
  });
});
