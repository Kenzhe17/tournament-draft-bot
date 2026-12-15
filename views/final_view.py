
"""View для финала — кнопки победителя."""

from __future__ import annotations

from config import replace_emojis

import logging

import discord

logger = logging.getLogger(__name__)


class FinalView(discord.ui.View):
    """View с кнопками победителей финала."""

    def __init__(self, guild_id: int, channel_id: int, final_teams: list[int], tournament):
        super().__init__(timeout=None)

        # Панель организатора: победитель / статистика (r!z3 CLASSIC)
        from views.matches_view import AdminPanelSelect
        self.add_item(AdminPanelSelect(guild_id, channel_id, tournament, "final"))

        # Team name button disabled - no team name changes allowed
        # has_editable_team = any(tournament.is_team_name_editable(i) for i in range(len(tournament.teams)))
        # if has_editable_team:
        #     from views.matches_view import TeamNameButton
        #     self.add_item(TeamNameButton(guild_id, tournament))

    

        # Данные комнат (ID/пароль Free Fire) — участники и организаторы
        from views.room_view import room_buttons
        for btn in room_buttons(guild_id, channel_id):
            self.add_item(btn)
