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
import uuid

import discord

from services.info_content import (
    BANNERS_DIR, SECTIONS, InfoSection, section_by_key,
)
from services.info_renderer import build_info_view
from storage.ui_bindings_store import ui_bindings_store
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


def build_hub_view() -> discord.ui.LayoutView:
    """Публичная карточка-хаб: карта разделов + select."""
    view = DesignView(title="Информационный центр", timeout=None)
    view.text(
        "Всё, что нужно знать о r!z3 — по разделам.\n"
        "Выберите раздел в меню ниже или откройте `/help` для "
        "полной справки по командам."
    )
    view.container.add_item(separator())
    view.text("\n".join(f"• {s.title}" for s in SECTIONS))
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


async def sync_info_panel(
    guild: discord.Guild, *, force: bool = False
) -> str:
    """Опубликовать/обновить хаб информационного центра.

    Возвращает статус-строку. Идемпотентно: существующее сообщение
    правится на месте; recreate — только при подтверждённом NotFound.
    """
    if not await panel_enabled(guild.id):
        return "panel: feature.info_panel_enabled выключен — пропущено"

    channel = await _resolve_channel(guild)
    if channel is None:
        return "panel: канал инфо-центра не найден"

    # Consistent snapshot: binding и CAS-версия — из ОДНОГО read.
    # Раздельные latest()+current_version() оставляли окно, где
    # stale binding спаривался с более новой версией — CAS
    # проходил на ложном baseline (дубль/чужое сообщение).
    try:
        binding, expected_version = await ui_bindings_store.snapshot(
            guild.id, PANEL_KIND)
    except Exception as exc:  # noqa: BLE001
        logger.warning("info_panel snapshot failed: %s", exc)
        return "panel: bindings store недоступен"
    from storage.ui_bindings_store import BindingsConflictError

    def _is_conflict(exc: Exception) -> bool:
        return isinstance(exc, BindingsConflictError)

    # 0) Pending/unknown intent без подтверждённой доставки —
    # НЕ пересоздавать панель вслепую: требуется reconciliation
    # (repair) перед повторной отправкой. Иначе concurrent/timeout
    # publish мог бы создать второе сообщение.
    if binding:
        state = ((binding.get("payload") or {}).get("state")
                 if isinstance(binding.get("payload"), dict)
                 else binding.get("payload"))
        mid = binding.get("message_id")
        if state in ("pending", "unknown") or (
            not mid and state is None
        ):
            return ("panel: delivery не подтверждена "
                    f"(state={state}) — требуется repair, "
                    "повторная отправка заблокирована")

    # 1) Существующий binding → проверить сообщение.
    if binding and binding.get("channel_id") and binding.get("message_id"):
        b_channel = guild.get_channel(int(binding["channel_id"]))
        channel_unknown = False
        if b_channel is None:
            try:
                b_channel = await guild.fetch_channel(
                    int(binding["channel_id"]))
            except discord.NotFound:
                # Канал подтверждённо удалён → recreate ниже.
                b_channel = None
            except Exception as exc:  # noqa: BLE001
                # Timeout/Forbidden/HTTPException — исход неизвестен,
                # НЕ пересоздаём панель.
                logger.warning("info_panel channel fetch failed: %s", exc)
                return "panel: канал недоступен (unknown) — повторите позже"
        msg = None
        if isinstance(b_channel, discord.TextChannel):
            try:
                msg = await b_channel.fetch_message(
                    int(binding["message_id"]))
            except discord.NotFound:
                msg = None
            except Exception as exc:  # noqa: BLE001 — временная ошибка API
                logger.warning("info_panel fetch failed: %s", exc)
                return "panel: ошибка Discord API — повторите позже"
        if msg is not None:
            if not force:
                return f"panel: актуально (#{msg.id})"
            try:
                await msg.edit(view=build_hub_view())
                return f"panel: обновлено (#{msg.id})"
            except discord.NotFound:
                pass  # сообщение удалено между fetch и edit → recreate
            except Exception as exc:  # noqa: BLE001
                logger.warning("info_panel edit failed: %s", exc)
                return "panel: ошибка Discord API — повторите позже"
        # msg is None → NotFound подтверждён → recreate ниже.

    # 2) Intent-first publish: placeholder binding → send → bind.
    # expected_version CAS: если другой publisher успел изменить
    # kind — конфузия, повторная попытка безопасна (send ещё не
    # выполнен → дублей сообщений нет).
    nonce = uuid.uuid4().hex[:12]
    intent_version: int | None = None
    try:
        intent_version = await ui_bindings_store.upsert(
            guild.id, PANEL_KIND, channel.id, 0,
            payload={"state": "pending", "nonce": nonce},
            expected_version=expected_version,
        )
    except Exception as exc:  # noqa: BLE001
        if _is_conflict(exc):
            return "panel: конфликт публикации — повторите позже"
        logger.warning("info_panel intent upsert failed: %s", exc)
        return "panel: bindings store недоступен"

    try:
        msg = await channel.send(
            view=build_hub_view(),
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except Exception as exc:  # noqa: BLE001
        # Не создаём новых сообщений при временной ошибке API —
        # помечаем unknown для repair, возвращаем статус.
        # CAS: только если intent всё ещё наш (nonce+version) —
        # stale intent не затирает чужую запись.
        try:
            await ui_bindings_store.upsert(
                guild.id, PANEL_KIND, channel.id, 0,
                payload={"state": "unknown", "nonce": nonce,
                         "error": str(exc)[:200]},
                expected_version=intent_version,
            )
        except Exception:  # noqa: BLE001
            pass
        logger.warning("info_panel send failed: %s", exc)
        return f"panel: ошибка отправки — {exc}"

    try:
        bind_version = await ui_bindings_store.upsert(
            guild.id, PANEL_KIND, channel.id, msg.id,
            payload={"state": "published", "nonce": nonce},
            expected_version=intent_version,
        )
        await ui_bindings_store.remove(
            guild.id, PANEL_KIND, channel.id, 0,
            expected_version=bind_version)
    except Exception as exc:  # noqa: BLE001
        if _is_conflict(exc):
            # Чужая запись перекрыла intent — наше сообщение
            # сирота: помечаем unknown для repair, не удаляем
            # чужой binding.
            logger.warning("info_panel bind conflict op=%s", nonce)
            return (f"panel: опубликовано (#{msg.id}), "
                    "bind conflict — требуется repair")
        logger.warning("info_panel bind failed: %s", exc)
        return f"panel: опубликовано (#{msg.id}), bind warning"

    return f"panel: опубликовано (#{msg.id})"
