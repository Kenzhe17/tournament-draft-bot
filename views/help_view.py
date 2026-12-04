"""Views для /help 5.0 (Session 18).

Persistent select с публичными разделами (custom_id ``info:help``)
и кнопка «Команды персонала» (``info:help_staff``) — команды
показываются только при соответствующих правах. Persistent views
зарегистрированы в InfoCog.cog_load.
"""

from __future__ import annotations

import logging

import discord

from services.help_guide import (
    category_embed, main_embed, member_sections, staff_sections,
)
from utils.design import compose
from utils.design.custom_ids import PREFIX_INFO, build_custom_id
from utils.design.emojis import emoji_component
from utils.permissions import is_admin_check
from config import BOT_OWNER_ID

logger = logging.getLogger(__name__)

HELP_SELECT_ID = build_custom_id(PREFIX_INFO, "help")
HELP_STAFF_ID = build_custom_id(PREFIX_INFO, "help_staff")
STAFF_SELECT_ID = "help_staff_select"

_SECTION_EMOJI = {
    "start": "sparkle",
    "profile": "profile",
    "community": "friends",
    "tournaments": "trophy",
    "teams": "group",
    "economy": "wallet",
    "shop": "shop",
    "games": "controller",
    "ranks": "crown",
    "rules": "shield",
    "organizers": "settings",
    "content": "pin",
}


def _options(sections) -> list[discord.SelectOption]:
    return [
        discord.SelectOption(
            label=s.label,
            description=s.description[:100],
            value=s.key,
            emoji=emoji_component(_SECTION_EMOJI.get(s.key, "info")),
        )
        for s in sections
    ]


async def _send_category(
    interaction: discord.Interaction, key: str
) -> None:
    """Отправить ephemeral-карточку раздела /help.

    Async: все response.send_message обязаны быть awaited —
    fire-and-forget оставлял interaction без ответа."""
    if interaction.guild_id is None:
        await interaction.response.send_message(
            "Справка доступна только на сервере.", ephemeral=True)
        return
    embed = category_embed(key, interaction.user, interaction.guild)
    if embed is None:
        # Не раскрываем существование раздела без прав.
        await interaction.response.send_message(
            "Этот раздел недоступен.", ephemeral=True)
        return
    await interaction.response.send_message(
        view=compose(embed, HelpPersistentView()), ephemeral=True)


class _HelpSelect(discord.ui.Select):
    """Persistent select публичных разделов (info:help)."""

    def __init__(self, current: str | None = None) -> None:
        sections = member_sections()
        super().__init__(
            custom_id=HELP_SELECT_ID,
            placeholder="Выберите категорию…",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label=s.label,
                    description=s.description[:100],
                    value=s.key,
                    emoji=emoji_component(
                        _SECTION_EMOJI.get(s.key, "info")),
                    default=(s.key == current),
                )
                for s in sections
            ],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await _send_category(interaction, self.values[0])


class _HelpStaffButton(discord.ui.Button):
    """Кнопка «Команды персонала» — только для staff/owner."""

    def __init__(self) -> None:
        super().__init__(
            label="Команды персонала",
            style=discord.ButtonStyle.secondary,
            custom_id=HELP_STAFF_ID,
            emoji=emoji_component("lock"),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        user = interaction.user
        is_owner = getattr(user, "id", 0) == BOT_OWNER_ID
        is_staff = False
        if guild is not None and isinstance(user, discord.Member):
            try:
                is_staff = is_admin_check(user, guild)
            except Exception:  # noqa: BLE001
                is_staff = False
        if not (is_owner or is_staff):
            await interaction.response.send_message(
                "Этот раздел доступен организаторам и администрации.",
                ephemeral=True)
            return
        sections = staff_sections(user, guild)
        if not sections:
            await interaction.response.send_message(
                "Нет доступных разделов.", ephemeral=True)
            return
        view = discord.ui.View(timeout=180)
        view.add_item(_StaffSectionSelect(sections))
        await interaction.response.send_message(
            "Разделы для персонала:", view=view, ephemeral=True)


class _StaffSectionSelect(discord.ui.Select):
    """Ephemeral select разделов персонала (не persistent)."""

    def __init__(self, sections) -> None:
        super().__init__(
            custom_id=STAFF_SELECT_ID,
            placeholder="Выберите раздел персонала…",
            min_values=1,
            max_values=1,
            options=_options(sections),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await _send_category(interaction, self.values[0])


class HelpPersistentView(discord.ui.View):
    """Persistent view /help: select разделов + кнопка персонала."""

    def __init__(self, current: str | None = None) -> None:
        super().__init__(timeout=None)
        self.add_item(_HelpSelect(current=current))
        self.add_item(_HelpStaffButton())


# Обратная совместимость имён для cogs/tournament.py.
GuideView = HelpPersistentView
HelpGuideView = HelpPersistentView


def main_view() -> discord.ui.View:
    return HelpPersistentView()


def category_view(key: str | None = None) -> discord.ui.View:
    return HelpPersistentView(current=key)
