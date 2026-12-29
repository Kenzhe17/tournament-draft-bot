import { useEffect, useState } from "react";
import { BookOpen, Gamepad2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { listEditorTemplates, type EditorTemplate, type TemplateListResult } from "../presence-api";
import { activityMeta, imageSrc } from "../types";
import { Panel } from "./Field";

/** Раздел «Шаблоны»: 16 официальных шаблонов сервиса.
 *  «Загрузить» переносит конфигурацию в редактор — пользовательский
 *  пресет при этом не создаётся. */
export function TemplatesCard({
  onApply,
  reloadKey = null,
}: {
  onApply: (template: EditorTemplate) => void;
  /** Смена сессии (user.id) — перезапрашиваем каталог. */
  reloadKey?: string | null;
}) {
  const [result, setResult] = useState<TemplateListResult | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setResult(null);
    void listEditorTemplates().then((r) => {
      if (!cancelled) setResult(r);
    });
    return () => {
      cancelled = true;
    };
  }, [reloadKey, nonce]);

  return (
    <Panel>
      <h2 className="text-base font-semibold">
        Шаблоны{" "}
        <span className="text-sm font-normal text-muted-foreground">
          {result?.ok ? result.templates.length : ""}
        </span>
      </h2>
      <p className="mt-2 text-xs text-muted-foreground">
        Официальные шаблоны r!z3. «Загрузить» подставит настройки в редактор — статус при этом не
        меняется.
      </p>

      {result === null ? (
        <p className="mt-4 text-sm text-muted-foreground">Загружаем шаблоны…</p>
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
      ) : result.templates.length === 0 ? (
        <p className="mt-4 rounded-lg border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
          Шаблоны пока недоступны.
        </p>
      ) : (
        <ul className="mt-4 space-y-2">
          {result.templates.map((t) => {
            const thumb = imageSrc(t.config.largeImage);
            return (
              <li key={t.id} className="rounded-lg border bg-surface/50 p-2.5">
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
                      {activityMeta(t.config.activityType).header}
                    </p>
                    <p className="truncate text-sm font-semibold">{t.name}</p>
                    {t.config.name || t.config.details || t.config.state ? (
                      <p className="truncate text-[11px] text-muted-foreground">
                        {[t.config.name, t.config.details, t.config.state]
                          .filter(Boolean)
                          .join(" · ")}
                      </p>
                    ) : null}
                  </div>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  className="mt-2 w-full"
                  aria-label={`Загрузить шаблон «${t.name}»`}
                  onClick={() => onApply(t)}
                >
                  <BookOpen className="size-3.5" aria-hidden />
                  Загрузить
                </Button>
              </li>
            );
          })}
        </ul>
      )}
    </Panel>
  );
}
