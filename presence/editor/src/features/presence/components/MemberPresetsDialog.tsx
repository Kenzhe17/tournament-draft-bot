import { useEffect, useState } from "react";
import { LayoutGrid } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { listMemberPresets, type MemberPresetsResult } from "../presence-api";
import { activityMeta, type PresenceConfig, type Preset } from "../types";

interface Row {
  id: string;
  name: string;
  author: string;
  config: PresenceConfig;
}

const NOTICE: Record<"not_connected" | "unauthorized" | "failed", string> = {
  not_connected:
    "Пресеты других участников появятся здесь после подключения сервиса Райз. Пока видны только ваши пресеты из этого браузера.",
  unauthorized:
    "Войдите через Discord, чтобы увидеть пресеты участников. Пока видны только ваши пресеты из этого браузера.",
  failed:
    "Не удалось загрузить пресеты участников. Пока видны только ваши пресеты из этого браузера.",
};

export function MemberPresetsDialog({
  open,
  ownPresets,
  onClose,
  onApply,
}: {
  open: boolean;
  ownPresets: Preset[];
  onClose: () => void;
  onApply: (config: PresenceConfig, name: string) => void;
}) {
  const [result, setResult] = useState<MemberPresetsResult | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setResult(null);
    void listMemberPresets().then((r) => {
      if (!cancelled) setResult(r);
    });
    return () => {
      cancelled = true;
    };
  }, [open]);

  const rows: Row[] = result?.ok
    ? result.presets
    : ownPresets.map((p) => ({ id: p.id, name: p.name, author: "Вы", config: p.config }));

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="flex max-h-[90dvh] max-w-2xl flex-col gap-4">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-xl">
            <LayoutGrid className="size-5 text-primary" aria-hidden />
            Пресеты участников
          </DialogTitle>
          <DialogDescription>
            Сюда попадают пресеты всех участников сервера. Выбранный пресет заменит текущие поля
            редактора — это можно отменить кнопкой «Отменить».
          </DialogDescription>
        </DialogHeader>

        {result === null ? (
          <p className="text-sm text-muted-foreground">Загружаем пресеты…</p>
        ) : (
          <>
            {result.ok ? null : (
              <p className="rounded-lg border bg-surface/50 px-3 py-2.5 text-[13px] text-muted-foreground">
                {NOTICE[result.reason]}
              </p>
            )}
            {rows.length === 0 ? (
              <p className="rounded-lg border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
                Пока нет ни одного пресета.
              </p>
            ) : (
              <ul className="-mr-2 grid min-h-0 flex-1 gap-2 overflow-y-auto pr-2 sm:grid-cols-2">
                {rows.map((row) => (
                  <li key={row.id} className="flex flex-col rounded-lg border bg-surface/50 p-3">
                    <p className="text-[11px] font-bold tracking-wide text-primary uppercase">
                      {activityMeta(row.config.activityType).header}
                    </p>
                    <p className="mt-1 truncate text-sm font-semibold">{row.name}</p>
                    {row.author ? (
                      <p className="truncate text-xs text-muted-foreground">Автор: {row.author}</p>
                    ) : null}
                    <div className="mt-2 flex-1 rounded-md bg-surface px-2.5 py-2 text-xs leading-snug">
                      <p className="truncate font-semibold">{row.config.name || "—"}</p>
                      <p className="truncate text-muted-foreground">{row.config.details}</p>
                      <p className="truncate text-muted-foreground">{row.config.state}</p>
                    </div>
                    <Button
                      variant="outline"
                      size="sm"
                      className="mt-3"
                      aria-label={`Применить пресет «${row.name}»`}
                      onClick={() => onApply(row.config, row.name)}
                    >
                      Применить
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
