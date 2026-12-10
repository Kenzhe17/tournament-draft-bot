"""Компактная карточка Tournament из утверждённого HTML.

Это только точка входа. Она не создаёт турнир, не открывает комнаты
и не меняет результаты: кнопки переходят к уже существующим приватным
экранам навигации, Squad Hub и ELO/SR лидерборда.
"""

from __future__ import annotations

import logging

import discord

logger = logging.getLogger(__name__)
_NO_MENTIONS = discord.AllowedMentions.none()


class TournamentEntryView(discord.ui.LayoutView):
    def __init__(self, *, guild_id: int, owner_id: int):
        super().__init__(timeout=180.0)
        self.guild_id = guild_id
        self.owner_id = owner_id

        container = discord.ui.Container(accent_color=0x454545)
        container.add_item(discord.ui.TextDisplay(
            content="### ◜ турниры · карточка"
        ))
        container.add_item(discord.ui.TextDisplay(
            content=(
                "Переход к действующим турнирам, командам, драфту, "
                "комнатам, результатам и рейтингу."
            )
        ))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(
            content="◜ Действующие турниры и регистрация"
        ))
        container.add_item(discord.ui.TextDisplay(
            content="◜ Команды, драфт и игровые комнаты"
        ))
        container.add_item(discord.ui.TextDisplay(
            content="◜ Результаты матчей и рейтинг ELO / SR"
        ))
        container.add_item(discord.ui.Separator())

        row = discord.ui.ActionRow()
        for label, custom_id, callback in (
            ("Открыть турниры", "tournament:open", self._open_tournaments),
            ("Команды", "tournament:teams", self._open_teams),
            ("Лидерборд", "tournament:leaderboard", self._open_leaderboard),
        ):
            button = discord.ui.Button(
                label=label,
                style=discord.ButtonStyle.secondary,
                custom_id=custom_id,
            )
            button.callback = callback
            row.add_item(button)
        container.add_item(row)
        self.add_item(container)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.user.id != self.owner_id
            or interaction.guild_id != self.guild_id
        ):
            await interaction.response.send_message(
                "Эта карточка открыта другим участником.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return False
        return True

    async def _open_tournaments(
        self, interaction: discord.Interaction
    ) -> None:
        # Reuse the existing permission-filtered navigator and its paging.
        from views.tournament_navigation import refresh
        await refresh(interaction, history=False, page=0, edit=False)

    async def _open_teams(
        self, interaction: discord.Interaction
    ) -> None:
        from views.squad_hub_view import hub_menu_view
        await interaction.response.edit_message(
            view=hub_menu_view(),
            allowed_mentions=_NO_MENTIONS,
        )
        self.stop()

    async def _open_leaderboard(
        self, interaction: discord.Interaction
    ) -> None:
        await interaction.response.defer()
        try:
            from utils.design import compose
            from utils.embeds import build_leaderboard_embed
            from views.leaderboard_view import UniversalLeaderboardView

            view = UniversalLeaderboardView(
                self.guild_id, self.owner_id, "elo")
            await view.initialize()
            embed = await build_leaderboard_embed(
                self.guild_id,
                page=1,
                leaderboard_type="elo",
                user_id=self.owner_id,
            )
            await interaction.edit_original_response(
                view=compose(embed, view),
                allowed_mentions=_NO_MENTIONS,
            )
            self.stop()
        except Exception:
            logger.exception(
                "tournament entry leaderboard failed guild=%s user=%s",
                self.guild_id, self.owner_id,
            )
            await interaction.edit_original_response(
                content="Не удалось открыть лидерборд. Попробуй ещё раз.",
                view=None,
                allowed_mentions=_NO_MENTIONS,
            )
