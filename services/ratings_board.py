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
    """Компактный формат времени из утверждённой карточки рейтинга."""
    minutes = max(0, int(seconds)) // 60
    return f"{minutes // 60}ч {minutes % 60:02d}м"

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
    rows, total = await _rows(
        kind, guild.id, start, PAGE_SIZE, page * PAGE_SIZE)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))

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


# ---------------------------------------------------------------- unified ratings hub (HTML preview D6 rev2)

HUB_FILTERS = ("all", *KINDS)
HUB_FILTER_LABELS = {
    "all": "Все",
    "rep": "REP",
    "voice": "Войс",
    "msgs": "Сообщения",
}
HUB_SLOT = "ratings"
_HUB_RE = (
    r"rz3:rh:(?P<action>f|p|i):"
    r"(?P<filter>all|rep|voice|msgs)"
    r"(?::(?P<kind>rep|voice|msgs))?"
    r"(?::(?P<page>[0-9]+))?"
    r":(?P<state>(?:[0-9]+,){5}[0-9]+)"
)


def _hub_state(raw: str | None = None) -> list[int]:
    if not raw:
        return [0, 0, 0, 0, 0, 0]
    try:
        values = [int(v) for v in raw.split(",")]
    except (TypeError, ValueError):
        return [0, 0, 0, 0, 0, 0]
    if len(values) != 6 or any(v < 0 for v in values):
        return [0, 0, 0, 0, 0, 0]
    return values


def _hub_state_id(state: list[int]) -> str:
    return ",".join(str(max(0, int(v))) for v in state)


def _hub_custom_id(
    action: str,
    selected: str,
    state: list[int],
    *,
    kind: str | None = None,
    page: int | None = None,
) -> str:
    parts = ["rz3", "rh", action, selected]
    if kind is not None:
        parts.append(kind)
    if page is not None:
        parts.append(str(max(0, page)))
    parts.append(_hub_state_id(state))
    value = ":".join(parts)
    if len(value) > 100:
        raise ValueError("rating hub custom_id exceeds Discord limit")
    return value


def _hub_card_buttons(
    kind: str,
    selected: str,
    state: list[int],
    pages: int,
) -> discord.ui.ActionRow:
    index = KINDS.index(kind)
    page_value = state[index * 2]
    row = discord.ui.ActionRow()
    row.add_item(discord.ui.Button(
        label="◁",
        style=discord.ButtonStyle.secondary,
        custom_id=_hub_custom_id(
            "p", selected, state, kind=kind,
            page=max(0, page_value - 1)),
        disabled=page_value <= 0,
    ))
    row.add_item(discord.ui.Button(
        label="▷",
        style=discord.ButtonStyle.secondary,
        custom_id=_hub_custom_id(
            "p", selected, state, kind=kind,
            page=min(max(0, pages - 1), page_value + 1)),
        disabled=page_value >= pages - 1,
    ))
    row.add_item(discord.ui.Button(
        label="ⓘ",
        style=discord.ButtonStyle.secondary,
        custom_id=_hub_custom_id("i", selected, state, kind=kind),
    ))
    return row


async def render_hub_card(
    guild: discord.Guild,
    selected: str = "all",
    state: list[int] | None = None,
) -> discord.ui.LayoutView:
    """Single D6 ratings panel with HTML-style filters and per-card controls."""
    if selected not in HUB_FILTERS:
        selected = "all"
    state = list(state or [0, 0, 0, 0, 0, 0])
    if len(state) != 6:
        state = [0, 0, 0, 0, 0, 0]
    start = week_start_almaty()
    visible = KINDS if selected == "all" else (selected,)
    cards = {}

    # Clamp each visible card state before rendering the shared filter controls.
    for kind in visible:
        index = KINDS.index(kind)
        page = max(0, state[index * 2])
        rows, total = await _rows(
            kind, guild.id, start, PAGE_SIZE, page * PAGE_SIZE)
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(page, pages - 1)
        state[index * 2] = page
        cards[kind] = (rows, total, pages, page)

    view = discord.ui.LayoutView(timeout=None)
    nav_card = discord.ui.Container()
    nav_card.add_item(discord.ui.TextDisplay(
        content="◜ рейтинги\nеженедельная активность"))
    filter_row = discord.ui.ActionRow()
    for key in HUB_FILTERS:
        filter_row.add_item(discord.ui.Button(
            label=HUB_FILTER_LABELS[key],
            style=discord.ButtonStyle.secondary,
            disabled=(selected == key),
            custom_id=_hub_custom_id("f", key, state),
        ))
    nav_card.add_item(filter_row)
    view.add_item(nav_card)

    for kind in visible:
        rows, total, pages, page = cards[kind]
        index = KINDS.index(kind)
        show_info = bool(state[index * 2 + 1])
        body_lines = []
        if rows:
            for place, (uid, score) in enumerate(
                    rows, start=page * PAGE_SIZE + 1):
                name = _display_name(guild, uid)
                body_lines.append(
                    f"{place}. {_esc(name)} — "
                    f"**{_VALUE_FMT[kind](score)}**")
        else:
            body_lines.append("пока нет данных за неделю")
        if show_info:
            body_lines.extend(["", INFO_BY_KIND[kind]])

        card = discord.ui.Container()
        heading = discord.ui.TextDisplay(content=(
            f"{TITLE_BY_KIND[kind]}\n"
            f"{SUBTITLE_BY_KIND[kind]}\n"
            "сброс : по недельному периоду"
        ))
        card.add_item(discord.ui.Section(
            heading,
            accessory=discord.ui.Thumbnail(
                media=f"attachment://{ART_FILE_BY_KIND[kind]}"),
        ))
        card.add_item(discord.ui.TextDisplay(
            content="\n".join(body_lines)[:1900]))
        card.add_item(discord.ui.Separator())
        card.add_item(discord.ui.TextDisplay(
            content=f"страница {page + 1}/{pages} ・ r!z3"))
        card.add_item(_hub_card_buttons(
            kind, selected, state, pages))
        view.add_item(card)

    return view


async def _hub_interaction_allowed(
    interaction: discord.Interaction,
) -> bool:
    if interaction.guild is None:
        return False
    try:
        return await panel_binding_guard.is_current(interaction, HUB_SLOT)
    except Exception:
        return False


def _hub_attachments(interaction: discord.Interaction):
    """Retain all three exact D6 thumbnails during view edits."""
    message = getattr(interaction, "message", None)
    attachments = list(getattr(message, "attachments", None) or [])
    existing = {getattr(item, "filename", None) for item in attachments}
    from pathlib import Path
    asset_dir = Path(__file__).resolve().parent.parent / "assets" / "panels"
    for filename in ART_FILE_BY_KIND.values():
        if filename in existing:
            continue
        path = asset_dir / filename
        if path.exists():
            attachments.append(discord.File(str(path), filename=filename))
    return attachments


class RatingHubButton(
    discord.ui.DynamicItem[discord.ui.Button], template=_HUB_RE
):
    """Persistent category, pagination and info controls for one ratings hub."""

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        action = match.group("action")
        selected = match.group("filter")
        kind = match.group("kind")
        page = int(match.group("page")) if match.group("page") else None
        state = _hub_state(match.group("state"))
        button = discord.ui.Button(
            label=item.label or "•",
            style=item.style or discord.ButtonStyle.secondary,
            custom_id=item.custom_id,
            disabled=item.disabled,
        )

        async def callback(inter: discord.Interaction) -> None:
            if not await _hub_interaction_allowed(inter):
                await inter.response.send_message(
                    "Недоступно.", ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none())
                return
            if action == "p" and kind in KINDS and page is not None:
                state[KINDS.index(kind) * 2] = max(0, page)
            elif action == "i" and kind in KINDS:
                pos = KINDS.index(kind) * 2 + 1
                state[pos] = 0 if state[pos] else 1
            try:
                await inter.response.defer()
                view = await render_hub_card(
                    inter.guild, selected=selected, state=state)
                await inter.edit_original_response(
                    view=view,
                    attachments=_hub_attachments(inter),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                logger.exception(
                    "ratings hub interaction failed action=%s kind=%s",
                    action, kind)
                if not inter.response.is_done():
                    await inter.response.send_message(
                        "Не удалось обновить рейтинги.", ephemeral=True)

        button.callback = callback
        return cls(button)
