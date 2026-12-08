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
    "rep": "недельный REP",
    "voice": "голосовая активность",
    "msgs": "сообщения",
}
_VALUE_FMT = {
    "rep": lambda v: f"{v} REP",
    "voice": lambda v: _fmt_hours(v),
    "msgs": lambda v: f"{v} сообщ.",
}

_RT_RE = r"rz3:rt:(?P<kind>rep|voice|msgs):(?P<page>\d+)"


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
    kind: str, guild: discord.Guild, page: int = 0
) -> discord.ui.LayoutView:
    """CV2-карточка рейтинга. kind ∈ rep|voice|msgs."""
    if kind not in KINDS:
        raise ValueError(f"unknown rating kind: {kind}")
    start = week_start_almaty()
    rows, total = await _rows(
        kind, guild.id, start, PAGE_SIZE, page * PAGE_SIZE)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))

    lines = [
        social_style.line(
            f"неделя с {start.strftime('%d.%m')} · "
            f"участников: {total}",
            social_style.icon("sparkle", guild=guild),
        )
    ]
    if rows:
        for i, (uid, score) in enumerate(rows, start=page * PAGE_SIZE + 1):
            name = _display_name(guild, uid)
            lines.append(
                social_style.line(
                    f"{i}. {_esc(name)} — "
                    f"**{_VALUE_FMT[kind](score)}**",
                )
            )
    else:
        lines.append(social_style.line("пока нет данных за неделю"))

    body = "\n".join(lines)
    if len(body) > 1900:
        body = body[:1900]

    nav = discord.ui.ActionRow()
    prev_btn = discord.ui.Button(
        label="‹", style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:rt:{kind}:{page - 1}", disabled=page <= 0)
    next_btn = discord.ui.Button(
        label="›", style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:rt:{kind}:{page + 1}",
        disabled=page >= pages - 1)
    nav.add_item(prev_btn)
    nav.add_item(next_btn)

    return social_style.compact_view(
        TITLE_BY_KIND[kind], body,
        footer=f"страница {page + 1}/{pages}",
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
