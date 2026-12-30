import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { PresetsCard } from "@/features/presence/components/PresetsCard";
import { defaultConfig, type Preset } from "@/features/presence/types";

const preset = (over: Partial<Preset> = {}): Preset => ({
  id: "p-1",
  name: "Турнир",
  config: defaultConfig(),
  updatedAt: 1,
  visibility: "private",
  ...over,
});

const baseProps = {
  activeId: null,
  onCreate: vi.fn(),
  onLoad: vi.fn(),
  onUpdate: vi.fn(),
  onRename: vi.fn(),
  onDelete: vi.fn(),
  onToggleVisibility: vi.fn(),
};

describe("PresetsCard", () => {
  it("renders «Созданное тобой» section", () => {
    render(<PresetsCard presets={[preset()]} {...baseProps} />);
    expect(screen.getByText("Созданное тобой")).toBeInTheDocument();
  });

  it("shows private preset with «Только для меня» active", () => {
    render(<PresetsCard presets={[preset()]} {...baseProps} />);
    const priv = screen.getByRole("button", {
      name: "Только для меня: пресет «Турнир»",
    });
    const pub = screen.getByRole("button", {
      name: "Для всех: пресет «Турнир»",
    });
    expect(priv).toHaveAttribute("aria-pressed", "true");
    expect(priv).toBeDisabled();
    expect(pub).toBeEnabled();
  });

  it("calls onToggleVisibility when switching to public", () => {
    const onToggleVisibility = vi.fn();
    render(
      <PresetsCard presets={[preset()]} {...baseProps} onToggleVisibility={onToggleVisibility} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Для всех: пресет «Турнир»" }));
    expect(onToggleVisibility).toHaveBeenCalledWith("p-1", "public");
  });

  it("calls onToggleVisibility back to private for public preset", () => {
    const onToggleVisibility = vi.fn();
    render(
      <PresetsCard
        presets={[preset({ visibility: "public" })]}
        {...baseProps}
        onToggleVisibility={onToggleVisibility}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Только для меня: пресет «Турнир»" }));
    expect(onToggleVisibility).toHaveBeenCalledWith("p-1", "private");
  });
});
