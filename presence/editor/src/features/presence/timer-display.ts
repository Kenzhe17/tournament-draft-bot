import type { ResolvedTimestamps } from "./activity";
import type { TimerMode } from "./types";

export function formatClock(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const p = (n: number) => String(n).padStart(2, "0");
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h > 0 ? `${p(h)}:${p(m)}:${p(s % 60)}` : `${p(m)}:${p(s % 60)}`;
}

export type TimerView =
  | { kind: "none" }
  | { kind: "text"; text: string }
  | { kind: "progress"; elapsed: string; total: string; ratio: number };

export function timerView(mode: TimerMode, ts: ResolvedTimestamps, now: number): TimerView {
  if (mode === "off") return { kind: "none" };
  if (mode === "progress_bar") {
    if (ts.start === undefined || ts.end === undefined) return { kind: "none" };
    const total = (ts.end - ts.start) / 1000;
    const elapsed = Math.min(total, Math.max(0, (now - ts.start) / 1000));
    return {
      kind: "progress",
      elapsed: formatClock(elapsed),
      total: formatClock(total),
      ratio: total > 0 ? elapsed / total : 0,
    };
  }
  if (ts.end !== undefined) {
    return { kind: "text", text: `${formatClock((ts.end - now) / 1000)} осталось` };
  }
  if (ts.start !== undefined) {
    const clock = formatClock((now - ts.start) / 1000);
    return { kind: "text", text: mode === "local_time" ? clock : `${clock} прошло` };
  }
  return { kind: "none" };
}
