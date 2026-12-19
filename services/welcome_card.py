"""Welcome-карточка (обычный Discord Embed) для новых участников.

Утверждённый макет (I1): author «Ты стал нашим N-м участником !!»
с иконкой бота, thumbnail — аватар участника, счётчик участников,
ссылки на правила/роли, приглашение и три link-кнопки на каналы.

send_welcome_message() — полная логика отправки: проверка настройки,
поиск канала WELCOME_CHANNEL_ID (env). Используется и on_member_join,
и /welcometest. Components V2 не используется: только
``discord.Embed`` + ``discord.ui.View`` с link-кнопками.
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


def _member_count_text(count) -> str:
    return f"{max(1, int(count or 0)):,}".replace(",", " ")


def soft_welcome_text(member_number, member, info_id, roles_id, commands_id):
    gid = member.guild.id
    return (
        "**welcome to r!z3, enjoy your stay!**",
        f"{member.mention} ♡",
        f"[#начало](https://discord.com/channels/{gid}/{info_id}) ・ "
        f"[#роли](https://discord.com/channels/{gid}/{roles_id}) ・ "
        f"[#команды-бота](https://discord.com/channels/{gid}/{commands_id})",
    )


_ACCENT = 0x44444B  # монохромный акцент карточки r!z3

# Утверждённые кастомные эмодзи Welcome Card (не переименовывать).
_EMOJI_RULES = "<:002_mwhite:1582518913646723133>"
_EMOJI_HEART = "<:002_aheart:1582518881442988194>"
_EMOJI_INVITE = "<a:002_white_swirl:1582519223421378730>"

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

_EMBED_DESC_LIMIT = 4000  # лимит description у Discord Embed — 4096


def _channel_url(guild_id: int, channel_id: int | None) -> str | None:
    if not channel_id:
        return None
    return f"https://discord.com/channels/{guild_id}/{channel_id}"


def _bot_avatar_url(client) -> str | None:
    """URL аватарки бота; безопасный fallback при недоступности."""
    try:
        user = getattr(client, "user", None)
        avatar = getattr(user, "display_avatar", None)
        url = getattr(avatar, "url", None)
        return url or None
    except Exception:  # noqa: BLE001
        return None


def _member_avatar_url(member: discord.Member) -> str | None:
    try:
        avatar = getattr(member, "display_avatar", None)
        return getattr(avatar, "url", None) or None
    except Exception:  # noqa: BLE001
        return None


def _link_buttons_view(
    guild,
    *,
    info_channel_id: int | None = None,
    voice_channel_id: int | None = VOICE_LINK_CHANNEL_ID,
    chat_channel_id: int | None = None,
) -> discord.ui.View | None:
    """View с link-кнопками info/voice/chat (без callback)."""
    gid = guild.id if guild else 0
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
    if not links:
        return None
    view = discord.ui.View(timeout=None)
    guild_emojis = getattr(guild, "emojis", None)
    for key, url, emoji_id in links[:5]:
        emoji = (
            discord.utils.get(guild_emojis, id=emoji_id)
            if guild_emojis is not None else None
        )
        label = key if emoji is not None else (
            f"{_BTN_FALLBACK[key]} {key}")
        view.add_item(discord.ui.Button(
            label=label, url=url, emoji=emoji,
            style=discord.ButtonStyle.link))
    return view


def build_welcome_message(
    member: discord.Member,
    *,
    member_count: int | None = None,
    rules_channel_id: int | None = None,
    roles_channel_id: int | None = None,
    chat_channel_id: int | None = None,
    social_channel_id: int | None = None,
    info_channel_id: int | None = None,
    voice_channel_id: int | None = VOICE_LINK_CHANNEL_ID,
    bot_avatar_url: str | None = None,
) -> tuple[discord.Embed, discord.ui.View | None]:
    """Стандартный Welcome Embed + View с link-кнопками."""
    guild = member.guild
    count = member_count if member_count is not None else (
        getattr(guild, "member_count", None) or 0)

    rules_ref = (
        f"<#{rules_channel_id}>" if rules_channel_id else "#правила")
    roles_ref = (
        f"<#{roles_channel_id}>" if roles_channel_id else "#роли")

    description = (
        f"{_EMOJI_RULES} ・ прочитай {rules_ref}\n"
        f"{_EMOJI_HEART} ・ выбери {roles_ref}\n"
        f"{_EMOJI_INVITE} ・ пригласи друзей!"
    )

    embed = discord.Embed(description=description, color=_ACCENT)
    _apply_member_identity(embed, member, bot_avatar_url, count)

    view = _link_buttons_view(
        guild,
        info_channel_id=info_channel_id,
        voice_channel_id=voice_channel_id,
        chat_channel_id=chat_channel_id,
    )
    return embed, view


def _apply_member_identity(
    embed: discord.Embed,
    member,
    bot_avatar_url: str | None,
    member_count=None,
) -> None:
    """Единый author с приветствием и номером участника +
    thumbnail аватара участника для всех режимов Welcome
    (standard / soft / custom)."""
    count_text = _member_count_text(member_count)
    # Discord не рендерит markdown в Embed Author Name —
    # чистый текст без '**', иначе звёздочки видны буквально.
    author = {"name": f"Ты стал нашим {count_text}-м участником !!"}
    if bot_avatar_url:
        author["icon_url"] = bot_avatar_url
    embed.set_author(**author)
    avatar_url = _member_avatar_url(member)
    if avatar_url:
        embed.set_thumbnail(url=avatar_url)


def build_soft_welcome_message(
    member_number: int,
    member: discord.Member,
    info_id: int,
    roles_id: int,
    commands_id: int,
    bot_avatar_url: str | None = None,
) -> discord.Embed:
    """Soft welcome как обычный Embed (баннер крепится отдельно)."""
    heading, greeting, links = soft_welcome_text(
        member_number, member, info_id, roles_id, commands_id)
    embed = discord.Embed(
        description=f"{heading}\n{greeting}\n{links}",
        color=_ACCENT,
    )
    _apply_member_identity(
        embed, member, bot_avatar_url, member_count=member_number)
    return embed


def render_template_embed(
    payload: dict,
    *,
    member=None,
    bot_avatar_url: str | None = None,
    member_count=None,
) -> tuple[discord.Embed, discord.ui.View | None]:
    """Custom welcome.card template → обычный Embed + link-кнопки.

    Тот же декларативный payload, что валидирует cv2_templates
    (heading/text/separator/image/fields/button_link), но вывод —
    стандартный Embed. Ошибки валидации пробрасываются —
    вызывающий код откатывается на стандартный Welcome.
    """
    from services.cv2_templates import validate_payload

    validate_payload(payload)
    embed = discord.Embed(color=_ACCENT)
    title = payload.get("title")
    if title:
        embed.title = str(title)[:80]

    parts: list[str] = []
    buttons: list[discord.ui.Button] = []
    image_set = False
    for b in payload.get("blocks", []):
        t = b["type"]
        if t == "heading":
            parts.append(f"**{str(b['text'])[:256]}**")
        elif t == "text":
            parts.append(str(b["text"])[:4000])
        elif t == "separator":
            parts.append("———")
        elif t == "image" and not image_set:
            embed.set_image(url=str(b["url"]))
            image_set = True
        elif t == "fields":
            for f in b["fields"][:25]:
                parts.append(
                    f"**{str(f['name'])[:256]}**\n{str(f['value'])[:4000]}")
        elif t == "button_link" and len(buttons) < 5:
            buttons.append(discord.ui.Button(
                label=str(b["label"])[:80],
                style=discord.ButtonStyle.link,
                url=str(b["url"])))

    description = "\n".join(parts)
    if len(description) > _EMBED_DESC_LIMIT:
        description = description[:_EMBED_DESC_LIMIT - 1] + "…"
    if description:
        embed.description = description

    view = discord.ui.View(timeout=None)
    for btn in buttons:
        view.add_item(btn)
    if member is not None:
        _apply_member_identity(
            embed, member, bot_avatar_url, member_count=member_count)
    return embed, view if buttons else None


async def _find_channel(
    client: discord.Client, member: discord.Member
) -> tuple[discord.abc.Messageable | None, discord.Guild | None]:
    """Канал приветствий — только в гильдии участника.

    Никакого поиска одноимённого канала на других серверах бота:
    welcome не должен уходить в чужую гильдию.
    """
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
    return None, None


async def send_welcome_message(
    client: discord.Client, member: discord.Member
) -> bool:
    """Отправить welcome Embed. True — сообщение отправлено."""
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
            f"in member guild {member.guild.id}")
        return False

    guild = member.guild

    # Soft welcome (owner_soft_migration): утверждённый баннер и
    # отдельный шаблон — имеет приоритет над стандартной карточкой.
    # Любая ошибка/невалидность → откат на стандартный Embed,
    # пользователь не остаётся без приветствия.
    number = guild.member_count
    if number is None or number < 1:
        logger.warning("Welcome skipped: member_count unavailable guild=%s", guild.id)
        return False
    soft = soft_welcome_config(guild.id)
    if soft:
        try:
            from services.social.common import BANNER_WELCOME, banner_file
            gid = guild.id
            if not channel.permissions_for(guild.me).attach_files:
                raise RuntimeError("missing attach_files")
            if channel.id != soft["welcome_id"]:
                raise RuntimeError("route changed")
            info_id, roles_id, commands_id = (
                soft[k] for k in ("info_id", "roles_id", "commands_id"))
            for cid in (info_id, roles_id, commands_id):
                if await channel_routing.resolve_explicit(guild, cid) is None:
                    raise RuntimeError(f"invalid link {cid}")
            embed = build_soft_welcome_message(
                number, member, info_id, roles_id, commands_id,
                bot_avatar_url=_bot_avatar_url(client))
            embed.set_image(url=f"attachment://{BANNER_WELCOME}")
            await channel.send(
                embed=embed,
                file=banner_file(BANNER_WELCOME),
                allowed_mentions=discord.AllowedMentions(
                    users=[member], roles=False, everyone=False,
                    replied_user=False))
            logger.info(
                "Soft welcome sent guild=%s channel=%s member=%s",
                gid, channel.id, member.id)
            return True
        except Exception:
            logger.exception(
                "Soft welcome failed guild=%s — fallback to standard",
                guild.id)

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

    # Control Center template override: admin_templates['welcome.card']
    # (guild → global). Шаблон рендерится в обычный Embed; при любой
    # ошибке — стандартный Welcome.
    embed = None
    view = None
    try:
        from storage import admin_config_store as _cfg_store
        tpl = await _cfg_store.get_template(guild.id, "welcome.card") \
            or await _cfg_store.get_template(0, "welcome.card")
        if tpl:
            embed, view = render_template_embed(
                tpl["payload"], member=member,
                bot_avatar_url=_bot_avatar_url(client),
                member_count=number)
    except Exception as exc:  # noqa: BLE001 — шаблон не должен ломать welcome
        logger.warning(f"welcome.card template failed, using default: {exc}")
        embed, view = None, None

    if embed is None:
        embed, view = build_welcome_message(
            member,
            member_count=guild.member_count,
            rules_channel_id=rules_id,
            roles_channel_id=roles_id,
            chat_channel_id=chat_id,
            info_channel_id=info_id,
            bot_avatar_url=_bot_avatar_url(client),
        )

    try:
        await channel.send(
            embed=embed,
            view=view,
            allowed_mentions=discord.AllowedMentions.none())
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


async def send_simple_welcome_message(
    client: discord.Client, member: discord.Member
) -> bool:
    """Компактное текстовое приветствие ``Welcome @user``.

    Отправляется в тот же настроенный welcome-канал, что и карточка.
    Не зависит от результата send_welcome_message: даже если карточка
    не ушла, простое приветствие всё равно отправляется (и наоборот).
    True — сообщение отправлено.
    """
    if member.bot or not WELCOME_CHANNEL_ID:
        return False

    from services.settings_service import settings_service
    if not settings_service.peek(member.guild.id, "feature.welcome_enabled"):
        return False

    channel, _ = await _find_channel(client, member)
    if channel is None:
        logger.error(
            f"Welcome channel {WELCOME_CHANNEL_ID} not found "
            f"in member guild {member.guild.id}")
        return False

    try:
        await channel.send(content=f"Welcome {member.mention}")
        logger.info(
            "Simple welcome sent to %s in guild %s for member %s",
            channel.id, member.guild.id, member.id)
        return True
    except Exception:
        logger.exception(
            "Failed to send simple welcome to channel %s",
            channel.id)
        return False
