import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PublicPresetsDialog } from "@/features/presence/components/PublicPresetsDialog";
import { defaultConfig, type Preset } from "@/features/presence/types";

const jsonRes = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

const CATALOG_ITEM = {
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

const ownPublic: Preset = {
  id: "own-1",
  name: "Мой публичный",
  config: defaultConfig(),
  updatedAt: 1,
  visibility: "public",
};

afterEach(() => vi.unstubAllGlobals());

describe("PublicPresetsDialog", () => {
  it("lists catalog presets with author and date", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(200, { presets: [CATALOG_ITEM] })),
    );
    render(<PublicPresetsDialog open ownPresets={[]} onClose={vi.fn()} onCopied={vi.fn()} />);
    expect(await screen.findByText("Чужой пресет")).toBeInTheDocument();
    expect(screen.getByText(/Member/)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Скопировать себе пресет «Чужой пресет»" }),
    ).toBeEnabled();
  });

  it("copy calls copy endpoint, does not apply, refreshes own list", async () => {
    const fetchMock = vi.fn(async (url: unknown) => {
      const u = String(url);
      if (u.endsWith("/presets/public")) {
        return jsonRes(200, { presets: [CATALOG_ITEM] });
      }
      if (u.endsWith("/presets/pub-1/copy")) {
        return jsonRes(201, {
          id: "copy-1",
          name: "Чужой пресет",
          config: defaultConfig(),
          settings: null,
          created_at: "2025-01-03T00:00:00+00:00",
          updated_at: "2025-01-03T00:00:00+00:00",
          visibility: "private",
        });
      }
      return jsonRes(404, {});
    });
    vi.stubGlobal("fetch", fetchMock);
    const onCopied = vi.fn();
    render(<PublicPresetsDialog open ownPresets={[]} onClose={vi.fn()} onCopied={onCopied} />);
    const btn = await screen.findByRole("button", {
      name: "Скопировать себе пресет «Чужой пресет»",
    });
    fireEvent.click(btn);
    await waitFor(() => expect(onCopied).toHaveBeenCalledTimes(1));
    const urls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(urls.some((u) => u.endsWith("/presets/pub-1/copy"))).toBe(true);
    // Копирование не загружает пресет в редактор — только copy endpoint.
    expect(urls.every((u) => !u.includes("/presence"))).toBe(true);
  });

  it("shows own public presets read-only when catalog unavailable", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonRes(403, { detail: "not_member" })),
    );
    render(
      <PublicPresetsDialog open ownPresets={[ownPublic]} onClose={vi.fn()} onCopied={vi.fn()} />,
    );
    expect(await screen.findByText("Мой публичный")).toBeInTheDocument();
    // Без каталога копировать нельзя — backend всё равно не даст.
    expect(
      screen.getByRole("button", { name: "Скопировать себе пресет «Мой публичный»" }),
    ).toBeDisabled();
  });
});
