import React from "react";

export const fmt = (n: unknown) =>
  (typeof n === "number" ? n.toLocaleString("en-US") : String(n ?? "—"));

export const ts = (v?: string | null) =>
  v ? String(v).slice(0, 19).replace("T", " ") : "—";

export function KV({ k, v }: { k: string; v: React.ReactNode }) {
  return (
    <div className="cc-kv">
      <span className="cc-muted cc-small">{k}</span>
      <span className="cc-small">{v}</span>
    </div>
  );
}
