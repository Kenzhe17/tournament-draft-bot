"""Welcome-карточка Components V2 для новых участников (Session 18).

Утверждённый дизайн (docs/design/DESIGN_SYSTEM.md §4.1,
docs/design/CARD_TEMPLATES.md §3):

- Title: ``welcome to r!z3, enjoy your stay!``
- Author: имя нового участника + его аватар (Section thumbnail).
- Description: ``{mention} добро пожаловать ♡`` + список стартовых
  каналов ``✿・{info_channel}`` / ``✿・{roles_channel}`` /
  ``✿・{chat_channel}``.
- Footer: ``♡ наше сообщество стало больше — теперь нас {member_count}``.

Компактная social-карточка: маленький anime thumbnail справа
(assets/social/welcome_thumb.png, опционален), без большого баннера
и без кнопок. member_count — реальный guild.member_count, без +1.

Каналы резолвятся через существующий configuration resolver
(services/discord_cfg + info_store + env-fallback'и config.py);
production ID не хардкодятся — невалидные/недоступные ID просто
пропускаются.

send_welcome_message() — единственная точка отправки: проверка
feature.welcome_enabled, поиск канала, сборка карточки. Используется
и on_member_join, и /welcometest.
"""

from __future__ import annotations

import logging
from pathlib import Path

import discord

from config import (
    CHAT_CHANNEL_ID,
    INFO_CHANNEL_ID,
    ROLES_CHANNEL_ID,
    WELCOME_CHANNEL_ID,
)
from services.discord_cfg import channel_id as cfg_channel_id
from utils.design.formatters import muted
from utils.design.layouts import DesignView

logger = logging.getLogger(__name__)

WELCOME_TITLE = "welcome to r!z3, enjoy your stay!"

SOCIAL_DIR = (
    Path(__file__).resolve().parents[1] / "assets" / "social"
)
WELCOME_THUMB_PATH = SOCIAL_DIR / "welcome_thumb.png"
WELCOME_THUMB_FILENAME = "welcome_thumb.png"


# ---------------------------------------------------------------------------
# Резолв каналов
# ---------------------------------------------------------------------------

def _valid_channel_id(value: int | None) -> int | None:
    try:
        cid = int(value or 0)
    except (TypeError, ValueError):
        return None
    return cid if cid > 0 else None


async def _channel_ref(
    guild: discord.Guild | None, channel_id: int
) -> str | None:
    """'<#id>' если канал существует и доступен, иначе None."""
    if guild is None or channel_id <= 0:
        return None
    channel = guild.get_channel(channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(channel_id)
        except Exception:  # noqa: BLE001 — невалидный/недоступный ID
            return None
    return f"<#{channel.id}>"


async def resolve_welcome_channels(
    guild: discord.Guild | None, *, guild_id: int | None = None
) -> list[tuple[str, str]]:
    """Список (label, channel_ref) стартовых каналов для карточки.

    Порядок: информация → роли → чат. Каждый ID проходит через
    configuration resolver (discord_cfg → env → info_store) и
    проверяется на существование в гильдии.
    """
    gid = guild_id if guild_id is not None else (guild.id if guild else 0)

    info_id = _valid_channel_id(INFO_CHANNEL_ID)
    if info_id is None and guild is not None:
        try:
            from storage.info_store import info_store
            info_id = _valid_channel_id(await info_store.get_channel_id(guild.id))
        except Exception:  # noqa: BLE001
            info_id = None

    roles_id = _valid_channel_id(
        cfg_channel_id(gid, "discord.roles_channel_id", ROLES_CHANNEL_ID)
    )
    chat_id = _valid_channel_id(
        cfg_channel_id(gid, "discord.chat_channel_id", CHAT_CHANNEL_ID)
    )

    candidates = (
        ("info", info_id),
        ("roles", roles_id),
        ("chat", chat_id),
    )
    out: list[tuple[str, str]] = []
    for _label, cid in candidates:
        if cid is None:
            continue
        ref = await _channel_ref(guild, cid)
        if ref:
            out.append((_label, ref))
    return out


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------

def welcome_thumb_media() -> str | None:
    """attachment://-media для маленького anime thumbnail, если файл есть."""
    if WELCOME_THUMB_PATH.exists():
        return f"attachment://{WELCOME_THUMB_FILENAME}"
    return None


def build_welcome_view(
    member: discord.Member,
    *,
    channels: list[tuple[str, str]] | None = None,
    member_count: int | None = None,
    thumb_media: str | None = None,
) -> discord.ui.LayoutView:
    """Собрать компактную welcome-карточку (без кнопок и баннера)."""
    view = DesignView(title=WELCOME_TITLE, timeout=None)

    # Author-блок: имя участника + аватар (Section thumbnail).
    avatar_url = None
    try:
        avatar = member.display_avatar
        avatar_url = avatar.url if avatar else None
    except Exception:  # noqa: BLE001
        avatar_url = None

    body = f"{member.mention} добро пожаловать ♡"
    if thumb_media:
        # Маленький anime thumbnail справа — у авторского блока.
        view.section_text(body, thumbnail=thumb_media)
    elif avatar_url:
        view.section_text(body, thumbnail=avatar_url)
    else:
        view.text(body)

    # Стартовые каналы.
    if channels:
        view.sep()
        lines = ["начни с этих каналов:"]
        lines.extend(f"✿・{ref}" for _label, ref in channels)
        view.text("\n".join(lines))

    # Footer: реальный member_count, без искусственного +1.
    if member_count and member_count > 0:
        view.sep()
        view.text(muted(
            f"♡ наше сообщество стало больше — теперь нас {member_count}"
        ))
    return view


# ---------------------------------------------------------------------------
# Отправка
# ---------------------------------------------------------------------------

async def _find_channel(
    client: discord.Client, member: discord.Member
) -> tuple[discord.abc.Messageable | None, discord.Guild | None]:
    """Канал приветствий: сначала гильдия участника, затем все гильдии бота."""
    wid = _valid_channel_id(
        cfg_channel_id(member.guild.id, "discord.welcome_channel_id",
                       WELCOME_CHANNEL_ID)
    )
    if not wid:
        return None, None

    channel = member.guild.get_channel(wid)
    if channel is not None:
        return channel, member.guild
    try:
        channel = await member.guild.fetch_channel(wid)
        return channel, member.guild
    except discord.HTTPException as e:
        logger.warning(
            f"Welcome channel fetch failed in member guild "
            f"{member.guild.id}: {e}")

    for g in client.guilds:
        if g.id == member.guild.id:
            continue
        ch = g.get_channel(wid)
        if ch is None:
            try:
                ch = await g.fetch_channel(wid)
            except discord.HTTPException as e:
                logger.warning(
                    f"Welcome channel fetch failed in guild {g.id}: {e}")
                ch = None
        if ch is not None:
            return ch, g
    return None, None


async def send_welcome_message(
    client: discord.Client, member: discord.Member
) -> bool:
    """Отправить welcome-карточку. True — сообщение отправлено."""
    if member.bot:
        return False

    # Control Center (PG) → legacy settings.json fallback в peek.
    from services.settings_service import settings_service
    if not settings_service.peek(member.guild.id, "feature.welcome_enabled"):
        return False

    channel, channel_guild = await _find_channel(client, member)
    if channel is None:
        logger.error(
            f"Welcome channel {WELCOME_CHANNEL_ID} not found "
            f"(member guild {member.guild.id}, bot guilds: "
            f"{[g.id for g in client.guilds]})")
        return False

    # Реальный member_count — без искусственного +1 (кэш Discord
    # может уже включать нового участника или отставать — оба
    # варианта честнее, чем подгонка).
    member_count = member.guild.member_count or \
        getattr(member.guild, "approximate_member_count", None)

    guild = channel_guild or member.guild
    channels = await resolve_welcome_channels(guild)

    # Control Center template override: admin_templates['welcome.card']
    # (guild → global). Если шаблон есть и валиден — используем его
    # вместо стандартной карточки; при ошибке — fallback на дефолт.
    custom_view = None
    try:
        from services.cv2_templates import render_template
        from storage import admin_config_store as _cfg_store
        tpl = await _cfg_store.get_template(member.guild.id, "welcome.card") \
            or await _cfg_store.get_template(0, "welcome.card")
        if tpl:
            custom_view = render_template(tpl["payload"])
    except Exception as exc:  # noqa: BLE001 — шаблон не должен ломать welcome
        logger.warning(f"welcome.card template failed, using default: {exc}")
        custom_view = None

    try:
        if custom_view is not None:
            await channel.send(view=custom_view)
        else:
            thumb_media = welcome_thumb_media()
            view = build_welcome_view(
                member,
                channels=channels,
                member_count=member_count,
                thumb_media=thumb_media,
            )
            kwargs = {}
            if thumb_media and WELCOME_THUMB_PATH.exists():
                kwargs["file"] = discord.File(
                    str(WELCOME_THUMB_PATH),
                    filename=WELCOME_THUMB_FILENAME,
                )
            await channel.send(view=view, **kwargs)
        logger.info(
            f"Welcome sent to {channel.id} in guild "
            f"{guild.id} for member {member.id}")
        return True
    except Exception:
        logger.exception(
            "Failed to send welcome message to channel %s",
            WELCOME_CHANNEL_ID)
        return False
