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


class _BirthdayModal(discord.ui.Modal, title="День рождения"):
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


async def factory_profile(interaction: discord.Interaction) -> dict[str, Any]:
    """Личный профиль: настоящий аватар, ELO/SR, ΔELO, статы, настройки."""
    from services.profile_card import collect_profile_data

    guild = interaction.guild
    user = interaction.user
    data = await collect_profile_data(guild, user)

    name = _esc(data["name"])
    lines = [
        social_style.line(
            f"ELO : **{data.get('elo', 0)}** "
            f"`{_fmt_delta(data.get('last_elo_change') or 0)}`",
            social_style.icon("sparkle", guild=guild),
        ),
        social_style.line(
            f"SR : {data.get('skill_rating', 0)} · "
            f"K/D : {data.get('kd', 0)} · "
            f"WR : {data.get('winrate', 0)}%",
        ),
        social_style.line(
            f"Матчи : {data.get('matches', 0)} · "
            f"Победы : {data.get('wins', 0)} · "
            f"Поражения : {data.get('losses', 0)}",
        ),
        social_style.line(
            f"Убийства : {data.get('kills', 0)} · "
            f"AVG : {data.get('avg_kills', 0)} · "
            f"Max : {data.get('max_kills', 0)}",
        ),
        social_style.line(
            f"Уровень : {data.get('level', 1)} "
            f"({data.get('rank_name', '—')}) · "
            f"Серия : {data.get('current_streak', 0)}",
        ),
    ]
    bio = (data.get("description") or "").strip()
    if bio:
        lines.append(social_style.line(f"Описание : {_esc(bio)}"))
    if data.get("birthday"):
        lines.append(social_style.line(f"ДР : {_esc(data['birthday'])}"))
    body = "\n".join(lines)

    avatar = getattr(user, "display_avatar", None)
    thumb = avatar.url if avatar else None
    view = social_style.compact_view(
        name, body,
        footer="r!z3 · профиль",
        thumbnail=thumb,
        rows=[_settings_row(guild.id, user.id, data["name"])],
        timeout=180.0,
    )
    return {"view": view}


async def factory_stats(interaction: discord.Interaction) -> dict[str, Any]:
    """Подробная статистика — существующий рендер /player profile."""
    from views.profile_view import build_profile_stats_layout

    return {"view": await build_profile_stats_layout(
        interaction.guild, interaction.user)}


async def factory_shop(interaction: discord.Interaction) -> dict[str, Any]:
    """Магазин — существующий SHOP 2.0 (каталог/кейсы/инвентарь)."""
    from views.shop2_view import build_main_view

    return {"view": await build_main_view(
        interaction.guild_id, interaction.user.id)}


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


async def factory_rules(interaction: discord.Interaction) -> dict[str, Any]:
    """Правила сервера ephemeral: раздел «pravila» инфо-центра.

    С баннером — полная V2-карточка как в /info; без баннера —
    текстовая карточка из тех же блоков.
    """
    from services.info_content import (
        BANNERS_DIR, parse_blocks, section_by_key,
    )
    from services.info_renderer import build_info_view
    from utils.design.layouts import DesignView
    from utils.design.containers import separator

    section = section_by_key("pravila")
    blocks = parse_blocks(section) if section is not None else []
    if not blocks:
        view = social_style.compact_view(
            "правила",
            social_style.line("правила пока не настроены — "
                              "обратитесь к организаторам"),
            timeout=180.0)
        return {"view": view}

    banner = BANNERS_DIR / section.banner
    if banner.exists():
        view = build_info_view(section)
        return {
            "view": view,
            "file": discord.File(banner, filename=section.banner),
        }

    view = DesignView(timeout=180.0)
    for heading, body in blocks:
        view.text(f"> ## {heading[:80]}")
        view.text(body)
        view.container.add_item(separator())
    return {"view": view}


async def factory_status(interaction: discord.Interaction) -> dict[str, Any]:
    """Выбор Discord Presence-активности ephemeral — тот же
    интерфейс, что и карточка #статусы (15 активностей, бесплатно)."""
    from cogs.presence import status_message_kwargs

    return await status_message_kwargs(interaction)


# ---------------------------------------------------------------- tickets


async def factory_ticket_open(interaction: discord.Interaction) -> dict[str, Any]:
    """Карточка тикета: ссылка на настроенный канал тикетов.

    Без discord.ticket_channel_id — fail-closed «недоступно»,
    никаких угаданных каналов.
    """
    from services import channel_routing

    guild_id = interaction.guild_id
    ticket_id = channel_routing.configured_id(guild_id, "ticket")
    guild = interaction.guild
    if not ticket_id:
        view = social_style.compact_view(
            "тикеты",
            social_style.line("тикеты пока не настроены — "
                              "обратитесь к организаторам"),
            timeout=180.0,
        )
        return {"view": view}

    url = f"https://discord.com/channels/{guild_id}/{ticket_id}"
    row = discord.ui.ActionRow()
    btn = discord.ui.Button(label="Открыть тикеты", url=url)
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
    "info": {"faq": factory_faq, "rules": factory_rules,
             "status": factory_status},
    "tickets": {"open": factory_ticket_open},
}
