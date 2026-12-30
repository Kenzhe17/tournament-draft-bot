import { useEffect, useState } from "react";
import { Clock, Copy } from "lucide-react";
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
import { copyText } from "../clipboard";
import { buildTimestampFormats, toLocalInput } from "../timestamps";

const QUICK: { label: string; get: () => Date }[] = [
  { label: "Сейчас", get: () => new Date() },
  { label: "+15 мин", get: () => new Date(Date.now() + 15 * 60_000) },
  { label: "+1 час", get: () => new Date(Date.now() + 3_600_000) },
  {
    label: "Сегодня в полночь",
    get: () => {
      const d = new Date();
      d.setHours(24, 0, 0, 0);
      return d;
    },
  },
  {
    label: "Завтра",
    get: () => {
      const d = new Date();
      d.setDate(d.getDate() + 1);
      return d;
    },
  },
  { label: "+7 дней", get: () => new Date(Date.now() + 7 * 86_400_000) },
  { label: "Новый год", get: () => new Date(new Date().getFullYear() + 1, 0, 1) },
];

export function TimestampsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [value, setValue] = useState("");
  useEffect(() => {
    if (open) setValue(toLocalInput(new Date()));
  }, [open]);

  const date = new Date(value);
  const valid = value !== "" && !Number.isNaN(date.getTime());
  const formats = valid ? buildTimestampFormats(date, new Date()) : [];

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="flex max-h-[90dvh] max-w-xl flex-col gap-4">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-xl">
            <Clock className="size-5 text-primary" aria-hidden />
            Метки времени Discord
          </DialogTitle>
          <DialogDescription>
            Выберите дату и время и скопируйте тег{" "}
            <code className="rounded bg-surface px-1 font-mono text-primary">{"<t:…>"}</code> для
            сообщений и объявлений. Discord покажет его каждому в своём часовом поясе.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-2">
          <label htmlFor="ts-date" className="block text-[13px] font-medium text-muted-foreground">
            Дата и время (ваш часовой пояс)
          </label>
          <Input
            id="ts-date"
            type="datetime-local"
            step={1}
            value={value}
            onChange={(e) => setValue(e.target.value)}
          />
          <div className="flex flex-wrap gap-1.5">
            {QUICK.map((q) => (
              <Button
                key={q.label}
                variant="outline"
                size="sm"
                className="bg-surface"
                onClick={() => setValue(toLocalInput(q.get()))}
              >
                {q.label}
              </Button>
            ))}
          </div>
        </div>

        <ul className="-mr-2 min-h-0 flex-1 space-y-2 overflow-y-auto pr-2">
          {valid ? null : (
            <li className="text-sm text-destructive" role="alert">
              Выберите дату и время.
            </li>
          )}
          {formats.map((f) => (
            <li
              key={f.label}
              className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 rounded-lg border bg-surface/50 px-3 py-2.5"
            >
              <div className="min-w-0">
                <p className="truncate text-sm font-semibold">{f.preview}</p>
                <p className="mt-0.5 truncate text-xs text-muted-foreground">
                  {f.label}{" "}
                  <code className="rounded bg-surface px-1 font-mono text-primary">{f.tag}</code>
                </p>
              </div>
              <Button
                variant="outline"
                size="sm"
                aria-label={`Копировать: ${f.label}`}
                onClick={() => copyText(f.tag, "Метка скопирована")}
              >
                <Copy />
                Копировать
              </Button>
            </li>
          ))}
        </ul>

        <DialogFooter className="border-t pt-4">
          <Button variant="outline" onClick={onClose}>
            Закрыть
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
