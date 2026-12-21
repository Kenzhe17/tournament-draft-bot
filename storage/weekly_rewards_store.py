"""Weekly Rewards: хранение обладателей наград за активность (PG).

Таблица weekly_rewards — по одной строке на (guild, kind, period_start,
rank): кто занял место в TOP-3 предыдущей недели и держит награду
текущую неделю. kind ∈ voice|msgs.

Для voice дополнительно хранится channel_id созданного персонального
канала, список приглашённых и флаг открытости. Данные переживают
рестарт бота — канал не пересоздаётся.

Расписание — «ленивое»: период не требует cron-задачи. При первом
обращении к карточке/панели текущего периода ensure_period()
вычисляет TOP-3 завершившейся недели из тех же дневных таблиц
(banner_voice_daily / panel_message_daily), фиксирует победителей
и завершает старые периоды (у voice — отзывает member overwrites).
"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from typing import Any

from storage.db import get_pool

logger = logging.getLogger(__name__)

KINDS = ("voice", "msgs", "elo")
VOICE_CATEGORY_ID = 1265301011996872788

_DDL_LOCK_KEY = 0x5757454B5257  # "WREKR"

_DDL = """
CREATE TABLE IF NOT EXISTS weekly_rewards (
    guild_id     BIGINT NOT NULL,
    kind         TEXT   NOT NULL,
    period_start DATE   NOT NULL,
    rank         INTEGER NOT NULL,
    user_id      BIGINT NOT NULL,
    channel_id   BIGINT,
    invited      JSONB  NOT NULL DEFAULT '[]'::jsonb,
    is_open      BOOLEAN NOT NULL DEFAULT false,
    is_hidden    BOOLEAN NOT NULL DEFAULT false,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, kind, period_start, rank)
);
-- Добавлено позже: видимость канала для @everyone (независимо
-- от is_open — «скрыть» и «закрыть» это разные настройки).
ALTER TABLE weekly_rewards
    ADD COLUMN IF NOT EXISTS is_hidden BOOLEAN NOT NULL DEFAULT false;
CREATE UNIQUE INDEX IF NOT EXISTS ux_weekly_rewards_holder
    ON weekly_rewards (guild_id, kind, period_start, user_id);
-- Очередь отзыва доступа к каналам завершённых периодов.
-- Строка удаляется только после подтверждённого отзыва overwrites —
-- переживает рестарт и повторяется на каждом тике, пока не успешно.
CREATE TABLE IF NOT EXISTS weekly_reward_cleanup (
    guild_id       BIGINT NOT NULL,
    channel_id     BIGINT NOT NULL,
    period_start   DATE   NOT NULL,
    holder_user_id BIGINT NOT NULL,
    attempts       INTEGER NOT NULL DEFAULT 0,
    last_error     TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, channel_id)
);
"""

_ready = False


async def _ensure() -> None:
    global _ready
    if _ready:
        return
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", _DDL_LOCK_KEY)
        await conn.execute(_DDL)
    _ready = True


def _row_to_dict(r) -> dict[str, Any]:
    d = dict(r)
    inv = d.get("invited")
    if isinstance(inv, str):
        try:
            inv = json.loads(inv)
        except Exception:  # noqa: BLE001
            inv = []
    d["invited"] = [int(x) for x in (inv or [])]
    d["is_open"] = bool(d.get("is_open", False))
    d["is_hidden"] = bool(d.get("is_hidden", False))
    return d


async def _fetch_period(
    guild_id: int, kind: str, period_start: date
) -> list[dict[str, Any]]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT * FROM weekly_rewards
               WHERE guild_id=$1 AND kind=$2 AND period_start=$3
               ORDER BY rank""",
            guild_id, kind, period_start)
    return [_row_to_dict(r) for r in rows]


async def _top_n(
    kind: str, guild_id: int, start: date, end: date, n: int
) -> list[tuple[int, int]]:
    """TOP-N за [start, end) — та же агрегация, что у рейтинга."""
    if kind == "elo":
        # ELO недели хранится по period_start, а не по дням —
        # TOP-3 берём из таблицы weekly_elo за предыдущий период.
        from storage import weekly_elo_store
        await weekly_elo_store._ensure()
        pool = await get_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT user_id, elo AS total FROM weekly_elo
                   WHERE guild_id=$1 AND period_start=$2
                     AND elo <> 0
                   ORDER BY elo DESC, user_id ASC
                   LIMIT $3""",
                guild_id, start, n)
        return [(int(r["user_id"]), int(r["total"])) for r in rows]

    if kind != "voice":
        # Гарантируем существование таблицы до acquire — _ensure
        # сам берёт соединение из пула.
        from storage.message_activity_store import message_activity_store
        await message_activity_store._ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        if kind == "voice":
            exists = await conn.fetchval(
                "SELECT to_regclass('banner_voice_daily')")
            if not exists:
                return []
            rows = await conn.fetch(
                """SELECT user_id, SUM(seconds)::int AS total
                   FROM banner_voice_daily
                   WHERE guild_id=$1 AND day >= $2 AND day < $3
                     AND seconds > 0
                   GROUP BY user_id
                   ORDER BY total DESC, user_id ASC
                   LIMIT $4""",
                guild_id, start, end, n)
        else:
            # Та же агрегация/порядок, что у карточки сообщений;
            # weekly_leaderboard не имеет верхней границы дня,
            # поэтому повторяем запрос с day < end.
            rows = await conn.fetch(
                """SELECT user_id, SUM(count)::int AS total
                   FROM panel_message_daily
                   WHERE guild_id=$1 AND day >= $2 AND day < $3
                     AND count > 0
                   GROUP BY user_id
                   ORDER BY total DESC, user_id ASC
                   LIMIT $4""",
                guild_id, start, end, n)
    return [(int(r["user_id"]), int(r["total"])) for r in rows]


async def ensure_period(guild_id: int, kind: str, bot=None) -> list[dict[str, Any]]:
    """Актуальные обладатели наград текущего периода.

    При первом обращении в новой неделе: TOP-3 предыдущей недели
    фиксируется как holders, прошлый период закрывается.
    Идемпотентно: повторный запуск не дублирует и не пересчитывает.
    """
    from services.ratings_board import week_start_almaty

    if kind not in KINDS:
        raise ValueError(f"unknown reward kind: {kind}")
    await _ensure()
    period = week_start_almaty()
    rows = await _fetch_period(guild_id, kind, period)
    if rows:
        return rows

    prev_start = period - timedelta(days=7)
    if kind == "elo":
        # Граница недель: сначала догоняем очередь ELO — матчи,
        # подтверждённые в прошлой неделе, но не начисленные из-за
        # сбоя, должны попасть в рейтинг ДО фиксации TOP-3.
        # Если очередь не пуста — неполный TOP-3 не фиксируем.
        from storage import weekly_elo_store
        await weekly_elo_store.process_pending_elo(guild_id, bot=bot)
        if await weekly_elo_store.has_pending_before(guild_id, period):
            logger.info(
                "weekly elo: pending events from previous periods "
                "guild=%s — TOP-3 rotation deferred", guild_id)
            return []
    top = await _top_n(kind, guild_id, prev_start, period, 3)
    await _log_left_guild_winners(guild_id, top, bot)
    # Каналы старых обладателей собираем ДО удаления строк периода —
    # после DELETE их уже не найти, а отзывать доступ ещё нужно.
    old_channels = await _old_voice_channels(guild_id, kind, period)
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            for rank, (uid, _score) in enumerate(top, start=1):
                await conn.execute(
                    """INSERT INTO weekly_rewards
                         (guild_id, kind, period_start, rank, user_id)
                       VALUES ($1,$2,$3,$4,$5)
                       ON CONFLICT (guild_id, kind, period_start, rank)
                       DO NOTHING""",
                    guild_id, kind, period, rank, uid)
            # Каналы старых обладателей — в persistent очередь
            # отзыва: обработается на тиках независимо от периода.
            for d in old_channels:
                await conn.execute(
                    """INSERT INTO weekly_reward_cleanup
                         (guild_id, channel_id, period_start,
                          holder_user_id)
                       VALUES ($1,$2,$3,$4)
                       ON CONFLICT (guild_id, channel_id)
                       DO NOTHING""",
                    guild_id, d["channel_id"], d["period_start"],
                    d["user_id"])
            # Удаляем завершённые периоды старше текущего — награды
            # действуют одну неделю.
            await conn.execute(
                """DELETE FROM weekly_rewards
                   WHERE guild_id=$1 AND kind=$2 AND period_start < $3""",
                guild_id, kind, period)
    # Best-effort немедленная обработка очереди (тик daily-loop
    # повторит всё, что не удалось).
    await process_pending_cleanups(guild_id, bot=bot)
    return await _fetch_period(guild_id, kind, period)


async def resync_elo_winners(guild_id: int) -> bool:
    """Пересчитать снимок TOP-3 ELO после позднего события.

    Pending-событие могло достичь MAX_PENDING_ATTEMPTS, ротация
    зафиксировала TOP-3 без него, а позже событие применилось к
    прошлой неделе и изменило weekly_elo. Снимок weekly_rewards
    (period_start = текущая неделя, данные — TOP-3 предыдущей)
    становится несогласованным — пересчитываем его.

    Безопасно только для kind='elo': его строки weekly_rewards —
    история/отображение (каналов и ролей нет). Для voice/msgs
    замена снимка потребовала бы отзыва уже выданных наград.

    Возвращает True, если снимок изменился. Если ротация ещё не
    зафиксирована (строк нет) — False: ensure_period при первом
    обращении посчитает TOP-3 уже с учётом применённого события.
    """
    from services.ratings_board import week_start_almaty

    await _ensure()
    period = week_start_almaty()
    prev_start = period - timedelta(days=7)
    pool = await get_pool()
    async with pool.acquire() as conn:
        existing = await conn.fetch(
            """SELECT rank, user_id FROM weekly_rewards
               WHERE guild_id=$1 AND kind='elo' AND period_start=$2
               ORDER BY rank""",
            guild_id, period)
    if not existing:
        return False
    top = await _top_n("elo", guild_id, prev_start, period, 3)
    new_rows = [(i + 1, int(uid)) for i, (uid, _s) in enumerate(top)]
    old_rows = [(int(r["rank"]), int(r["user_id"]))
                for r in existing]
    if new_rows == old_rows:
        return False
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """DELETE FROM weekly_rewards
                   WHERE guild_id=$1 AND kind='elo'
                     AND period_start=$2""",
                guild_id, period)
            for rank, uid in new_rows:
                await conn.execute(
                    """INSERT INTO weekly_rewards
                         (guild_id, kind, period_start, rank, user_id)
                       VALUES ($1,'elo',$2,$3,$4)
                       ON CONFLICT (guild_id, kind, period_start, rank)
                       DO NOTHING""",
                    guild_id, period, rank, uid)
    logger.info(
        "weekly elo winners resynced guild=%s %s -> %s",
        guild_id, old_rows, new_rows)
    return True


async def _log_left_guild_winners(
    guild_id: int, top: list[tuple[int, int]], bot
) -> None:
    """Победитель покинул сервер — фиксируем в логе, награду и
    строки периода не трогаем (замена — отдельное решение)."""
    if bot is None or not top:
        return
    guild = bot.get_guild(guild_id)
    if guild is None:
        return
    for uid, _score in top:
        member = guild.get_member(uid)
        if member is None:
            try:
                member = await guild.fetch_member(uid)
            except Exception:  # noqa: BLE001 — NotFound и пр.
                member = None
        if member is None:
            logger.warning(
                "weekly reward: winner %s not in guild %s — "
                "reward kept, channel unavailable", uid, guild_id)


async def _old_voice_channels(
    guild_id: int, kind: str, period: date
) -> list[dict[str, Any]]:
    """Строки прошлых voice-периодов с созданными каналами."""
    if kind != "voice":
        return []
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT * FROM weekly_rewards
               WHERE guild_id=$1 AND kind=$2 AND period_start < $3
                 AND channel_id IS NOT NULL""",
            guild_id, kind, period)
    return [_row_to_dict(r) for r in rows]


async def holders(guild_id: int, kind: str) -> list[dict[str, Any]]:
    """Обладатели наград текущего периода для отображения в карточке.

    Не создаёт период — read-only; распределение делает ensure_period.
    """
    from services.ratings_board import week_start_almaty
    await _ensure()
    return await _fetch_period(guild_id, kind, week_start_almaty())


async def holder_for(
    guild_id: int, kind: str, user_id: int
) -> dict[str, Any] | None:
    """Запись награды пользователя в текущем периоде (или None)."""
    from services.ratings_board import week_start_almaty
    await _ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        r = await conn.fetchrow(
            """SELECT * FROM weekly_rewards
               WHERE guild_id=$1 AND kind=$2 AND period_start=$3
                 AND user_id=$4""",
            guild_id, kind, week_start_almaty(), user_id)
    return _row_to_dict(r) if r else None


async def set_channel(guild_id: int, kind: str, user_id: int,
                      channel_id: int) -> None:
    await _ensure()
    from services.ratings_board import week_start_almaty
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE weekly_rewards SET channel_id=$5, updated_at=now()
               WHERE guild_id=$1 AND kind=$2 AND period_start=$3
                 AND user_id=$4""",
            guild_id, kind, week_start_almaty(), user_id, channel_id)


async def clear_channel(guild_id: int, user_id: int) -> None:
    """Сбросить channel_id текущего voice-периода.

    Используется, когда владелец удалил канал вручную — награда
    (строка периода) сохраняется, канал можно создать заново.
    """
    await _ensure()
    from services.ratings_board import week_start_almaty
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE weekly_rewards SET channel_id=NULL,
                   updated_at=now()
               WHERE guild_id=$1 AND kind='voice' AND period_start=$2
                 AND user_id=$3""",
            guild_id, week_start_almaty(), user_id)


async def update_voice_state(
    guild_id: int, user_id: int, *,
    invited: list[int] | None = None,
    is_open: bool | None = None,
    is_hidden: bool | None = None,
) -> None:
    await _ensure()
    from services.ratings_board import week_start_almaty
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE weekly_rewards
               SET invited = COALESCE($4::jsonb, invited),
                   is_open = COALESCE($5, is_open),
                   is_hidden = COALESCE($6, is_hidden),
                   updated_at = now()
               WHERE guild_id=$1 AND kind='voice' AND period_start=$2
                 AND user_id=$3""",
            guild_id, week_start_almaty(), user_id,
            json.dumps(invited) if invited is not None else None,
            is_open, is_hidden)


def _member_overwrite_target(target) -> bool:
    """True, если overwrite-ключ — member (или Object типа Member).

    channel.overwrites: Dict[Role | Member | Object, PermissionOverwrite].
    У Member/Role нет .type — у Object(type=Member) он есть.
    """
    import discord
    if isinstance(target, discord.Member):
        return True
    if isinstance(target, discord.Object) and not isinstance(
            target, (discord.Role, discord.Member)):
        return target.type is discord.Member
    return False


async def _channel_overwrites_remove(channel) -> str | None:
    """Снять все member-specific overwrites кроме бота.

    Роли (включая @everyone) не трогаем. Возвращает None при успехе
    или текст ошибки — строка остаётся в очереди на повтор.
    """
    failed = []
    for target in list(channel.overwrites):
        if not _member_overwrite_target(target):
            continue
        if target.id == channel.guild.me.id:
            continue
        try:
            await channel.set_permissions(target, overwrite=None)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "weekly reward: cannot clear overwrite %s on %s: %s",
                target.id, channel.id, exc)
            failed.append(f"{target.id}:{exc}")
    return "; ".join(failed) or None


async def _revoke_channel_access(bot, holder: dict[str, Any]) -> str | None:
    """Отозвать доступ владельца и приглашённых к каналу награды.

    None — доступ отозван или отзывать нечего (канал удалён,
    не voice, не в целевой категории). str — текст ошибки,
    операция должна быть повторена.
    """
    import discord
    channel_id = holder.get("channel_id")
    if not channel_id:
        return None
    if bot is None:
        return "no_bot"
    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(
            channel_id)
    except discord.NotFound:
        # Канал удалён (в т.ч. владельцем вручную) — отзывать
        # нечего, очередь можно закрывать.
        logger.info(
            "weekly reward: channel %s already gone", channel_id)
        return None
    except Exception as exc:  # noqa: BLE001
        return f"fetch_channel:{exc}"
    if channel is None:
        return "fetch_channel:none"
    if not isinstance(channel, discord.VoiceChannel):
        logger.warning(
            "weekly reward: channel %s is not voice, skip",
            channel_id)
        return None
    # Проверка: канал в целевой категории — защита от отзыва прав
    # на чужом канале. Вне категории не трогаем и не ретраим.
    if channel.category_id != VOICE_CATEGORY_ID:
        logger.warning(
            "weekly reward: channel %s not in target category, skip",
            channel_id)
        return None
    return await _channel_overwrites_remove(channel)


async def process_pending_cleanups(
    guild_id: int, bot=None
) -> int:
    """Обработать очередь отзыва доступов старых каналов.

    Каждая строка weekly_reward_cleanup повторяется на каждом тике,
    пока отзыв не подтверждён; только тогда строка удаляется.
    Возвращает число завершённых операций.
    """
    if bot is None:
        return 0
    await _ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT * FROM weekly_reward_cleanup
               WHERE guild_id=$1 ORDER BY created_at""",
            guild_id)
    done = 0
    for r in rows:
        holder = {
            "channel_id": int(r["channel_id"]),
            "user_id": int(r["holder_user_id"]),
        }
        error = await _revoke_channel_access(bot, holder)
        async with pool.acquire() as conn:
            if error is None:
                await conn.execute(
                    """DELETE FROM weekly_reward_cleanup
                       WHERE guild_id=$1 AND channel_id=$2""",
                    guild_id, holder["channel_id"])
                done += 1
                logger.info(
                    "weekly reward cleanup done guild=%s channel=%s",
                    guild_id, holder["channel_id"])
            else:
                await conn.execute(
                    """UPDATE weekly_reward_cleanup
                       SET attempts = attempts + 1,
                           last_error = $3,
                           updated_at = now()
                       WHERE guild_id=$1 AND channel_id=$2""",
                    guild_id, holder["channel_id"], error[:500])
                logger.warning(
                    "weekly reward cleanup retry guild=%s channel=%s: %s",
                    guild_id, holder["channel_id"], error)
    return done


REWARD_CHANNEL_PREFIX = "[🪽] "


def reward_channel_name(raw: str) -> str:
    """Каноническое имя канала награды: «[🪽] name», ≤100 символов.

    Префикс не дублируется, если пользователь уже ввёл «[🪽]».
    """
    name = (raw or "").strip()
    for prefix in (REWARD_CHANNEL_PREFIX, "[🪽]"):
        if name.startswith(prefix):
            name = name[len(prefix):].lstrip()
            break
    if not name:
        return REWARD_CHANNEL_PREFIX.rstrip()
    return (REWARD_CHANNEL_PREFIX + name)[:100]


async def create_reward_channel(
    interaction, holder: dict[str, Any]
) -> discord.VoiceChannel | None:
    """Создать персональный голосовой канал победителя.

    Категория VOICE_CATEGORY_ID, overwrites: @everyone view+no-connect,
    владелец view+connect. Без Manage*-прав. Идемпотентно: если у
    holder уже есть channel_id — возвращает его.
    """
    import discord

    guild = interaction.guild
    if guild is None:
        return None
    if holder.get("channel_id"):
        ch = guild.get_channel(holder["channel_id"])
        if ch is None:
            try:
                ch = await guild.fetch_channel(holder["channel_id"])
            except Exception:  # noqa: BLE001 — канал удалён
                ch = None
        if isinstance(ch, discord.VoiceChannel):
            return ch
        # Канал удалён вручную — создаём новый и перезаписываем
        # channel_id (set_channel в конце функции).
    category = guild.get_channel(VOICE_CATEGORY_ID)
    if not isinstance(category, discord.CategoryChannel):
        try:
            category = await guild.fetch_channel(VOICE_CATEGORY_ID)
        except Exception:  # noqa: BLE001
            category = None
    if not isinstance(category, discord.CategoryChannel):
        raise RuntimeError("reward_category_missing")

    me = guild.me
    owner = guild.get_member(interaction.user.id) or interaction.user
    # @everyone: видимость и подключение — независимые настройки
    # (is_open/is_hidden хранятся в weekly_rewards). VAD всегда
    # разрешён, чтобы не форсировать Push-to-Talk; speak — только
    # когда канал открыт. Участник-allow перекрывает роль.
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=True, connect=False, speak=False,
            use_voice_activation=True),
        owner: discord.PermissionOverwrite(
            view_channel=True, connect=True, speak=True,
            use_voice_activation=True),
        me: discord.PermissionOverwrite(
            view_channel=True, connect=True, speak=True,
            use_voice_activation=True, manage_channels=True),
    }
    name = reward_channel_name(interaction.user.display_name)
    try:
        channel = await guild.create_voice_channel(
            name=name, category=category,
            overwrites=overwrites, reason="weekly voice reward")
    except discord.HTTPException as exc:
        raise RuntimeError(f"channel_create_failed:{exc.status}") from exc
    await set_channel(guild.id, "voice", interaction.user.id, channel.id)
    return channel
