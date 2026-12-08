"""Конфигурация presence-сервиса из переменных окружения."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Settings:
    database_url: str
    public_url: str
    discord_client_id: str
    discord_client_secret: str
    token_encryption_key: str
    internal_token: str
    admin_token: str
    session_secret: str
    bot_token: str
    invite_url: str
    invite_code: str
    guild_id: str
    heartbeat_seconds: int
    kill_switch: bool
    port: int
    # Discord Session Timer feature flag — ОТДЕЛЬНО от kill_switch.
    # off (default) — прежняя работа Presence: worker рефрешит
    # heartbeat всем enabled независимо от gateway-статуса,
    # /publish не gated по presence.
    # allowlist — timer-логика только для PRESENCE_TIMER_USER_IDS.
    # all — timer-логика для всех enabled.
    timer_mode: str
    timer_user_ids: frozenset

    def timer_active_for(self, discord_id) -> bool:
        """Попадает ли пользователь под Discord Session Timer."""
        if self.timer_mode == "all":
            return True
        if self.timer_mode == "allowlist":
            return str(discord_id) in self.timer_user_ids
        return False


def load() -> Settings:
    public_url = _env("PRESENCE_PUBLIC_URL", "http://localhost:8080").rstrip("/")
    return Settings(
        database_url=_env("DATABASE_URL"),
        public_url=public_url,
        discord_client_id=_env("DISCORD_CLIENT_ID", "1579156425161052213"),
        discord_client_secret=_env("DISCORD_CLIENT_SECRET"),
        token_encryption_key=_env("TOKEN_ENCRYPTION_KEY"),
        internal_token=_env("PRESENCE_INTERNAL_TOKEN"),
        admin_token=_env("PRESENCE_ADMIN_TOKEN"),
        session_secret=_env("PRESENCE_SESSION_SECRET") or _env("TOKEN_ENCRYPTION_KEY"),
        bot_token=_env("DISCORD_BOT_TOKEN") or _env("DISCORD_TOKEN"),
        invite_url=(
            _env("RIZ3_SERVER_INVITE_URL")
            or _env("DISCORD_INVITE_URL")
        ),
        invite_code=_env("DISCORD_INVITE_CODE"),
        guild_id=_env("DISCORD_GUILD_ID", "1196165488565289012"),
        heartbeat_seconds=int(_env("PRESENCE_HEARTBEAT_SECONDS", "840") or 840),
        kill_switch=_env("PRESENCE_KILL_SWITCH", "").lower() in {"1", "true", "yes"},
        port=int(_env("PORT", "8080") or 8080),
        timer_mode=_env("PRESENCE_TIMER_MODE", "off").lower(),
        timer_user_ids=frozenset(
            x.strip()
            for x in _env("PRESENCE_TIMER_USER_IDS").split(",")
            if x.strip()
        ),
    )


def base_path() -> str:
    """Префикс монтирования (/presence в проде, '' для standalone)."""
    from urllib.parse import urlparse

    return urlparse(SETTINGS.public_url).path.rstrip("/")


SETTINGS = load()
