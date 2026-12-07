"""Discord presence tracker → presence.user_presence (общий PG).

Единственный источник online-статуса для presence-таймера
(«Discord как игра»): таймер идёт, пока пользователь online/idle/dnd
хотя бы в одной сессии; offline >60с завершает активность.

Источники данных — только gateway-события, без per-user опроса:
- on_presence_update (intent presences)
- on_ready / on_resumed seed всех members целевого guild
- on_member_remove / on_member_join — lifecycle присутствия
- heartbeat presence_tracker_alive в presence.kv — worker сервиса
  не делает выводов по устаревшим или нездоровым данным

Модель сессии (P0.1):
- online_since живёт с начала непрерывного онлайн-стрика;
- offline_since фиксирует НАЧАЛО offline-стрика один раз —
  повторные offline-события grace не продлевают;
- возврат <60с → тот же online_since (таймер продолжается);
- возврат >60с → новый online_since (новая сессия), даже если
  worker ещё не успел выполнить teardown.

'invisible' маппится в 'offline' — режим невидимости не обходится.
Трекаются только аккаунты presence.users (data minimization):
строки не подключивших Presence не создаются и зачищаются.
"""

from __future__ import annotations

import asyncio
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
_OFFLINE_GRACE = "60 seconds"  # должен совпадать с worker.OFFLINE_GRACE_SECONDS
_HEARTBEAT_SECONDS = 60
_MARK_THROTTLE_SECONDS = 30.0
# Ошибка записи в БД «здоровой» считается только этот срок —
# после неё tracker unhealthy, worker fail-safe.
_DB_ERROR_GRACE_SECONDS = 120.0
_CHUNK_TIMEOUT_SECONDS = 30.0

# Grace-семантика offline_since — атомарно в SQL:
# - переход online→offline: offline_since=now() (начало стрика);
# - повторный offline: offline_since сохраняется (grace не растёт);
# - возврат online <60с: online_since сохраняется (та же сессия);
# - возврат online >60с: online_since=now() (новая сессия);
# - переходы между online/idle/dnd: оба счётчика не трогаются;
# - online_since НЕ обнуляется при offline — нужен для grace-решения.
# Трекаются только аккаунты, подключившие Presence (EXISTS presence.users).
_UPSERT = f"""
INSERT INTO presence.user_presence
    (discord_id, status, online_since, offline_since, updated_at)
SELECT $1, $2,
    CASE WHEN $2 IN ('online','idle','dnd') THEN now() ELSE NULL END,
    CASE WHEN $2 IN ('online','idle','dnd') THEN NULL ELSE now() END,
    now()
WHERE EXISTS (SELECT 1 FROM presence.users u WHERE u.discord_id = $1)
ON CONFLICT (discord_id) DO UPDATE SET
    status = EXCLUDED.status,
    online_since = CASE
        WHEN EXCLUDED.status IN ('online','idle','dnd') THEN
            CASE
                WHEN presence.user_presence.status
                     IN ('online','idle','dnd')
                    THEN presence.user_presence.online_since
                WHEN presence.user_presence.offline_since IS NOT NULL
                     AND presence.user_presence.online_since IS NOT NULL
                     AND now() - presence.user_presence.offline_since
                         <= interval '{_OFFLINE_GRACE}'
                    THEN presence.user_presence.online_since
                ELSE now()
            END
        ELSE presence.user_presence.online_since
    END,
    offline_since = CASE
        WHEN EXCLUDED.status IN ('online','idle','dnd') THEN NULL
        WHEN presence.user_presence.status IN ('online','idle','dnd')
            THEN now()
        ELSE COALESCE(presence.user_presence.offline_since, now())
    END,
    updated_at = now()
"""

# Reconciliation после ПОЛНОГО (chunked) seed: убрать строки
# участников, которых нет в guild, и аккаунтов, удалённых из
# presence.users (revoke/delete). Без chunked-кэша не выполняется —
# частичный список members не доказывает отсутствие пользователя.
_DELETE_NON_MEMBERS = """
DELETE FROM presence.user_presence p
WHERE NOT (p.discord_id = ANY($1::text[]))
"""
_DELETE_NON_USERS = """
DELETE FROM presence.user_presence p
WHERE NOT EXISTS (
    SELECT 1 FROM presence.users u WHERE u.discord_id = p.discord_id
)
"""


async def _pool():
    from storage import db as dbmod

    return await dbmod.get_pool()


async def record_presence(discord_id: int | str, status: str) -> bool:
    """Upsert присутствия одного участника.

    True — запись выполнена; False — трекер обязан пометить себя
    unhealthy (ошибки БД не маскируются heartbeat'ом).
    """
    if not DB_ENABLED or not PRESENCE_GUILD_ID:
        return False
    try:
        pool = await _pool()
        async with pool.acquire() as conn:
            await conn.execute(_UPSERT, str(discord_id), status)
        return True
    except Exception:  # noqa: BLE001
        log.debug("presence record failed", exc_info=True)
        return False


async def reconcile_presence(member_ids: list[int]) -> bool:
    """Удалить stale-строки после полного seed. True при успехе."""
    if not DB_ENABLED:
        return False
    try:
        pool = await _pool()
        async with pool.acquire() as conn:
            await conn.execute(
                _DELETE_NON_MEMBERS, [str(i) for i in member_ids]
            )
            await conn.execute(_DELETE_NON_USERS)
        return True
    except Exception:  # noqa: BLE001
        log.debug("presence reconcile failed", exc_info=True)
        return False


def normalize_status(member: discord.Member) -> str:
    """discord.Status → 'online'|'idle'|'dnd'|'offline'.

    invisible → offline (не обходим невидимость); неизвестные статусы
    → raw, worker консервативно их игнорирует.
    """
    s = str(getattr(member, "status", "offline") or "offline")
    if s in ONLINE_STATUSES:
        return s
    if s == "invisible":
        return "offline"
    return s


class PresenceTrackerCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._last_mark = 0.0
        self._last_seed_attempt = 0.0
        # Gateway health: отражает реальное состояние соединения,
        # а не просто живой asyncio-loop.
        self._gateway_ok = False
        self._seeded = False
        self._member_count = 0
        self._db_errors = 0
        self._last_db_error = 0.0

    # ------------------------------------------------------------ health

    def _db_failure(self) -> None:
        self._db_errors += 1
        self._last_db_error = time.time()

    def _health(self) -> dict:
        """Состояние трекера для worker'а. ok=True только когда:
        gateway подключён + seed завершён + нет свежих ошибок БД."""
        now = time.time()
        db_ok = (
            self._last_db_error == 0.0
            or now - self._last_db_error > _DB_ERROR_GRACE_SECONDS
        )
        ok = self._gateway_ok and self._seeded and db_ok
        if ok:
            state = "ready"
        elif not self._gateway_ok:
            state = "down"
        elif not self._seeded:
            state = "syncing"
        else:
            state = "degraded"
        return {
            "at": now,
            "ok": ok,
            "state": state,
            "seeded": self._seeded,
            "members": self._member_count,
            "db_errors": self._db_errors,
        }

    async def _mark(self) -> None:
        if not DB_ENABLED:
            return
        try:
            import json as _json

            pool = await _pool()
            async with pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO presence.kv (key, value, updated_at)
                       VALUES ('presence_tracker_alive', $1::jsonb, now())
                       ON CONFLICT (key) DO UPDATE
                       SET value = $1::jsonb, updated_at = now()""",
                    _json.dumps(self._health()),
                )
        except Exception:  # noqa: BLE001
            # Не можем записать метку — считаем это db-ошибкой,
            # чтобы worker не доверял устаревшей 'ok'.
            self._db_failure()
            log.debug("presence tracker mark failed", exc_info=True)

    # ------------------------------------------------------------- seed

    async def _seed_all(self, *, force: bool = False) -> None:
        """Seed/reconcile присутствия всех members guild'а.

        _seeded=True только после успешного полного (chunked) сбора:
        до этого worker не должен доверять данным трекера.
        """
        if not (DB_ENABLED and PRESENCE_GUILD_ID):
            return
        if self._seeded and not force:
            return
        guild = self.bot.get_guild(PRESENCE_GUILD_ID)
        if guild is None:
            log.debug("presence tracker: guild %s not in cache", PRESENCE_GUILD_ID)
            return
        if not guild.chunked:
            try:
                await asyncio.wait_for(
                    guild.chunk(), timeout=_CHUNK_TIMEOUT_SECONDS
                )
            except Exception:  # noqa: BLE001
                log.warning("presence tracker: guild chunk failed")
        members = [m for m in guild.members if not m.bot]
        ok = True
        for member in members:
            if not await record_presence(member.id, normalize_status(member)):
                ok = False
        self._member_count = len(members)
        if ok and guild.chunked:
            # Полный кэш → безопасная reconciliation stale-строк.
            if await reconcile_presence([m.id for m in members]):
                self._seeded = True
                log.info(
                    "presence tracker seeded guild=%s members=%s",
                    guild.id, len(members),
                )
            else:
                self._db_failure()
        elif ok:
            # Частичный кэш: статусы записаны, но seeded не ставим —
            # heartbeat будет повторять seed до полного chunk.
            log.debug(
                "presence tracker: partial member cache guild=%s (%s)",
                guild.id, len(members),
            )
        else:
            self._db_failure()

    # ------------------------------------------------------------ events

    async def cog_load(self) -> None:
        if not (DB_ENABLED and PRESENCE_GUILD_ID):
            return
        self._heartbeat.start()
        await self._mark()  # state=syncing/down до первого READY

    async def cog_unload(self) -> None:
        self._heartbeat.cancel()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if not (DB_ENABLED and PRESENCE_GUILD_ID):
            return
        self._gateway_ok = True
        await self._seed_all(force=True)
        await self._mark()

    @commands.Cog.listener()
    async def on_resumed(self) -> None:
        """Resume после обрыва: presence-кэш может быть устаревшим —
        пересобираем seed, gateway снова считается живым."""
        if not (DB_ENABLED and PRESENCE_GUILD_ID):
            return
        self._gateway_ok = True
        self._seeded = False
        await self._seed_all(force=True)
        await self._mark()

    @commands.Cog.listener()
    async def on_disconnect(self) -> None:
        if not (DB_ENABLED and PRESENCE_GUILD_ID):
            return
        self._gateway_ok = False
        self._seeded = False
        await self._mark()

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        """Участник покинул guild → offline: grace 60с → teardown.
        Повторный вход покрывается on_member_join/seed."""
        if not (DB_ENABLED and PRESENCE_GUILD_ID):
            return
        if member.guild is None or member.guild.id != PRESENCE_GUILD_ID:
            return
        if member.bot:
            return
        if not await record_presence(member.id, "offline"):
            self._db_failure()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if not (DB_ENABLED and PRESENCE_GUILD_ID):
            return
        if member.guild is None or member.guild.id != PRESENCE_GUILD_ID:
            return
        if member.bot:
            return
        if not await record_presence(member.id, normalize_status(member)):
            self._db_failure()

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
        if not await record_presence(after.id, status):
            self._db_failure()
        # kv-метка не на каждое событие — heartbeat-loop покрывает,
        # здесь только троттлингованная подстраховка.
        now = time.time()
        if now - self._last_mark > _MARK_THROTTLE_SECONDS:
            self._last_mark = now
            await self._mark()

    @tasks.loop(seconds=_HEARTBEAT_SECONDS)
    async def _heartbeat(self) -> None:
        # Если seed не завершён (guild не был в кэше на READY) —
        # повторяем с throttling'ом, не чаще раза в 30с.
        if not self._seeded and self._gateway_ok:
            now = time.time()
            if now - self._last_seed_attempt > 30.0:
                self._last_seed_attempt = now
                await self._seed_all()
        await self._mark()

    @_heartbeat.before_loop
    async def _before_heartbeat(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PresenceTrackerCog(bot))
