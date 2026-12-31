import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  getPublicPreset,
  listPublicPresets,
  publishPresence,
  type PublicPresetItem,
  type PublicPresetListResult,
} from "../presence-api";
import { ACTIVITY_TYPES, type EditorSettings, type PresenceConfig } from "../types";
import { Panel } from "./Field";

function activityHeader(activityType: string): string {
  return (ACTIVITY_TYPES.find((a) => a.value === activityType) ?? ACTIVITY_TYPES[0]).header;
}

function fmtDate(ms: number): string {
  if (!ms) return "";
  return new Date(ms).toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
}

/** Постоянная панель «Кастомки участников»: публичные пресеты всех
 *  пользователей с автором, датой создания и счётчиком применений.
 *  «Применить» разворачивает конфиг как Custom Presence с атрибуцией
 *  источника (usage_count на backend). */
export function PublicPresetsPanel({
  settings,
  onApplied,
  reloadKey = null,
}: {
  settings: EditorSettings;
  onApplied?: () => void;
  reloadKey?: string | null;
}) {
  const [result, setResult] = useState<PublicPresetListResult | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setResult(null);
    void listPublicPresets().then((r) => {
      if (!cancelled) setResult(r);
    });
    return () => {
      cancelled = true;
    };
  }, [reloadKey, nonce]);

  const apply = async (item: PublicPresetItem) => {
    if (busyId) return;
    setBusyId(item.id);
    try {
      const full = await getPublicPreset(item.id);
      if (!full.ok) {
        toast.error(full.message || "Не удалось загрузить кастомку");
        return;
      }
      const config = (full.preset?.config ?? null) as PresenceConfig | null;
      if (!config) {
        toast.error("Кастомка повреждена");
        return;
      }
      const presetSettings =
        (full.preset as { settings?: EditorSettings } | undefined)?.settings ?? settings;
      const r = await publishPresence(config, presetSettings, item.id);
      if (r.ok) {
        toast.success(`Статус «${item.name}» применён`);
        onApplied?.();
      } else {
        toast.error(r.message || "Не удалось применить статус");
      }
    } finally {
      setBusyId(null);
    }
  };

  return (
    <Panel>
      <h2 className="text-base font-semibold">
        Кастомки участников{" "}
        <span className="text-sm font-normal text-muted-foreground">
          {result?.ok ? result.presets.length : ""}
        </span>
      </h2>
      <p className="mt-2 text-xs text-muted-foreground">
        Публичные оформления, созданные другими участниками сервера. «Применить» ставит статус как
        есть.
      </p>

      {result === null ? (
        <p className="mt-4 text-sm text-muted-foreground">Загружаем кастомки…</p>
      ) : !result.ok ? (
        <div className="mt-4 rounded-lg border border-dashed px-4 py-6 text-center">
          <p className="text-sm text-muted-foreground">{result.message}</p>
          <Button
            variant="outline"
            size="sm"
            className="mt-3"
            onClick={() => setNonce((n) => n + 1)}
          >
            Повторить
          </Button>
        </div>
      ) : result.presets.length === 0 ? (
        <p className="mt-4 rounded-lg border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
          Публичных кастомок пока нет — сделайте свой пресет общедоступным.
        </p>
      ) : (
        <ul className="mt-4 space-y-2">
          {result.presets.map((p) => (
            <li key={p.id} className="rounded-lg border bg-surface/50 p-2.5">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="truncate text-sm font-semibold">{p.name}</p>
                  <p className="mt-0.5 text-[11px] text-muted-foreground">
                    {activityHeader(p.preview.activityType)}
                    {p.preview.name ? ` · ${p.preview.name}` : ""}
                  </p>
                  <p className="mt-1 text-[11px] text-muted-foreground">
                    {p.author ? `@${p.author}` : "Участник"} · {fmtDate(p.createdAt)}
                    {p.usageCount > 0 ? ` · используют: ${p.usageCount}` : ""}
                  </p>
                </div>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busyId !== null}
                  onClick={() => void apply(p)}
                >
                  {busyId === p.id ? "Применяем…" : "Применить"}
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
