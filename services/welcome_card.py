"""Welcome-карточка Components V2 для новых участников.

Soft: компактная утверждённая карточка — member count, thumbnail,
короткие ссылки и две навигационные кнопки. Другие guild сохраняют
legacy-шаблон.

send_welcome_message() — полная логика отправки: проверка настройки,
поиск канала WELCOME_CHANNEL_ID (env). Используется и on_member_join,
и /welcometest.
"""

from __future__ import annotations

import logging

import discord

logger = logging.getLogger(__name__)

from config import INFO_CHANNEL_ID, WELCOME_CHANNEL_ID
from services import channel_routing

SOFT_WELCOME_SETTING = "discord.soft_welcome"


def soft_welcome_config(guild_id):
    from services.settings_service import settings_service
    value = settings_service.peek(guild_id, SOFT_WELCOME_SETTING)
    if (isinstance(value, dict) and value.get("guild_id") == guild_id
            and all(channel_routing.valid_id(value.get(k)) for k in
                    ("welcome_id", "info_id", "roles_id", "commands_id"))):
        return value
    return None


def soft_welcome_text(member_number, member, rules_id, roles_id):
    """Текст утверждённой welcome-карточки; ссылки ведут в каналы этого сервера."""
    gid = member.guild.id
    lines = [f"нас уже **{member_number:,}**!".replace(",", " ")]
    if rules_id:
        lines.append(
            f"・ прочитай [правила](https://discord.com/channels/{gid}/{rules_id})")
    if roles_id:
        lines.append(
            f"・ выбери [роли](https://discord.com/channels/{gid}/{roles_id})")
    lines.extend(("・ пригласи друзей!", "рады видеть тебя здесь ♡"))
    return (
        "welcome to r!z3, enjoy your stay!",
        f"welcome {member.mention} !",
        "\n".join(lines),
    )


def build_soft_welcome_view(
    member_number, member, rules_id, roles_id, social_id=None, chat_id=None
) -> discord.ui.LayoutView:
    """Компактная карточка по утверждённому макету: участник, счётчик и переходы."""
    from utils.design.layouts import DesignView

    heading, greeting, details = soft_welcome_text(
        member_number, member, rules_id, roles_id)
    view = DesignView(title=heading, timeout=None)

    avatar = getattr(member, "display_avatar", None)
    thumbnail = getattr(avatar, "url", None) if avatar else None
    if not thumbnail:
        guild_icon = getattr(member.guild, "icon", None)
        thumbnail = getattr(guild_icon, "url", None) if guild_icon else None

    if thumbnail:
        view.section_text(greeting, thumbnail=thumbnail)
    else:
        view.text(greeting)

    view.sep()
    view.text(details)
    buttons = []
    gid = member.guild.id
    if social_id:
        buttons.append(discord.ui.Button(
            label="социальное ↗", style=discord.ButtonStyle.link,
            url=f"https://discord.com/channels/{gid}/{social_id}"))
    if chat_id:
        buttons.append(discord.ui.Button(
            label="чат ↗", style=discord.ButtonStyle.link,
            url=f"https://discord.com/channels/{gid}/{chat_id}"))
    if buttons:
        view.row(*buttons)
    return view


def build_welcome_view(
    member_number: int,
    member: discord.Member,
    info_channel_id: int | None = None,
) -> discord.ui.LayoutView:
    """Собрать V2-view приветствия с баннером welcome.png."""
    from services.social.common import BANNER_WELCOME, social_view

    info_ref = f"<#{info_channel_id}>" if info_channel_id else "#информация"
    view = social_view(BANNER_WELCOME, timeout=None)
    view.text(
        "**Добро пожаловать на сервер**, "
        f"{member.mention}!\n\n"
        f"Ты стал(а) нашим **{member_number}-м** участником"
    )
    view.sep()
    view.text(
        "Рады видеть тебя среди нас. Ознакомься с информацией и "
        f"правилами в {info_ref}."
    )
    view.sep()
    view.text("୨୧ надеемся, тебе у нас понравится ୨୧")
    return view


async def _find_channel(
    client: discord.Client, member: discord.Member
) -> tuple[discord.abc.Messageable | None, discord.Guild | None]:
    """Resolve only in the joining guild; never relay welcomes across servers."""
    guild = member.guild
    soft = soft_welcome_config(guild.id)
    cid = soft["welcome_id"] if soft else channel_routing.configured_id(
        guild.id, "welcome", default=WELCOME_CHANNEL_ID)
    channel = await channel_routing.resolve_explicit(guild, cid, send=True)
    return (channel, guild) if channel is not None else (None, None)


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
            "Welcome channel unavailable in guild %s (configured route or permissions)",
            member.guild.id)
        return False

    # discord.py increments member_count before dispatching on_member_join.
    # Do not add one again, including for /welcometest.
    number = member.guild.member_count
    if number is None or number < 1:
        logger.warning("Welcome skipped: member_count unavailable guild=%s", member.guild.id)
        return False
    soft = soft_welcome_config(member.guild.id)
    if soft:
        gid = member.guild.id
        if channel.id != soft["welcome_id"]:
            logger.warning("Soft welcome skipped: route changed guild=%s", gid)
            return False

        # The approved compact card is a classic Discord embed:
        # welcome mention + real member count + small member thumbnail,
        # short rules/roles/invite lines, and same-guild Social/Chat links.
        # It deliberately has no oversized welcome banner.
        async def verified_welcome_channel(key: str):
            candidate = soft.get(key)
            if not channel_routing.valid_id(candidate):
                return None
            if await channel_routing.resolve_explicit(
                    member.guild, candidate) is None:
                logger.warning(
                    "Welcome link skipped: key=%s guild=%s channel=%s",
                    key, gid, candidate)
                return None
            return candidate

        # Prefer dedicated runtime routes; legacy stored IDs remain fallbacks.
        rules_id = channel_routing.configured_id(gid, "rules")
        if rules_id and await channel_routing.resolve_explicit(
                member.guild, rules_id) is None:
            rules_id = None
        if not rules_id:
            rules_id = await verified_welcome_channel("rules_id")
        if rules_id is None:
            rules_id = await verified_welcome_channel("info_id")

        roles_id = channel_routing.configured_id(gid, "roles")
        if roles_id and await channel_routing.resolve_explicit(
                member.guild, roles_id) is None:
            roles_id = None
        if not roles_id:
            roles_id = await verified_welcome_channel("roles_id")
        social_id = channel_routing.configured_id(gid, "social")
        chat_id = channel_routing.configured_id(gid, "chat")
        for key, candidate in (("social", social_id), ("chat", chat_id)):
            if candidate and await channel_routing.resolve_explicit(
                    member.guild, candidate) is None:
                logger.warning(
                    "Welcome link skipped: key=%s guild=%s channel=%s",
                    key, gid, candidate)
                if key == "social":
                    social_id = None
                else:
                    chat_id = None
        try:
            view = build_soft_welcome_view(
                number, member, rules_id, roles_id, social_id, chat_id)
            allowed_mentions = discord.AllowedMentions(
                users=[member],
                roles=False,
                everyone=False,
                replied_user=False,
            )
            await channel.send(
                view=view,
                allowed_mentions=allowed_mentions,
            )
            logger.info(
                "Approved welcome sent guild=%s channel=%s member=%s",
                gid, channel.id, member.id)
            return True
        except Exception:
            logger.exception("Approved welcome send failed guild=%s", gid)
            return False

    info_channel_id = INFO_CHANNEL_ID or None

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
            from services.social.common import BANNER_WELCOME, banner_file
            view = build_welcome_view(number, member, info_channel_id)
            await channel.send(view=view, file=banner_file(BANNER_WELCOME))
        logger.info(
            f"Welcome sent to {channel.id} in guild "
            f"{channel_guild.id if channel_guild else '?'} "
            f"for member {member.id}")
        return True
    except Exception:
        logger.exception(
            "Failed to send welcome message to channel %s",
            WELCOME_CHANNEL_ID)
        return False
