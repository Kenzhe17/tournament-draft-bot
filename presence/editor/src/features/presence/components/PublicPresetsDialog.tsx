import { useEffect, useState } from "react";
import { Copy, Globe, LayoutGrid } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  copyPreset,
  listPublicPresets,
  type PublicPresetItem,
  type PublicPresetListResult,
} from "../presence-api";
import { ACTIVITY_TYPES, type Preset } from "../types";

interface Row {
  id: string;
  name: string;
  author: string;
  /** ms epoch; 0 — дата неизвестна. */
  date: number;
  activityType: string;
  activityName: string;
  details: string;
  state: string;
}

const NOTICE: Record<"not_connected" | "unauthorized" | "failed", string> = {
  not_connected:
    "Публичные кастомки участников появятся здесь после подключения сервиса Райз. Пока видны только ваши публичные пресеты.",
  unauthorized:
    "Войдите через Discord, чтобы увидеть кастомки участников. Пока видны только ваши публичные пресеты.",
  failed: "Не удалось загрузить кастомки участников. Пока видны только ваши публичные пресеты.",
};

function activityHeader(activityType: string): string {
  return (ACTIVITY_TYPES.find((a) => a.value === activityType) ?? ACTIVITY_TYPES[0]).header;
}

function toRow(item: PublicPresetItem): Row {
  return {
    id: item.id,
    name: item.name,
    author: item.author,
    date: item.createdAt,
    activityType: item.preview.activityType,
    activityName: item.preview.name,
    details: item.preview.details,
    state: item.preview.state,
  };
}

/** Свои публичные пресеты — fallback, когда каталог недоступен
 *  (нет соединения/сессии): показываем read-only. */
function ownPublicRows(ownPresets: Preset[]): Row[] {
  return ownPresets
    .filter((p) => (p.visibility ?? "private") === "public")
    .map((p) => ({
      id: p.id,
      name: p.name,
      author: "Вы",
      date: 0,
      activityType: p.config.activityType,
      activityName: p.config.name,
      details: p.config.details,
      state: p.config.state,
    }));
}

export function PublicPresetsDialog({
  open,
  ownPresets,
  onClose,
  onCopied,
}: {
  open: boolean;
  ownPresets: Preset[];
  onClose: () => void;
  /** После успешного копирования — родитель обновляет «Созданное тобой». */
  onCopied: () => void;
}) {
  const [result, setResult] = useState<PublicPresetListResult | null>(null);
  const [copyingId, setCopyingId] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setResult(null);
    setCopyingId(null);
    void listPublicPresets().then((r) => {
      if (!cancelled) setResult(r);
    });
    return () => {
      cancelled = true;
    };
  }, [open]);

  const catalogOk = result?.ok === true;
  const rows: Row[] = catalogOk ? result.presets.map(toRow) : ownPublicRows(ownPresets);
  // PresetErrorCode → короткая причина для NOTICE.
  const failReason =
    result !== null && !result.ok
      ? result.error === "unauthorized"
        ? ("unauthorized" as const)
        : result.error === "network"
          ? ("not_connected" as const)
          : ("failed" as const)
      : null;

  const copy = async (row: Row) => {
    if (copyingId !== null) return;
    setCopyingId(row.id);
    try {
      const r = await copyPreset(row.id);
      if (r.ok) {
        toast.success(`«${row.name}» скопирован в «Созданное тобой»`, {
          description: "Копия приватная — примените её, когда будете готовы.",
        });
        onCopied();
      } else {
        toast.error(r.message);
      }
    } finally {
      setCopyingId(null);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="flex max-h-[90dvh] max-w-2xl flex-col gap-4">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-xl">
            <LayoutGrid className="size-5 text-primary" aria-hidden />
            Кастомки
          </DialogTitle>
          <DialogDescription>
            Публичные пресеты участников сервера. «Скопировать себе» добавит приватную копию в
            «Созданное тобой» — статус при этом не меняется.
          </DialogDescription>
        </DialogHeader>

        {result === null ? (
          <p className="text-sm text-muted-foreground">Загружаем кастомки…</p>
        ) : (
          <>
            {catalogOk || failReason === null ? null : (
              <p className="rounded-lg border bg-surface/50 px-3 py-2.5 text-[13px] text-muted-foreground">
                {NOTICE[failReason]}
              </p>
            )}
            {rows.length === 0 ? (
              <p className="rounded-lg border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
                Пока нет публичных кастомок.
              </p>
            ) : (
              <ul className="-mr-2 grid min-h-0 flex-1 gap-2 overflow-y-auto pr-2 sm:grid-cols-2">
                {rows.map((row) => (
                  <li key={row.id} className="flex flex-col rounded-lg border bg-surface/50 p-3">
                    <p className="text-[11px] font-bold tracking-wide text-primary uppercase">
                      {activityHeader(row.activityType)}
                    </p>
                    <p className="mt-1 truncate text-sm font-semibold">{row.name}</p>
                    <p className="flex items-center gap-1 truncate text-xs text-muted-foreground">
                      <Globe className="size-3 shrink-0" aria-hidden />
                      <span className="truncate">
                        {row.author}
                        {row.date > 0 ? ` · ${new Date(row.date).toLocaleDateString("ru-RU")}` : ""}
                      </span>
                    </p>
                    <div className="mt-2 flex-1 rounded-md bg-surface px-2.5 py-2 text-xs leading-snug">
                      <p className="truncate font-semibold">{row.activityName || "—"}</p>
                      <p className="truncate text-muted-foreground">{row.details}</p>
                      <p className="truncate text-muted-foreground">{row.state}</p>
                    </div>
                    <Button
                      variant="outline"
                      size="sm"
                      className="mt-3"
                      disabled={!catalogOk || copyingId !== null}
                      aria-label={`Скопировать себе пресет «${row.name}»`}
                      onClick={() => void copy(row)}
                    >
                      <Copy className="size-3.5" aria-hidden />
                      {copyingId === row.id ? "Копируем…" : "Скопировать себе"}
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}

        <DialogFooter className="border-t pt-4">
          <Button variant="outline" onClick={onClose}>
            Закрыть
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
