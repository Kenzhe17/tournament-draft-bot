"""Компактная приватная карточка панели организатора.

Карточка использует утверждённую Gojo-композицию и передаёт управление
существующим экранам турнира. Все действия повторно проверяют права;
никаких самостоятельных изменений состояния в этой панели нет.
"""

from __future__ import annotations

import logging

import discord

from utils.permissions import can_manage_channel_tournament

logger = logging.getLogger(__name__)
_NO_MENTIONS = discord.AllowedMentions.none()


class OrganizerEntryView(discord.ui.LayoutView):
    """Входная карточка организатора для одного канала."""

    def __init__(
        self,
        *,
        guild_id: int,
        channel_id: int,
        owner_id: int,
    ) -> None:
        super().__init__(timeout=180.0)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.owner_id = owner_id

        container = discord.ui.Container(accent_color=0x303136)
        container.add_item(discord.ui.MediaGallery(
            discord.MediaGalleryItem(
                media="attachment://gojo_organizer_mock.jpg"
            )
        ))
        container.add_item(discord.ui.TextDisplay(
            content="### Панель организатора"
        ))
        container.add_item(discord.ui.TextDisplay(
            content="Рабочее пространство для управления турниром."
        ))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(
            content="◜ **Текущие матчи**\n-# Составы, ход турнира и игровые комнаты."
        ))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(
            content="◜ **Управление турниром**\n-# Регистрация и действия с участниками."
        ))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(
            content="◜ **Результаты и история**\n-# Подтверждения и журнал действий."
        ))

        row = discord.ui.ActionRow()
        actions = (
            ("Матчи", f"org-entry:matches:{guild_id}:{channel_id}", self._open_matches),
            ("Управление", f"org-entry:manage:{guild_id}:{channel_id}", self._open_management),
            ("История", f"org-entry:history:{guild_id}:{channel_id}", self._open_history),
        )
        for label, custom_id, callback in actions:
            button = discord.ui.Button(
                label=label,
                style=discord.ButtonStyle.secondary,
                custom_id=custom_id,
            )
            button.callback = callback
            row.add_item(button)
        container.add_item(row)
        self.add_item(container)

    async def _authorized(self, interaction: discord.Interaction) -> bool:
        guild = interaction.guild
        if (
            interaction.user.id != self.owner_id
            or guild is None
            or guild.id != self.guild_id
            or interaction.channel_id != self.channel_id
        ):
            return False
        try:
            return can_manage_channel_tournament(
                interaction.user, guild, self.channel_id
            )
        except Exception:
            logger.exception(
                "organizer entry permission check failed guild=%s channel=%s user=%s",
                self.guild_id, self.channel_id, self.owner_id,
            )
            return False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if await self._authorized(interaction):
            return True
        await interaction.response.send_message(
            "У вас больше нет доступа к этой панели.",
            ephemeral=True,
            allowed_mentions=_NO_MENTIONS,
        )
        return False

    async def _open_matches(self, interaction: discord.Interaction) -> None:
        from views.tournament_navigation import refresh
        await refresh(interaction, history=False, page=0, edit=False)
        self.stop()

    async def _open_management(self, interaction: discord.Interaction) -> None:
        from storage.json_store import store
        tournament = store.get(self.guild_id, self.channel_id)
        if tournament is None:
            await interaction.response.send_message(
                "В этом канале нет активного турнира.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return

        # The existing OrgMenuView and callbacks own all mutations and
        # perform their own fresh can_manage_tournament checks.
        from utils.design import compose
        from views.setup_view import OrgMenuView, _org_menu_text
        await interaction.response.edit_message(
            view=compose(
                text=_org_menu_text(tournament),
                view=OrgMenuView(tournament),
            ),
            allowed_mentions=_NO_MENTIONS,
        )
        self.stop()

    async def _open_history(self, interaction: discord.Interaction) -> None:
        from views.tournament_audit_view import _can_view, open_audit_panel
        if not await _can_view(interaction, None):
            await interaction.response.send_message(
                "У вас нет прав на просмотр журнала этого канала.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return
        await open_audit_panel(interaction)
        self.stop()
