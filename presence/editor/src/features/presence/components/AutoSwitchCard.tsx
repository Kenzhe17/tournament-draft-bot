import { useEffect, useMemo, useState } from "react";
import { ArrowDown, ArrowUp, Plus, TimerReset, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";
import type { AutoSwitchRule, AutoSwitchSettings, AutoSwitchUpdate } from "../presence-api";
import type { Preset } from "../types";
import { Field, Panel, selectTriggerClass } from "./Field";

const MAX_RULES = 10;

const DAY_LABELS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"] as const;

const TIMEZONES = [
  "Europe/Kaliningrad",
  "Europe/Moscow",
  "Europe/Samara",
  "Asia/Yekaterinburg",
  "Asia/Omsk",
  "Asia/Novosibirsk",
  "Asia/Krasnoyarsk",
  "Asia/Irkutsk",
  "Asia/Yakutsk",
  "Asia/Vladivostok",
  "Asia/Almaty",
  "Asia/Tashkent",
  "Europe/Minsk",
  "Europe/Kyiv",
  "UTC",
] as const;

function browserTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

function newRule(): AutoSwitchRule {
  return { preset_id: "", start: "09:00", end: "18:00", days: [0, 1, 2, 3, 4] };
}

function ToggleRow({
  id,
  title,
  description,
  checked,
  onChange,
}: {
  id: string;
  title: string;
  description: string;
  checked: boolean;
  onChange: (v: boolean) => void;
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
    </div>
  );
}

export function AutoSwitchCard({
  settings,
  presets,
  busy = false,
  error = null,
  onSave,
}: {
  settings: AutoSwitchSettings;
  presets: Preset[];
  busy?: boolean;
  error?: string | null;
  onSave: (update: AutoSwitchUpdate) => void;
}) {
  const [enabled, setEnabled] = useState(settings.enabled);
  const [timezone, setTimezone] = useState(settings.timezone);
  const [rules, setRules] = useState<AutoSwitchRule[]>(settings.rules);
  const [fallback, setFallback] = useState<string>(settings.fallback_preset_id ?? "");

  // Серверные настройки — источник истины; локальный черновик
  // пересинхронизируется после каждой загрузки/сохранения.
  useEffect(() => {
    setEnabled(settings.enabled);
    setTimezone(settings.timezone);
    setRules(settings.rules);
    setFallback(settings.fallback_preset_id ?? "");
  }, [settings]);

  const presetName = useMemo(() => {
    const map = new Map(presets.map((p) => [p.id, p.name]));
    return (id: string) => map.get(id) ?? "Пресет удалён";
  }, [presets]);

  const tzOptions = useMemo(() => {
    const opts: string[] = [...TIMEZONES];
    if (timezone && !opts.includes(timezone)) {
      opts.unshift(timezone);
    }
    return opts;
  }, [timezone]);

  const patchRule = (i: number, patch: Partial<AutoSwitchRule>) =>
    setRules((prev) => prev.map((r, j) => (j === i ? { ...r, ...patch } : r)));

  const moveRule = (i: number, dir: -1 | 1) =>
    setRules((prev) => {
      const j = i + dir;
      if (j < 0 || j >= prev.length) return prev;
      const next = [...prev];
      const a = next[i];
      const b = next[j];
      if (a === undefined || b === undefined) return prev;
      next[i] = b;
      next[j] = a;
      return next;
    });

  const dirty =
    enabled !== settings.enabled ||
    timezone !== settings.timezone ||
    fallback !== (settings.fallback_preset_id ?? "") ||
    JSON.stringify(rules) !== JSON.stringify(settings.rules);

  const save = () =>
    onSave({
      enabled,
      timezone,
      rules,
      fallback_preset_id: fallback || null,
    });

  return (
    <Panel>
      <ToggleRow
        id="autoswitch-enabled"
        title="Автопереключение пресетов"
        description="По расписанию Discord-статус сам меняется на другой сохранённый пресет."
        checked={enabled}
        onChange={(v) => {
          setEnabled(v);
          if (v && timezone === "UTC" && rules.length === 0) {
            setTimezone(browserTimezone());
          }
        }}
      />

      {settings.manual_override ? (
        <p className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
          Автопереключение приостановлено: вы вручную сохранили или остановили статус.
          Сохраните настройки ниже, чтобы возобновить.
        </p>
      ) : null}

      {enabled ? (
        <div className="mt-4 space-y-4">
          <Field label="Часовой пояс" note="время в правилах — по этому поясу">
            <Select value={timezone} onValueChange={setTimezone}>
              <SelectTrigger className={selectTriggerClass}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {tzOptions.map((tz) => (
                  <SelectItem key={tz} value={tz}>
                    {tz}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

          {rules.length === 0 ? (
            <p className="rounded-lg border border-dashed px-4 py-4 text-center text-sm text-muted-foreground">
              Правил пока нет — будет использоваться пресет по умолчанию, если он выбран.
            </p>
          ) : (
            <ul className="space-y-3">
              {rules.map((rule, i) => (
                <li key={i} className="rounded-lg border bg-surface/50 p-3">
                  <div className="flex items-center justify-between gap-2">
                    <p className="text-[11px] font-bold tracking-wide text-primary uppercase">
                      Правило {i + 1}
                      {i === 0 ? " · высший приоритет" : ""}
                    </p>
                    <div className="flex items-center gap-1">
                      <Button
                        variant="ghost"
                        size="icon"
                        className="size-7"
                        aria-label="Выше приоритет"
                        disabled={busy || i === 0}
                        onClick={() => moveRule(i, -1)}
                      >
                        <ArrowUp className="size-3.5" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon"
                        className="size-7"
                        aria-label="Ниже приоритет"
                        disabled={busy || i === rules.length - 1}
                        onClick={() => moveRule(i, 1)}
                      >
                        <ArrowDown className="size-3.5" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon"
                        className="size-7 text-destructive"
                        aria-label="Удалить правило"
                        disabled={busy}
                        onClick={() => setRules((prev) => prev.filter((_, j) => j !== i))}
                      >
                        <Trash2 className="size-3.5" />
                      </Button>
                    </div>
                  </div>

                  <div className="mt-2 grid gap-2 sm:grid-cols-2">
                    <Field label="Пресет">
                      <Select
                        value={rule.preset_id}
                        onValueChange={(v) => patchRule(i, { preset_id: v })}
                      >
                        <SelectTrigger className={selectTriggerClass}>
                          <SelectValue placeholder="Выберите пресет" />
                        </SelectTrigger>
                        <SelectContent>
                          {presets.map((p) => (
                            <SelectItem key={p.id} value={p.id}>
                              {p.name}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </Field>
                    <div className="grid grid-cols-2 gap-2">
                      <Field label="С">
                        <Input
                          type="time"
                          value={rule.start}
                          onChange={(e) => patchRule(i, { start: e.target.value })}
                        />
                      </Field>
                      <Field label="До">
                        <Input
                          type="time"
                          value={rule.end}
                          onChange={(e) => patchRule(i, { end: e.target.value })}
                        />
                      </Field>
                    </div>
                  </div>

                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {DAY_LABELS.map((label, d) => {
                      const on = rule.days.includes(d);
                      return (
                        <button
                          key={d}
                          type="button"
                          aria-pressed={on}
                          disabled={busy}
                          onClick={() =>
                            patchRule(i, {
                              days: on
                                ? rule.days.filter((x) => x !== d)
                                : [...rule.days, d].sort((a, b) => a - b),
                            })
                          }
                          className={cn(
                            "h-7 cursor-pointer rounded-md border px-2 text-xs font-semibold transition-colors",
                            on
                              ? "border-primary bg-primary/15 text-primary"
                              : "bg-surface text-muted-foreground hover:text-foreground",
                          )}
                        >
                          {label}
                        </button>
                      );
                    })}
                  </div>
                </li>
              ))}
            </ul>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              className="bg-surface"
              disabled={busy || rules.length >= MAX_RULES || presets.length === 0}
              onClick={() => setRules((prev) => [...prev, newRule()])}
            >
              <Plus />
              Добавить правило
            </Button>
            <span className="text-xs text-muted-foreground">
              Интервал через полночь: «с» позже «до» — например, 22:00–02:00.
            </span>
          </div>

          <Field
            label="Пресет по умолчанию"
            note="применяется, когда ни одно правило не подходит; «Нет» — оставить текущий"
          >
            <Select
              value={fallback || "__none__"}
              onValueChange={(v) => setFallback(v === "__none__" ? "" : v)}
            >
              <SelectTrigger className={selectTriggerClass}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="__none__">Нет</SelectItem>
                {presets.map((p) => (
                  <SelectItem key={p.id} value={p.id}>
                    {p.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

        </div>
      ) : (
        <p className="mt-3 text-xs text-muted-foreground">
          Автопереключение выключено — Discord-статус не будет меняться по расписанию.
        </p>
      )}

      {error ? (
        <p role="alert" className="mt-3 text-xs text-destructive">
          {error}
        </p>
      ) : null}

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <Button
          className="font-semibold"
          disabled={busy || (!dirty && !settings.manual_override)}
          onClick={save}
        >
          <TimerReset />
          {settings.manual_override && !dirty
            ? "Возобновить автопереключение"
            : "Сохранить настройки"}
        </Button>
        {settings.active_preset_id ? (
          <span className="text-xs text-muted-foreground">
            Сейчас применён: {presetName(settings.active_preset_id)}
          </span>
        ) : null}
      </div>
    </Panel>
  );
}
