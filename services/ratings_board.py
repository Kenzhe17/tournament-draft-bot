"""D8 рейтинги: три независимые карточки — недельный REP, войс, сообщения.

Реальные источники данных, без подмен:
- rep   → reputation_transactions (created_at, amount > 0), неделя Asia/Almaty
- voice → banner_voice_daily.seconds за дни текущей недели
- msgs  → panel_message_daily.count (storage/message_activity_store)

Карточка: топ-10 на страницу, пагинация persistent DynamicItem
`rz3:rt:{kind}:{page}` — stateless, переживает рестарт.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any

import discord

from services import panel_binding_guard
from services.elo_delta_format import format_elo_delta
from utils.design import social_style

logger = logging.getLogger(__name__)

PAGE_SIZE = 10
# Все строки рейтинга — текстовые линии в одном TextDisplay,
# CV2 LayoutView ограничен 40 компонентами и страница из
# PAGE_SIZE строк им не угрожает.

KINDS = ("voice", "msgs", "elo")
SLOT_BY_KIND = {k: f"ratings_{k}" for k in KINDS}
TITLE_BY_KIND = {
    "voice": "голосовые",
    "msgs": "сообщения",
    "elo": "ELO",
}
# Кастомный эмодзи сообщений (утверждённый набор 002_*).
_MSGS_EMOJI = "<:002_aheart:1582518881442988194>"
# Заголовок ELO — утверждённый кастомный эмодзи 002_mwhite
# (тот же ID, что в Status Card / welcome card).
_ELO_HEADING_EMOJI = "<:002_mwhite:1582518913646723133>"
_HEADING_ICON = {"voice": "🪽", "msgs": _MSGS_EMOJI,
                 "elo": _ELO_HEADING_EMOJI}
_FOOTER_NAME = {"voice": "голосовые", "msgs": "сообщения",
                "elo": "ELO"}
# Кастомная монохромная корона для первого места (эмодзи гильдии).
_CROWN = "<:black_crown:1562782580984782848>"


def _info_text(kind: str) -> str:
    from services.weekly_rewards import INFO_MSGS, INFO_VOICE
    if kind == "voice":
        return INFO_VOICE
    if kind == "elo":
        return (
            "**Рейтинг ELO**\n\n"
            "Очки начисляются за результаты матчей турниров.\n\n"
            "- Победа и поражение влияют на ELO всех участников "
            "стороны.\n"
            "- Размер изменения зависит от рейтинга относительно "
            "среднего по неделе.\n"
            "- Рейтинг сбрасывается каждую неделю, победители "
            "фиксируются в истории.")
    return INFO_MSGS
_THUMB_EMOJI = {"voice": "voice", "msgs": "chat"}
_VALUE_FMT = {
    "voice": lambda v: _fmt_hours(v),
    "msgs": lambda v: f"{v:,} msg.".replace(",", " "),
    "elo": lambda v: f"{v} ELO",
}

# «Моё место»: страница пользователя в рейтинге.
_ME_PAGE = -2
# ⚙ управление voice-наградой (только kind=voice).
_CFG_PAGE = -3
_RT_RE = r"rz3:rt:(?P<kind>voice|msgs|elo):(?P<page>\d+|i|me|cfg)"


def _almaty_tz():
    from zoneinfo import ZoneInfo
    return ZoneInfo("Asia/Almaty")


def week_start_almaty(now: datetime | None = None) -> date:
    """Понедельник текущей недели Asia/Almaty."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    today = now.astimezone(_almaty_tz()).date()
    return today - timedelta(days=today.weekday())


def _fmt_hours(seconds: int) -> str:
    h = seconds // 3600
    m = (seconds % 3600) // 60
    if h and m:
        return f"{h} ч {m} мин"
    if h:
        return f"{h} ч"
    return f"{m} мин"


async def _rows(kind: str, guild_id: int, start: date,
                limit: int, offset: int) -> tuple[list[tuple[int, int]], int]:
    """(user_id, score) страница + total. Реальные источники только."""
    from storage.db import get_pool

    if kind == "voice":
        pool = await get_pool()
        async with pool.acquire() as conn:
            # banner_voice_daily может отсутствовать на старых БД.
            exists = await conn.fetchval(
                "SELECT to_regclass('banner_voice_daily')")
            if not exists:
                return [], 0
            rows = await conn.fetch(
                """
                SELECT user_id, SUM(seconds)::int AS total
                FROM banner_voice_daily
                WHERE guild_id = $1 AND day >= $2 AND seconds > 0
                GROUP BY user_id
                ORDER BY total DESC, user_id ASC
                LIMIT $3 OFFSET $4
                """,
                guild_id, start, limit, offset,
            )
            total = await conn.fetchval(
                """
                SELECT COUNT(*) FROM (
                    SELECT user_id FROM banner_voice_daily
                    WHERE guild_id = $1 AND day >= $2 AND seconds > 0
                    GROUP BY user_id
                ) t
                """,
                guild_id, start,
            )
        return ([(int(r["user_id"]), int(r["total"])) for r in rows],
                int(total or 0))

    if kind == "msgs":
        from storage.message_activity_store import message_activity_store
        return await message_activity_store.weekly_leaderboard(
            guild_id, start, limit=limit, offset=offset)

    if kind == "elo":
        from storage import weekly_elo_store
        page_rows, total = await weekly_elo_store.leaderboard(
            guild_id, start, limit=limit, offset=offset)
        return ([(int(r["user_id"]), int(r["elo"]))
                 for r in page_rows], total)

    raise ValueError(f"unknown rating kind: {kind}")


# ------------------------------------------------- отображаемые имена
#
# Голый <@id> на мобильном Discord показывает «Неизвестный
# пользователь» для участников вне кэша клиента (вышедшие, редкие
# взаимодействия). Резолвим имена на стороне бота: guild member →
# fetch_member → глобальный user, с TTL-кешем. Совсем неразрешимый
# ID откатывается на mention — регрессии нет.

_NAME_CACHE: dict[tuple[int, int], tuple[str, float]] = {}
_NAME_TTL = 600.0
_NAME_CACHE_MAX = 4000


def _name_cache_put(guild_id: int, user_id: int, name: str) -> None:
    if len(_NAME_CACHE) >= _NAME_CACHE_MAX:
        _NAME_CACHE.clear()
    _NAME_CACHE[(guild_id, user_id)] = (name, time.time())


async def _display_names(
    guild: discord.Guild | None, uids: list[int]
) -> dict[int, str | None]:
    """user_id → display name (или None, если нигде не нашёлся)."""
    from models.tournament import get_bot_instance

    bot = get_bot_instance()
    now = time.time()
    out: dict[int, str | None] = {}
    missing: list[int] = []
    for uid in uids:
        member = guild.get_member(uid) if guild is not None else None
        if member is not None:
            out[uid] = member.display_name
            continue
        cached = _NAME_CACHE.get((guild.id, uid)) if guild else None
        if cached and now - cached[1] < _NAME_TTL:
            out[uid] = cached[0]
            continue
        missing.append(uid)

    for uid in missing:
        name: str | None = None
        if guild is not None:
            try:
                member = await guild.fetch_member(uid)
                name = member.display_name
            except Exception:  # noqa: BLE001 — NotFound/HTTP/timeout
                name = None
        if name is None and bot is not None:
            try:
                user = bot.get_user(uid)
                if user is None:
                    user = await bot.fetch_user(uid)
                if user is not None:
                    name = user.display_name
            except Exception:  # noqa: BLE001
                name = None
        if name:
            if guild is not None:
                _name_cache_put(guild.id, uid, name)
            out[uid] = name
        else:
            stale = _NAME_CACHE.get((guild.id, uid)) if guild else None
            out[uid] = stale[0] if stale else None
    return out


# ------------------------------------------------------------- rank


async def _rank_of(
    kind: str, guild_id: int, user_id: int, start: date
) -> tuple[int, int] | None:
    """(rank, score) пользователя в недельном рейтинге или None."""
    from storage.db import get_pool

    if kind == "voice":
        pool = await get_pool()
        async with pool.acquire() as conn:
            exists = await conn.fetchval(
                "SELECT to_regclass('banner_voice_daily')")
            if not exists:
                return None
            row = await conn.fetchrow(
                """
                WITH totals AS (
                    SELECT user_id, SUM(seconds)::int AS total
                    FROM banner_voice_daily
                    WHERE guild_id = $1 AND day >= $2 AND seconds > 0
                    GROUP BY user_id
                )
                SELECT u.total,
                    (SELECT COUNT(*) FROM totals t
                     WHERE t.total > u.total
                        OR (t.total = u.total AND t.user_id < u.user_id)
                    ) + 1 AS rank
                FROM totals u WHERE u.user_id = $3
                """,
                guild_id, start, user_id,
            )
    elif kind == "msgs":
        from storage.message_activity_store import message_activity_store
        return await message_activity_store.weekly_rank(
            guild_id, start, user_id)
    elif kind == "elo":
        from storage import weekly_elo_store
        row = await weekly_elo_store.weekly_rank(
            guild_id, start, user_id)
        if row is None:
            return None
        return int(row["rank"]), int(row["elo"])
    else:
        return None
    if row is None:
        return None
    return int(row["rank"]), int(row["total"])


def _thumb_url(guild: discord.Guild | None, kind: str) -> str | None:
    """Эмблема рейтинга — CDN URL кастомного эмодзи гильдии."""
    name = _THUMB_EMOJI.get(kind)
    guild_emojis = getattr(guild, "emojis", None)
    if guild_emojis is None or not name:
        return None
    emoji = discord.utils.get(guild_emojis, name=name)
    if emoji is None:
        return None
    return f"https://cdn.discordapp.com/emojis/{emoji.id}.png"


def _elo_stats_line(stats: dict) -> str:
    """Строка недельной статистики матчей для «Моё место» ELO.

    matches = wins + losses (уже посчитано в store); win rate —
    один знак после запятой, без деления на ноль.
    """
    matches = int(stats.get("matches") or 0)
    wins = int(stats.get("wins") or 0)
    rate = (wins / matches * 100) if matches else 0.0
    return (f"Матчи: **{matches}** · Победы: **{wins}** · "
            f"Win rate: **{rate:.1f}%**")


def _next_reset_ts() -> int:
    """Epoch следующего сброса рейтинга — понедельник 00:00 Asia/Almaty."""
    start = week_start_almaty()
    from datetime import datetime as _dt
    nxt = _dt.combine(start + timedelta(days=7), dtime.min,
                      tzinfo=_almaty_tz())
    return int(nxt.timestamp())


async def render_card(
    kind: str, guild: discord.Guild, page: int = 0
) -> discord.ui.LayoutView:
    """CV2-карточка рейтинга. kind ∈ voice|msgs."""
    if kind not in KINDS:
        raise ValueError(f"unknown rating kind: {kind}")
    start = week_start_almaty()
    page_size = PAGE_SIZE
    rows, total = await _rows(
        kind, guild.id, start, page_size, page * page_size)
    pages = max(1, (total + page_size - 1) // page_size)
    page = max(0, min(page, pages - 1))

    head = (
        f"## {_HEADING_ICON[kind]} ) ノライズ // {TITLE_BY_KIND[kind]}\n"
        f"Сброс <t:{_next_reset_ts()}:R> 🔄"
    )
    # Строка обладателей наград прошлой недели (TOP-3) — обновляется
    # только при недельном распределении, не зависит от текущего
    # рейтинга. ensure_period лениво фиксирует новый период при первом
    # обращении после сброса (пн 00:00 Asia/Almaty) и закрывает старый.
    try:
        from models.tournament import get_bot_instance
        from storage.weekly_rewards_store import (
            ensure_period, holders as _holders)
        await ensure_period(
            guild.id, kind, bot=get_bot_instance())
        reward_rows = await _holders(guild.id, kind)
    except Exception:  # noqa: BLE001 — награды не должны ломать карточку
        logger.exception("weekly rewards holders failed kind=%s", kind)
        reward_rows = []
    reward_names = await _display_names(
        guild, [int(r["user_id"]) for r in reward_rows])
    names = await _display_names(guild, [uid for uid, _ in rows])
    # ELO: последние изменения (стрелка + цветные цифры) для
    # строк рейтинга.
    elo_details: dict[int, dict] = {}
    if kind == "elo" and rows:
        try:
            from storage import weekly_elo_store
            elo_details = await weekly_elo_store.details_map(
                guild.id, start, [uid for uid, _ in rows])
        except Exception:  # noqa: BLE001
            logger.exception("elo details failed guild=%s", guild.id)
    reward_line = ""
    if reward_rows:
        reward_line = "♛ " + " · ".join(
            f"**{reward_names[int(r['user_id'])]}**"
            if reward_names.get(int(r["user_id"]))
            else f"<@{int(r['user_id'])}>"
            for r in reward_rows) + "\n\n"
    if rows:
        lines = []
        for rank, (uid, score) in enumerate(
                rows, start=page * page_size + 1):
            crown = f" {_CROWN}" if rank == 1 else ""
            name = names.get(uid)
            who = f"**{name}**" if name else f"<@{uid}>"
            if kind == "elo":
                # Строка ELO: «ник · N ELO» + дельта отдельной
                # subtext-строкой (-#) — custom emoji V3 рендерится
                # в markdown и в subtext меньше основного текста.
                det = elo_details.get(uid) or {}
                delta = det.get("last_delta") or 0
                lines.append(
                    f"`{rank}.` {who}{crown} · "
                    f"**{_VALUE_FMT[kind](score)}**")
                lines.append(f"-# {format_elo_delta(delta)}")
            else:
                lines.append(
                    f"`{rank}.` {who}{crown} — "
                    f"**{_VALUE_FMT[kind](score)}**")
        body = head + "\n\n" + reward_line + "\n".join(lines)
    else:
        body = head + "\n\n" + reward_line + "за эту неделю пока нет записей"
    if len(body) > 1900:
        body = body[:1900]

    # Утверждённая иллюстрация из дизайн-превью (assets/panels).
    # attachment:// резолвится из файлов, приложенных при publish_panel.
    art = {"voice": "ratings_voice.jpg",
           "msgs": "ratings_msgs.png",
           "elo": "ratings_elo.png"}.get(kind)
    art_path = (
        __import__("pathlib").Path(__file__).resolve().parent.parent
        / "assets" / "panels" / art
        if art else None
    )
    thumb = (f"attachment://{art}"
             if art_path is not None and art_path.exists()
             else _thumb_url(guild, kind))
    head_component = (
        discord.ui.Section(
            discord.ui.TextDisplay(content=body),
            accessory=discord.ui.Thumbnail(media=thumb))
        if thumb else discord.ui.TextDisplay(content=body)
    )

    nav = discord.ui.ActionRow()
    nav.add_item(discord.ui.Button(
        label=social_style.PREVIOUS, style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:rt:{kind}:{page - 1}", disabled=page <= 0))
    nav.add_item(discord.ui.Button(
        label="Моё место", style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:rt:{kind}:me"))
    nav.add_item(discord.ui.Button(
        label=social_style.NEXT, style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:rt:{kind}:{page + 1}",
        disabled=page >= pages - 1))
    nav.add_item(discord.ui.Button(
        label="ⓘ", style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:rt:{kind}:i"))
    if kind == "voice":
        # ⚙ — приватная панель управления персональным каналом
        # для обладателей Voice-награды; остальным — отказ.
        nav.add_item(discord.ui.Button(
            label="⚙", style=discord.ButtonStyle.secondary,
            custom_id=f"rz3:rt:{kind}:cfg"))

    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container()
    container.add_item(head_component)
    container.add_item(discord.ui.Separator())
    container.add_item(discord.ui.TextDisplay(
        content=f"-# страница {page + 1}/{pages} · райз // "
                f"{_FOOTER_NAME[kind]}"))
    container.add_item(social_style.style_action_row(nav))
    view.add_item(container)
    return view



class RatingPageButton(
    discord.ui.DynamicItem[discord.ui.Button], template=_RT_RE
):
    """Persistent пагинация рейтингов — stateless по custom_id."""

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        kind = match.group("kind")
        token = match.group("page")
        page = (-1 if token == "i"
                else _ME_PAGE if token == "me"
                else _CFG_PAGE if token == "cfg" else int(token))
        button = discord.ui.Button(
            label=item.label or "•",
            style=discord.ButtonStyle.secondary,
            custom_id=item.custom_id,
            disabled=item.disabled,
        )

        async def callback(inter: discord.Interaction) -> None:
            await _on_page(inter, kind, page)

        button.callback = callback
        return cls(button)


async def _on_page(
    interaction: discord.Interaction, kind: str, page: int
) -> None:
    guild = interaction.guild
    if guild is None or kind not in KINDS:
        await interaction.response.send_message(
            "Недоступно.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    # Fail-closed: только каноническое связанное сообщение.
    try:
        ok = await panel_binding_guard.is_current(
            interaction, SLOT_BY_KIND[kind])
    except Exception:
        ok = False
    if not ok:
        await interaction.response.send_message(
            "Недоступно.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    if page == -1:
        await interaction.response.send_message(
            _info_text(kind), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    if page == _CFG_PAGE:
        from services.weekly_rewards import handle_cfg
        await handle_cfg(interaction, kind)
        return
    if page == _ME_PAGE:
        # «Моё место»: страница, где находится нажавший.
        try:
            rank_info = await _rank_of(
                kind, guild.id, interaction.user.id, week_start_almaty())
        except Exception:  # noqa: BLE001
            logger.exception("rating rank lookup failed kind=%s", kind)
            rank_info = None
        if rank_info is None:
            await interaction.response.send_message(
                "За эту неделю ты пока не в рейтинге.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        rank, score = rank_info
        if kind == "elo":
            # «Моё место» ELO: позиция, рейтинг, последний матч
            # и недельная статистика матчей (из elo_match_events —
            # только матчи, реально начислившие ELO).
            from storage import weekly_elo_store
            try:
                det = await weekly_elo_store.weekly_rank(
                    guild.id, week_start_almaty(), interaction.user.id)
            except Exception:  # noqa: BLE001
                det = None
            lines = [f"Ваше место: **#{rank}**",
                     f"Текущий рейтинг: **{score} ELO**"]
            if det and det.get("last_match_id"):
                res = det.get("last_result")
                res_s = "Победа" if res == "win" else "Поражение"
                d = det.get("last_delta") or 0
                lines.append(
                    f"Последний матч: {res_s} · "
                    f"{format_elo_delta(d)} ELO")
            else:
                lines.append("Нет матчей")
            try:
                stats = await weekly_elo_store.user_match_stats(
                    guild.id, week_start_almaty(), interaction.user.id)
            except Exception:  # noqa: BLE001
                logger.exception("elo match stats failed kind=%s",
                                 kind)
                stats = None
            if stats is not None:
                lines.append(_elo_stats_line(stats))
            await interaction.response.send_message(
                "\n".join(lines), ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        # «Моё место» — ephemeral с позицией нажавшего, карточка
        # и её страница не переключаются.
        await interaction.response.send_message(
            f"Твоё место в рейтинге: **#{rank}** — "
            f"{_VALUE_FMT[kind](score)}",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    if page < 0:
        await interaction.response.send_message(
            "Недоступно.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    try:
        await interaction.response.defer()
        view = await render_card(kind, guild, page)
        await interaction.edit_original_response(
            view=view,
            allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        logger.exception("rating page render failed kind=%s", kind)
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "Не удалось обновить рейтинг.", ephemeral=True)
