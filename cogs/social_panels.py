"""D8 каноническая социальная карточка: publisher + persistent dispatcher.

Одна карточка на guild/slot 'social': баннер + три существующих маршрута
(rep / birthdays / relationships) + первая кнопка «Выбрать статус»,
открывающая тот же ephemeral factory, что и /status (status_message_kwargs).

Привязка сообщения — PostgreSQL ui_panel_bindings (R5.5): CAS-bind после
проверенного bot-authored сообщения, generation защищает от устаревших
кнопок. Публикация только по явной админ-команде — авто-отправки при
старте нет; persistent view регистрируется один раз для активных привязок.
"""

from __future__ import annotations

import logging
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from cogs.presence import status_message_kwargs
from services import (
    channel_routing,
    panel_binding_guard,
    social_panel_style,
    social_private_hub,
)
from storage import ui_bindings_store

logger = logging.getLogger(__name__)

SLOT = "social"
SURFACE = "social"

# Одобренный баннер панели. Файл доставляется существующим механизмом
# attachment:// + discord.File (как assets/social/*.png и info-баннеры);
# выдуманных URL нет — без файла на диске art=None.
SOCIAL_ART_FILENAME = "social.jpg"


def _panel_art() -> tuple[str | None, discord.File | None]:
    """(media, file) для MediaGallery: attachment:// + File или (None, None)."""
    from services.social import common as social_common

    path = social_common.banner_path(SOCIAL_ART_FILENAME)
    if not path.exists():
        return None, None
    return (
        f"attachment://{SOCIAL_ART_FILENAME}",
        discord.File(str(path), filename=SOCIAL_ART_FILENAME),
    )


def _has_art_attachment(message) -> bool:
    for att in getattr(message, "attachments", None) or []:
        if getattr(att, "filename", "") == SOCIAL_ART_FILENAME:
            return True
    return False


# ---------------------------------------------------------------- factories
# Read-only message-kwargs factories: та же политика, что у реальных
# команд. Никаких побочных эффектов, мутаций или acknowledge здесь нет —
# open_private уже сделал defer.


async def _factory_rep(interaction: discord.Interaction) -> dict[str, Any]:
    """Собственная репутация — те же store и формат, что /rep profile."""
    from storage import player_stats_store, reputation_store
    from utils.design.layouts import profile_view

    guild_id = interaction.guild_id
    user = interaction.user
    stats = await player_stats_store.get(guild_id, user.id)
    total = int(getattr(stats, "reputation", 0) or 0) if stats else 0
    breakdown = await reputation_store.get_source_breakdown(guild_id, user.id)
    invite_stats = await reputation_store.get_user_invite_stats(guild_id, user.id)
    given = await reputation_store.count_manual_given(guild_id, user.id)

    rep_info = {"balance": 0, "earned_total": 0, "spent_total": 0}
    try:
        from storage.rep_balance_store import rep_balance_store

        rep_info = await rep_balance_store.get_info(guild_id, user.id)
    except Exception:  # noqa: BLE001
        pass

    tracked = sum(breakdown.values())
    legacy = max(0, total - tracked)
    lines = [
        f"**{user.display_name}**",
        f"Всего репутации: {total}",
        f"Доступно REP: **{rep_info['balance']}** "
        f"(потрачено: {rep_info['spent_total']})",
    ]
    from storage.reputation_store import SRC_BOOST, SRC_INVITE, SRC_MANUAL

    for src, label in (
        (SRC_INVITE, "Получено за приглашения"),
        (SRC_MANUAL, "Получено через /rep"),
        (SRC_BOOST, "Получено за буст"),
    ):
        if breakdown.get(src):
            lines.append(f"{label}: {breakdown[src]}")
    for src, val in breakdown.items():
        if src not in (SRC_INVITE, SRC_MANUAL, SRC_BOOST) and val:
            lines.append(f"Получено ({src}): {val}")
    if legacy:
        lines.append(f"Репутация до обновления: {legacy}")
    lines.append(f"Подтверждённых приглашений: {invite_stats['rewarded']}")
    lines.append(f"Выдано репутации другим: {given}")

    return {
        "view": profile_view(
            title="ТВОЯ РЕПУТАЦИЯ",
            lines=lines,
            thumbnail=user.display_avatar.url,
            timeout=None,
        )
    }


async def _factory_birthdays(interaction: discord.Interaction) -> dict[str, Any]:
    """Список дней рождения — тот же render, что /birthdays."""
    from services.social.birthdays import build_birthdays_view, birthdays_file
    from views.birthdays_view import collect_entries

    entries = await collect_entries(interaction.guild)
    return {
        "view": build_birthdays_view(entries),
        "file": birthdays_file(),
    }


async def _factory_relationships(interaction: discord.Interaction) -> dict[str, Any]:
    """Relationship chooser: proposal + active pairs, matching weddings preview."""
    from views.relationships_hub_view import RelationshipsHubView
    return {
        "view": RelationshipsHubView(
            guild_id=interaction.guild_id,
            invoker_id=interaction.user.id,
        )
    }


FACTORIES: dict[str, Any] = {
    "rep": _factory_rep,
    "birthdays": _factory_birthdays,
    "relationships": _factory_relationships,
    "status": status_message_kwargs,
}


# ---------------------------------------------------------------- dispatcher


async def _authorize(interaction: discord.Interaction, route: str) -> bool:
    """R5.5: каноническая привязка сообщения + текущий member + не bot.

    Fail closed при любой ошибке; read-only проверка — не write fence,
    доменные мутации защищены своими CAS.
    """
    try:
        if interaction.user.bot:
            return False
        guild = interaction.guild
        if guild is None or guild.id != interaction.guild_id:
            return False
        member = guild.get_member(interaction.user.id)
        if member is None:
            try:
                member = await guild.fetch_member(interaction.user.id)
            except Exception:  # noqa: BLE001
                return False
        if member is None:
            return False
        return await panel_binding_guard.is_current(interaction, SLOT)
    except Exception:  # noqa: BLE001
        return False


def _panel_view(*, guild_id: int, channel_id: int) -> discord.ui.LayoutView:
    """Свежая карточка с привязанными persistent controls.

    Те же custom_id при каждом рендере — dispatcher после рестарта
    находит их через bot.add_view.
    """
    def btn(label: str, route: str) -> discord.ui.Button:
        return social_private_hub.private_button(
            label,
            route,
            guild_id=guild_id,
            channel_id=channel_id,
            surface=SURFACE,
            factories=FACTORIES,
            authorize=_authorize,
        )

    buttons = (
        btn("репутация", "rep"),
        btn("дни рождения", "birthdays"),
        btn("отношения", "relationships"),
    )
    status_button = btn("Выбрать статус", "status")
    art, _art_file = _panel_art()
    return social_panel_style.build_social_guide(
        buttons,
        art=art,
        nonce=f"social:{guild_id}",
        status_button=status_button,
    )


async def publish_panel(bot: commands.Bot, guild: discord.Guild, *, existing_only: bool = False) -> str:
    """Опубликовать/актуализировать единственную социальную карточку.

    Возвращает короткий статус для лога/ответа. Не создаёт вторую
    панель: активная привязка → edit того же сообщения; иначе CAS-bind.
    """
    gid = guild.id
    channel_id = channel_routing.configured_id(gid, "social")
    if not channel_id:
        return "no_channel"
    channel = await channel_routing.resolve_explicit(guild, channel_id, send=True)
    if channel is None:
        return "bad_channel"

    existing = await ui_bindings_store.get(gid, SLOT)
    expected = existing.generation if existing else 0

    if existing and existing.active and existing.channel_id == channel_id:
        try:
            msg = await channel.fetch_message(existing.message_id)
            if msg.author.id == bot.user.id:
                view = _panel_view(guild_id=gid, channel_id=channel_id)
                edit_kwargs: dict[str, Any] = {}
                _art, art_file = _panel_art()
                if art_file is not None and not _has_art_attachment(msg):
                    edit_kwargs["attachments"] = [art_file]
                await msg.edit(
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                    **edit_kwargs,
                )
                return "updated"
            return "foreign_message"
        except discord.NotFound:
            logger.info("social panel message %s deleted; republishing",
                        existing.message_id)

    if existing_only:
        return "missing_existing_message"
    view = _panel_view(guild_id=gid, channel_id=channel_id)
    _art, art_file = _panel_art()
    send_kwargs: dict[str, Any] = {}
    if art_file is not None:
        send_kwargs["file"] = art_file
    msg = await channel.send(
        view=view,
        allowed_mentions=discord.AllowedMentions.none(),
        **send_kwargs,
    )
    try:
        await ui_bindings_store.bind(
            gid, SLOT, channel_id, msg.id, expected_generation=expected
        )
    except ui_bindings_store.BindingConflict:
        # Кто-то успел привязать другой message — наш orphan удаляем.
        try:
            await msg.delete()
        except Exception:  # noqa: BLE001
            pass
        return "conflict"
    except Exception:
        try:
            await msg.delete()
        except Exception:  # noqa: BLE001
            pass
        raise
    return "published"


class SocialPanelsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._registered_bindings: set[tuple[int, int, int, int]] = set()

    async def cog_load(self) -> None:
        """Install schema and restore any guilds already present in cache."""
        try:
            await ui_bindings_store.install_schema()
        except Exception:  # noqa: BLE001
            logger.warning("ui_panel_bindings schema install failed", exc_info=True)
        await self._restore_bound_views()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Restore social dispatcher after first READY and on reconnect.

        Extensions are loaded from setup_hook before the gateway READY event,
        so bot.guilds may be empty in cog_load. Binding keys make reconnect
        restoration idempotent and avoid duplicate add_view registrations.
        """
        await self._restore_bound_views()

    async def _restore_bound_views(self) -> None:
        for guild in self.bot.guilds:
            try:
                binding = await ui_bindings_store.get(guild.id, SLOT)
            except Exception:  # noqa: BLE001
                logger.warning("binding lookup failed guild=%s", guild.id)
                continue
            if not (binding and binding.active):
                continue
            key = (
                int(guild.id),
                int(binding.channel_id),
                int(binding.message_id),
                int(binding.generation),
            )
            if key in self._registered_bindings:
                continue
            try:
                self.bot.add_view(
                    _panel_view(
                        guild_id=guild.id, channel_id=binding.channel_id
                    )
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "social panel dispatcher registration failed guild=%s",
                    guild.id, exc_info=True)
                continue
            self._registered_bindings.add(key)
            logger.info(
                "social panel dispatcher registered guild=%s msg=%s gen=%s",
                guild.id, binding.message_id, binding.generation,
            )

    @app_commands.command(
        name="socialpanel",
        description="Опубликовать/обновить каноническую социальную карточку",
    )
    @app_commands.default_permissions(administrator=True)
    async def socialpanel(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Только на сервере.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            status = await publish_panel(self.bot, interaction.guild)
        except Exception:  # noqa: BLE001
            logger.exception("social panel publish failed")
            status = "error"
        await interaction.followup.send(
            f"Social panel: {status}",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SocialPanelsCog(bot))
