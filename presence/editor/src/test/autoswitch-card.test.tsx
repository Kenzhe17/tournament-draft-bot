import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { AutoSwitchCard } from "@/features/presence/components/AutoSwitchCard";
import type { AutoSwitchSettings, AutoSwitchUpdate } from "@/features/presence/presence-api";
import { defaultConfig, type Preset } from "@/features/presence/types";

const baseSettings = (over: Partial<AutoSwitchSettings> = {}): AutoSwitchSettings => ({
  enabled: true,
  timezone: "Europe/Moscow",
  rules: [
    {
      preset_id: "11111111-1111-4111-8111-111111111111",
      start: "09:00",
      end: "18:00",
      days: [0, 1, 2, 3, 4],
    },
  ],
  fallback_preset_id: null,
  active_preset_id: null,
  manual_override: false,
  ...over,
});

const presets: Preset[] = [
  {
    id: "11111111-1111-4111-8111-111111111111",
    name: "Дневной",
    config: defaultConfig(),
    updatedAt: 1,
  },
];

describe("AutoSwitchCard", () => {
  it("allows saving disabled autoswitch after toggling off", () => {
    const onSave = vi.fn<(u: AutoSwitchUpdate) => void>();
    render(<AutoSwitchCard settings={baseSettings()} presets={presets} onSave={onSave} />);

    const save = screen.getByRole("button", { name: "Сохранить настройки" });
    expect(save).toBeDisabled();

    fireEvent.click(screen.getByRole("switch"));
    expect(save).toBeEnabled();

    fireEvent.click(save);
    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({ enabled: false, timezone: "Europe/Moscow" }),
    );
  });

  it("allows resuming manual override without editing settings", () => {
    const onSave = vi.fn<(u: AutoSwitchUpdate) => void>();
    render(
      <AutoSwitchCard
        settings={baseSettings({ manual_override: true })}
        presets={presets}
        onSave={onSave}
      />,
    );

    const resume = screen.getByRole("button", { name: "Возобновить автопереключение" });
    expect(resume).toBeEnabled();
    fireEvent.click(resume);
    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({ enabled: true, timezone: "Europe/Moscow" }),
    );
  });

  it("keeps save disabled for clean settings without manual override", () => {
    render(<AutoSwitchCard settings={baseSettings()} presets={presets} onSave={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Сохранить настройки" })).toBeDisabled();
  });
});
