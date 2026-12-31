import { useEffect, useState } from "react";
import { toast } from "sonner";
import { LayoutGrid, Users } from "lucide-react";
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

  const count = result?.ok ? result.presets.length : null;

  return (
    <Panel className="border-primary/40 bg-gradient-to-br from-primary/10 via-card to-card">
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/15 text-primary">
          <LayoutGrid className="h-5 w-5" />
        </div>
        <div className="min-w-0 flex-1">
          <h2 className="flex items-center gap-2 text-base font-semibold">
            Кастомки участников
            {count !== null && count > 0 ? (
              <span className="rounded-full bg-primary/15 px-2 py-0.5 text-xs font-medium text-primary">
                {count}
              </span>
            ) : null}
          </h2>
          <p className="mt-0.5 text-xs text-muted-foreground">
            Готовые статусы, которые другие участники сервера сделали публичными. Нажмите
            «Применить» — и статус сразу появится у вас в Discord.
          </p>
        </div>
      </div>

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
        <div className="mt-4 flex items-center gap-3 rounded-lg border border-dashed px-4 py-4">
          <Users className="h-5 w-5 shrink-0 text-muted-foreground" />
          <p className="text-sm text-muted-foreground">
            Пока пусто — сделайте свой пресет общедоступным, и он появится здесь для всех.
          </p>
        </div>
      ) : (
        <ul className="mt-4 grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
          {result.presets.map((p) => (
            <li
              key={p.id}
              className="flex flex-col rounded-lg border bg-surface/60 p-3 transition-colors hover:border-primary/50"
            >
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-semibold">{p.name}</p>
                <p className="mt-0.5 truncate text-[11px] text-muted-foreground">
                  {activityHeader(p.preview.activityType)}
                  {p.preview.name ? ` · ${p.preview.name}` : ""}
                </p>
                <p className="mt-1.5 text-[11px] text-muted-foreground">
                  {p.author ? `@${p.author}` : "Участник"} · {fmtDate(p.createdAt)}
                </p>
                <p className="mt-0.5 text-[11px] font-medium text-primary">
                  сейчас используют: {p.usageCount}
                </p>
              </div>
              <Button
                size="sm"
                className="mt-3 w-full"
                disabled={busyId !== null}
                onClick={() => void apply(p)}
              >
                {busyId === p.id ? "Применяем…" : "Применить"}
              </Button>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
