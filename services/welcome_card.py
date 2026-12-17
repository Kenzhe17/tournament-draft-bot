"""Welcome-карточка Components V2 для новых участников.

Утверждённый макет (I1): строка «welcome @участник!» → карточка
с аватаром, счётчиком участников, ссылками на правила/роли,
приглашением и кнопками-ссылками на каналы.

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


def soft_welcome_text(member_number, member, info_id, roles_id, commands_id):
    gid = member.guild.id
    return (
        "**welcome to r!z3, enjoy your stay!**",
        f"{member.mention} ♡\nТы наш **{member_number}**-й участник.",
        f"[#начало](https://discord.com/channels/{gid}/{info_id}) ・ "
        f"[#роли](https://discord.com/channels/{gid}/{roles_id}) ・ "
        f"[#команды-бота](https://discord.com/channels/{gid}/{commands_id})",
    )


def build_soft_welcome_view(member_number, member, info_id, roles_id, commands_id):
    from services.social.common import BANNER_WELCOME, social_view
    view = social_view(BANNER_WELCOME, timeout=None)
    heading, greeting, links = soft_welcome_text(member_number, member, info_id, roles_id, commands_id)
    view.text(heading)
    view.text(greeting)
    view.sep()
    view.text(links)
    return view

_ACCENT = 0x44444B  # левая кромка карточки из утверждённого макета

# Утверждённые кастомные эмодзи Welcome Card (не переименовывать).
_EMOJI_RULES = "<:002_mwhite:1582518913646723133>"
_EMOJI_HEART = "<:002_aheart:1582518881442988194>"
_EMOJI_INVITE = "<a:002_white_swirl:1582519223421378730>"

# Эмодзи вступления в заголовке карточки (ID из ТЗ; имя резолвится
# из кэша гильдии, разметка строится по ID).
_JOIN_EMOJI_ID = 1554202269594034227

# Канал «🔊・перекинуть» — целевой для кнопки voice.
VOICE_LINK_CHANNEL_ID = 1575514732302172344

# Кастомные эмодзи кнопок info/voice/chat (ID из ТЗ). Эмодзи ищется
# в кэше гильдии; если не найден — fallback на unicode в label.
_BTN_EMOJI_IDS = {
    "info": 1579554593912660020,
    "voice": 1579554938214809640,
    "chat": 1579554403512225882,
}
_BTN_FALLBACK = {"info": "🪐", "voice": "🔊", "chat": "💬"}


def _channel_url(guild_id: int, channel_id: int | None) -> str | None:
    if not channel_id:
        return None
    return f"https://discord.com/channels/{guild_id}/{channel_id}"


def build_welcome_view(
    member: discord.Member,
    *,
    member_count: int | None = None,
    rules_channel_id: int | None = None,
    roles_channel_id: int | None = None,
    chat_channel_id: int | None = None,
    social_channel_id: int | None = None,
    info_channel_id: int | None = None,
    voice_channel_id: int | None = VOICE_LINK_CHANNEL_ID,
) -> discord.ui.LayoutView:
    """CV2-view приветствия — второй референс: заголовок с числом
    участников и иконкой бота."""
    guild = member.guild
    gid = guild.id if guild else 0
    count = member_count if member_count is not None else (
        getattr(guild, "member_count", None) or 0)
    count_text = f"{max(1, count):,}".replace(",", " ")

    rules_ref = (
        f"<#{rules_channel_id}>" if rules_channel_id else "#правила")
    roles_ref = (
        f"<#{roles_channel_id}>" if roles_channel_id else "#роли")

    flower = _EMOJI_RULES
    heart = _EMOJI_HEART
    invite = _EMOJI_INVITE

    # Thumbnail — аватар нового участника (display avatar; для
    # пользователя без своего аватара Discord отдаёт дефолтный).
    member_avatar = getattr(member, "display_avatar", None)
    accessory = (
        discord.ui.Thumbnail(media=member_avatar.url)
        if member_avatar is not None else None
    )

    join_emoji = discord.utils.get(
        getattr(guild, "emojis", None) or [], id=_JOIN_EMOJI_ID)
    join_prefix = f"{join_emoji} " if join_emoji is not None else ""
    card_text = (
        f"{join_prefix}Ты стал нашим {count_text} участником !!\n\n"
        f"{flower} ・ прочитай {rules_ref}\n"
        f"{heart} ・ выбери {roles_ref}\n"
        f"{invite} ・ пригласи друзей!"
    )
    section_children = [discord.ui.TextDisplay(card_text)]
    section = (
        discord.ui.Section(*section_children, accessory=accessory)
        if accessory is not None
        else discord.ui.TextDisplay(card_text)
    )

    view = discord.ui.LayoutView(timeout=None)
    # Приветствие — отдельной строкой над карточкой в том же сообщении
    # (не дублируется внутри Embed).
    view.add_item(discord.ui.TextDisplay(
        content=f"Welcome {member.mention}!"))
    container = discord.ui.Container(
        section, accent_color=_ACCENT)
    view.add_item(container)

    # Три кнопки-ссылки под карточкой: info / voice / chat.
    # Иконки — утверждённые кастомные эмодзи гильдии.
    links: list[tuple[str, str, int]] = []
    seen: set[str] = set()
    for key, cid in (
        ("info", info_channel_id),
        ("voice", voice_channel_id),
        ("chat", chat_channel_id),
    ):
        url = _channel_url(gid, cid)
        if url and url not in seen:
            seen.add(url)
            links.append((key, url, _BTN_EMOJI_IDS[key]))
    if links:
        row = discord.ui.ActionRow()
        guild_emojis = getattr(guild, "emojis", None)
        for key, url, emoji_id in links[:5]:
            emoji = (
                discord.utils.get(guild_emojis, id=emoji_id)
                if guild_emojis is not None else None
            )
            label = key if emoji is not None else (
                f"{_BTN_FALLBACK[key]} {key}")
            row.add_item(discord.ui.Button(
                label=label, url=url, emoji=emoji,
                style=discord.ButtonStyle.link))
        view.add_item(row)

    return view


async def _find_channel(
    client: discord.Client, member: discord.Member
) -> tuple[discord.abc.Messageable | None, discord.Guild | None]:
    """Канал приветствий: сначала гильдия участника, затем все гильдии бота."""
    channel = member.guild.get_channel(WELCOME_CHANNEL_ID)
    if channel is not None:
        return channel, member.guild
    try:
        channel = await member.guild.fetch_channel(WELCOME_CHANNEL_ID)
        return channel, member.guild
    except discord.HTTPException as e:
        logger.warning(
            f"Welcome channel fetch failed in member guild "
            f"{member.guild.id}: {e}")

    for g in client.guilds:
        if g.id == member.guild.id:
            continue
        ch = g.get_channel(WELCOME_CHANNEL_ID)
        if ch is None:
            try:
                ch = await g.fetch_channel(WELCOME_CHANNEL_ID)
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
    if member.bot or not WELCOME_CHANNEL_ID:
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

    guild = member.guild

    # Soft welcome (owner_soft_migration): утверждённый баннер и
    # отдельный шаблон — имеет приоритет над стандартной карточкой.
    number = guild.member_count
    if number is None or number < 1:
        logger.warning("Welcome skipped: member_count unavailable guild=%s", guild.id)
        return False
    soft = soft_welcome_config(guild.id)
    if soft:
        from services.social.common import BANNER_WELCOME, banner_file
        gid = guild.id
        if not channel.permissions_for(guild.me).attach_files:
            logger.warning("Soft welcome skipped: missing attach_files guild=%s", gid)
            return False
        if channel.id != soft["welcome_id"]:
            logger.warning("Soft welcome skipped: route changed guild=%s", gid)
            return False
        info_id, roles_id, commands_id = (soft[k] for k in ("info_id", "roles_id", "commands_id"))
        for cid in (info_id, roles_id, commands_id):
            if await channel_routing.resolve_explicit(guild, cid) is None:
                logger.warning("Soft welcome skipped: invalid link guild=%s channel=%s", gid, cid)
                return False
        try:
            view = build_soft_welcome_view(number, member, info_id, roles_id, commands_id)
            await channel.send(view=view, file=banner_file(BANNER_WELCOME),
                               allowed_mentions=discord.AllowedMentions(
                                   users=[member], roles=False, everyone=False, replied_user=False))
            logger.info("Soft welcome sent guild=%s channel=%s member=%s", gid, channel.id, member.id)
            return True
        except Exception:
            logger.exception("Soft welcome send failed guild=%s", gid)
            return False

    from services import channel_routing
    rules_id = (
        channel_routing.configured_id(guild.id, "rules")
        or channel_routing.configured_id(guild.id, "info")
        or INFO_CHANNEL_ID or None)
    roles_id = (
        channel_routing.configured_id(guild.id, "roles") or None)
    chat_id = (
        channel_routing.configured_id(guild.id, "chat") or None)
    info_id = (
        channel_routing.configured_id(guild.id, "info")
        or rules_id)
    social_id = (
        channel_routing.configured_id(guild.id, "social")
        or chat_id)

    # Control Center template override: admin_templates['welcome.card']
    # (guild → global). Если шаблон есть и валиден — используем его
    # вместо стандартной карточки; при ошибке — fallback на дефолт.
    custom_view = None
    try:
        from services.cv2_templates import render_template
        from storage import admin_config_store as _cfg_store
        tpl = await _cfg_store.get_template(guild.id, "welcome.card") \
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
            view = build_welcome_view(
                member,
                member_count=guild.member_count,
                rules_channel_id=rules_id,
                roles_channel_id=roles_id,
                chat_channel_id=chat_id,
                social_channel_id=social_id,
                info_channel_id=info_id,
            )
            await channel.send(view=view)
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
