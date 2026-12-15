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

KINDS = ("voice", "msgs")
SLOT_BY_KIND = {k: f"ratings_{k}" for k in KINDS}
TITLE_BY_KIND = {
    "voice": "голосовые",
    "msgs": "сообщения",
}
# Кастомный эмодзи сообщений (утверждённый набор 002_*).
_MSGS_EMOJI = "<:002_aheart:1582518881442988194>"
_HEADING_ICON = {"voice": "🪽", "msgs": _MSGS_EMOJI}
_FOOTER_NAME = {"voice": "голосовые", "msgs": "сообщения"}
# Кастомная монохромная корона для первого места (эмодзи гильдии).
_CROWN = "<:black_crown:1562782580984782848>"
INFO_BY_KIND = {
    "voice": "Время, зачтённое за неделю в голосовых каналах.",
    "msgs": "Количество зачтённых сообщений за неделю.",
}
_THUMB_EMOJI = {"voice": "voice", "msgs": "chat"}
_VALUE_FMT = {
    "voice": lambda v: _fmt_hours(v),
    "msgs": lambda v: f"{v:,}".replace(",", " "),
}

_RT_RE = r"rz3:rt:(?P<kind>voice|msgs):(?P<page>\d+|i)"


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

    raise ValueError(f"unknown rating kind: {kind}")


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


def _next_reset_ts() -> int:
    """Epoch следующего сброса рейтинга — понедельник 00:00 Asia/Almaty."""
    start = week_start_almaty()
    from datetime import datetime as _dt
    nxt = _dt.combine(start + timedelta(days=7), time.min,
                      tzinfo=_almaty_tz())
    return int(nxt.timestamp())


async def render_card(
    kind: str, guild: discord.Guild, page: int = 0
) -> discord.ui.LayoutView:
    """CV2-карточка рейтинга. kind ∈ voice|msgs."""
    if kind not in KINDS:
        raise ValueError(f"unknown rating kind: {kind}")
    start = week_start_almaty()
    rows, total = await _rows(
        kind, guild.id, start, PAGE_SIZE, page * PAGE_SIZE)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))

    head = (
        f"## {_HEADING_ICON[kind]} ) ノライズ // {TITLE_BY_KIND[kind]}\n"
        f"Сброс <t:{_next_reset_ts()}:R> 🔄"
    )
    if rows:
        lines = []
        for rank, (uid, score) in enumerate(
                rows, start=page * PAGE_SIZE + 1):
            crown = f" {_CROWN}" if rank == 1 else ""
            lines.append(
                f"`{rank}.` <@{uid}>{crown} — "
                f"**{_VALUE_FMT[kind](score)}**")
        body = head + "\n\n" + "\n".join(lines)
    else:
        body = head + "\n\nза эту неделю пока нет записей"
    if len(body) > 1900:
        body = body[:1900]

    # Утверждённая иллюстрация из дизайн-превью (assets/panels).
    # attachment:// резолвится из файлов, приложенных при publish_panel.
    art = {"voice": "ratings_voice.jpg", "msgs": "ratings_msgs.png"}[kind]
    art_path = (
        __import__("pathlib").Path(__file__).resolve().parent.parent
        / "assets" / "panels" / art
    )
    thumb = (f"attachment://{art}" if art_path.exists()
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
        label=social_style.NEXT, style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:rt:{kind}:{page + 1}",
        disabled=page >= pages - 1))
    nav.add_item(discord.ui.Button(
        label="ⓘ", style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:rt:{kind}:i"))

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
        page = -1 if token == "i" else int(token)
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
            INFO_BY_KIND[kind], ephemeral=True,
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
