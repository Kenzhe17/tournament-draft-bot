"""Информационная панель r!z3 (Session 18) — persistent hub + навигация.

Единая публичная карта разделов (docs/design/INFORMATION_ARCHITECTURE.md):
хаб-сообщение с select-меню разделов + кнопка «Навигация» на карточках
разделов. Всё за feature.info_panel_enabled (default OFF).

Контракты:
- custom_id через utils.design.custom_ids (info:nav / info:section);
- публикация хаба — через ui_bindings_store (CAS, kind="info_panel"):
  intent-first upsert → send → bind; recreate только при
  подтверждённом NotFound; временные ошибки Discord API не создают
  новых сообщений;
- публичная навигация не обходит ACL: карточки разделов — публичный
  контент, доступный всем участникам.
"""

from __future__ import annotations

import logging

import discord

from services.info_content import (
    BANNERS_DIR, SECTIONS, InfoSection, section_by_key,
)
from services.info_renderer import build_info_view
from utils.design.components import btn
from utils.design.containers import separator
from utils.design.custom_ids import PREFIX_INFO, build_custom_id
from utils.design.emojis import emoji_component
from utils.design.layouts import DesignView

logger = logging.getLogger(__name__)

PANEL_KIND = "info_panel"
NAV_CUSTOM_ID = build_custom_id(PREFIX_INFO, "nav")
SECTION_CUSTOM_ID = build_custom_id(PREFIX_INFO, "section")
EPHEMERAL_SELECT_ID = "info_nav_select"

# emoji-ключи rz-реестра для пунктов навигации (без хардкода unicode).
_SECTION_EMOJI = {
    "about": "info",
    "rules": "shield",
    "profile": "profile",
    "tournaments": "trophy",
    "teams": "friends",
    "economy": "wallet",
    "entertainment": "controller",
    "faq": "question",
}


async def panel_enabled(guild_id: int | None) -> bool:
    """Fail-closed проверка feature.info_panel_enabled."""
    from services.response_renderer import (
        FLAG_INFO_PANEL, panel_enabled as _pe,
    )
    return await _pe(guild_id, FLAG_INFO_PANEL)


def section_options() -> list[discord.SelectOption]:
    return [
        discord.SelectOption(
            label=s.title,
            value=s.key,
            emoji=emoji_component(_SECTION_EMOJI.get(s.key, "info")),
        )
        for s in SECTIONS
    ]


def _section_file(section: InfoSection) -> discord.File:
    return discord.File(
        str(BANNERS_DIR / section.banner), filename=section.banner)


async def send_section_card(
    interaction: discord.Interaction, key: str
) -> None:
    """Ephemeral карточка раздела (ответ на select/кнопку).

    P0: флаг info_panel_enabled и guild-изоляция проверяются на
    КАЖДОМ callback — панель, опубликованная до выключения флага
    или из другого guild, не отдаёт контент.
    """
    if interaction.guild_id is None or not await panel_enabled(
        interaction.guild_id
    ):
        await interaction.response.send_message(
            "Информационный центр недоступен.", ephemeral=True)
        return
    section = section_by_key(key)
    if section is None:
        await interaction.response.send_message(
            "Неизвестный раздел.", ephemeral=True)
        return
    await interaction.response.send_message(
        view=build_info_view(section),
        file=_section_file(section),
        ephemeral=True,
    )


# ---------------------------------------------------------------------------
# Item-классы с callback (работают и в LayoutView, и persistent)
# ---------------------------------------------------------------------------

class _InfoNavButton(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(
            label="Навигация",
            style=discord.ButtonStyle.secondary,
            custom_id=NAV_CUSTOM_ID,
            emoji=emoji_component("info"),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None or not await panel_enabled(
            interaction.guild_id
        ):
            await interaction.response.send_message(
                "Информационный центр недоступен.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Выберите раздел информационного центра:",
            view=_ephemeral_nav_view(),
            ephemeral=True,
        )


def add_nav_row(view: discord.ui.LayoutView) -> discord.ui.LayoutView:
    """Добавить кнопку «Навигация» в карточку раздела."""
    view.container.add_item(separator())
    view.row(_InfoNavButton())
    return view


class _EphemeralSectionSelect(discord.ui.Select):
    def __init__(self) -> None:
        super().__init__(
            custom_id=EPHEMERAL_SELECT_ID,
            placeholder="Выберите раздел…",
            min_values=1,
            max_values=1,
            options=section_options(),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await send_section_card(interaction, self.values[0])


def _ephemeral_nav_view() -> discord.ui.View:
    """Временное ephemeral-оглавление (не persistent)."""
    view = discord.ui.View(timeout=180)
    view.add_item(_EphemeralSectionSelect())
    return view


class _InfoSectionSelect(discord.ui.Select):
    def __init__(self) -> None:
        super().__init__(
            custom_id=SECTION_CUSTOM_ID,
            placeholder="Выберите раздел…",
            min_values=1,
            max_values=1,
            options=section_options(),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await send_section_card(interaction, self.values[0])


# ---------------------------------------------------------------------------
# Persistent views (регистрируются один раз в InfoCog.cog_load)
# ---------------------------------------------------------------------------

class InfoNavPersistentView(discord.ui.View):
    """Persistent view для кнопки info:nav на карточках разделов."""

    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(_InfoNavButton())


class InfoHubPersistentView(discord.ui.View):
    """Persistent view для select info:section на хаб-сообщении."""

    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(_InfoSectionSelect())


def build_hub_view(nonce: str = "") -> discord.ui.LayoutView:
    """Публичная карточка-хаб: карта разделов + select.

    ``nonce`` — delivery-маркер попытки публикации (muted-футер):
    reconcile доказывает владение сообщением по автору/guild/
    каналу/nonce. Хранится и в published-binding payload."""
    from utils.design.formatters import muted
    view = DesignView(title="Информационный центр", timeout=None)
    view.text(
        "Всё, что нужно знать о r!z3 — по разделам.\n"
        "Выберите раздел в меню ниже или откройте `/help` для "
        "полной справки по командам."
    )
    view.container.add_item(separator())
    view.text("\n".join(f"• {s.title}" for s in SECTIONS))
    if nonce:
        view.text(muted(f"info hub · {nonce}"))
    view.row(_InfoSectionSelect())
    return view


# ---------------------------------------------------------------------------
# Публикация хаба через ui_bindings_store (CAS-протокол)
# ---------------------------------------------------------------------------

async def _resolve_channel(
    guild: discord.Guild,
) -> discord.TextChannel | None:
    """Канал инфо-центра: сохранённый → env → по имени."""
    from config import INFO_CHANNEL_ID
    from storage.info_store import info_store

    cid = INFO_CHANNEL_ID or await info_store.get_channel_id(guild.id)
    if cid:
        ch = guild.get_channel(cid)
        if ch is None:
            try:
                ch = await guild.fetch_channel(cid)
            except Exception:  # noqa: BLE001
                ch = None
        if isinstance(ch, discord.TextChannel):
            return ch
    for ch in guild.text_channels:
        if ch.name.lower() in (
            "info", "информация", "инфо", "📌・info",
            "┌📢・информация",
        ):
            return ch
    return None


def _publisher():
    from services.panel_publish import PanelPublisher
    return PanelPublisher(PANEL_KIND)


async def sync_info_panel(
    guild: discord.Guild, *, force: bool = False,
    bot: discord.Client | None = None,
) -> str:
    """Опубликовать/обновить хаб информационного центра.

    Shared publication protocol (services/panel_publish.py):
    durable intent до send, nonce-fencing, CAS-переходы,
    reconcile «unknown» доставки без blind retry, recovery-gate.
    Существующее сообщение правится на месте; recreate — только
    при подтверждённом NotFound. ``bot`` нужен reconcile для
    доказательства авторства сообщения (bot user id).
    """
    if not await panel_enabled(guild.id):
        return "panel: feature.info_panel_enabled выключен — пропущено"

    channel = await _resolve_channel(guild)
    if channel is None:
        return "panel: канал инфо-центра не найден"

    from services.panel_publish import split_items
    pub = _publisher()
    gid = int(guild.id)

    for _attempt in range(3):
        snap = await pub.snapshot(gid)
        if snap is None:
            return "panel: bindings store недоступен"
        items, version = snap
        published, intent = split_items(items)

        # Незавершённый intent — authoritative reconcile до любого
        # нового send. Без bot нельзя доказать авторство —
        # сохраняем fail-closed «требуется repair».
        if intent is not None:
            if bot is None:
                return ("panel: delivery не подтверждена — "
                        "требуется repair")
            status, payload = await pub.reconcile_intent(
                guild, intent, bot,
                expected_version=version, published=published)
            if status in ("published", "absent", "conflict"):
                continue  # re-read свежего snapshot
            if status == "blocked":
                return ("panel: предыдущая публикация ещё "
                        "завершается — повторите позже")
            return ("panel: состояние предыдущей публикации "
                    "неизвестно — требуется repair")

        if published is not None:
            p_ch = int(published["channel_id"])
            p_msg = int(published["message_id"])
            nonce = str(
                (published.get("payload") or {}).get("nonce") or "")
            msg, fstate = await pub.fetch_bound_message(
                guild, published)
            if fstate == "unknown":
                return "panel: ошибка Discord API — повторите позже"
            if msg is not None:
                if not force:
                    return f"panel: актуально (#{msg.id})"
                try:
                    await msg.edit(
                        view=build_hub_view(nonce=nonce),
                        allowed_mentions=discord
                        .AllowedMentions.none())
                    return f"panel: обновлено (#{msg.id})"
                except discord.NotFound:
                    pass  # сообщение удалено → recreate ниже
                except Exception as exc:  # noqa: BLE001
                    logger.warning("info_panel edit failed: %s", exc)
                    return "panel: ошибка Discord API — повторите позже"
            # not_found ИЛИ edit→NotFound: доказанное отсутствие —
            # снимаем stale binding и публикуем заново.
            await pub.remove_item(gid, p_ch, p_msg)
            continue

        # Нет authoritative-карточки → intent-first публикация.
        msg, outcome = await pub.publish(
            guild, channel, bot,
            render=lambda n: build_hub_view(nonce=n),
            expected_version=version,
            allowed_mentions=discord.AllowedMentions.none())
        if outcome == "bound":
            return f"panel: опубликовано (#{msg.id})"
        if outcome == "duplicate":
            return ("panel: обнаружена другая авторитетная "
                    "карточка — обновите её")
        if outcome == "conflict":
            continue
        return ("panel: не удалось подтвердить публикацию — "
                "повторите позже")

    return "panel: конфликт публикации — повторите позже"
