import { afterEach, describe, expect, it, vi } from "vitest";
import {
  apiBase,
  checkAccess,
  copyPreset,
  createPreset,
  getAutoSwitch,
  getPublicPreset,
  listPublicPresets,
  publishPresence,
  saveAutoSwitch,
  deletePreset,
  getDiscordLoginUrl,
  getEditorSession,
  listMemberPresets,
  listPresets,
  listEditorTemplates,
  updatePreset,
} from "@/features/presence/presence-api";
import { defaultConfig, defaultSettings } from "@/features/presence/types";

const jsonRes = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

const BOOSTER = {
  authenticated: true,
  user: {
    id: "111",
    username: "test",
    display_name: "Test",
    avatar_url: "/api/editor/auth/avatar",
  },
  membership: "member",
  boost: true,
  can_edit: true,
  reason: "ok",
};

afterEach(() => vi.unstubAllGlobals());

describe("apiBase", () => {
  it("derives /api/editor from the editor page path", () => {
    // jsdom default URL is http://localhost:3000/ — no /editor suffix,
    // so the fallback root prefix is used.
    expect(apiBase()).toBe("/api/editor");
    expect(getDiscordLoginUrl()).toBe("/api/editor/auth/discord");
  });
});

describe("getEditorSession", () => {
  it("maps 401 to anonymous", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(401, { detail: "unauthorized" })),
    );
    const s = await getEditorSession();
    expect(s.status).toBe("anonymous");
    expect(s.canEdit).toBe(false);
  });

  it("maps booster payload to editable session", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(200, BOOSTER)),
    );
    const s = await getEditorSession();
    expect(s.status).toBe("ready");
    expect(s.canEdit).toBe(true);
    expect(s.user?.displayName).toBe("Test");
    expect(s.user?.avatarUrl).toBe("/api/editor/auth/avatar");
  });

  it("maps no_boost to read-only session", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonRes(200, { ...BOOSTER, can_edit: false, reason: "no_boost", boost: false }),
      ),
    );
    const s = await getEditorSession();
    expect(s.status).toBe("ready");
    expect(s.canEdit).toBe(false);
    expect(s.reason).toBe("no_boost");
  });

  it("maps HTTP failure to error state", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(503, { detail: "x" })),
    );
    const s = await getEditorSession();
    expect(s.status).toBe("error");
  });

  it("maps network failure to error state", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Promise.reject(new Error("offline"))),
    );
    const s = await getEditorSession();
    expect(s.status).toBe("error");
  });
});

describe("checkAccess", () => {
  it("returns canEdit for booster", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonRes(200, { can_edit: true, reason: "ok", membership: "member", boost: true }),
      ),
    );
    expect(await checkAccess()).toEqual({ canEdit: true, reason: "ok" });
  });

  it("returns null on 401", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(401, {})),
    );
    expect(await checkAccess()).toBeNull();
  });
});

// ---------------------------------------------------------------- presets

const PRESET_ITEM = {
  id: "p-1",
  name: "Турнир",
  config: { ...defaultConfig(), name: "Игра" },
  settings: { hideWhenOffline: true },
  created_at: "2025-01-01T00:00:00+00:00",
  updated_at: "2025-01-02T00:00:00+00:00",
};

describe("listPresets", () => {
  it("parses list with count and max", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(200, { presets: [PRESET_ITEM], count: 1, max: 20 })),
    );
    const r = await listPresets();
    expect(r.ok).toBe(true);
    if (r.ok) {
      expect(r.presets).toHaveLength(1);
      expect(r.presets[0]!.name).toBe("Турнир");
      expect(r.presets[0]!.config.name).toBe("Игра");
      expect(r.presets[0]!.settings?.hideWhenOffline).toBe(true);
      expect(r.presets[0]!.updatedAt).toBeGreaterThan(0);
      expect(r.count).toBe(1);
      expect(r.max).toBe(20);
    }
  });

  it("returns empty list", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(200, { presets: [], count: 0, max: 20 })),
    );
    const r = await listPresets();
    expect(r.ok && r.presets).toEqual([]);
  });

  it("maps 401 to unauthorized", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(401, { detail: "unauthorized" })),
    );
    const r = await listPresets();
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("unauthorized");
  });

  it("maps network failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Promise.reject(new Error("offline"))),
    );
    const r = await listPresets();
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("network");
  });
});

describe("preset mutations", () => {
  it("createPreset posts name+config+settings", async () => {
    const fetchMock = vi.fn(async () => jsonRes(201, PRESET_ITEM));
    vi.stubGlobal("fetch", fetchMock);
    const r = await createPreset("Турнир", defaultConfig(), defaultSettings());
    expect(r.ok).toBe(true);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/editor/presets");
    expect(init.method).toBe("POST");
    const body = JSON.parse(String(init.body));
    expect(body.name).toBe("Турнир");
    expect(body.config).toBeDefined();
    expect(body.settings).toBeDefined();
  });

  it("createPreset maps limit_reached", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(409, { detail: "limit_reached" })),
    );
    const r = await createPreset("x", defaultConfig(), defaultSettings());
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("limit_reached");
  });

  it("createPreset maps no_boost 403", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(403, { detail: "no_boost" })),
    );
    const r = await createPreset("x", defaultConfig(), defaultSettings());
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("no_boost");
  });

  it("updatePreset sends partial update", async () => {
    const fetchMock = vi.fn(async () => jsonRes(200, PRESET_ITEM));
    vi.stubGlobal("fetch", fetchMock);
    const r = await updatePreset("p-1", { name: "Новое имя" });
    expect(r.ok).toBe(true);
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.method).toBe("PUT");
    expect(JSON.parse(String(init.body))).toEqual({ name: "Новое имя" });
  });

  it("updatePreset maps not_found for foreign preset", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(404, { detail: "not_found" })),
    );
    const r = await updatePreset("p-x", { name: "x" });
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("not_found");
  });

  it("deletePreset returns ok", async () => {
    const fetchMock = vi.fn(async () => jsonRes(200, { ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    const r = await deletePreset("p-1");
    expect(r.ok).toBe(true);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/editor/presets/p-1");
    expect(init.method).toBe("DELETE");
  });

  it("createPreset sends visibility and defaults to private", async () => {
    const fetchMock = vi.fn(async () => jsonRes(201, PRESET_ITEM));
    vi.stubGlobal("fetch", fetchMock);
    await createPreset("Турнир", defaultConfig(), defaultSettings());
    let body = JSON.parse(
      String((fetchMock.mock.calls[0] as unknown as [string, RequestInit])[1]!.body),
    );
    expect(body.visibility).toBe("private");

    await createPreset("Публичный", defaultConfig(), defaultSettings(), "public");
    body = JSON.parse(
      String((fetchMock.mock.calls[1] as unknown as [string, RequestInit])[1]!.body),
    );
    expect(body.visibility).toBe("public");
  });

  it("updatePreset sends visibility toggle", async () => {
    const fetchMock = vi.fn(async () => jsonRes(200, { ...PRESET_ITEM, visibility: "public" }));
    vi.stubGlobal("fetch", fetchMock);
    const r = await updatePreset("p-1", { visibility: "public" });
    expect(r.ok).toBe(true);
    if (r.ok) expect(r.preset.visibility).toBe("public");
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({ visibility: "public" });
  });

  it("maps invalid_visibility 422", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(422, { detail: "invalid_visibility" })),
    );
    const r = await updatePreset("p-1", { visibility: "public" });
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("invalid_visibility");
  });
});

// ------------------------------------------------- public catalog (6.3)

const PUBLIC_ITEM = {
  id: "pub-1",
  name: "Чужой пресет",
  author: "Member",
  created_at: "2025-01-01T00:00:00+00:00",
  updated_at: "2025-01-02T00:00:00+00:00",
  preview: {
    activityType: "playing",
    name: "Игра",
    details: "Детали",
    state: "Статус",
  },
};

describe("listPublicPresets", () => {
  it("parses catalog metadata + preview", async () => {
    const fetchMock = vi.fn(async () => jsonRes(200, { presets: [PUBLIC_ITEM] }));
    vi.stubGlobal("fetch", fetchMock);
    const r = await listPublicPresets();
    expect(r.ok).toBe(true);
    if (r.ok) {
      expect(r.presets).toHaveLength(1);
      const p = r.presets[0]!;
      expect(p.id).toBe("pub-1");
      expect(p.author).toBe("Member");
      expect(p.preview.name).toBe("Игра");
      expect(p.preview.details).toBe("Детали");
      expect(p.createdAt).toBeGreaterThan(0);
    }
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toBe("/api/editor/presets/public");
  });

  it("maps 403 not_member", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(403, { detail: "not_member" })),
    );
    const r = await listPublicPresets();
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("not_member");
  });

  it("maps network failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Promise.reject(new Error("offline"))),
    );
    const r = await listPublicPresets();
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("network");
  });
});

describe("getPublicPreset", () => {
  it("fetches detail by id", async () => {
    const fetchMock = vi.fn(async () =>
      jsonRes(200, { ...PRESET_ITEM, visibility: "public", author: "Member" }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const r = await getPublicPreset("pub-1");
    expect(r.ok).toBe(true);
    if (r.ok) {
      expect(r.preset.config.name).toBe("Игра");
      expect(r.preset.visibility).toBe("public");
      expect(r.preset.author).toBe("Member");
    }
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toBe("/api/editor/presets/public/pub-1");
  });

  it("maps private/404 to not_found", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(404, { detail: "not_found" })),
    );
    const r = await getPublicPreset("priv-1");
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("not_found");
  });
});

describe("copyPreset", () => {
  it("POSTs to copy endpoint and returns private copy", async () => {
    const fetchMock = vi.fn(async () => jsonRes(201, { ...PRESET_ITEM, visibility: "private" }));
    vi.stubGlobal("fetch", fetchMock);
    const r = await copyPreset("pub-1");
    expect(r.ok).toBe(true);
    if (r.ok) expect(r.preset.visibility).toBe("private");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/editor/presets/pub-1/copy");
    expect(init.method).toBe("POST");
  });

  it("maps 404 (private source) to not_found", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(404, { detail: "not_found" })),
    );
    const r = await copyPreset("priv-1");
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("not_found");
  });

  it("maps limit_reached 409", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(409, { detail: "limit_reached" })),
    );
    const r = await copyPreset("pub-1");
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("limit_reached");
  });
});

describe("listMemberPresets", () => {
  it("parses {presets:[...]} envelope", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonRes(200, {
          presets: [{ ...PRESET_ITEM, author: "Member" }],
        }),
      ),
    );
    const r = await listMemberPresets();
    expect(r.ok).toBe(true);
    if (r.ok) {
      expect(r.presets[0]!.author).toBe("Member");
      expect(r.presets[0]!.name).toBe("Турнир");
    }
  });

  it("maps 401 to unauthorized", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(401, {})),
    );
    const r = await listMemberPresets();
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.reason).toBe("unauthorized");
  });
});

describe("autoswitch API", () => {
  const AUTO = {
    enabled: true,
    timezone: "Europe/Moscow",
    rules: [{ preset_id: "p1", start: "22:00", end: "02:00", days: [0, 1, 2, 3, 4] }],
    fallback_preset_id: "p2",
    active_preset_id: "p1",
    manual_override: false,
  };

  it("getAutoSwitch parses settings", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(200, AUTO)),
    );
    const r = await getAutoSwitch();
    expect(r.ok).toBe(true);
    if (r.ok) {
      expect(r.settings.enabled).toBe(true);
      expect(r.settings.rules[0]?.start).toBe("22:00");
      expect(r.settings.fallback_preset_id).toBe("p2");
      expect(r.settings.manual_override).toBe(false);
    }
  });

  it("getAutoSwitch returns defaults on empty body", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(200, {})),
    );
    const r = await getAutoSwitch();
    // {} не проходит enabled:boolean → failed
    expect(r.ok).toBe(false);
  });

  it("getAutoSwitch maps 401 to unauthorized", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(401, { detail: "unauthorized" })),
    );
    const r = await getAutoSwitch();
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("unauthorized");
  });

  it("saveAutoSwitch PUTs update and parses response", async () => {
    const spy = vi.fn(async () => jsonRes(200, AUTO));
    vi.stubGlobal("fetch", spy);
    const r = await saveAutoSwitch({
      enabled: true,
      timezone: "Europe/Moscow",
      rules: AUTO.rules,
      fallback_preset_id: "p2",
    });
    expect(r.ok).toBe(true);
    const [url, init] = spy.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toContain("/api/editor/autoswitch");
    expect(init.method).toBe("PUT");
  });

  it("saveAutoSwitch maps invalid_rule detail", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(422, { detail: "invalid_rule" })),
    );
    const r = await saveAutoSwitch({ enabled: true });
    expect(r.ok).toBe(false);
    if (!r.ok) {
      expect(r.error).toBe("invalid_rule");
      expect(r.message).toContain("автопереключения");
    }
  });

  it("saveAutoSwitch maps network failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Promise.reject(new Error("down"))),
    );
    const r = await saveAutoSwitch({ enabled: true });
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("network");
  });
});

// ------------------------------------------------- kill switch / member gate (5.8.2)

describe("publishPresence", () => {
  it("maps kill_switch 503 to dedicated reason", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(503, { detail: "kill_switch" })),
    );
    const r = await publishPresence(defaultConfig(), defaultSettings());
    expect(r.ok).toBe(false);
    if (!r.ok) {
      expect(r.reason).toBe("kill_switch");
      expect(r.message).toContain("администратором");
    }
  });

  it("sends browser timezone inside settings", async () => {
    const fetchMock = vi.fn(async (_url: unknown, _init?: RequestInit) =>
      jsonRes(200, { state: "active", version: 1, published_version: 1 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    await publishPresence(defaultConfig(), { ...defaultSettings(), timezone: "" });
    const body = JSON.parse(String(fetchMock.mock.calls[0]![1]!.body));
    expect(typeof body.settings.timezone).toBe("string");
  });
});

describe("listMemberPresets errors", () => {
  it("maps 403 not_member to failed without data", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(403, { detail: "not_member" })),
    );
    const r = await listMemberPresets();
    expect(r).toEqual({ ok: false, reason: "failed" });
  });

  it("maps 503 check_failed to failed without data", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(503, { detail: "check_failed" })),
    );
    const r = await listMemberPresets();
    expect(r).toEqual({ ok: false, reason: "failed" });
  });
});

describe("listEditorTemplates", () => {
  it("parses official templates list", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonRes(200, {
          templates: [
            {
              id: "moonlight",
              name: "Moonlight",
              config: { ...defaultConfig(), name: "Moonlight" },
            },
          ],
        }),
      ),
    );
    const r = await listEditorTemplates();
    expect(r.ok).toBe(true);
    if (r.ok) {
      expect(r.templates).toHaveLength(1);
      expect(r.templates[0]!.id).toBe("moonlight");
      expect(r.templates[0]!.name).toBe("Moonlight");
      expect(r.templates[0]!.config.name).toBe("Moonlight");
    }
  });

  it("maps auth failure without data", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(401, { detail: "unauthorized" })),
    );
    const r = await listEditorTemplates();
    expect(r.ok).toBe(false);
  });

  it("maps network failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Promise.reject(new Error("down"))),
    );
    const r = await listEditorTemplates();
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("network");
  });
});
