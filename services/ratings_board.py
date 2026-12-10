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
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import discord

from services import panel_binding_guard
from utils.design import social_style

logger = logging.getLogger(__name__)

PAGE_SIZE = 10

KINDS = ("rep", "voice", "msgs")
SLOT_BY_KIND = {k: f"ratings_{k}" for k in KINDS}
TITLE_BY_KIND = {
    "rep": "◜ топ репутации",
    "voice": "◜ топ голосовых",
    "msgs": "◜ топ сообщений",
}
SUBTITLE_BY_KIND = {
    "rep": "заработано за неделю",
    "voice": "время в голосовых",
    "msgs": "активность в чате",
}
INFO_BY_KIND = {
    "rep": (
        "Сумма начисленной за неделю REP. "
        "Расходы в магазине не уменьшают результат."
    ),
    "voice": (
        "Время, зачтённое за неделю в голосовых каналах. "
        "Правила фильтрации AFK нужно утвердить."
    ),
    "msgs": (
        "Количество зачтённых сообщений за неделю. "
        "Правила исключения спама и технических каналов нужно утвердить."
    ),
}
ART_FILE_BY_KIND = {
    "rep": "rank_rep.webp",
    "voice": "rank_voice.webp",
    "msgs": "rank_msg.webp",
}
_VALUE_FMT = {
    "rep": lambda v: f"+{v} REP",
    "voice": lambda v: _fmt_preview_voice(v),
    "msgs": lambda v: f"{v} сообщ.",
}

_RT_RE = (
    r"rz3:rt:(?P<kind>rep|voice|msgs):(?P<page>\d+)"
    r"(?::(?P<info>[01]))?"
)
_INFO_RE = (
    r"rz3:rt:info:(?P<kind>rep|voice|msgs):"
    r"(?P<page>\d+):(?P<shown>[01])"
)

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


def _fmt_preview_voice(seconds: int) -> str:
    """Компактный формат времени; source banner_voice_daily stores seconds."""
    value = max(0, int(seconds))
    hours = value // 3600
    minutes = (value % 3600) // 60
    return f"{hours}ч {minutes:02d}м"

async def _rows(kind: str, guild_id: int, start: date,
                limit: int, offset: int) -> tuple[list[tuple[int, int]], int]:
    """(user_id, score) страница + total. Реальные источники только."""
    from storage.db import get_pool

    if kind == "rep":
        # Неделя — по created_at UTC, граница = понедельник 00:00 Almaty.
        tz = _almaty_tz()
        start_utc = datetime.combine(start, time.min, tzinfo=tz).astimezone(
            timezone.utc)
        pool = await get_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT user_id, SUM(amount)::int AS total
                FROM reputation_transactions
                WHERE guild_id = $1 AND amount > 0 AND created_at >= $2
                GROUP BY user_id
                ORDER BY total DESC, user_id ASC
                LIMIT $3 OFFSET $4
                """,
                guild_id, start_utc, limit, offset,
            )
            total = await conn.fetchval(
                """
                SELECT COUNT(*) FROM (
                    SELECT user_id FROM reputation_transactions
                    WHERE guild_id = $1 AND amount > 0
                      AND created_at >= $2
                    GROUP BY user_id
                ) t
                """,
                guild_id, start_utc,
            )
        return ([(int(r["user_id"]), int(r["total"])) for r in rows],
                int(total or 0))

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

    raise ValueError(f"unknown rating kind: {kind}")


def _display_name(guild: discord.Guild | None, user_id: int) -> str:
    if guild is not None:
        member = guild.get_member(user_id)
        if member is not None:
            return member.display_name
    return f"user {user_id}"


async def render_card(
    kind: str,
    guild: discord.Guild,
    page: int = 0,
    *,
    show_info: bool = False,
) -> discord.ui.LayoutView:
    """CV2-карточка рейтинга по утверждённому HTML.

    Источник чисел остаётся реальным (PG/voice/message activity).
    Статические имена, значения и позиции из HTML-демо не используются.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown rating kind: {kind}")
    start = week_start_almaty()
    # Resolve the real page count before rendering. If a persistent
    # button is stale after the leaderboard shrinks, clamp and fetch the
    # last valid page again instead of showing an empty page with a
    # misleading "last page" footer.
    rows, total = await _rows(
        kind, guild.id, start, PAGE_SIZE, max(0, page) * PAGE_SIZE)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    clamped_page = max(0, min(page, pages - 1))
    if clamped_page != page:
        page = clamped_page
        rows, total = await _rows(
            kind, guild.id, start, PAGE_SIZE, page * PAGE_SIZE)
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    else:
        page = clamped_page

    lines = [
        SUBTITLE_BY_KIND[kind],
        "сброс : по недельному периоду",
    ]
    if rows:
        for i, (uid, score) in enumerate(rows, start=page * PAGE_SIZE + 1):
            name = _display_name(guild, uid)
            lines.append(
                f"{i}. {_esc(name)} — **{_VALUE_FMT[kind](score)}**"
            )
    else:
        lines.append("пока нет данных за неделю")

    if show_info:
        lines.extend(["", INFO_BY_KIND[kind]])

    body = "\n".join(lines)
    if len(body) > 1900:
        body = body[:1900]

    nav = discord.ui.ActionRow()
    prev_btn = discord.ui.Button(
        label="◁", style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:rt:{kind}:{page - 1}:{int(show_info)}",
        disabled=page <= 0)
    next_btn = discord.ui.Button(
        label="▷", style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:rt:{kind}:{page + 1}:{int(show_info)}",
        disabled=page >= pages - 1)
    info_btn = discord.ui.Button(
        label="ⓘ", style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:rt:info:{kind}:{page}:{int(show_info)}",
    )
    nav.add_item(prev_btn)
    nav.add_item(next_btn)
    nav.add_item(info_btn)

    return social_style.compact_view(
        TITLE_BY_KIND[kind], body,
        footer=f"страница {page + 1}/{pages} ・ r!z3",
        thumbnail=f"attachment://{ART_FILE_BY_KIND[kind]}",
        rows=[nav], timeout=None,
    )

def _esc(text: str) -> str:
    import discord.utils
    return discord.utils.escape_markdown(str(text))


class RatingPageButton(
    discord.ui.DynamicItem[discord.ui.Button], template=_RT_RE
):
    """Persistent пагинация рейтингов — stateless по custom_id."""

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        kind = match.group("kind")
        page = int(match.group("page"))
        button = discord.ui.Button(
            label=item.label or "•",
            style=discord.ButtonStyle.secondary,
            custom_id=item.custom_id,
            disabled=item.disabled,
        )

        info_flag = match.group("info")
        show_info = info_flag == "1" if info_flag is not None else False

        async def callback(inter: discord.Interaction) -> None:
            await _on_page(inter, kind, page, show_info=show_info)

        button.callback = callback
        return cls(button)


class RatingInfoButton(
    discord.ui.DynamicItem[discord.ui.Button], template=_INFO_RE
):
    """Persistent inline help toggle for a weekly rating card."""

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        kind = match.group("kind")
        page = int(match.group("page"))
        shown = match.group("shown") == "1"
        button = discord.ui.Button(
            label=item.label or "ⓘ",
            style=discord.ButtonStyle.secondary,
            custom_id=item.custom_id,
            disabled=item.disabled,
        )

        async def callback(inter: discord.Interaction) -> None:
            await _on_info(inter, kind, page, shown=shown)

        button.callback = callback
        return cls(button)


def _rating_attachments(interaction: discord.Interaction, kind: str):
    """Keep the exact preview thumbnail attached across V2 message edits."""
    message = getattr(interaction, "message", None)
    attachments = list(getattr(message, "attachments", None) or [])
    filename = ART_FILE_BY_KIND[kind]
    if not any(getattr(item, "filename", None) == filename
               for item in attachments):
        from pathlib import Path
        path = (
            Path(__file__).resolve().parent.parent
            / "assets" / "panels" / filename
        )
        if path.exists():
            attachments.append(discord.File(str(path), filename=filename))
    return attachments


async def _rating_interaction_allowed(
    interaction: discord.Interaction, kind: str
) -> bool:
    if interaction.guild is None or kind not in KINDS:
        return False
    try:
        return await panel_binding_guard.is_current(
            interaction, SLOT_BY_KIND[kind])
    except Exception:
        return False


async def _on_info(
    interaction: discord.Interaction,
    kind: str,
    page: int,
    *,
    shown: bool,
) -> None:
    if page < 0 or not await _rating_interaction_allowed(interaction, kind):
        await interaction.response.send_message(
            "Недоступно.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    try:
        await interaction.response.defer()
        view = await render_card(
            kind, interaction.guild, page, show_info=not shown)
        await interaction.edit_original_response(
            view=view,
            attachments=_rating_attachments(interaction, kind),
            allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        logger.exception("rating info toggle failed kind=%s", kind)
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "Не удалось обновить карточку.", ephemeral=True)


async def _on_page(
    interaction: discord.Interaction,
    kind: str,
    page: int,
    *,
    show_info: bool = False,
) -> None:
    guild = interaction.guild
    if page < 0 or not await _rating_interaction_allowed(interaction, kind):
        await interaction.response.send_message(
            "Недоступно.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    try:
        await interaction.response.defer()
        view = await render_card(
            kind, guild, page, show_info=show_info)
        await interaction.edit_original_response(
            view=view,
            attachments=_rating_attachments(interaction, kind),
            allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        logger.exception("rating page render failed kind=%s", kind)
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "Не удалось обновить рейтинг.", ephemeral=True)

