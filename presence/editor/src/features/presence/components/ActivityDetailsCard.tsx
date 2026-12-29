import { Clock, LayoutGrid, Sparkles, Type } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  ACTIVITY_TYPES,
  PLATFORMS,
  PROGRESS_BAR_TYPES,
  STATUS_DISPLAYS,
  TIMER_MODES,
  activityMeta,
  type ActivityType,
  type Platform,
  type PresenceConfig,
  type StatusDisplay,
  type TimerConfig,
  type TimerMode,
} from "../types";
import type { Errors } from "../validation";
import { endAtToLocalInput, localInputToIso } from "../timestamps";
import { Field, Panel, selectTriggerClass } from "./Field";

export type Tool = "combos" | "fonts" | "timestamps" | "presets";

const TOOLS: { id: Tool; label: string; icon: typeof Clock }[] = [
  { id: "combos", label: "Эмодзи", icon: Sparkles },
  { id: "fonts", label: "Шрифты", icon: Type },
  { id: "timestamps", label: "Метки времени", icon: Clock },
  { id: "presets", label: "Пресеты", icon: LayoutGrid },
];

function DurationInput({
  id,
  label,
  seconds,
  onChange,
}: {
  id: string;
  label: string;
  seconds: number;
  onChange: (seconds: number) => void;
}) {
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  const num = (v: string) => Math.max(0, Math.floor(Number(v) || 0));
  return (
    <Field label={label} htmlFor={`${id}-min`}>
      <div className="flex items-center gap-2">
        <Input
          id={`${id}-min`}
          type="number"
          min={0}
          inputMode="numeric"
          aria-label={`${label}: минуты`}
          value={minutes === 0 ? "" : minutes}
          placeholder="0"
          onChange={(e) => onChange(num(e.target.value) * 60 + rest)}
        />
        <span className="text-xs text-muted-foreground">мин</span>
        <Input
          type="number"
          min={0}
          max={59}
          inputMode="numeric"
          aria-label={`${label}: секунды`}
          value={rest === 0 ? "" : rest}
          placeholder="0"
          onChange={(e) => onChange(minutes * 60 + Math.min(59, num(e.target.value)))}
        />
        <span className="text-xs text-muted-foreground">сек</span>
      </div>
    </Field>
  );
}

export function ActivityDetailsCard({
  config,
  errors,
  patch,
  onOpenTool,
}: {
  config: PresenceConfig;
  errors: Errors;
  patch: (p: Partial<PresenceConfig>, key?: string) => void;
  onOpenTool: (tool: Tool) => void;
}) {
  const timer = config.timer;
  const setTimer = (p: Partial<TimerConfig>, key?: string) =>
    patch({ timer: { ...timer, ...p } }, key);
  const progressAllowed = PROGRESS_BAR_TYPES.includes(config.activityType);
  const party = (v: string) => (v === "" ? null : Math.max(0, Math.floor(Number(v) || 0)));
  const shown =
    (config.statusDisplay === "details" && config.details.trim()) ||
    (config.statusDisplay === "state" && config.state.trim()) ||
    config.name.trim() ||
    "…";

  return (
    <Panel>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base font-semibold">Детали активности</h2>
        <div className="flex flex-wrap gap-1.5">
          {TOOLS.map((t) => (
            <Button
              key={t.id}
              type="button"
              variant="outline"
              size="sm"
              className="bg-surface font-semibold"
              onClick={() => onOpenTool(t.id)}
            >
              <t.icon />
              {t.label}
            </Button>
          ))}
        </div>
      </div>

      <div className="mt-5 grid gap-4 sm:grid-cols-3">
        <Field label="Тип активности" htmlFor="activity-type">
          <Select
            value={config.activityType}
            onValueChange={(v) => patch({ activityType: v as ActivityType })}
          >
            <SelectTrigger id="activity-type" className={selectTriggerClass}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ACTIVITY_TYPES.map((a) => (
                <SelectItem key={a.value} value={a.value}>
                  {a.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <Field label="Значок устройства" htmlFor="platform">
          <Select value={config.platform} onValueChange={(v) => patch({ platform: v as Platform })}>
            <SelectTrigger id="platform" className={selectTriggerClass}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {PLATFORMS.map((p) => (
                <SelectItem key={p.value} value={p.value}>
                  {p.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <Field label="Таймер" htmlFor="timer-mode">
          <Select value={timer.mode} onValueChange={(v) => setTimer({ mode: v as TimerMode })}>
            <SelectTrigger id="timer-mode" className={selectTriggerClass}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {TIMER_MODES.map((m) => (
                <SelectItem
                  key={m.value}
                  value={m.value}
                  disabled={m.value === "progress_bar" && !progressAllowed}
                >
                  {m.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
      </div>

      {timer.mode === "custom_elapsed" ||
      timer.mode === "countdown" ||
      timer.mode === "progress_bar" ||
      timer.mode === "date_countdown" ? (
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          {timer.mode === "countdown" || timer.mode === "progress_bar" ? (
            <DurationInput
              id="timer-duration"
              label="Длительность"
              seconds={timer.durationSeconds}
              onChange={(s) => setTimer({ durationSeconds: s }, "timer-duration")}
            />
          ) : null}
          {timer.mode === "custom_elapsed" || timer.mode === "progress_bar" ? (
            <DurationInput
              id="timer-elapsed"
              label="Уже прошло"
              seconds={timer.elapsedSeconds}
              onChange={(s) => setTimer({ elapsedSeconds: s }, "timer-elapsed")}
            />
          ) : null}
          {timer.mode === "date_countdown" ? (
            <Field label="Дата и время окончания" htmlFor="timer-end">
              <Input
                id="timer-end"
                type="datetime-local"
                value={endAtToLocalInput(timer.endAt)}
                onChange={(e) =>
                  setTimer({ endAt: localInputToIso(e.target.value) }, "timer-end")
                }
              />
            </Field>
          ) : null}
        </div>
      ) : null}
      {errors.timer ? (
        <p role="alert" className="mt-2 text-xs text-destructive">
          {errors.timer}
        </p>
      ) : !progressAllowed ? (
        <p className="mt-2 text-xs text-muted-foreground">
          Полоса прогресса доступна только для типов «Слушает» и «Смотрит».
        </p>
      ) : null}

      <div className="mt-4 space-y-4">
        <Field label="Название" htmlFor="name" required error={errors.name}>
          <Input
            id="name"
            value={config.name}
            maxLength={200}
            placeholder="Название активности"
            aria-invalid={Boolean(errors.name)}
            onChange={(e) => patch({ name: e.target.value }, "name")}
          />
        </Field>
        <Field label="Детали" htmlFor="details" error={errors.details}>
          <Input
            id="details"
            value={config.details}
            maxLength={200}
            placeholder="Первая строка под названием"
            aria-invalid={Boolean(errors.details)}
            onChange={(e) => patch({ details: e.target.value }, "details")}
          />
        </Field>
        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="Статус" htmlFor="state" error={errors.state}>
            <Input
              id="state"
              value={config.state}
              maxLength={200}
              placeholder="Вторая строка"
              aria-invalid={Boolean(errors.state)}
              onChange={(e) => patch({ state: e.target.value }, "state")}
            />
          </Field>
          <Field label="В группе сейчас" htmlFor="party-current">
            <Input
              id="party-current"
              type="number"
              min={0}
              inputMode="numeric"
              placeholder="0"
              value={config.partyCurrent ?? ""}
              aria-invalid={Boolean(errors.party)}
              onChange={(e) => patch({ partyCurrent: party(e.target.value) }, "party-current")}
            />
          </Field>
          <Field label="Максимум в группе" htmlFor="party-max">
            <Input
              id="party-max"
              type="number"
              min={0}
              inputMode="numeric"
              placeholder="0"
              value={config.partyMax ?? ""}
              aria-invalid={Boolean(errors.party)}
              onChange={(e) => patch({ partyMax: party(e.target.value) }, "party-max")}
            />
          </Field>
        </div>
        {errors.party ? (
          <p role="alert" className="-mt-2 text-xs text-destructive">
            {errors.party}
          </p>
        ) : null}
        <div className="grid items-end gap-x-4 gap-y-2 sm:grid-cols-2">
          <Field label="Показывать в списке участников" htmlFor="status-display">
            <Select
              value={config.statusDisplay}
              onValueChange={(v) => patch({ statusDisplay: v as StatusDisplay })}
            >
              <SelectTrigger id="status-display" className={selectTriggerClass}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {STATUS_DISPLAYS.map((s) => (
                  <SelectItem key={s.value} value={s.value}>
                    {s.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <p className="truncate pb-2.5 text-xs text-muted-foreground">
            В списке: {activityMeta(config.activityType).verb} {shown}
          </p>
        </div>
      </div>
    </Panel>
  );
}
