import { useEffect, useRef, useState } from "react";
import {
  Copy,
  Eraser,
  Paperclip,
  Redo2,
  Save,
  Share2,
  Square,
  Trash2,
  Undo2,
  Upload,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import {
  type EditorSettings,
  type ImageRef,
  type PresenceButton,
  type PresenceConfig,
} from "../types";
import type { Errors } from "../validation";
import {
  deleteImage,
  IMAGE_MESSAGES,
  listImages,
  uploadImage,
  type EditorImage,
} from "../presence-api";
import { Field, Panel } from "./Field";
import { ImageFitDialog } from "./ImageFitDialog";

const MAX_FILE_BYTES = 5 * 1024 * 1024;
const ACCEPTED_TYPES = ["image/png", "image/jpeg", "image/webp"];

/** dataURL → Blob для multipart upload.
 *  НЕ через fetch(dataUrl): CSP connect-src 'self' блокирует data:-URL,
 *  поэтому декодируем base64 вручную. */
function dataUrlToBlob(dataUrl: string): Blob {
  const comma = dataUrl.indexOf(",");
  const header = dataUrl.slice(0, comma);
  const mime = /data:([^;,]+)/.exec(header)?.[1] || "image/webp";
  const bin = atob(dataUrl.slice(comma + 1));
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return new Blob([bytes], { type: mime });
}

function ImageRow({
  id,
  label,
  hoverLabel,
  image,
  text,
  imageError,
  textError,
  onImage,
  onText,
  onUpload,
}: {
  id: string;
  label: string;
  hoverLabel: string;
  image: ImageRef;
  text: string;
  imageError: string | undefined;
  textError: string | undefined;
  onImage: (ref: ImageRef, key?: string) => void;
  onText: (text: string) => void;
  /** Загрузить подготовленный dataURL на сервер; вернуть hosted URL
   *  или null при ошибке (прогресс 0..1 через onProgress). */
  onUpload: (
    dataUrl: string,
    fileName: string,
    onProgress: (fraction: number) => void,
  ) => Promise<string | null>;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState<{ src: string; name: string } | null>(null);
  const [uploadPct, setUploadPct] = useState<number | null>(null);

  const pick = (file: File | undefined) => {
    if (!file) return;
    if (file.type && !ACCEPTED_TYPES.includes(file.type)) {
      toast.error("Поддерживаются только PNG, JPEG и WebP");
      return;
    }
    if (file.size > MAX_FILE_BYTES) {
      toast.error("Файл больше 5 МБ");
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") setPending({ src: reader.result, name: file.name });
    };
    reader.onerror = () => toast.error("Не удалось прочитать файл");
    reader.readAsDataURL(file);
  };

  return (
    <div className="grid gap-4 sm:grid-cols-2">
      <Field label={label} htmlFor={`${id}-url`} error={imageError}>
        <div className="flex gap-2">
          {image.upload ? (
            <div className="flex h-10 min-w-0 flex-1 items-center gap-2 rounded-lg border bg-surface px-2">
              <img
                src={image.upload.dataUrl}
                alt=""
                className="size-7 shrink-0 rounded-md object-cover"
              />
              <span className="min-w-0 flex-1 truncate text-sm">
                <Paperclip className="mr-1 inline size-3 text-muted-foreground" />
                {image.upload.fileName}
              </span>
              <button
                type="button"
                aria-label={`Убрать файл: ${label}`}
                className="shrink-0 cursor-pointer rounded p-1 text-muted-foreground hover:text-foreground"
                onClick={() => onImage({ url: image.url, upload: null })}
              >
                <X className="size-4" />
              </button>
            </div>
          ) : (
            <Input
              id={`${id}-url`}
              type="url"
              inputMode="url"
              placeholder="https://…"
              value={image.url}
              aria-invalid={Boolean(imageError)}
              onChange={(e) => onImage({ url: e.target.value, upload: null }, `${id}-url`)}
            />
          )}
          <input
            ref={fileRef}
            type="file"
            accept="image/png,image/jpeg,image/webp"
            className="hidden"
            aria-label={`Файл: ${label}`}
            onChange={(e) => {
              pick(e.target.files?.[0]);
              e.target.value = "";
            }}
          />
          <Button
            type="button"
            variant="outline"
            className="h-10 shrink-0 bg-surface font-semibold"
            onClick={() => fileRef.current?.click()}
            disabled={uploadPct !== null}
          >
            <Upload />
            {uploadPct !== null ? `Загрузка ${Math.round(uploadPct * 100)}%` : "Загрузить"}
          </Button>
        </div>
      </Field>
      <Field label={hoverLabel} htmlFor={`${id}-text`} error={textError}>
        <Input
          id={`${id}-text`}
          value={text}
          maxLength={200}
          placeholder="Подсказка при наведении"
          aria-invalid={Boolean(textError)}
          onChange={(e) => onText(e.target.value)}
        />
      </Field>
      <ImageFitDialog
        source={pending?.src ?? null}
        onCancel={() => setPending(null)}
        onConfirm={(dataUrl) => {
          const name = pending?.name ?? "image";
          setPending(null);
          setUploadPct(0);
          void onUpload(dataUrl, name, setUploadPct).then((url) => {
            setUploadPct(null);
            if (url) onImage({ url, upload: null });
          });
        }}
      />
    </div>
  );
}

function ToggleRow({
  id,
  title,
  description,
  checked,
  onChange,
  children,
}: {
  id: string;
  title: string;
  description: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  children?: React.ReactNode;
}) {
  return (
    <div className="rounded-lg border bg-surface/50 px-4 py-3">
      <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-4">
        <div className="min-w-0">
          <label htmlFor={id} className="block text-sm font-semibold">
            {title}
          </label>
          <p className="text-xs text-muted-foreground">{description}</p>
        </div>
        <Switch id={id} checked={checked} onCheckedChange={onChange} />
      </div>
      {children}
    </div>
  );
}

export function ImagesButtonsCard({
  config,
  settings,
  errors,
  canUndo,
  canRedo,
  presenceState = null,
  presenceBusy = false,
  patch,
  patchSettings,
  actions,
}: {
  config: PresenceConfig;
  settings: EditorSettings;
  errors: Errors;
  canUndo: boolean;
  canRedo: boolean;
  presenceState?: string | null;
  presenceBusy?: boolean;
  patch: (p: Partial<PresenceConfig>, key?: string) => void;
  patchSettings: (p: Partial<EditorSettings>, key?: string) => void;
  actions: {
    save: () => void;
    stop: () => void;
    undo: () => void;
    redo: () => void;
    clear: () => void;
    share: () => void;
    copyJson: () => void;
  };
}) {
  const setButton = (index: 0 | 1, p: Partial<PresenceButton>, key: string) => {
    const [b0, b1] = config.buttons;
    patch({ buttons: index === 0 ? [{ ...b0, ...p }, b1] : [b0, { ...b1, ...p }] }, key);
  };
  const labelErrors = [errors.button0Label, errors.button1Label];

  // Загруженные на сервер изображения: список, выбор, удаление.
  const [images, setImages] = useState<EditorImage[]>([]);
  const [imagesBusy, setImagesBusy] = useState(false);

  const refreshImages = () => {
    setImagesBusy(true);
    void listImages()
      .then(setImages)
      .finally(() => setImagesBusy(false));
  };
  useEffect(() => {
    refreshImages();
  }, []);

  const handleUpload = async (
    dataUrl: string,
    fileName: string,
    onProgress: (fraction: number) => void,
  ): Promise<string | null> => {
    try {
      const blob = dataUrlToBlob(dataUrl);
      const res = await uploadImage(blob, fileName || "image", onProgress);
      if (!res.ok) {
        toast.error(res.message);
        return null;
      }
      toast.success("Изображение загружено");
      refreshImages();
      return res.image.url;
    } catch {
      toast.error(IMAGE_MESSAGES.network);
      return null;
    }
  };

  const handleDeleteImage = async (img: EditorImage) => {
    const reason = await deleteImage(img.id);
    if (reason) {
      toast.error(IMAGE_MESSAGES[reason]);
      return;
    }
    // Убрать мёртвые ссылки из текущей (ещё не сохранённой) конфигурации.
    if (config.largeImage.url === img.url) {
      patch({ largeImage: { url: "", upload: null } }, "large-image-url");
    }
    if (config.smallImage.url === img.url) {
      patch({ smallImage: { url: "", upload: null } }, "small-image-url");
    }
    setImages((xs) => xs.filter((x) => x.id !== img.id));
    toast.success("Изображение удалено");
  };

  return (
    <Panel>
      <h2 className="text-base font-semibold">Картинки и кнопки</h2>
      <p className="mt-1 text-xs text-muted-foreground">
        Неквадратные файлы можно обрезать или вписать в квадрат 1:1, чтобы Discord показывал их
        аккуратно.
      </p>

      <div className="mt-5 space-y-4">
        <ImageRow
          id="large-image"
          label="Большая картинка"
          hoverLabel="Подсказка большой картинки"
          image={config.largeImage}
          text={config.largeText}
          imageError={errors.largeImage}
          textError={errors.largeText}
          onImage={(ref, key) => patch({ largeImage: ref }, key)}
          onText={(t) => patch({ largeText: t }, "large-text")}
          onUpload={handleUpload}
        />
        <ImageRow
          id="small-image"
          label="Маленький значок в углу"
          hoverLabel="Подсказка маленького значка"
          image={config.smallImage}
          text={config.smallText}
          imageError={errors.smallImage}
          textError={errors.smallText}
          onImage={(ref, key) => patch({ smallImage: ref }, key)}
          onText={(t) => patch({ smallText: t }, "small-text")}
          onUpload={handleUpload}
        />

        {images.length > 0 ? (
          <div className="rounded-lg border bg-surface/50 px-4 py-3">
            <p className="text-sm font-semibold">Загруженные изображения</p>
            <p className="mt-0.5 text-xs text-muted-foreground">
              Подставьте сохранённый файл в статус кнопками «Большая» / «Маленькая».
            </p>
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
              {images.map((img) => (
                <div key={img.id} className="rounded-lg border bg-surface p-2">
                  <img
                    src={img.url}
                    alt={img.fileName}
                    loading="lazy"
                    className="h-16 w-full rounded-md object-cover"
                  />
                  <p
                    className="mt-1 truncate text-[11px] text-muted-foreground"
                    title={img.fileName}
                  >
                    {img.fileName}
                  </p>
                  <div className="mt-1.5 flex gap-1">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="h-7 flex-1 px-1 text-[11px]"
                      onClick={() => {
                        patch({ largeImage: { url: img.url, upload: null } }, "large-image-url");
                        toast.success("Подставлено в большую картинку");
                      }}
                    >
                      Большая
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="h-7 flex-1 px-1 text-[11px]"
                      onClick={() => {
                        patch({ smallImage: { url: img.url, upload: null } }, "small-image-url");
                        toast.success("Подставлено в маленький значок");
                      }}
                    >
                      Маленькая
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="h-7 px-2 text-destructive hover:bg-destructive/10 hover:text-destructive"
                      disabled={imagesBusy}
                      aria-label={`Удалить ${img.fileName}`}
                      onClick={() => void handleDeleteImage(img)}
                    >
                      <Trash2 className="size-3.5" />
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : null}

        <div className="grid gap-4 sm:grid-cols-2">
          {([0, 1] as const).map((i) => (
            <Field
              key={i}
              label={`Текст кнопки ${i + 1}`}
              note="(обычный текст)"
              htmlFor={`button-${i}-label`}
              error={labelErrors[i]}
            >
              <Input
                id={`button-${i}-label`}
                value={config.buttons[i].label}
                maxLength={64}
                placeholder={i === 0 ? "Зайти на сервер" : "Наш Discord"}
                aria-invalid={Boolean(labelErrors[i])}
                onChange={(e) => setButton(i, { label: e.target.value }, `button-${i}-label`)}
              />
            </Field>
          ))}
        </div>
        <p className="-mt-2 text-xs text-muted-foreground">Обе кнопки ведут на сервер Райз.</p>

        <ToggleRow
          id="hide-offline"
          title="Скрывать, когда не в сети"
          description="Статус ставится на паузу, когда Discord закрыт."
          checked={settings.hideWhenOffline}
          onChange={(v) => patchSettings({ hideWhenOffline: v })}
        />
      </div>

      <div className="mt-5 border-t pt-5">
        <Button
          className="h-12 w-full text-[15px] font-semibold"
          onClick={actions.save}
          disabled={presenceBusy}
        >
          <Save />
          Сохранить
        </Button>
        <p className="mt-2 text-center text-xs text-muted-foreground">
          {presenceState === "active"
            ? "Статус активен в Discord."
            : presenceState === "publishing"
              ? "Публикуем статус…"
              : presenceState === "failed"
                ? "Последняя публикация не удалась — нажмите ещё раз."
                : presenceState === "boost_lost"
                  ? "Публикация приостановлена: вы не состоите на сервере r!z3."
                  : presenceState === "paused_offline"
                    ? "Статус на паузе — вы офлайн. Возобновится автоматически."
                    : "Сохраняет пресет и устанавливает его как активный статус."}
        </p>
        <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-3">
          <Button
            variant="outline"
            className="bg-surface"
            onClick={actions.undo}
            disabled={!canUndo}
          >
            <Undo2 />
            Отменить
          </Button>
          <Button
            variant="outline"
            className="bg-surface"
            onClick={actions.redo}
            disabled={!canRedo}
          >
            <Redo2 />
            Повторить
          </Button>
          <Button variant="outline" className="bg-surface" onClick={actions.clear}>
            <Eraser />
            Очистить всё
          </Button>
          <Button variant="outline" className="bg-surface" onClick={actions.share}>
            <Share2 />
            Поделиться
          </Button>
          <Button variant="outline" className="bg-surface" onClick={actions.copyJson}>
            <Copy />
            Копировать JSON
          </Button>
          {presenceState === "active" ||
          presenceState === "failed" ||
          presenceState === "paused_offline" ? (
            <Button
              variant="outline"
              className="border-destructive/40 text-destructive hover:bg-destructive/10 hover:text-destructive"
              onClick={actions.stop}
              disabled={presenceBusy}
            >
              <Square />
              Остановить статус
            </Button>
          ) : null}
        </div>
      </div>
    </Panel>
  );
}
