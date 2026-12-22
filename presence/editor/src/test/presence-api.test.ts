import { afterEach, describe, expect, it, vi } from "vitest";
import {
  apiBase,
  checkAccess,
  getDiscordLoginUrl,
  getEditorSession,
} from "@/features/presence/presence-api";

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
    vi.stubGlobal("fetch", vi.fn(async () => jsonRes(401, { detail: "unauthorized" })));
    const s = await getEditorSession();
    expect(s.status).toBe("anonymous");
    expect(s.canEdit).toBe(false);
  });

  it("maps booster payload to editable session", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonRes(200, BOOSTER)));
    const s = await getEditorSession();
    expect(s.status).toBe("ready");
    expect(s.canEdit).toBe(true);
    expect(s.user?.displayName).toBe("Test");
    expect(s.user?.avatarUrl).toBe("/api/editor/auth/avatar");
  });

  it("maps no_boost to read-only session", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(200, { ...BOOSTER, can_edit: false, reason: "no_boost", boost: false })),
    );
    const s = await getEditorSession();
    expect(s.status).toBe("ready");
    expect(s.canEdit).toBe(false);
    expect(s.reason).toBe("no_boost");
  });

  it("maps HTTP failure to error state", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonRes(503, { detail: "x" })));
    const s = await getEditorSession();
    expect(s.status).toBe("error");
  });

  it("maps network failure to error state", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new Error("offline"))));
    const s = await getEditorSession();
    expect(s.status).toBe("error");
  });
});

describe("checkAccess", () => {
  it("returns canEdit for booster", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(200, { can_edit: true, reason: "ok", membership: "member", boost: true })),
    );
    expect(await checkAccess()).toEqual({ canEdit: true, reason: "ok" });
  });

  it("returns null on 401", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonRes(401, {})));
    expect(await checkAccess()).toBeNull();
  });
});
