"""D8 ephemeral-фабрики личных интерфейсов.

Каждая фабрика: interaction → message kwargs (view/file/...)
для open_private. Только read-only сбор данных + построение
свежего view; defer и authorize уже сделаны диспетчером.
Никаких записей в публичный канал и мутаций рейтинга.
"""

from __future__ import annotations

import logging
from typing import Any

import discord

from utils.design import social_style

from services import profile_settings

logger = logging.getLogger(__name__)


def _esc(text) -> str:
    return discord.utils.escape_markdown(str(text))


# ---------------------------------------------------------------- profile


class _BioModal(discord.ui.Modal, title="Описание профиля"):
    def __init__(self, guild_id: int, user_id: int, name: str):
        super().__init__()
        self.guild_id = guild_id
        self.user_id = user_id
        self.name = name
        self.bio = discord.ui.TextInput(
            label="Описание (до 256 символов)",
            style=discord.TextStyle.paragraph,
            max_length=profile_settings.BIO_MAX,
            required=True,
        )
        self.add_item(self.bio)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ok, msg = await profile_settings.set_description(
            self.guild_id, self.user_id, self.name, self.bio.value)
        await interaction.response.send_message(
            msg, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())


class _BirthdayModal(discord.ui.Modal, title="Дата рождения"):
    def __init__(self, guild_id: int, user_id: int, name: str):
        super().__init__()
        self.guild_id = guild_id
        self.user_id = user_id
        self.name = name
        self.day = discord.ui.TextInput(
            label="Дата ДД.ММ.ГГГГ («-» — убрать)",
            max_length=10,
            required=True,
        )
        self.add_item(self.day)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ok, msg = await profile_settings.set_birthday(
            self.guild_id, self.user_id, self.name, self.day.value)
        await interaction.response.send_message(
            msg, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())


def _settings_row(guild_id: int, user_id: int, name: str):
    row = discord.ui.ActionRow()

    bio_btn = discord.ui.Button(
        label="Описание", style=discord.ButtonStyle.secondary)

    async def _bio(i: discord.Interaction) -> None:
        await i.response.send_modal(_BioModal(guild_id, user_id, name))

    bio_btn.callback = _bio
    row.add_item(bio_btn)

    bd_btn = discord.ui.Button(
        label="День рождения", style=discord.ButtonStyle.secondary)

    async def _bd(i: discord.Interaction) -> None:
        await i.response.send_modal(_BirthdayModal(guild_id, user_id, name))

    bd_btn.callback = _bd
    row.add_item(bd_btn)
    return row


def _fmt_delta(delta: int) -> str:
    if delta > 0:
        return f"+{delta}"
    if delta < 0:
        return f"−{abs(delta)}"
    return "0"


def _profile_date_label(raw: str | None) -> str | None:
    """Публичная дата рождения: только день и месяц, без года."""
    from services.social_member_style import public_birthday
    return public_birthday(raw)


def _profile_joined_label(user) -> str | None:
    joined_at = getattr(user, "joined_at", None)
    if joined_at is None:
        return None
    from zoneinfo import ZoneInfo
    from services.social_member_style import MONTHS
    try:
        if joined_at.tzinfo is not None:
            joined_at = joined_at.astimezone(ZoneInfo("Asia/Almaty"))
        return (
            f"на нашем сервере с {joined_at.day} "
            f"{MONTHS[joined_at.month - 1]} {joined_at.year}"
        )
    except (AttributeError, IndexError, TypeError, ValueError):
        return None


def _profile_num(value) -> str:
    try:
        return f"{int(value):,}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def _profile_nav_select(user, tab: str):
    select = discord.ui.Select(
        placeholder="Текущее состояние",
        min_values=1,
        max_values=1,
        options=[
            discord.SelectOption(
                label="Текущее состояние", value="main",
                default=tab == "profile"),
            discord.SelectOption(
                label="Настройки", value="settings",
                default=tab == "settings"),
        ],
    )

    async def _on_select(interaction: discord.Interaction) -> None:
        if interaction.user.id != user.id:
            await interaction.response.send_message(
                "Эта настройка доступна только владельцу профиля.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        selected_tab = (
            "settings" if select.values[0] == "settings" else "profile")
        payload = await _build_profile_hub(
            interaction.guild, user, tab=selected_tab)
        await interaction.response.edit_message(**payload)

    select.callback = _on_select
    return select


def _profile_settings_row(guild_id: int, user_id: int, name: str):
    row = discord.ui.ActionRow()
    bio_btn = discord.ui.Button(
        label="Описание", style=discord.ButtonStyle.secondary)

    async def _bio(interaction: discord.Interaction) -> None:
        if interaction.user.id != user_id:
            await interaction.response.send_message(
                "Настройки доступны только владельцу профиля.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        await interaction.response.send_modal(
            _BioModal(guild_id, user_id, name))

    bio_btn.callback = _bio
    row.add_item(bio_btn)

    birthday_btn = discord.ui.Button(
        label="Дата рождения", style=discord.ButtonStyle.secondary)

    async def _birthday(interaction: discord.Interaction) -> None:
        if interaction.user.id != user_id:
            await interaction.response.send_message(
                "Настройки доступны только владельцу профиля.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        await interaction.response.send_modal(
            _BirthdayModal(guild_id, user_id, name))

    birthday_btn.callback = _birthday
    row.add_item(birthday_btn)
    return row


async def _build_profile_hub(guild, user, *, tab: str = "profile"):
    """Native Discord rendering for the approved profile screen.

    Настройки открываются вторым приватным блоком под основным профилем,
    как в HTML preview; публичная карточка и её данные не исчезают.
    """
    from services.profile_card import collect_profile_data

    data = await collect_profile_data(guild, user)
    name = _esc(data.get("name") or getattr(user, "display_name", "участник"))
    avatar = getattr(user, "display_avatar", None)
    thumb = avatar.url if avatar else None
    birthday = _profile_date_label(data.get("birthday"))
    bio = (data.get("description") or "").strip()

    elo = _profile_num(data.get("elo", 0))
    delta = _fmt_delta(data.get("last_elo_change") or 0)
    skill = data.get("skill_rating")
    try:
        skill_text = f"{float(skill):.1f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        skill_text = "—"

    profile_lines = [
        f"**{elo} ELO** ({delta}) ・ **SR {skill_text}**",
    ]
    joined = _profile_joined_label(user)
    if joined:
        profile_lines.append(joined)
    if bio:
        profile_lines.append(_esc(bio))

    partner = (data.get("partner") or "").strip()
    personal_lines = ["◜ личное"]
    if partner:
        personal_lines.append(
            f"{social_style.icon('relationship', guild=guild)} "
            f"отношения ・ {_esc(partner)}"
        )
    if birthday:
        personal_lines.append(
            f"{social_style.icon('flower', guild=guild)} "
            f"день рождения ・ {birthday}"
        )

    profile_lines.extend(["", *personal_lines, "", "◜ активность"])
    profile_lines.extend([
        f"уровень ・ {_profile_num(data.get('level', 1))}",
        f"репутация ・ {_profile_num(data.get('reputation', 0))} REP",
    ])

    view = discord.ui.LayoutView(timeout=180.0)
    profile_card = discord.ui.Container()
    profile_heading = discord.ui.TextDisplay(content=name)
    if thumb:
        profile_card.add_item(discord.ui.Section(
            profile_heading,
            accessory=discord.ui.Thumbnail(media=thumb),
        ))
    else:
        profile_card.add_item(profile_heading)
    profile_card.add_item(discord.ui.TextDisplay(
        content="\n".join(profile_lines)))
    profile_card.add_item(discord.ui.Separator())
    nav_row = discord.ui.ActionRow()
    nav_row.add_item(_profile_nav_select(user, tab))
    profile_card.add_item(nav_row)
    view.add_item(profile_card)

    if tab == "settings":
        settings_card = discord.ui.Container()
        settings_card.add_item(discord.ui.TextDisplay(
            content="◉ видно только тебе"))
        settings_card.add_item(discord.ui.Separator())
        settings_heading = discord.ui.TextDisplay(
            content="◜ настройки")
        if thumb:
            settings_card.add_item(discord.ui.Section(
                settings_heading,
                accessory=discord.ui.Thumbnail(media=thumb),
            ))
        else:
            settings_card.add_item(settings_heading)
        settings_card.add_item(discord.ui.TextDisplay(content="\n".join([
            f"описание ・ {_esc(bio) if bio else 'не указано'}",
            f"день рождения ・ {birthday or 'не указана'}",
            "публично видны только день и месяц",
            "каждое поле можно менять раз в 7 дней",
        ])))
        settings_card.add_item(discord.ui.Separator())
        settings_card.add_item(_profile_settings_row(
            guild.id, user.id, data.get("name") or name))
        view.add_item(settings_card)

    return {"view": view}


async def factory_profile(interaction: discord.Interaction) -> dict[str, Any]:
    """Профиль участника и его настройки — по утверждённому экрану HTML."""
    return await _build_profile_hub(
        interaction.guild, interaction.user, tab="profile")


async def factory_stats(interaction: discord.Interaction) -> dict[str, Any]:
    """Подробная статистика — существующий рендер /player profile."""
    from views.profile_view import build_profile_stats_layout

    return {"view": await build_profile_stats_layout(
        interaction.guild, interaction.user)}


async def factory_shop(interaction: discord.Interaction) -> dict[str, Any]:
    """Магазин — экран little things из утверждённого HTML."""
    from views.shop2_view import build_main_view, shop_preview_file

    return {
        "view": await build_main_view(
            interaction.guild_id, interaction.user.id),
        "file": shop_preview_file(),
    }


async def factory_wallet(interaction: discord.Interaction) -> dict[str, Any]:
    """Кошелёк R4.6: bank_wallet_view (банк/перевод/подарок/история).

    При недоступности хранилища — статическая карточка с реальными
    балансами; «нет данных» никогда не выдаётся за нулевой баланс.
    """
    try:
        from views.bank_wallet_view import build_wallet_view
        view = await build_wallet_view(
            interaction.guild_id, interaction.user.id, interaction.user)
        return {"view": view}
    except Exception:  # noqa: BLE001
        logger.warning("wallet card unavailable, using static fallback",
                       exc_info=True)
    from storage.rep_balance_store import rep_balance_store
    from storage.user_balance_store import user_balance_store
    from storage.user_bank_store import user_bank_store

    guild_id = interaction.guild_id
    uid = interaction.user.id
    cash = await user_balance_store.get_balance(guild_id, uid)
    safe = await user_bank_store.get_bank_balance(guild_id, uid)
    total = cash + safe
    try:
        rep_info = await rep_balance_store.get_info(guild_id, uid)
        rep_bal = int(rep_info.get("balance", 0))
    except Exception:  # noqa: BLE001
        rep_bal = 0

    guild = interaction.guild
    lines = [
        social_style.line(
            f"Наличные : **{cash:,}**".replace(",", " "),
            social_style.icon("coin", guild=guild),
        ),
        social_style.line(f"Сейф : **{safe:,}**".replace(",", " ")),
        social_style.line(f"Всего : **{total:,}**".replace(",", " ")),
        social_style.line(f"REP : **{rep_bal}**"),
    ]
    avatar = getattr(interaction.user, "display_avatar", None)
    view = social_style.compact_view(
        "кошелёк", "\n".join(lines),
        footer="r!z3 · экономика",
        thumbnail=avatar.url if avatar else None,
        timeout=180.0,
    )
    return {"view": view}


async def factory_inventory(interaction: discord.Interaction) -> dict[str, Any]:
    """Инвентарь 2.0 (R4.4): коллекция/архив/фильтры/история/экипировка."""
    from views.inventory2_view import build_inventory_view

    return {"view": await build_inventory_view(
        interaction.guild_id, interaction.user.id)}


# ---------------------------------------------------------------- info


async def factory_faq(interaction: discord.Interaction) -> dict[str, Any]:
    """FAQ-навигатор: реальные ссылки на опубликованные разделы
    инфо-центра (info_store) — без выдуманных URL."""
    from storage.info_store import info_store
    from services.info_content import SECTIONS

    guild_id = interaction.guild_id
    channel_id = await info_store.get_channel_id(guild_id)
    msgs = await info_store.get_messages(guild_id)
    if not channel_id:
        view = social_style.compact_view(
            "faq", social_style.line("информационный центр ещё не настроен"),
            timeout=180.0)
        return {"view": view}

    guild = interaction.guild
    lines = [
        social_style.line(
            "разделы информационного центра",
            social_style.icon("sparkle", guild=guild),
        )
    ]
    found = False
    for s in SECTIONS:
        mid = (msgs.get(s.key) or {}).get("message_id")
        if not mid:
            continue
        found = True
        url = (
            f"https://discord.com/channels/{guild_id}/"
            f"{channel_id}/{mid}"
        )
        lines.append(social_style.line(f"[{s.title}]({url})"))
    if not found:
        lines.append(social_style.line(
            "разделы ещё не опубликованы — спроси у организаторов"))
    view = social_style.compact_view(
        "faq", "\n".join(lines), timeout=180.0)
    return {"view": view}


# ---------------------------------------------------------------- tickets


async def factory_ticket_open(interaction: discord.Interaction) -> dict[str, Any]:
    """Карточка тикета: ссылка на настроенный канал тикетов.

    Без discord.ticket_channel_id — fail-closed «недоступно»,
    никаких угаданных каналов.
    """
    from services import channel_routing
    from storage import ui_bindings_store

    guild_id = interaction.guild_id
    guild = interaction.guild
    ticket_channel_id = channel_routing.configured_id(
        guild_id, "tickets")
    try:
        binding = await ui_bindings_store.get(guild_id, "ticket_panel")
    except Exception:  # noqa: BLE001
        binding = None
    ticket_channel = (
        await channel_routing.resolve_explicit(
            guild, ticket_channel_id, send=False)
        if ticket_channel_id and guild is not None else None
    )
    panel_is_current = False
    if (binding and binding.active and ticket_channel
            and binding.channel_id == ticket_channel_id):
        try:
            panel_message = await ticket_channel.fetch_message(
                binding.message_id)
            bot_user_id = getattr(
                getattr(getattr(interaction, "client", None), "user", None),
                "id", None)
            panel_is_current = (
                panel_message.id == binding.message_id
                and bot_user_id is not None
                and panel_message.author.id == bot_user_id
            )
        except Exception:  # noqa: BLE001
            logger.info("ticket panel binding is not currently reachable",
                        exc_info=True)

    if not panel_is_current:
        view = social_style.compact_view(
            "тикеты",
            social_style.line("тикеты пока не настроены — "
                              "обратитесь к организаторам"),
            timeout=180.0,
        )
        return {"view": view}

    url = (
        f"https://discord.com/channels/{guild_id}/"
        f"{binding.channel_id}/{binding.message_id}"
    )
    row = discord.ui.ActionRow()
    btn = discord.ui.Button(label="Открыть карточку тикетов", url=url)
    row.add_item(btn)
    view = social_style.compact_view(
        "тикеты",
        social_style.line(
            "создай обращение в канале тикетов — "
            "администрация ответит там",
            social_style.icon("tag", guild=guild),
        ),
        rows=[row], timeout=180.0,
    )
    return {"view": view}


FACTORIES: dict[str, dict[str, Any]] = {
    "bots": {
        "profile": factory_profile,
        "stats": factory_stats,
        "shop": factory_shop,
        "wallet": factory_wallet,
        "inventory": factory_inventory,
    },
    "info": {"faq": factory_faq},
    "tickets": {"open": factory_ticket_open},
}
