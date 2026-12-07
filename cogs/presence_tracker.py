"""Discord presence tracker → presence.user_presence (общий PG).

Единственный источник online-статуса для presence-таймера
(«Discord как игра»): таймер идёт, пока пользователь online/idle/dnd
хотя бы в одной сессии; offline >60с завершает активность.

Источники данных — только gateway-события, без per-user опроса:
- on_presence_update (intent presences)
- on_ready seed всех members целевого guild (покрывает рестарт бота)
- heartbeat presence_tracker_alive в presence.kv — worker сервиса
  не делает выводов по устаревшим данным (>10 мин → fail-safe skip)

'invisible' маппится в 'offline' — режим невидимости не обходится.
"""

from __future__ import annotations

import logging
import os
import time

import discord
from discord.ext import commands, tasks

from config import DATABASE_URL

log = logging.getLogger(__name__)

DB_ENABLED = bool(DATABASE_URL)

# Целевой guild presence-фичи (тот же дефолт, что у сервиса).
PRESENCE_GUILD_ID = int(
    os.getenv("DISCORD_GUILD_ID", "1196165488565289012") or 0
)

ONLINE_STATUSES = ("online", "idle", "dnd")
_HEARTBEAT_SECONDS = 60
_MARK_THROTTLE_SECONDS = 30.0

# Переход в online фиксируется атомарно в SQL: online_since живёт
# с начала непрерывного онлайн-стрика и не сбрасывается heartbeat'ами,
# рефрешами токенов, сменой оформления и рестартами (строка в PG).
_UPSERT = """
INSERT INTO presence.user_presence
    (discord_id, status, online_since, updated_at)
VALUES (
    $1, $2,
    CASE WHEN $2 IN ('online','idle','dnd') THEN now() ELSE NULL END,
    now()
)
ON CONFLICT (discord_id) DO UPDATE SET
    status = EXCLUDED.status,
    online_since = CASE
        WHEN EXCLUDED.status IN ('online','idle','dnd')
             AND presence.user_presence.status
                 NOT IN ('online','idle','dnd')
            THEN now()
        WHEN EXCLUDED.status IN ('online','idle','dnd')
            THEN presence.user_presence.online_since
        ELSE NULL END,
    updated_at = now()
"""

_KV_MARK = """
INSERT INTO presence.kv (key, value, updated_at)
VALUES ('presence_tracker_alive', $1::jsonb, now())
ON CONFLICT (key) DO UPDATE
SET value = $1::jsonb, updated_at = now()
"""


def normalize_status(member: discord.Member) -> str:
    """discord.Status → 'online'|'idle'|'dnd'|'offline'.

    invisible → offline (не обходим невидимость); неизвестные статусы
    → offline консервативно не трактуем — оставляем raw, worker сам
    решит (не-online и не-offline = unknown → без действий).
    """
    s = str(getattr(member, "status", "offline") or "offline")
    if s in ONLINE_STATUSES:
        return s
    if s == "invisible":
        return "offline"
    return s


async def record_presence(discord_id: int | str, status: str) -> None:
    """Upsert присутствия одного участника. Ошибки не пробрасываются —
    трекер не должен ломать gateway-цикл."""
    if not DB_ENABLED or not PRESENCE_GUILD_ID:
        return
    try:
        from storage import db as dbmod

        pool = await dbmod.get_pool()
        async with pool.acquire() as conn:
            await conn.execute(_UPSERT, str(discord_id), status)
    except Exception:  # noqa: BLE001
        log.debug("presence record failed", exc_info=True)


async def mark_alive() -> None:
    """kv-метка живости трекера для worker'а сервиса."""
    if not DB_ENABLED:
        return
    try:
        import json as _json

        from storage import db as dbmod

        pool = await dbmod.get_pool()
        async with pool.acquire() as conn:
            await conn.execute(_KV_MARK, _json.dumps({"at": time.time()}))
    except Exception:  # noqa: BLE001
        log.debug("presence tracker mark failed", exc_info=True)


class PresenceTrackerCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._last_mark = 0.0

    async def cog_load(self) -> None:
        if not (DB_ENABLED and PRESENCE_GUILD_ID):
            return
        await self._seed_all()
        await mark_alive()
        self._heartbeat.start()

    async def cog_unload(self) -> None:
        self._heartbeat.cancel()

    async def _seed_all(self) -> None:
        """READY/рестарт: записать текущие статусы всех members —
        gateway не шлёт on_presence_update для уже известных."""
        guild = self.bot.get_guild(PRESENCE_GUILD_ID)
        if guild is None:
            return
        for member in guild.members:
            if member.bot:
                continue
            await record_presence(member.id, normalize_status(member))
        log.info("presence tracker seeded guild=%s members=%s",
                 guild.id, len(guild.members))

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if DB_ENABLED and PRESENCE_GUILD_ID:
            await self._seed_all()
            await mark_alive()

    @commands.Cog.listener()
    async def on_presence_update(
        self,
        before: discord.Member,
        after: discord.Member,
    ) -> None:
        if not (DB_ENABLED and PRESENCE_GUILD_ID):
            return
        if after.guild is None or after.guild.id != PRESENCE_GUILD_ID:
            return
        if after.bot:
            return
        status = normalize_status(after)
        await record_presence(after.id, status)
        # kv-метка не на каждое событие — heartbeat-loop покрывает,
        # здесь только троттлингованная подстраховка.
        now = time.time()
        if now - self._last_mark > _MARK_THROTTLE_SECONDS:
            self._last_mark = now
            await mark_alive()

    @tasks.loop(seconds=_HEARTBEAT_SECONDS)
    async def _heartbeat(self) -> None:
        await mark_alive()

    @_heartbeat.before_loop
    async def _before_heartbeat(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PresenceTrackerCog(bot))
