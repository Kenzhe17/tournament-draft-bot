import { useState } from "react";
import { Sparkles, TriangleAlert, Type } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { copyText } from "../clipboard";
import { EMOJI_COMBOS } from "../data/emoji-combos";
import { FONT_STYLES, SAFETY_LABEL } from "../fonts";

export type TextField = "name" | "details" | "state";
export type TextTab = "combos" | "fonts";

const FIELDS: { value: TextField; label: string }[] = [
  { value: "name", label: "Название" },
  { value: "details", label: "Детали" },
  { value: "state", label: "Статус" },
];

export function TextToolsDialog({
  open,
  tab,
  values,
  onTabChange,
  onClose,
  onApply,
}: {
  open: boolean;
  tab: TextTab;
  values: Record<TextField, string>;
  onTabChange: (tab: TextTab) => void;
  onClose: () => void;
  onApply: (field: TextField, text: string) => void;
}) {
  const [field, setField] = useState<TextField>("details");
  const [custom, setCustom] = useState("");
  const fieldLabel = FIELDS.find((f) => f.value === field)?.label ?? "";
  const source = custom || values[field] || "Discord status";

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="flex max-h-[90dvh] max-w-2xl flex-col gap-4">
        <DialogHeader>
          <DialogTitle className="text-xl">Эмодзи и шрифты</DialogTitle>
          <DialogDescription className="sr-only">
            Наборы символов и стили текста для полей карточки
          </DialogDescription>
        </DialogHeader>

        <div className="grid grid-cols-2 gap-1 rounded-lg border bg-surface p-1">
          {(
            [
              ["combos", "Эмодзи-наборы", Sparkles],
              ["fonts", "Шрифты", Type],
            ] as const
          ).map(([value, label, Icon]) => (
            <button
              key={value}
              type="button"
              role="tab"
              aria-selected={tab === value}
              onClick={() => onTabChange(value)}
              className={cn(
                "flex cursor-pointer items-center justify-center gap-2 rounded-md border py-2 text-sm font-semibold transition-colors",
                tab === value
                  ? "border-primary/60 bg-accent text-foreground"
                  : "border-transparent text-muted-foreground hover:text-foreground",
              )}
            >
              <Icon className="size-4" aria-hidden />
              {label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted-foreground">
            {tab === "fonts" ? "Применить шрифт к:" : "Добавить в поле:"}
          </span>
          <div
            className="flex gap-1 rounded-lg border bg-surface p-1"
            role="group"
            aria-label="Поле"
          >
            {FIELDS.map((f) => (
              <button
                key={f.value}
                type="button"
                aria-pressed={field === f.value}
                onClick={() => setField(f.value)}
                className={cn(
                  "cursor-pointer rounded-md px-2.5 py-1 text-sm font-semibold transition-colors",
                  field === f.value ? "bg-accent text-foreground" : "text-muted-foreground",
                )}
              >
                {f.label}
              </button>
            ))}
          </div>
        </div>

        {tab === "fonts" ? (
          <>
            <div className="flex gap-2.5 rounded-lg border border-warning/30 bg-warning/10 px-3 py-2.5 text-[13px] leading-snug">
              <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
              <p>
                <strong>Некоторые шрифты могут сломаться:</strong> стилизованные буквы на части
                устройств выглядят как пустые квадраты, а Discord может скрыть карточку. Стили
                меняют только латиницу и цифры — кириллица остаётся обычной.
              </p>
            </div>
            <Input
              aria-label="Текст для стилизации"
              placeholder="Введите текст (или оставьте пустым — возьмём текст поля)…"
              value={custom}
              onChange={(e) => setCustom(e.target.value)}
            />
            <div className="-mr-2 grid min-h-0 flex-1 gap-2 overflow-y-auto pr-2 sm:grid-cols-3">
              {FONT_STYLES.map((style) => {
                const styled = style.apply(source);
                return (
                  <div key={style.id} className="rounded-lg border bg-surface/50">
                    <button
                      type="button"
                      className="block w-full cursor-pointer truncate px-3 pt-4 pb-3 text-center text-base hover:text-primary"
                      aria-label={`Применить «${style.label}» к полю «${fieldLabel}»`}
                      onClick={() => onApply(field, styled)}
                    >
                      {styled}
                    </button>
                    <div className="border-t px-3 py-2 text-[11px]">
                      <p className="truncate text-muted-foreground">{style.label}</p>
                      <div className="mt-1 flex items-center justify-between gap-2">
                        <span
                          className={cn(
                            "truncate font-semibold",
                            style.safety === "risky" &&
                              "rounded border border-warning/40 px-1 text-warning",
                          )}
                        >
                          {SAFETY_LABEL[style.safety]}
                        </span>
                        <button
                          type="button"
                          className="shrink-0 cursor-pointer text-muted-foreground hover:text-foreground"
                          aria-label={`Копировать: ${style.label}`}
                          onClick={() => copyText(styled, "Текст скопирован")}
                        >
                          Копировать
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        ) : (
          <div className="-mr-2 min-h-0 flex-1 space-y-4 overflow-y-auto pr-2">
            {EMOJI_COMBOS.map((group) => (
              <div key={group.title}>
                <p className="mb-2 text-xs font-semibold text-muted-foreground">{group.title}</p>
                <div className="flex flex-wrap gap-2">
                  {group.items.map((item) => (
                    <button
                      key={item}
                      type="button"
                      aria-label={`Добавить ${item} в поле «${fieldLabel}»`}
                      onClick={() => {
                        const current = values[field];
                        onApply(field, current ? `${current} ${item}` : item);
                      }}
                      onContextMenu={(e) => {
                        e.preventDefault();
                        void copyText(item, "Набор скопирован");
                      }}
                      className="cursor-pointer rounded-lg border bg-surface/50 px-3 py-2 text-sm transition-colors hover:border-primary/60"
                    >
                      {item}
                    </button>
                  ))}
                </div>
              </div>
            ))}
            <p className="text-xs text-muted-foreground">
              Нажмите на набор, чтобы добавить его в выбранное поле. Правый клик — скопировать.
            </p>
          </div>
        )}

        <DialogFooter className="border-t pt-4">
          <Button variant="outline" onClick={onClose}>
            Готово
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
