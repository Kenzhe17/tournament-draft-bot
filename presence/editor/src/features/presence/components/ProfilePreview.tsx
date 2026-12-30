import { useEffect, useState } from "react";
import { Gamepad2, Monitor, Smartphone, UserRound } from "lucide-react";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { timerView } from "../timer-display";
import {
  activityMeta,
  imageSrc,
  type DiscordUser,
  type Platform,
  type PresenceConfig,
} from "../types";
import { buttonLabels, resolveTimestamps } from "../activity";
import { serverInviteUrl } from "../server";
import { Panel } from "./Field";

type Device = "pc" | "phone";

function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);
  return now;
}

function PlatformIcon({ platform }: { platform: Platform }) {
  const Icon =
    platform === "desktop"
      ? Monitor
      : platform === "ios" || platform === "android"
        ? Smartphone
        : Gamepad2;
  return <Icon className="size-3.5" aria-hidden />;
}

function Avatar({ user, className }: { user: DiscordUser | null; className?: string }) {
  if (user?.avatarUrl) {
    return (
      <img
        src={user.avatarUrl}
        alt={`Аватар ${user.displayName}`}
        className={cn("rounded-full bg-secondary object-cover", className)}
      />
    );
  }
  return (
    <div
      className={cn(
        "flex items-center justify-center rounded-full bg-secondary text-muted-foreground",
        className,
      )}
      aria-hidden
    >
      <UserRound className="size-1/2" />
    </div>
  );
}

function WithHover({ text, children }: { text: string; children: React.ReactElement }) {
  if (!text.trim()) return children;
  return (
    <Tooltip>
      <TooltipTrigger asChild>{children}</TooltipTrigger>
      <TooltipContent>{text.trim()}</TooltipContent>
    </Tooltip>
  );
}

function ActivityCard({
  config,
  anchor,
  now,
  compact,
}: {
  config: PresenceConfig;
  anchor: number;
  now: number;
  compact: boolean;
}) {
  const meta = activityMeta(config.activityType);
  const large = imageSrc(config.largeImage);
  const small = imageSrc(config.smallImage);
  const timer = timerView(config.timer.mode, resolveTimestamps(config, anchor), now);
  const hasParty = config.partyCurrent !== null && config.partyMax !== null;
  const state = [
    config.state.trim(),
    hasParty ? `(${config.partyCurrent} из ${config.partyMax})` : "",
  ]
    .filter(Boolean)
    .join(" ");
  const buttons = buttonLabels(config);
  const invite = serverInviteUrl();
  const img = compact ? "size-14" : "size-16";

  return (
    <div className="rounded-lg border bg-card p-3" data-testid="activity-card">
      <div className="flex items-center justify-between gap-2 text-[11px] font-bold tracking-wide text-muted-foreground uppercase">
        <span>{meta.header}</span>
        <PlatformIcon platform={config.platform} />
      </div>
      <div className="mt-2.5 flex gap-3">
        <div className={cn("relative shrink-0", img)}>
          <WithHover text={config.largeText}>
            {large ? (
              <img
                src={large}
                alt="Большая картинка"
                className="size-full rounded-lg bg-preview-banner object-cover"
              />
            ) : (
              <div className="flex size-full items-center justify-center rounded-lg bg-preview-banner text-muted-foreground">
                <Gamepad2 className="size-6" aria-hidden />
              </div>
            )}
          </WithHover>
          {small ? (
            <WithHover text={config.smallText}>
              <img
                src={small}
                alt="Маленький значок"
                className="absolute -right-1.5 -bottom-1.5 size-6 rounded-full border-2 border-card bg-preview-banner object-cover"
              />
            </WithHover>
          ) : null}
        </div>
        <div className="min-w-0 flex-1 text-[13px] leading-snug">
          <p className="truncate text-sm font-bold">
            {config.name.trim() || "Название активности"}
          </p>
          {config.details.trim() ? <p className="truncate">{config.details.trim()}</p> : null}
          {state ? <p className="truncate">{state}</p> : null}
          {timer.kind === "text" ? (
            <p className="mt-0.5 truncate font-mono text-xs text-success" data-testid="timer">
              {timer.text}
            </p>
          ) : null}
        </div>
      </div>
      {timer.kind === "progress" ? (
        <div className="mt-3 flex items-center gap-2 font-mono text-[11px] text-muted-foreground">
          <span>{timer.elapsed}</span>
          <div
            className="h-1 flex-1 overflow-hidden rounded-full bg-accent"
            role="progressbar"
            aria-label="Прогресс"
            aria-valuenow={Math.round(timer.ratio * 100)}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <div
              className="h-full rounded-full bg-foreground"
              style={{ width: `${timer.ratio * 100}%` }}
            />
          </div>
          <span>{timer.total}</span>
        </div>
      ) : null}
      {buttons.length > 0 ? (
        <div className="mt-3 space-y-1.5">
          {buttons.map((label, i) =>
            invite ? (
              <a
                key={i}
                href={invite}
                target="_blank"
                rel="noreferrer noopener"
                className="block truncate rounded-md bg-secondary px-3 py-1.5 text-center text-[13px] font-semibold transition-colors hover:bg-accent"
              >
                {label}
              </a>
            ) : (
              <span
                key={i}
                className="block truncate rounded-md bg-secondary px-3 py-1.5 text-center text-[13px] font-semibold"
              >
                {label}
              </span>
            ),
          )}
        </div>
      ) : null}
    </div>
  );
}

function ProfileCard({
  user,
  ...props
}: {
  user: DiscordUser | null;
  config: PresenceConfig;
  anchor: number;
  now: number;
  compact: boolean;
}) {
  const bannerHeight = props.compact ? "h-16" : "h-24";
  return (
    <div className="overflow-hidden rounded-xl border bg-preview">
      {user?.bannerUrl ? (
        <img
          src={user.bannerUrl}
          alt="Баннер профиля"
          className={cn("w-full object-cover", bannerHeight)}
        />
      ) : (
        <div
          className={cn("bg-preview-banner", bannerHeight)}
          style={user?.bannerColor ? { backgroundColor: user.bannerColor } : undefined}
        />
      )}
      <div className="px-4 pb-4">
        <div className="relative -mt-9 w-fit">
          <Avatar user={user} className="size-[72px] border-4 border-preview" />
          <span className="absolute right-1 bottom-1 size-4 rounded-full border-[3px] border-preview bg-success" />
        </div>
        <p className="mt-2 truncate text-lg leading-tight font-bold" data-testid="profile-name">
          {user ? user.displayName : "Ваш ник"}
        </p>
        <p className="truncate text-sm text-muted-foreground">
          {user ? user.username : "ваш юзернейм"}
        </p>
        {user ? null : (
          <p className="mt-1 text-xs text-muted-foreground">
            Баннер, аватар и ник появятся после входа через Discord.
          </p>
        )}
        <div className="mt-3">
          <ActivityCard {...props} />
        </div>
      </div>
    </div>
  );
}

export function ProfilePreview({
  config,
  anchor,
  user,
}: {
  config: PresenceConfig;
  anchor: number;
  user: DiscordUser | null;
}) {
  const [device, setDevice] = useState<Device>("pc");
  const now = useNow();
  const meta = activityMeta(config.activityType);
  const shownKey =
    config.statusDisplay === "details" && config.details.trim()
      ? "details"
      : config.statusDisplay === "state" && config.state.trim()
        ? "state"
        : "name";
  const shownText =
    shownKey === "details"
      ? config.details.trim()
      : shownKey === "state"
        ? config.state.trim()
        : config.name.trim() || "Название активности";
  const shownLabel =
    shownKey === "details" ? "детали" : shownKey === "state" ? "статус" : "название";

  return (
    <Panel>
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-base font-semibold">Предпросмотр профиля</h2>
        <div
          className="flex gap-1 rounded-lg border bg-surface p-1"
          role="group"
          aria-label="Устройство"
        >
          {(
            [
              ["pc", "ПК", Monitor],
              ["phone", "Телефон", Smartphone],
            ] as const
          ).map(([value, label, Icon]) => (
            <button
              key={value}
              type="button"
              aria-pressed={device === value}
              onClick={() => setDevice(value)}
              className={cn(
                "flex cursor-pointer items-center gap-1.5 rounded-md px-2.5 py-1 text-sm font-semibold transition-colors",
                device === value
                  ? "bg-accent text-foreground"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              <Icon className="size-4" aria-hidden />
              {label}
            </button>
          ))}
        </div>
      </div>

      <TooltipProvider delayDuration={150}>
        <div className="mt-5 flex justify-center">
          {device === "pc" ? (
            <div className="w-full max-w-[340px]" data-testid="preview-pc">
              <ProfileCard user={user} config={config} anchor={anchor} now={now} compact={false} />
            </div>
          ) : (
            <div
              className="w-full max-w-[290px] rounded-[2.25rem] border-4 border-accent bg-background p-2"
              data-testid="preview-phone"
            >
              <div className="flex items-center justify-between px-5 pt-1 pb-2 text-[11px] font-semibold text-muted-foreground">
                <span>9:41</span>
                <span className="h-4 w-16 rounded-full bg-accent" />
                <span>5G</span>
              </div>
              <div className="overflow-hidden rounded-[1.6rem]">
                <ProfileCard user={user} config={config} anchor={anchor} now={now} compact />
              </div>
              <div className="mx-auto mt-2 mb-1 h-1 w-24 rounded-full bg-accent" />
            </div>
          )}
        </div>
      </TooltipProvider>

      <div className="mx-auto mt-5 max-w-[360px]">
        <div className="flex items-center justify-between text-xs text-muted-foreground">
          <span>В списке участников</span>
          <span>Показано: {shownLabel}</span>
        </div>
        <div
          className="mt-1.5 flex items-center gap-2.5 rounded-lg border bg-surface px-2.5 py-2"
          data-testid="member-row"
        >
          <div className="relative shrink-0">
            <Avatar user={user} className="size-8" />
            <span className="absolute -right-0.5 -bottom-0.5 size-3 rounded-full border-2 border-surface bg-success" />
          </div>
          <div className="min-w-0 text-[13px] leading-tight">
            <p className="truncate font-semibold">{user ? user.displayName : "Ваш ник"}</p>
            <p className="truncate text-xs text-muted-foreground">
              {meta.verb} <span className="font-semibold text-foreground">{shownText}</span>
            </p>
          </div>
        </div>
      </div>
    </Panel>
  );
}
