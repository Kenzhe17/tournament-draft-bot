"""Discord Administration Hub — persistent view (SESSION 19).

Одна компактная точка входа: публичная карточка «Администрирование»
с select-меню разделов. Сама карточка не содержит sensitive-данных;
каждый callback заново проверяет tier через
``services.admin_hub.resolve_tier`` — скрытые кнопки не являются
авторизацией, права могли быть отозваны после публикации.

Контракты:

- custom_id через utils.design.custom_ids, namespace ``ahub``;
- все ответы — ephemeral; shared panel никогда не редактируется
  private-взаимодействиями;
- ephemeral section-карточки — новые сообщения (не перезаписывают
  ни публичную панель, ни предыдущие ephemeral-ответы);
- persistent view регистрируется один раз (AdminHubCog.cog_load) —
  переживает рестарт без повторной публикации;
- отказы и просмотры разделов пишутся в admin_audit_log
  (action=admin_hub.*) — best-effort, не блокирует ответ.
"""

from __future__ import annotations

import logging
import time

import discord

from services import admin_hub
from utils.design.containers import separator
from utils.design.custom_ids import build_custom_id, register_prefix
from utils.design.emojis import emoji_component
from utils.design.layouts import DesignView

logger = logging.getLogger(__name__)

register_prefix("ahub")

PICK_CUSTOM_ID = build_custom_id("ahub", "pick")
MENU_CUSTOM_ID = build_custom_id("ahub", "menu")

MAX_OPTIONS = 25  # лимит Discord Select


def _publisher():
    """Shared publication protocol для kind="admin_hub"."""
    from services.panel_publish import PanelPublisher
    return PanelPublisher(admin_hub.PANEL_KIND)


async def _is_authoritative_card(interaction: discord.Interaction
                                 ) -> bool:
    """True — сообщение является текущей published-привязкой
    admin_hub в ЭТОМ guild/канале. Orphan/stale/unbound карточки
    не открывают разделы: custom_id сам по себе — не
    авторизация."""
    msg = getattr(interaction, "message", None)
    if msg is None or interaction.guild_id is None:
        return False
    channel = getattr(msg, "channel", None)
    if channel is None:
        return False
    try:
        return await _publisher().is_bound_message(
            int(interaction.guild_id), int(channel.id), int(msg.id))
    except Exception:  # noqa: BLE001 — fail closed
        logger.debug("admin_hub binding check failed",
                     exc_info=True)
        return False


def _guild_allowed(interaction: discord.Interaction) -> bool:
    try:
        from config import guild_allowed
        return guild_allowed(interaction.guild_id)
    except Exception:  # noqa: BLE001 — fail closed
        return False


def section_options() -> list[discord.SelectOption]:
    return [
        discord.SelectOption(
            label=s.label,
            value=s.key,
            description=s.note[:100] if s.note else None,
            emoji=emoji_component(s.emoji),
        )
        for s in admin_hub.SECTIONS[:MAX_OPTIONS]
    ]


# ----------------------------------------------------------------------
# Авторизация callback'ов
# ----------------------------------------------------------------------

async def _audit(interaction: discord.Interaction, action: str,
                 *, result: str, object_id: str = "") -> None:
    """Best-effort запись в admin_audit_log. Никогда не бросает."""
    try:
        from storage import admin_config_store as store
        await store.insert_audit(
            guild_id=int(interaction.guild_id or 0),
            actor_id=int(interaction.user.id),
            action=action,
            object_type="admin_hub",
            object_id=object_id,
            new_value={"result": result},
        )
    except Exception as exc:  # noqa: BLE001 — аудит не блокирует UX
        logger.debug("admin_hub audit failed: %s", exc)


async def authorize(interaction: discord.Interaction) -> str | None:
    """Tier пользователя или None. Fail-closed."""
    if interaction.guild is None or interaction.guild_id is None:
        return None
    member = interaction.user
    if not isinstance(member, discord.Member):
        try:
            member = await interaction.guild.fetch_member(member.id)
        except Exception:  # noqa: BLE001
            return None
    tier = admin_hub.resolve_tier(member, interaction.guild)
    return tier if tier != admin_hub.TIER_NONE else None


async def _deny(interaction: discord.Interaction, *,
                audit_action: str | None = None) -> None:
    if audit_action:
        await _audit(interaction, audit_action, result="denied")
    text = "У вас нет доступа к этому разделу администрирования."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except Exception:
        logger.debug("admin_hub deny send failed", exc_info=True)


# ----------------------------------------------------------------------
# Карточки
# ----------------------------------------------------------------------

def build_hub_card(nonce: str = "") -> discord.ui.LayoutView:
    """Публичная карточка-хаб. Не содержит sensitive-данных.

    ``nonce`` — delivery-маркер попытки публикации (muted-футер):
    reconcile доказывает владение сообщением по автору/guild/
    каналу/nonce. Хранится и в published-binding payload."""
    from utils.design.formatters import muted
    view = DesignView(title="Администрирование", timeout=None)
    view.text(
        "Панель администратора сервера.\n"
        "Откройте раздел в меню ниже — данные раздела видны "
        "только вам и только при достаточных правах."
    )
    view.container.add_item(separator())
    view.text(
        "Разделы: Участники · Турниры · Экономика · Развлечения · "
        "Голосовые · Карточки · Настройки · Система"
    )
    if nonce:
        view.text(muted(f"admin hub · {nonce}"))
    view.row(_HubSelect())
    return view


async def build_section_card(interaction: discord.Interaction,
                             section_key: str) -> discord.ui.LayoutView | None:
    """Ephemeral карточка раздела. None — нет доступа/неизвестный."""
    section = admin_hub.SECTION_BY_KEY.get(section_key)
    if section is None:
        return None
    tier = await authorize(interaction)
    if tier is None or not admin_hub.tier_at_least(tier, section.min_tier):
        return None
    bot = interaction.client
    guild = interaction.guild
    lines = await admin_hub.collect_section(bot, guild, section.key)
    view = DesignView(
        title=f"{section.label} — диагностика",
        timeout=180.0,
    )
    body = "\n".join(lines) if lines else "- нет данных"
    view.text(body[:1900])
    view.sep()
    view.text(
        f"_Доступ: {tier} · обновлено "
        f"<t:{int(time.time())}:R> · только чтение_"
    )
    return view


# ----------------------------------------------------------------------
# Item-классы
# ----------------------------------------------------------------------

class _HubSelect(discord.ui.Select):
    """Select публичной persistent-карточки.

    Требует authoritative binding: stale/orphan/unbound копии
    карточки отвечают ephemeral-отказом."""

    def __init__(self) -> None:
        super().__init__(
            custom_id=PICK_CUSTOM_ID,
            placeholder="Раздел администрирования…",
            min_values=1,
            max_values=1,
            options=section_options(),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        key = self.values[0] if self.values else ""
        section = admin_hub.SECTION_BY_KEY.get(key)
        if section is None:
            await _deny(interaction)
            return
        if not _guild_allowed(interaction):
            await _deny(
                interaction,
                audit_action="admin_hub.guild_denied")
            return
        if not await _is_authoritative_card(interaction):
            await _deny(
                interaction,
                audit_action="admin_hub.binding_denied")
            return
        tier = await authorize(interaction)
        if tier is None:
            await _deny(
                interaction,
                audit_action="admin_hub.access_denied")
            return
        if not admin_hub.tier_at_least(tier, section.min_tier):
            await _deny(
                interaction,
                audit_action="admin_hub.section_denied")
            return
        # ACK до длинных collector-запросов (до 15s на раздел).
        try:
            await interaction.response.defer(ephemeral=True)
        except Exception:
            logger.debug("admin_hub defer failed", exc_info=True)
            await _deny(interaction)
            return
        card = await build_section_card(interaction, section.key)
        if card is None:
            try:
                await interaction.followup.send(
                    "У вас нет доступа к этому разделу "
                    "администрирования.", ephemeral=True)
            except Exception:
                logger.debug("admin_hub deny followup failed",
                             exc_info=True)
            return
        await _audit(
            interaction, "admin_hub.view",
            result="ok", object_id=section.key)
        try:
            await interaction.followup.send(
                view=card, ephemeral=True)
        except Exception:
            logger.debug("admin_hub section send failed",
                         exc_info=True)


class _MenuSelect(discord.ui.Select):
    """Select ephemeral-меню ``/admin hub``.

    Отдельный custom_id: ephemeral-сообщение не является
    published-привязкой, поэтому binding-проверка не применяется.
    Меню видимо только инициировавшему пользователю — authorize()
    всё равно перепроверяет tier на каждый выбор."""

    def __init__(self) -> None:
        super().__init__(
            custom_id=MENU_CUSTOM_ID,
            placeholder="Раздел администрирования…",
            min_values=1,
            max_values=1,
            options=section_options(),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        key = self.values[0] if self.values else ""
        section = admin_hub.SECTION_BY_KEY.get(key)
        if section is None:
            await _deny(interaction)
            return
        if not _guild_allowed(interaction):
            await _deny(
                interaction,
                audit_action="admin_hub.guild_denied")
            return
        tier = await authorize(interaction)
        if tier is None:
            await _deny(
                interaction,
                audit_action="admin_hub.access_denied")
            return
        if not admin_hub.tier_at_least(tier, section.min_tier):
            await _deny(
                interaction,
                audit_action="admin_hub.section_denied")
            return
        try:
            await interaction.response.defer(ephemeral=True)
        except Exception:
            logger.debug("admin_hub menu defer failed",
                         exc_info=True)
            await _deny(interaction)
            return
        card = await build_section_card(interaction, section.key)
        if card is None:
            try:
                await interaction.followup.send(
                    "У вас нет доступа к этому разделу "
                    "администрирования.", ephemeral=True)
            except Exception:
                logger.debug("admin_hub menu deny failed",
                             exc_info=True)
            return
        await _audit(
            interaction, "admin_hub.view",
            result="ok", object_id=section.key)
        try:
            await interaction.followup.send(
                view=card, ephemeral=True)
        except Exception:
            logger.debug("admin_hub menu send failed",
                         exc_info=True)


# ----------------------------------------------------------------------
# Persistent view (регистрация в cog_load)
# ---------------------------------------------------------------------------

class AdminHubPersistentView(discord.ui.View):
    """Persistent view для select ``ahub:pick``."""

    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(_HubSelect())


# ----------------------------------------------------------------------
# Эфемерное меню (ответ на /admin hub)
# ----------------------------------------------------------------------

def build_ephemeral_menu() -> discord.ui.LayoutView:
    """Ephemeral карточка-меню для открывшего команду."""
    view = DesignView(title="Администрирование", timeout=300.0)
    view.text(
        "Ваш уровень доступа определяет доступные разделы.\n"
        "Все данные — только чтение; действия выполняются через "
        "существующие команды и Control Center."
    )
    view.container.add_item(separator())
    view.row(_MenuSelect())
    return view
