"""Публичная карточка Squad Hub (persistent) + приватное меню.

Кнопки карточки — Button-классы с callback; тот же набор
(``hub_buttons()``) используется и в отправляемом сообщении
(render_hub_card), и в persistent SquadHubView — dispatch по
custom_id работает и в сессии (auto-registration отправленного
view), и после рестарта (add_view / глобальная регистрация).
"""

from __future__ import annotations

import logging

import discord

from services import squad_service as svc
from utils.design import colors
from utils.design.emojis import emoji_component
from utils.design.layouts import DesignView

logger = logging.getLogger(__name__)

_NO_MENTIONS = discord.AllowedMentions.none()


async def _require_guild(interaction: discord.Interaction) -> bool:
    """Hub-действия — только на сервере (guild-контекст)."""
    if interaction.guild is None:
        await interaction.response.send_message(
            "Это действие доступно только на сервере.",
            ephemeral=True)
        return False
    return True


async def _require_bound_card(interaction: discord.Interaction
                              ) -> bool:
    """Действия публичной карточки — только с актуальной
    привязанной (published) карточки.

    Orphan/устаревшая/неподтверждённая карточка (send без
    binding, intent перехвачен, привязка снята) не даёт
    рабочих действий — ephemeral-отказ. Эфемерное меню
    (hub_menu_view) — личное управление, проверка не нужна."""
    if not await _require_guild(interaction):
        return False
    msg = interaction.message
    if msg is not None and getattr(
            getattr(msg, "flags", None), "ephemeral", False):
        return True
    guild = interaction.guild
    ch_id = getattr(interaction, "channel_id", None)
    if ch_id is None and msg is not None:
        ch_id = getattr(getattr(msg, "channel", None), "id", None)
    mid = getattr(msg, "id", None) if msg is not None else None
    if guild is None or ch_id is None or mid is None:
        ok = False
    else:
        try:
            ok = await svc.hub_message_is_bound(
                int(guild.id), int(ch_id), int(mid))
        except Exception:
            ok = False
    if not ok:
        await interaction.response.send_message(
            "Эта карточка устарела — используйте актуальную "
            "карточку Squad Hub.",
            ephemeral=True)
    return ok


# ----------------------------------------------------------------------
# Кнопки публичной карточки
# ----------------------------------------------------------------------


class _HubFindBtn(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(style=discord.ButtonStyle.primary,
                         label="Найти команду",
                         emoji=emoji_component("search"),
                         custom_id="squad:find")

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _require_bound_card(interaction):
            return
        from views.squad_panels import open_catalog
        await open_catalog(interaction)


class _HubCreateBtn(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(style=discord.ButtonStyle.success,
                         label="Создать",
                         emoji=emoji_component("sparkle"),
                         custom_id="squad:create")

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _require_bound_card(interaction):
            return
        from views.team_create_view import open_create_flow
        await open_create_flow(interaction)


class _HubLfgBtn(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(style=discord.ButtonStyle.secondary,
                         label="Ищу команду",
                         emoji=emoji_component("chat"),
                         custom_id="squad:lfg")

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _require_bound_card(interaction):
            return
        from views.squad_panels import open_lfg
        await open_lfg(interaction)


class _HubMineBtn(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(style=discord.ButtonStyle.secondary,
                         label="Моя команда",
                         emoji=emoji_component("group"),
                         custom_id="squad:mine")

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _require_bound_card(interaction):
            return
        from views.squad_panels import open_my_team
        await open_my_team(interaction)


class _HubInvitesBtn(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(style=discord.ButtonStyle.secondary,
                         label="Приглашения",
                         emoji=emoji_component("invite"),
                         custom_id="squad:invites")

    async def callback(self, interaction: discord.Interaction) -> None:
        if not await _require_bound_card(interaction):
            return
        from views.squad_panels import open_invites_panel
        await open_invites_panel(interaction)


def hub_buttons() -> list[discord.ui.Button]:
    return [_HubFindBtn(), _HubCreateBtn(), _HubLfgBtn(),
            _HubMineBtn(), _HubInvitesBtn()]


class SquadHubView(discord.ui.View):
    """Persistent View — dispatch кнопок публичной карточки Squad Hub."""

    def __init__(self) -> None:
        super().__init__(timeout=None)
        for b in hub_buttons():
            self.add_item(b)


# ----------------------------------------------------------------------
# Приватное меню Squad Hub (после «Назад» из каталогов)
# ----------------------------------------------------------------------


def hub_menu_view() -> discord.ui.LayoutView:
    """Эфемерное меню с теми же действиями, что и публичная карточка."""
    view = DesignView(title="squad hub", accent=colors.SIGNATURE)
    view.text(
        "♡ find your people\n"
        "Найди своих. Играй вместе.\n"
        "-# Выберите действие:")
    view.row(*hub_buttons())
    return view


# ----------------------------------------------------------------------
# Рекрутинговая карточка команды (persistent DynamicItem)
# ----------------------------------------------------------------------

# Реэкспорт для services.squad_service.restore_hub_views
from views.team_recruit_view import (  # noqa: E402,F401
    RecruitmentCardView,
    render_recruit_card,
)
