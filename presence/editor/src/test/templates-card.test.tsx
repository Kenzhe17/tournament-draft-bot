import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { TemplatesCard } from "@/features/presence/components/TemplatesCard";
import type { EditorTemplate } from "@/features/presence/presence-api";
import { defaultConfig } from "@/features/presence/types";

const template = (id: string, name: string): EditorTemplate => ({
  id,
  name,
  config: { ...defaultConfig(), name },
});

const SIXTEEN = Array.from({ length: 16 }, (_, i) => template(`t-${i}`, `Шаблон ${i}`));

describe("TemplatesCard", () => {
  it("renders exactly the templates returned by the API", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ templates: SIXTEEN }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );
    render(<TemplatesCard onApply={vi.fn()} />);
    // Имя шаблона может дублироваться в preview-строке — ждём список.
    await screen.findAllByText("Шаблон 0");
    expect(screen.getAllByText("Шаблон 15").length).toBeGreaterThan(0);
    expect(screen.getAllByRole("button", { name: /Загрузить шаблон/ })).toHaveLength(16);
  });

  it("«Загрузить» hands the full config to onApply", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ templates: [template("moonlight", "Moonlight")] }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
      ),
    );
    const onApply = vi.fn();
    render(<TemplatesCard onApply={onApply} />);
    fireEvent.click(await screen.findByRole("button", { name: "Загрузить шаблон «Moonlight»" }));
    expect(onApply).toHaveBeenCalledTimes(1);
    const t = onApply.mock.calls[0]![0] as EditorTemplate;
    expect(t.id).toBe("moonlight");
    expect(t.config.name).toBe("Moonlight");
  });

  it("shows error state with retry on failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "unauthorized" }), { status: 401 })),
    );
    render(<TemplatesCard onApply={vi.fn()} />);
    expect(await screen.findByRole("button", { name: "Повторить" })).toBeInTheDocument();
  });
});
