import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Slider } from "@/components/ui/slider";
import { cn } from "@/lib/utils";

const SIZE = 320;
type Mode = "crop" | "fit";

function render(src: string, mode: Mode, zoom: number): Promise<string> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => {
      const canvas = document.createElement("canvas");
      canvas.width = SIZE;
      canvas.height = SIZE;
      const ctx = canvas.getContext("2d");
      if (!ctx) return reject(new Error("canvas"));
      const base =
        mode === "crop"
          ? Math.max(SIZE / img.width, SIZE / img.height) * zoom
          : Math.min(SIZE / img.width, SIZE / img.height);
      const w = img.width * base;
      const h = img.height * base;
      ctx.drawImage(img, (SIZE - w) / 2, (SIZE - h) / 2, w, h);
      resolve(canvas.toDataURL("image/webp", 0.85));
    };
    img.onerror = () => reject(new Error("image"));
    img.src = src;
  });
}

export function ImageFitDialog({
  source,
  onCancel,
  onConfirm,
}: {
  source: string | null;
  onCancel: () => void;
  onConfirm: (dataUrl: string) => void;
}) {
  const [mode, setMode] = useState<Mode>("crop");
  const [zoom, setZoom] = useState(1);
  const [busy, setBusy] = useState(false);

  const confirm = async () => {
    if (!source) return;
    setBusy(true);
    try {
      onConfirm(await render(source, mode, zoom));
      setMode("crop");
      setZoom(1);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={source !== null} onOpenChange={(o) => !o && onCancel()}>
      <DialogContent className="max-w-sm">
        <DialogHeader>
          <DialogTitle>Подготовка картинки</DialogTitle>
          <DialogDescription>
            Discord показывает квадратные картинки. Обрежьте изображение или впишите его целиком.
          </DialogDescription>
        </DialogHeader>
        <div className="mx-auto size-56 overflow-hidden rounded-xl border bg-surface">
          {source ? (
            <img
              src={source}
              alt="Предпросмотр картинки"
              className={cn("size-full", mode === "crop" ? "object-cover" : "object-contain")}
              style={mode === "crop" ? { transform: `scale(${zoom})` } : undefined}
            />
          ) : null}
        </div>
        <div className="grid grid-cols-2 gap-1 rounded-lg border bg-surface p-1">
          {(
            [
              ["crop", "Обрезать"],
              ["fit", "Вписать"],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              type="button"
              aria-pressed={mode === value}
              onClick={() => setMode(value)}
              className={cn(
                "cursor-pointer rounded-md py-1.5 text-sm font-semibold transition-colors",
                mode === value ? "bg-accent text-foreground" : "text-muted-foreground",
              )}
            >
              {label}
            </button>
          ))}
        </div>
        {mode === "crop" ? (
          <div className="space-y-2">
            <p className="text-xs text-muted-foreground">Приближение</p>
            <Slider
              aria-label="Приближение"
              min={1}
              max={3}
              step={0.05}
              value={[zoom]}
              onValueChange={(v) => setZoom(v[0] ?? 1)}
            />
          </div>
        ) : null}
        <DialogFooter>
          <Button variant="outline" onClick={onCancel}>
            Отмена
          </Button>
          <Button onClick={confirm} disabled={busy}>
            Использовать
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
