import { useState } from "react";
import { Gamepad2, Pencil, Plus } from "lucide-react";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { MAX_PRESETS, activityMeta, imageSrc, type Preset } from "../types";
import { Panel } from "./Field";

export function PresetsCard({
  presets,
  activeId,
  max = MAX_PRESETS,
  busy = false,
  onCreate,
  onLoad,
  onUpdate,
  onRename,
  onDelete,
}: {
  presets: Preset[];
  activeId: string | null;
  max?: number;
  busy?: boolean;
  onCreate: () => void;
  onLoad: (id: string) => void;
  onUpdate: (id: string) => void;
  onRename: (id: string) => void;
  onDelete: (id: string) => void;
}) {
  const [deleting, setDeleting] = useState<Preset | null>(null);

  return (
    <Panel>
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-base font-semibold">
          Сохранённые пресеты{" "}
          <span className="text-sm font-normal text-muted-foreground">
            {presets.length}/{max}
          </span>
        </h2>
        <Button
          variant="outline"
          size="sm"
          className="bg-surface font-semibold"
          onClick={onCreate}
          disabled={busy || presets.length >= max}
        >
          <Plus />
          Новый
        </Button>
      </div>
      <p className="mt-2 text-xs text-muted-foreground">
        Сохраняются в вашем аккаунте r!z3 и доступны с любого устройства.
      </p>

      {presets.length === 0 ? (
        <p className="mt-4 rounded-lg border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
          Пока нет пресетов. Настройте карточку и нажмите «Сохранить пресет».
        </p>
      ) : (
        <ul className="mt-4 space-y-2">
          {presets.map((p) => {
            const thumb = imageSrc(p.config.largeImage);
            const active = p.id === activeId;
            return (
              <li
                key={p.id}
                className={cn(
                  "rounded-lg border bg-surface/50 p-2.5",
                  active && "border-primary/60",
                )}
              >
                <div className="flex items-center gap-2.5">
                  {thumb ? (
                    <img src={thumb} alt="" className="size-9 shrink-0 rounded-md object-cover" />
                  ) : (
                    <div className="flex size-9 shrink-0 items-center justify-center rounded-md bg-accent text-muted-foreground">
                      <Gamepad2 className="size-4" aria-hidden />
                    </div>
                  )}
                  <div className="min-w-0 flex-1">
                    <p className="text-[11px] font-bold tracking-wide text-primary uppercase">
                      {activityMeta(p.config.activityType).header}
                      {active ? <span className="text-muted-foreground"> · открыт</span> : null}
                    </p>
                    <p className="truncate text-sm font-semibold">{p.name}</p>
                    {p.updatedAt > 0 ? (
                      <p className="text-[11px] text-muted-foreground">
                        Обновлён {new Date(p.updatedAt).toLocaleDateString("ru-RU")}
                      </p>
                    ) : null}
                  </div>
                  <button
                    type="button"
                    aria-label={`Переименовать пресет «${p.name}»`}
                    className="shrink-0 cursor-pointer rounded p-1.5 text-muted-foreground hover:text-foreground"
                    onClick={() => onRename(p.id)}
                    disabled={busy}
                  >
                    <Pencil className="size-4" />
                  </button>
                </div>
                <div className="mt-2 grid grid-cols-3 gap-1.5">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => onLoad(p.id)}
                    disabled={busy}
                  >
                    Загрузить
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => onUpdate(p.id)}
                    disabled={busy}
                  >
                    Обновить
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    className="border-destructive/40 text-destructive hover:bg-destructive/10 hover:text-destructive"
                    onClick={() => setDeleting(p)}
                    disabled={busy}
                  >
                    Удалить
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <AlertDialog open={deleting !== null} onOpenChange={(o) => !o && setDeleting(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Удалить пресет?</AlertDialogTitle>
            <AlertDialogDescription>
              Пресет «{deleting?.name}» будет удалён из этого браузера. Вернуть его не получится.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Отмена</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                if (deleting) onDelete(deleting.id);
                setDeleting(null);
              }}
            >
              Удалить
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Panel>
  );
}
