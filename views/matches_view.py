
"""View для полуфиналов — кнопки победителей и генерации матчей."""

from __future__ import annotations

from config import replace_emojis

import logging
from typing import TYPE_CHECKING

import discord
from utils.design import colors as design_colors, compose, text_card

from models.tournament import TournamentPhase, TournamentSize, FormationMode, TournamentStateError
from storage.json_store import store
from storage.bet_store import bet_store
from storage.user_balance_store import user_balance_store
from utils.embeds import build_embed_for_phase
from utils.permissions import can_manage_channel_tournament
from views.bet_views import BetButton, ViewBetsButton


def team_roster_names(tournament, team_index: int) -> list[str]:
    """Имена игроков команды (players-список или circle1..4)."""
    if team_index >= len(tournament.teams):
        return []
    data = tournament.teams[team_index] or {}
    players = [p for p in (data.get("players") or []) if p]
    if players:
        return players
    return [
        data.get(f"circle{c}") for c in range(1, 5)
        if data.get(f"circle{c}")
    ]


def team_match_stats_filled(tournament, match_id: str, team_index: int) -> bool:
    """Все игроки команды внесли K/D в temp_match_stats."""
    stats = tournament.temp_match_stats.get(match_id, {})
    roster = team_roster_names(tournament, team_index)
    return bool(roster) and all(p in stats for p in roster)

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)


def _team_display_name(tournament, team_index: int) -> str:
    team_data = (
        tournament.teams[team_index]
        if team_index < len(tournament.teams) else {}
    )
    captain = team_data.get("captain", f"П{team_index + 1}")
    return tournament.team_names.get(team_index, captain)


async def _open_admin_stats_match(
    interaction: discord.Interaction,
    guild_id: int,
    channel_id: int,
    tournament,
    match_type: str,
    match_index: int,
    match: list,
) -> None:
    """Общая логика «выбран матч» для админ-статистики:
    обе команды заполнены → подтверждение, иначе → выбор команды."""
    match_id = f"{tournament.id}_{match_type}_{match_index}"

    team_a_filled = any(
        tournament.teams[match[0]].get(f"circle{c}")
        in tournament.temp_match_stats.get(match_id, {})
        for c in range(1, 5)
    )
    team_b_filled = any(
        tournament.teams[match[1]].get(f"circle{c}")
        in tournament.temp_match_stats.get(match_id, {})
        for c in range(1, 5)
    )

    if team_a_filled and team_b_filled:
        try:
            view = AdminStatsConfirmView(
                guild_id, channel_id, tournament,
                match_type, match_index, match)
            embed = _build_admin_stats_embed(tournament, match_type, match_index, match)
            await interaction.response.send_message(
                view=compose(embed, view), ephemeral=True)
        except Exception as e:
            logger.error(f"Error creating AdminConfirmView: {e}", exc_info=True)
            await interaction.response.send_message(
                replace_emojis(f"Ошибка при создании окна подтверждения: {e}"),
                ephemeral=True
            )
    else:
        team_view = AdminStatsTeamSelectView(
            guild_id, channel_id, tournament,
            match_type, match_index, match)
        embed = discord.Embed(
            title=replace_emojis("Выберите команду"),
            description="Выберите команду для заполнения статистики:",
            color=discord.Color(design_colors.SIGNATURE)
        )
        await interaction.response.send_message(
            view=compose(embed, team_view), ephemeral=True)


def _build_admin_stats_embed(tournament, match_type: str, match_index: int, match: list) -> discord.Embed:
    """Embed со статистикой обеих команд матча."""
    match_id = f"{tournament.id}_{match_type}_{match_index}"
    stats = tournament.temp_match_stats.get(match_id, {})

    team_a_data = tournament.teams[match[0]] if match[0] < len(tournament.teams) else {}
    team_b_data = tournament.teams[match[1]] if match[1] < len(tournament.teams) else {}
    team_a_name = tournament.team_names.get(match[0], team_a_data.get("captain", f"Team {match[0]}"))
    team_b_name = tournament.team_names.get(match[1], team_b_data.get("captain", f"Team {match[1]}"))

    def _lines(team_data):
        out = []
        for c in range(1, 5):
            player = team_data.get(f"circle{c}")
            if player and player in stats:
                s = stats[player]
                out.append(f"{player}: {s.get('kills', 0)}/{s.get('deaths', 0)}")
        return out

    embed = discord.Embed(
        title=replace_emojis("Статистика матча"),
        description=f"**{team_a_name}** vs **{team_b_name}**",
        color=discord.Color(design_colors.SIGNATURE)
    )
    embed.add_field(name=team_a_name, value="\n".join(_lines(team_a_data)) or "Нет данных", inline=True)
    embed.add_field(name=team_b_name, value="\n".join(_lines(team_b_data)) or "Нет данных", inline=True)
    return embed


class AdminStatsMatchSelectView(discord.ui.View):
    """Выбор матча для админ-статистики — один Select вместо ряда кнопок."""

    def __init__(self, guild_id: int, channel_id: int, tournament, match_type: str):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type

        if match_type == "qualifier":
            matches = tournament.qualifier_matches
        elif match_type == "semifinal":
            matches = tournament.semifinal_matches
        elif match_type == "final":
            matches = [tournament.final_teams]
        else:
            return

        options = []
        for i, match in enumerate(matches[:25]):
            name_a = _team_display_name(tournament, match[0])
            name_b = _team_display_name(tournament, match[1])
            options.append(discord.SelectOption(
                label=f"Матч #{i + 1} — {name_a} vs {name_b}"[:100],
                value=str(i),
                description=f"{name_a[:45]} vs {name_b[:45]}",
            ))
        if options:
            select = discord.ui.Select(
                placeholder="Выберите матч",
                options=options,
                custom_id=f"admin_stats_match:{guild_id}:{channel_id}:{match_type}",
                min_values=1,
                max_values=1,
            )
            async def _cb(interaction, _s=select):
                await self._on_select(interaction, _s)
            select.callback = _cb
            self.add_item(select)

    async def _on_select(self, interaction: discord.Interaction,
                         select: discord.ui.Select) -> None:
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            await interaction.response.send_message(
                replace_emojis("У вас нет прав для использования админ-панели!"),
                ephemeral=True
            )
            return

        try:
            idx = int(select.values[0])
        except (ValueError, IndexError):
            await interaction.response.send_message(
                replace_emojis("Некорректный выбор."), ephemeral=True)
            return

        if self.match_type == "qualifier":
            matches = self.tournament.qualifier_matches
        elif self.match_type == "semifinal":
            matches = self.tournament.semifinal_matches
        elif self.match_type == "final":
            matches = [self.tournament.final_teams]
        else:
            return
        if idx >= len(matches):
            await interaction.response.send_message(
                replace_emojis("Матч не найден."), ephemeral=True)
            return

        await _open_admin_stats_match(
            interaction, self.guild_id, self.channel_id,
            self.tournament, self.match_type, idx, matches[idx])


class AdminStatsMatchButton(discord.ui.Button):
    """Button to select a match and show team selection."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, label: str, match: list):
        super().__init__(
            label=label,
            style=discord.ButtonStyle.primary,
            custom_id=f"admin_stats_match:{guild_id}:{channel_id}:{match_type}:{match_index}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.match = match

    async def callback(self, interaction: discord.Interaction) -> None:
        import logging
        logging.info(f"AdminStatsMatchButton callback: match_type={self.match_type}, match_index={self.match_index}")

        # Check permissions
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            await interaction.response.send_message(
                replace_emojis("У вас нет прав для использования админ-панели!"),
                ephemeral=True
            )
            return

        await _open_admin_stats_match(
            interaction, self.guild_id, self.channel_id,
            self.tournament, self.match_type, self.match_index, self.match)

    def _build_stats_embed(self) -> discord.Embed:
        """Build embed showing stats for both teams."""
        return _build_admin_stats_embed(
            self.tournament, self.match_type, self.match_index, self.match)


class AdminStatsConfirmView(discord.ui.View):
    """View for admin to view and edit stats only (no winner selection here)."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, match: list):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.match = match

        # Add only edit button (winner selection is done via "Выбрать победителя" panel)
        self.add_item(AdminEditStatsButton(guild_id, channel_id, tournament, match_type, match_index, match))


class WinnerConfirmationView(discord.ui.View):
    """View for final winner confirmation with stats display."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, team_index: int, team_name: str, match: tuple):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.team_index = team_index
        self.team_name = team_name
        self.match = match

        self.add_item(ConfirmFinalWinnerButton(guild_id, channel_id, tournament, match_type, match_index, team_index, team_name, match))
        self.add_item(CancelWinnerButton(guild_id, channel_id, tournament, match_type, match_index, match))


class ConfirmFinalWinnerButton(discord.ui.Button):
    """Button to finally confirm winner after confirmation dialog."""
    
    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, team_index: int, team_name: str, match: tuple):
        super().__init__(
            label=f"Подтвердить победу {team_name}",
            style=discord.ButtonStyle.success,
            custom_id=f"confirm_final_winner:{guild_id}:{channel_id}:{match_type}:{match_index}:{team_index}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.team_index = team_index
        self.team_name = team_name
        self.match = match
    
    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_tournament

        # Актуальный турнир из хранилища: права и фаза проверяются
        # на момент нажатия, а не на момент отрисовки кнопки.
        fresh = store.get(self.guild_id, self.channel_id)
        if fresh is None:
            await interaction.response.send_message(replace_emojis("Турнир не найден."), ephemeral=True)
            return
        if not can_manage_tournament(interaction.user, interaction.guild, fresh):
            await interaction.response.send_message(
                replace_emojis("У вас нет прав!"),
                ephemeral=True
            )
            return

        # Идемпотентность: завершённый турнир нельзя «подтвердить»
        # повторно — иначе ELO/история/ставки обработались бы дважды.
        if fresh.phase == TournamentPhase.COMPLETE:
            await interaction.response.send_message(
                replace_emojis("Результат турнира уже подтверждён."),
                ephemeral=True
            )
            return

        # Get match teams
        if self.match_type == "qualifier":
            match = self.tournament.qualifier_matches[self.match_index]
        elif self.match_type == "semifinal":
            match = self.tournament.semifinal_matches[self.match_index]
        else:  # final
            match = (self.tournament.final_teams[0], self.tournament.final_teams[1])

        team_a_index, team_b_index = match

        # Check if stats are filled
        match_id = f"{self.tournament.id}_{self.match_type}_{self.match_index}"
        temp_stats = self.tournament.temp_match_stats.get(match_id, {})

        if not temp_stats:
            # No stats - require stats to be filled first
            await interaction.response.send_message(
                replace_emojis("Сначала заполните статистику через 'Заполнить статистику', выберите матч, заполните данные для обеих команд"),
                ephemeral=True
            )
            return

        # Stats are filled - process match with stats
        from views.kd_input_view import process_match_result
        await process_match_result(self.guild_id, self.tournament, {
            "match_type": self.match_type,
            "match_index": self.match_index,
            "winning_team_index": self.team_index,
            "team1_index": team_a_index,
            "team2_index": team_b_index,
            "temp_kd_data": temp_stats,
            "finalize_match_id": match_id,
        }, None)

        # Save match to history for all players
        from storage.match_history_store import match_history_store
        from models.match_history import MatchHistory
        from datetime import datetime
        from storage.player_stats_store import player_stats_store
        import logging

        logging.info(f"========== Saving match history from ConfirmFinalWinnerButton ==========")
        logging.info(f"match_type={self.match_type}, match_index={self.match_index}, winning_team_index={self.team_index}")

        # Get match teams
        if self.match_type == "qualifier":
            match = self.tournament.qualifier_matches[self.match_index]
        elif self.match_type == "semifinal":
            match = self.tournament.semifinal_matches[self.match_index]
        else:  # final
            match = (self.tournament.final_teams[0], self.tournament.final_teams[1])

        team_a_idx, team_b_idx = match
        team_a = self.tournament.teams[team_a_idx] if team_a_idx < len(self.tournament.teams) else {}
        team_b = self.tournament.teams[team_b_idx] if team_b_idx < len(self.tournament.teams) else {}

        team_a_name = self.tournament.team_names.get(team_a_idx, team_a.get("captain", f"Team {team_a_idx}"))
        team_b_name = self.tournament.team_names.get(team_b_idx, team_b.get("captain", f"Team {team_b_idx}"))

        # Prepare teammates and opponents with Kill/Death
        def prepare_players_data(team_data: dict, temp_stats: dict, user_ids: dict) -> list:
            players = []

            # Use circles for both RANDOM and ELO/SKILL modes
            for circle in range(1, 5):
                player = team_data.get(f"circle{circle}")
                if player:
                    kd_data = temp_stats.get(player, {})
                    kills = kd_data.get("kills", 0)
                    deaths = kd_data.get("deaths", 0)
                    players.append({"name": player, "kills": kills, "deaths": deaths, "user_id": user_ids.get(player)})

            return players

        # Build user_id mapping for all players - combine tournament's player_user_ids with current player_stats
        # This handles nickname changes: tournament has old names, player_stats has new names
        user_ids = {}
        user_ids.update(self.tournament.player_user_ids)  # Add old names from tournament structure
        all_stats = await player_stats_store.get_all(self.guild_id)
        for stat in all_stats:
            user_ids[stat.name] = stat.user_id  # Add/update with current names from player_stats

        team_a_players = prepare_players_data(team_a, temp_stats, user_ids)
        team_b_players = prepare_players_data(team_b, temp_stats, user_ids)

        # Determine winner
        if self.match_type == "qualifier":
            winner_idx = self.tournament.qualifier_winners[self.match_index]
        elif self.match_type == "semifinal":
            winner_idx = self.tournament.semifinal_pending_winners[self.match_index]
        else:
            winner_idx = self.team_index

        # Save history for each player
        for player_name, kd_data in temp_stats.items():
            logging.info(f"Processing history for player: {player_name}")

            # Find which team the player is on
            is_team_a = player_name in [p["name"] for p in team_a_players]
            is_team_b = player_name in [p["name"] for p in team_b_players]

            if not (is_team_a or is_team_b):
                logging.warning(f"Player {player_name} not found in either team")
                continue

            # Get user_id from user_ids mapping
            user_id = user_ids.get(player_name)
            if not user_id:
                logging.warning(f"No user_id found for player {player_name}, skipping history save")
                continue

            logging.info(f"Found user_id {user_id} for player {player_name}")

            # Determine team and opponent
            if is_team_a:
                my_team_idx = team_a_idx
                my_team_name = team_a_name
                my_teammates = team_a_players  # Включить всех игроков включая себя
                opp_team_idx = team_b_idx
                opp_team_name = team_b_name
                opponents = team_b_players
            else:
                my_team_idx = team_b_idx
                my_team_name = team_b_name
                my_teammates = team_b_players  # Включить всех игроков включая себя
                opp_team_idx = team_a_idx
                opp_team_name = team_a_name
                opponents = team_a_players

            # Determine result based on winning team
            if my_team_idx == self.team_index:
                result = "win"
            else:
                result = "loss"

            # Get ELO change for player stats
            player_stats = await player_stats_store.get(self.guild_id, user_id)
            elo_change = player_stats.last_elo_change if player_stats and hasattr(player_stats, 'last_elo_change') else 0

            # Create match history entry
            match_entry = MatchHistory(
                guild_id=self.guild_id,
                user_id=user_id,
                match_id=f"{self.tournament.id}_{self.match_type}_{self.match_index}",
                tournament_id=self.tournament.id,
                date=datetime.now(),
                match_type=self.match_type,
                match_index=self.match_index,
                team_index=my_team_idx,
                team_name=my_team_name,
                teammates=my_teammates,
                opponent_team_index=opp_team_idx,
                opponent_team_name=opp_team_name,
                opponents=opponents,
                kills=kd_data.get("kills", 0),
                deaths=kd_data.get("deaths", 0),
                result=result,
                elo_change=elo_change
            )

            logging.info(f"Saving match history for {player_name}: result={result}, kills={match_entry.kills}, deaths={match_entry.deaths}")
            await match_history_store.add(match_entry)
            logging.info(f"Successfully saved match history for {player_name}")

        # Confirm winner
        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            await interaction.response.send_message(replace_emojis("Турнир не найден."), ephemeral=True)
            return

        if self.match_type == "qualifier":
            tournament.confirm_qualifier_winner(self.match_index, self.team_index)
        elif self.match_type == "semifinal":
            tournament.confirm_semifinal_winner(self.match_index, self.team_index)
        elif self.match_type == "final":
            try:
                await tournament.confirm_final_winner(self.team_index)
            except TournamentStateError as e:
                try:
                    if interaction.response.is_done():
                        await interaction.followup.send(str(e), ephemeral=True)
                    else:
                        await interaction.response.send_message(str(e), ephemeral=True)
                except Exception:
                    pass
                return

        store.set(tournament)

        # Resolve bets for this match
        match_id = f"{self.tournament.id}_{self.match_type}_{self.match_index}"
        team_a_data = tournament.teams[self.match[0]] if self.match[0] < len(tournament.teams) else {}
        team_b_data = tournament.teams[self.match[1]] if self.match[1] < len(tournament.teams) else {}
        team_a_name = tournament.team_names.get(self.match[0], team_a_data.get("captain", f"Team {self.match[0]}"))
        team_b_name = tournament.team_names.get(self.match[1], team_b_data.get("captain", f"Team {self.match[1]}"))
        winning_team_name = team_a_name if self.team_index == self.match[0] else team_b_name
        winning_team_index = 0 if self.team_index == self.match[0] else 1

        import logging
        logging.info(f"Resolving bets: tournament_id={tournament.id}, match_id={match_id}, team_a_name='{team_a_name}', team_b_name='{team_b_name}', winning_team_name='{winning_team_name}', winning_team_index={winning_team_index}")

        try:
            # Выплата выигрышей выполняется атомарно внутри
            # resolve_match_bets — здесь только учёт для статистики.
            _, payouts_by_name = await bet_store.resolve_match_bets(self.guild_id, tournament.id, match_id, winning_team_name, winning_team_index)
            # Store payouts in tournament for max payout calculation
            for user_name, payout in payouts_by_name.items():
                if payout > 0:
                    tournament.betting_results[user_name] = tournament.betting_results.get(user_name, 0) + payout
        except Exception as e:
            import logging
            logging.error(f"Error resolving bets: {e}", exc_info=True)

        # Аудит подтверждения результата (дедупликация по match_id —
        # повторное нажатие/рестарт не создаёт вторую запись).
        try:
            from services import tournament_audit_service as audit_svc
            _is_final = self.match_type == "final" or (
                tournament.phase == TournamentPhase.COMPLETE)
            await audit_svc.record_interaction(
                interaction,
                tournament_id=str(tournament.id),
                match_id=match_id,
                action=(
                    audit_svc.A.FINAL_CONFIRM if _is_final
                    else audit_svc.A.RESULT_CONFIRM
                ),
                after={
                    "winner_team_index": self.team_index,
                    "winning_team": winning_team_name,
                    "phase": tournament.phase.value,
                },
                dedup_key=(
                    f"confirm:{tournament.id}:{self.match_type}"
                    f":{self.match_index}"
                ),
            )
            # Переход этапа после подтверждения (QUALIFIERS→
            # SEMIFINALS→FINAL→COMPLETE).
            if fresh is not None and tournament.phase != fresh.phase:
                await audit_svc.record_interaction(
                    interaction,
                    tournament_id=str(tournament.id),
                    match_id=match_id,
                    action=audit_svc.A.TOURNAMENT_NEXT_PHASE,
                    before={"phase": fresh.phase.value},
                    after={"phase": tournament.phase.value},
                )
        except Exception as _exc:
            logger.warning("audit confirm failed: %s", _exc)

        # Update tournament message — результат проверяем:
        # матч уже сохранён (ELO/история не дублируются), но если
        # карточка не обновилась, организатор должен об этом знать.
        from bot import TournamentBot
        bot = interaction.client  # type: ignore[assignment]
        card_updated = True
        try:
            card_updated = await bot.update_tournament_message(
                interaction.guild, tournament)
        except Exception as exc:
            logger.warning("final card update failed: %s", exc)
            card_updated = False

        result_text = f"Победитель {self.team_name} подтверждён!"
        if not card_updated:
            result_text += (
                "\n-# Итоговая карточка не обновилась — "
                "обратитесь к администратору бота."
            )
        try:
            await interaction.response.edit_message( view=text_card(result_text)
            )
        except (discord.NotFound, discord.InteractionResponded):
            # Interaction expired or already responded, use followup instead
            try:
                await interaction.followup.send(
                    f"Победитель {self.team_name} подтверждён!",
                    ephemeral=True
                )
            except (discord.NotFound, discord.InteractionResponded):
                # Both failed, interaction is completely expired - silently ignore
                pass


class CancelWinnerButton(discord.ui.Button):
    """Button to cancel winner selection and return to stats view."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, match: tuple):
        super().__init__(
            label="Отмена",
            style=discord.ButtonStyle.danger,
            custom_id=f"cancel_winner:{guild_id}:{channel_id}:{match_type}:{match_index}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.match = match
    
    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            await interaction.response.send_message(
                replace_emojis("У вас нет прав!"),
                ephemeral=True
            )
            return

        # Return to stats view with winner selection buttons
        match_id = f"{self.tournament.id}_{self.match_type}_{self.match_index}"
        try:
            from services import tournament_audit_service as audit_svc
            await audit_svc.record_interaction(
                interaction,
                tournament_id=str(self.tournament.id),
                match_id=match_id,
                action=audit_svc.A.RESULT_RESET,
                after={"reason": "cancel_winner"},
            )
        except Exception:
            pass
        temp_stats = self.tournament.temp_match_stats.get(match_id, {})
        
        team_a_index, team_b_index = self.match
        team_a_data = self.tournament.teams[team_a_index] if team_a_index < len(self.tournament.teams) else {}
        team_b_data = self.tournament.teams[team_b_index] if team_b_index < len(self.tournament.teams) else {}
        team_a_name = self.tournament.team_names.get(team_a_index, team_a_data.get("captain", f"Team {team_a_index}"))
        team_b_name = self.tournament.team_names.get(team_b_index, team_b_data.get("captain", f"Team {team_b_index}"))
        
        embed = discord.Embed(
            title="Статистика матча",
            description=f"{team_a_name} vs {team_b_name}",
            color=discord.Color.blue()
        )
        
        if temp_stats:
            # Add team A stats
            team_a_stats_lines = []
            for circle in range(1, 5):
                player = team_a_data.get(f"circle{circle}")
                if player and player in temp_stats:
                    kd = temp_stats[player]
                    team_a_stats_lines.append(f"{player}: {kd.get('kills', 0)}/{kd.get('deaths', 0)}")
            if team_a_stats_lines:
                embed.add_field(name=team_a_name, value="\n".join(team_a_stats_lines), inline=False)
            
            # Add team B stats
            team_b_stats_lines = []
            for circle in range(1, 5):
                player = team_b_data.get(f"circle{circle}")
                if player and player in temp_stats:
                    kd = temp_stats[player]
                    team_b_stats_lines.append(f"{player}: {kd.get('kills', 0)}/{kd.get('deaths', 0)}")
            if team_b_stats_lines:
                embed.add_field(name=team_b_name, value="\n".join(team_b_stats_lines), inline=False)
        
        # Create view with winner selection buttons
        teams = [(team_a_index, team_a_name), (team_b_index, team_b_name)]
        team_view = TeamWinnerSelectView(self.guild_id, self.channel_id, self.tournament, self.match_type, self.match_index, teams, self.match)

        await interaction.response.edit_message( view=compose(embed, team_view))


class AdminEditStatsButton(discord.ui.Button):
    """Button to edit stats instead of confirming."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, match: list):
        super().__init__(
            label="Изменить статистику",
            style=discord.ButtonStyle.secondary,
            custom_id=f"edit_stats:{guild_id}:{channel_id}:{match_type}:{match_index}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.match = match

    async def callback(self, interaction: discord.Interaction) -> None:
        # Show team selection for editing
        team_view = AdminStatsTeamSelectView(self.guild_id, self.channel_id, self.tournament, self.match_type, self.match_index, self.match)
        embed = discord.Embed(
            title="Выберите команду для редактирования",
            color=discord.Color(design_colors.SIGNATURE)
        )
        await interaction.response.edit_message( view=compose(embed, team_view))


class AdminStatsTeamSelectView(discord.ui.View):
    """View for admin to select a team to fill stats for."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, match: list):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.match = match

        # Add buttons for each team
        for team_index in match:
            team_data = tournament.teams[team_index] if team_index < len(tournament.teams) else {}
            captain = team_data.get("captain", f"П{team_index + 1}")
            team_name = tournament.team_names.get(team_index, captain)
            self.add_item(AdminStatsTeamButton(guild_id, channel_id, tournament, match_type, match_index, team_index, team_name))


class AdminStatsTeamButton(discord.ui.Button):
    """Button to select a team and open modal for that team's players."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, team_index: int, team_name: str):
        super().__init__(
            label=team_name,
            style=discord.ButtonStyle.secondary,
            custom_id=f"admin_stats_team:{guild_id}:{channel_id}:{match_type}:{match_index}:{team_index}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.team_index = team_index
        self.team_name = team_name

    async def callback(self, interaction: discord.Interaction) -> None:
        # Get players for this team
        team_data = self.tournament.teams[self.team_index] if self.team_index < len(self.tournament.teams) else {}
        players = []

        if self.tournament.formation_mode in (
            FormationMode.RANDOM, FormationMode.RANDOM_AUTO,
            FormationMode.BALANCED_SR,
        ):
            # Random/auto/balanced режимы: teams.players
            players = [p for p in team_data.get("players", []) if p]
        else:
            # ELO/SKILL/draft режимы: circles
            for circle in range(1, 5):
                player = team_data.get(f"circle{circle}")
                if player:
                    players.append(player)

        if not players:
            await interaction.response.send_message("Нет игроков в команде.", ephemeral=True)
            return

        # Open modal with K/D fields for this team's players
        modal = AdminStatsModal(self.guild_id, self.channel_id, self.tournament, self.match_type, self.match_index, self.team_index, self.team_name, players)
        await interaction.response.send_modal(modal)


class AdminStatsModal(discord.ui.Modal, title="Статистика команды"):
    """Modal for admin to fill K/D for 4 players in a team."""

    def __init__(self, guild_id: int, channel_id: int, tournament, match_type: str, match_index: int, team_index: int, team_name: str, players: list):
        super().__init__(title=f"Статистика: {team_name}")
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.team_index = team_index
        self.team_name = team_name
        self.players = players

        # Check if stats already filled by captains
        match_id = f"{tournament.id}_{match_type}_{match_index}"
        existing_stats = tournament.temp_match_stats.get(match_id, {})

        # Create input fields for each player (max 4 for a team)
        for i, player_name in enumerate(players):
            existing_kd = ""
            if player_name in existing_stats:
                stats = existing_stats[player_name]
                existing_kd = (
                    f"{stats.get('kills', 0)}/{stats.get('deaths', 0)}"
                )

            kd_input = discord.ui.TextInput(
                label=f"K/D {player_name}",
                placeholder="7/4",
                required=True,
                max_length=12,
                default=existing_kd if existing_kd else None
            )
            setattr(self, f"kd_{i}", kd_input)
            self.add_item(kd_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        from storage.json_store import store

        # Defer to avoid timeout. thinking=True: приватный ответ —
        # иначе defer() на modal_submit — DEFERRED_MESSAGE_UPDATE
        # в сообщение-источник модалки (может быть публичной
        # карточкой матча).
        await interaction.response.defer(
            ephemeral=True, thinking=True)

        # Parse and validate statistics
        match_id = f"{self.tournament.id}_{self.match_type}_{self.match_index}"
        stats = {}

        from utils import kd_stat

        for i, player_name in enumerate(self.players):
            kd_field = getattr(self, f"kd_{i}")

            parsed = kd_stat.parse_kd(kd_field.value)
            if parsed is None:
                await interaction.followup.send(
                    replace_emojis(
                        f"Некорректный формат K/D у {player_name}! "
                        "Введите два целых неотрицательных числа через `/`. "
                        "Пример: 7/4"
                    ),
                    ephemeral=True
                )
                return

            stats[player_name] = {
                "kills": parsed[0],
                "deaths": parsed[1],
            }

        # Store in tournament temp stats
        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            await interaction.followup.send(replace_emojis("Турнир не найден."), ephemeral=True)
            return

        if match_id not in tournament.temp_match_stats:
            tournament.temp_match_stats[match_id] = {}

        # Update only this team's stats (remove old stats for this team first)
        team_players = set(self.players)
        prev_team_stats = {
            p: tournament.temp_match_stats.get(match_id, {}).get(p)
            for p in self.players
        }
        tournament.temp_match_stats[match_id] = {
            k: v for k, v in tournament.temp_match_stats[match_id].items()
            if k not in team_players
        }
        tournament.temp_match_stats[match_id].update(stats)
        store.set(tournament)

        # Аудит исправления K/D организатором: до/после по игрокам.
        try:
            from services import tournament_audit_service as audit_svc
            _kd = lambda d: (
                f"{d.get('kills', 0)}/{d.get('deaths', 0)}"
                if isinstance(d, dict) else None
            )
            await audit_svc.record_interaction(
                interaction,
                tournament_id=str(tournament.id),
                match_id=match_id,
                action=audit_svc.A.KD_ADMIN_EDIT,
                before={
                    p: _kd(v) for p, v in prev_team_stats.items() if v
                },
                after={p: _kd(stats[p]) for p in stats},
            )
        except Exception as _exc:
            logger.warning("audit kd_edit failed: %s", _exc)

        # Update tournament message and view
        try:
            from bot import TournamentBot
            bot = interaction.client  # type: ignore[assignment]
            await bot.update_tournament_message(interaction.guild, tournament)

            # Refresh the view to hide captain buttons for filled teams
            await interaction.followup.send(
                replace_emojis("Статистика заполнена. Кнопка капитана для этой команды исчезла."),
                ephemeral=True
            )
        except Exception as e:
            import logging
            logging.error(f"Error updating tournament message after stats: {e}", exc_info=True)


class WinnerConfirmationView(discord.ui.View):
    """View for confirming winner selection with stats display."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, team_index: int, team_name: str, match: tuple):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.team_index = team_index
        self.team_name = team_name
        self.match = match

        self.add_item(ConfirmFinalWinnerButton(guild_id, channel_id, tournament, match_type, match_index, team_index, team_name, match))
        self.add_item(CancelWinnerButton(guild_id, channel_id, tournament, match_type, match_index, match))


class ConfirmWinnerButton(discord.ui.Button):
    """Button to confirm winner selection."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, team_index: int, team_name: str):
        super().__init__(
            label=f"Подтвердить победу {team_name}",
            style=discord.ButtonStyle.success,
            custom_id=f"confirm_winner:{guild_id}:{channel_id}:{match_type}:{match_index}:{team_index}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.team_index = team_index
        self.team_name = team_name

    async def callback(self, interaction: discord.Interaction) -> None:
        import logging
        logging.info(f"ConfirmWinnerButton callback: match_type={self.match_type}, match_index={self.match_index}, team_index={self.team_index}")

        # Check permissions
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            await interaction.response.send_message(
                replace_emojis("У вас нет прав для использования админ-панели!"),
                ephemeral=True
            )
            return

        # Finalize winner selection
        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            await interaction.response.send_message(replace_emojis("Турнир не найден."), ephemeral=True)
            return

        # Check if winner already set to prevent duplicate finalization
        if self.match_type == "qualifier":
            if tournament.qualifier_winners[self.match_index] is not None:
                await interaction.response.send_message(
                    replace_emojis("Результат этого матча уже зафиксирован."),
                    ephemeral=True
                )
                return
        elif self.match_type == "semifinal":
            if tournament.semifinal_pending_winners[self.match_index] is not None:
                await interaction.response.send_message(
                    replace_emojis("Результат этого матча уже зафиксирован."),
                    ephemeral=True
                )
                return
        elif self.match_type == "final":
            if tournament.final_pending_winner is not None:
                await interaction.response.send_message(
                    replace_emojis("Результат этого матча уже зафиксирован."),
                    ephemeral=True
                )
                return

        # Get match teams
        if self.match_type == "qualifier":
            match = tournament.qualifier_matches[self.match_index]
        elif self.match_type == "semifinal":
            match = tournament.semifinal_matches[self.match_index]
        else:  # final
            match = (tournament.final_teams[0], tournament.final_teams[1])

        team_a_index, team_b_index = match

        # Check if stats are filled - REQUIRE stats for winner selection
        match_id = f"{self.tournament.id}_{self.match_type}_{self.match_index}"
        temp_stats = tournament.temp_match_stats.get(match_id, {})

        logging.info(f"ConfirmWinnerButton: match_id={match_id}, temp_stats={temp_stats}")

        if not temp_stats:
            # No stats - require stats to be filled first
            logging.warning("No stats found, blocking winner selection")
            await interaction.response.send_message(
                replace_emojis("Сначала заполните статистику через 'Заполнить статистику', выберите матч, заполните данные для обеих команд"),
                ephemeral=True
            )
            return

        # Stats are filled - process match with stats
        from views.kd_input_view import process_match_result
        await process_match_result(self.guild_id, tournament, {
            "match_type": self.match_type,
            "match_index": self.match_index,
            "winning_team_index": self.team_index,
            "team1_index": team_a_index,
            "team2_index": team_b_index,
            "temp_kd_data": temp_stats,
            "finalize_match_id": match_id,
        }, interaction)
        logging.info("Stats processed successfully")

        # Фиксируем предыдущее pending-значение для аудита
        # «изменение результата до подтверждения».
        if self.match_type == "qualifier":
            _prev_winner = (
                tournament.qualifier_winners[self.match_index]
                if self.match_index < len(tournament.qualifier_winners)
                else None
            )
        elif self.match_type == "semifinal":
            _pend = getattr(tournament, "semifinal_pending_winners", [])
            _prev_winner = (
                _pend[self.match_index]
                if self.match_index < len(_pend) else None
            )
        else:
            _prev_winner = getattr(tournament, "final_pending_winner", None)

        # Call the appropriate winner setter based on match type (pending)
        if self.match_type == "qualifier":
            tournament.set_qualifier_winner(self.match_index, self.team_index)
        elif self.match_type == "semifinal":
            tournament.set_semifinal_winner(self.match_index, self.team_index)
        elif self.match_type == "final":
            tournament.set_final_winner(self.team_index)

        store.set(tournament)

        try:
            from services import tournament_audit_service as audit_svc
            _changed = (
                _prev_winner is not None
                and _prev_winner != self.team_index
            )
            await audit_svc.record_interaction(
                interaction,
                tournament_id=str(tournament.id),
                match_id=match_id,
                action=(
                    audit_svc.A.WINNER_CHANGE if _changed
                    else audit_svc.A.WINNER_SELECT
                ),
                before={"winner_team_index": _prev_winner}
                if _prev_winner is not None else None,
                after={
                    "winner_team_index": self.team_index,
                    "team": self.team_name,
                    "pending": True,
                },
            )
        except Exception as _exc:
            logger.warning("audit winner_select failed: %s", _exc)

        # Update tournament message
        try:
            from bot import TournamentBot
            bot = interaction.client  # type: ignore[assignment]
            await bot.update_tournament_message(interaction.guild, tournament)
        except Exception as e:
            import logging
            logging.error(f"Error updating tournament message after winner selection: {e}", exc_info=True)

        await interaction.response.edit_message( view=text_card(f"Победитель Игра #{self.match_index + 1} ({self.team_name}) успешно зафиксирован!")
        )




class GenerateMatchesButton(discord.ui.Button):
    """Кнопка генерации пар для матчей."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            label="Распределить",
            style=discord.ButtonStyle.primary,
            custom_id=f"generate_matches:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            await interaction.response.send_message(
                replace_emojis("Только организаторы (роль 'org') могут генерировать матчи."),
                ephemeral=True
            )
            return

        await interaction.response.defer()

        try:
            tournament = store.get(self.guild_id, self.channel_id)
            if not tournament:
                # Ошибки — только ephemeral followup: публичная
                # карточка не должна заменяться текстом ошибки.
                await interaction.followup.send(
                    replace_emojis("Турнир не найден."), ephemeral=True)
                return

            # Auto-fix phase mismatch: if phase is not TEAMS but we have teams, reset to TEAMS
            if tournament.phase != TournamentPhase.TEAMS and tournament.teams:
                tournament.phase = TournamentPhase.TEAMS
                tournament.qualifier_matches = []
                tournament.qualifier_winners = []
                tournament.semifinal_matches = []
                tournament.semifinal_winners = []
                tournament.final_teams = []
                tournament.winner_team_index = None
                store.set(tournament)

            if tournament.phase != TournamentPhase.TEAMS:
                await interaction.followup.send(
                    replace_emojis(
                        f"Турнир не в фазе команд. "
                        f"Текущая фаза: {tournament.phase.value}"),
                    ephemeral=True)
                return

            logger.info(f"Generating bracket for tournament size: {tournament.size.value}, teams: {len(tournament.teams)}")
            tournament.generate_bracket()
            logger.info(f"After generate_bracket, phase: {tournament.phase.value}")
            store.set(tournament)

            try:
                from services import tournament_audit_service as audit_svc
                await audit_svc.record_interaction(
                    interaction,
                    tournament_id=str(tournament.id),
                    action=audit_svc.A.MATCH_GENERATE,
                    after={
                        "phase": tournament.phase.value,
                        "size": tournament.size.value,
                    },
                )
            except Exception:
                pass

            # Initialize betting odds for all matches
            from storage.bet_store import bet_store
            from utils.embeds import get_team_avg_skill

            if tournament.size == TournamentSize.EIGHT:
                # Final match
                match_id = f"{tournament.id}_final_0"
                team_a_data = tournament.teams[0] if 0 < len(tournament.teams) else {}
                team_b_data = tournament.teams[1] if 1 < len(tournament.teams) else {}
                avg_skill_a = await get_team_avg_skill(team_a_data, tournament)
                avg_skill_b = await get_team_avg_skill(team_b_data, tournament)
                captain_a = team_a_data.get("captain", f"П1")
                captain_b = team_b_data.get("captain", f"П2")
                name_a = tournament.team_names.get(0, captain_a)
                name_b = tournament.team_names.get(1, captain_b)
                await bet_store.initialize_match_odds_db(match_id, name_a, name_b, avg_skill_a, avg_skill_b)
            elif tournament.size == TournamentSize.SIXTEEN:
                # Semifinals + final
                for i, (team_a, team_b) in enumerate(tournament.semifinal_matches):
                    match_id = f"{tournament.id}_semifinal_{i}"
                    team_a_data = tournament.teams[team_a] if team_a < len(tournament.teams) else {}
                    team_b_data = tournament.teams[team_b] if team_b < len(tournament.teams) else {}
                    avg_skill_a = await get_team_avg_skill(team_a_data, tournament)
                    avg_skill_b = await get_team_avg_skill(team_b_data, tournament)
                    captain_a = team_a_data.get("captain", f"П{team_a + 1}")
                    captain_b = team_b_data.get("captain", f"П{team_b + 1}")
                    name_a = tournament.team_names.get(team_a, captain_a)
                    name_b = tournament.team_names.get(team_b, captain_b)
                    await bet_store.initialize_match_odds_db(match_id, name_a, name_b, avg_skill_a, avg_skill_b)
                # Final match (will be initialized when semifinals complete)
            elif tournament.size == TournamentSize.THIRTY_TWO:
                # Qualifiers
                for i, (team_a, team_b) in enumerate(tournament.qualifier_matches):
                    match_id = f"{tournament.id}_qualifier_{i}"
                    team_a_data = tournament.teams[team_a] if team_a < len(tournament.teams) else {}
                    team_b_data = tournament.teams[team_b] if team_b < len(tournament.teams) else {}
                    avg_skill_a = await get_team_avg_skill(team_a_data, tournament)
                    avg_skill_b = await get_team_avg_skill(team_b_data, tournament)
                    captain_a = team_a_data.get("captain", f"П{team_a + 1}")
                    captain_b = team_b_data.get("captain", f"П{team_b + 1}")
                    name_a = tournament.team_names.get(team_a, captain_a)
                    name_b = tournament.team_names.get(team_b, captain_b)
                    await bet_store.initialize_match_odds_db(match_id, name_a, name_b, avg_skill_a, avg_skill_b)

            # Update games for all players (tournament started)
            from storage.player_stats_store import player_stats_store
            from storage.user_balance_store import user_balance_store
            for team in tournament.teams:
                for circle in range(1, 5):
                    player = team.get(f"circle{circle}")
                    if player:
                        # Get user_id from tournament's player_user_ids
                        user_id = tournament.player_user_ids.get(player, 0)
                        await player_stats_store.update_player(tournament.guild_id, user_id, player, result="none", count_game=False)
                        # Give participation reward
                        await user_balance_store.add_balance(tournament.guild_id, user_id, 20)

            bot: TournamentBot = interaction.client  # type: ignore[assignment]
            await bot.update_tournament_message(interaction.guild, tournament)
        except Exception as e:
            logger.error(f"Error generating matches: {e}", exc_info=True)
            await interaction.followup.send(
                replace_emojis(f"Ошибка при генерации матчей: {str(e)}"),
                ephemeral=True)


class TeamNameButton(discord.ui.Button):
    """Единая кнопка для капитанов назвать свою команду."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament):
        super().__init__(
            label="Название команды",
            style=discord.ButtonStyle.secondary,
            custom_id=f"team_name:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament

    async def callback(self, interaction: discord.Interaction) -> None:
        # Team name changes disabled
        await interaction.response.send_message(
            replace_emojis("Изменение названия команд отключено."),
            ephemeral=True
        )
        return


class TeamNameModal(discord.ui.Modal, title="Название команды"):
    """Modal для ввода названия команды."""

    def __init__(self, guild_id: int, team_index: int):
        super().__init__()
        self.guild_id = guild_id
        self.team_index = team_index
        self.name_input = discord.ui.TextInput(
            label="Название команды",
            placeholder="Введите название...",
            max_length=30,
            required=True
        )
        self.add_item(self.name_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        # thinking=True: приватный ответ, не сообщение-источник.
        await interaction.response.defer(
            ephemeral=True, thinking=True)

        name = self.name_input.value.strip()
        if not name:
            await interaction.followup.send(
                replace_emojis("Название не может быть пустым."),
                ephemeral=True
            )
            return

        tournament = store.get(self.guild_id, self.channel_id)
        if tournament:
            # Check if this team can still edit their name
            if not tournament.is_team_name_editable(self.team_index):
                await interaction.followup.send(
                    replace_emojis("Ваша команда уже изменила название. Можно изменить только один раз."),
                    ephemeral=True
                )
                return

            tournament.team_names[self.team_index] = name
            tournament.team_names_changed_teams.add(self.team_index)
            store.set(tournament)

            bot: TournamentBot = interaction.client  # type: ignore[assignment]
            await bot.update_tournament_message(interaction.guild, tournament)

        await interaction.followup.send(
            replace_emojis("Название команды изменено."),
            ephemeral=True
        )


class TeamsView(discord.ui.View):
    """View с кнопкой генерации матчей после драфта."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament):
        super().__init__(timeout=None)
        self.add_item(GenerateMatchesButton(guild_id, channel_id))

        # Team name button disabled - no team name changes allowed
        # has_editable_team = any(tournament.is_team_name_editable(i) for i in range(len(tournament.teams)))
        # if has_editable_team:
        #     self.add_item(TeamNameButton(guild_id, channel_id, tournament))


def _match_for_type(tournament, match_type: str, match_index: int):
    if match_type == "qualifier":
        return tournament.qualifier_matches[match_index]
    if match_type == "semifinal":
        return tournament.semifinal_matches[match_index]
    if match_type == "final":
        return (tournament.final_teams[0], tournament.final_teams[1])
    return None


async def _open_match_result_card(
    interaction: discord.Interaction,
    tournament,
    match_type: str,
    match_index: int,
    match: tuple,
) -> None:
    """Карточка матча: статистика 8 игроков + выбор победителя."""
    match_id = f"{tournament.id}_{match_type}_{match_index}"
    temp_stats = tournament.temp_match_stats.get(match_id, {})

    if not temp_stats:
        embed = discord.Embed(
            title=replace_emojis("Статистика не заполнена"),
            description=replace_emojis(
                "Сначала заполните статистику через 'Заполнить статистику', "
                "выберите этот матч, заполните данные для обеих команд.\n\n"
                "После заполнения статистики возвращайтесь сюда для выбора победителя."
            ),
            color=discord.Color.orange()
        )
        await interaction.response.edit_message(view=compose(embed, None))
        return

    team_a_index, team_b_index = match
    team_a_data = tournament.teams[team_a_index] if team_a_index < len(tournament.teams) else {}
    team_b_data = tournament.teams[team_b_index] if team_b_index < len(tournament.teams) else {}
    team_a_name = tournament.team_names.get(team_a_index, team_a_data.get("captain", f"Team {team_a_index}"))
    team_b_name = tournament.team_names.get(team_b_index, team_b_data.get("captain", f"Team {team_b_index}"))

    embed = discord.Embed(
        title=replace_emojis("Статистика матча"),
        description=f"{team_a_name} vs {team_b_name}",
        color=discord.Color.blue()
    )

    def _stats_lines(team_data):
        lines = []
        if tournament.formation_mode == FormationMode.RANDOM:
            captain = team_data.get("captain")
            if captain and captain in temp_stats:
                kd = temp_stats[captain]
                lines.append(f"{captain}: {kd.get('kills', 0)}/{kd.get('deaths', 0)}")
            for player in team_data.get("players", []):
                if player in temp_stats:
                    kd = temp_stats[player]
                    lines.append(f"{player}: {kd.get('kills', 0)}/{kd.get('deaths', 0)}")
        else:
            for circle in range(1, 5):
                player = team_data.get(f"circle{circle}")
                if player and player in temp_stats:
                    kd = temp_stats[player]
                    lines.append(f"{player}: {kd.get('kills', 0)}/{kd.get('deaths', 0)}")
        return lines

    lines_a = _stats_lines(team_a_data)
    if lines_a:
        embed.add_field(name=team_a_name, value="\n".join(lines_a), inline=False)
    lines_b = _stats_lines(team_b_data)
    if lines_b:
        embed.add_field(name=team_b_name, value="\n".join(lines_b), inline=False)

    teams = [
        (team_a_index, team_a_name),
        (team_b_index, team_b_name),
    ]
    team_view = TeamWinnerSelectView(
        tournament.guild_id, tournament.channel_id,
        tournament, match_type, match_index, teams, match)

    await interaction.response.edit_message(view=compose(embed, team_view))


class MatchWinnerSelectView(discord.ui.View):
    """Выбор матча для фиксации результата — один Select вместо
    ряда кнопок (квалификация до 8 матчей)."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type

        if match_type == "qualifier":
            matches = tournament.qualifier_matches
            winners = tournament.qualifier_winners
        elif match_type == "semifinal":
            matches = tournament.semifinal_matches
            winners = tournament.semifinal_winners
        elif match_type == "final":
            matches = [tournament.final_teams]
            winners = [tournament.final_pending_winner]
        else:
            return

        options = []
        for i, (team1, team2) in enumerate(matches[:25]):
            done = i < len(winners) and winners[i] is not None
            if done:
                continue
            name_a = _team_display_name(tournament, team1)
            name_b = _team_display_name(tournament, team2)
            label = (
                f"Финал: {name_a} vs {name_b}" if match_type == "final"
                else f"Матч #{i + 1} — {name_a} vs {name_b}"
            )
            options.append(discord.SelectOption(
                label=label[:100], value=str(i),
                description=f"{name_a[:45]} vs {name_b[:45]}",
            ))

        if options:
            select = discord.ui.Select(
                placeholder="Выберите матч",
                options=options,
                custom_id=f"winner_match:{guild_id}:{channel_id}:{match_type}",
                min_values=1,
                max_values=1,
            )
            async def _cb(interaction, _s=select):
                await self._on_select(interaction, _s)
            select.callback = _cb
            self.add_item(select)

    async def _on_select(self, interaction: discord.Interaction,
                         select: discord.ui.Select) -> None:
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            await interaction.response.send_message(
                replace_emojis("У вас нет прав для использования админ-панели!"),
                ephemeral=True
            )
            return

        try:
            idx = int(select.values[0])
        except (ValueError, IndexError):
            await interaction.response.send_message(
                replace_emojis("Некорректный выбор."), ephemeral=True)
            return

        match = _match_for_type(self.tournament, self.match_type, idx)
        if match is None:
            await interaction.response.send_message(
                replace_emojis("Матч не найден."), ephemeral=True)
            return

        await _open_match_result_card(
            interaction, self.tournament, self.match_type, idx, match)


class MatchButton(discord.ui.Button):
    """Legacy-кнопка выбора матча (совместимость со старыми сообщениями)."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, label: str):
        super().__init__(
            label=label,
            style=discord.ButtonStyle.primary,
            custom_id=f"match_select:{guild_id}:{channel_id}:{match_type}:{match_index}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index

    async def callback(self, interaction: discord.Interaction) -> None:
        import logging
        logging.info(f"MatchButton callback: match_type={self.match_type}, match_index={self.match_index}")

        match = _match_for_type(self.tournament, self.match_type, self.match_index)
        if match is None:
            await interaction.response.send_message(replace_emojis("Неверный тип матча."), ephemeral=True)
            return

        await _open_match_result_card(
            interaction, self.tournament, self.match_type,
            self.match_index, match)


class TeamWinnerSelectView(discord.ui.View):
    """View for selecting the winning team."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, teams: list[tuple[int, str]], match: tuple):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.match = match

        # Check if winner already selected
        winner_already_selected = False
        if match_type == "qualifier":
            winner_already_selected = tournament.qualifier_winners[match_index] is not None
        elif match_type == "semifinal":
            winner_already_selected = tournament.semifinal_pending_winners[match_index] is not None
        elif match_type == "final":
            winner_already_selected = tournament.final_pending_winner is not None

        for team_index, team_name in teams:
            # Disable button if winner already selected
            disabled = winner_already_selected
            self.add_item(TeamWinnerButton(guild_id, channel_id, tournament, match_type, match_index, team_index, team_name, match, disabled))


class TeamWinnerButton(discord.ui.Button):
    """Button to select the winning team."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_type: str, match_index: int, team_index: int, team_name: str, match: tuple, disabled: bool = False):
        super().__init__(
            label=team_name[:80],
            style=discord.ButtonStyle.secondary,
            custom_id=f"team_winner_select:{guild_id}:{channel_id}:{match_type}:{match_index}:{team_index}",
            disabled=disabled
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.team_index = team_index
        self.team_name = team_name
        self.match = match

    async def callback(self, interaction: discord.Interaction) -> None:
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            await interaction.response.send_message(
                replace_emojis("У вас нет прав для использования админ-панели!"),
                ephemeral=True
            )
            return

        # Show confirmation view
        confirmation_view = WinnerConfirmationView(
            self.guild_id, self.channel_id, self.tournament, self.match_type, self.match_index, self.team_index, self.team_name, self.match
        )

        embed = discord.Embed(
            title="Подтвердите выбор победителя",
            description=f"Вы действительно хотите объявить **{self.team_name}** победителем в Игра #{self.match_index + 1}?\n*Это действие подведёт итоги ставок и откроет доступ к статистике.*",
            color=discord.Color.orange()
        )

        await interaction.response.edit_message( view=compose(embed, confirmation_view))


class AdminPanelSelect(discord.ui.Select):
    """Панель организатора: победитель / статистика (r!z3 CLASSIC)."""

    def __init__(self, guild_id: int, channel_id: int, tournament, match_type: str):
        options = [
            discord.SelectOption(
                label="Выбрать победителя",
                value="select_winner",
                description="Зафиксировать победителя матча",
            ),
            discord.SelectOption(
                label="Заполнить статистику",
                value="fill_stats",
                description="Внести/исправить K/D матча",
            ),
        ]
        super().__init__(
            placeholder="Панель организатора...",
            options=options,
            custom_id=f"admin_panel:{guild_id}:{channel_id}:{match_type}",
            min_values=1,
            max_values=1,
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_type = match_type

    async def callback(self, interaction: discord.Interaction) -> None:
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            await interaction.response.send_message(
                replace_emojis("У вас нет прав для использования админ-панели!"),
                ephemeral=True,
            )
            return

        selected = self.values[0]

        if selected == "select_winner":
            match_view = MatchWinnerSelectView(
                self.guild_id, self.channel_id, self.tournament, self.match_type
            )
            await interaction.response.send_message(
                view=compose(
                    text="**Выберите матч для фиксации результата:**",
                    view=match_view,
                ),
                ephemeral=True,
            )
        elif selected == "fill_stats":
            match_view = AdminStatsMatchSelectView(
                self.guild_id, self.channel_id, self.tournament, self.match_type
            )
            await interaction.response.send_message(
                view=compose(
                    text="**Выберите матч для внесения статистики:**",
                    view=match_view,
                ),
                ephemeral=True,
            )


class QualifiersView(discord.ui.View):
    """View с кнопками отборочных матчей (классика: админ-панель,
    ставки, кнопки капитанов K/D)."""

    def __init__(self, guild_id: int, channel_id: int, matches: list[tuple[int, int]], winners: list, tournament):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament

        self.add_item(AdminPanelSelect(guild_id, channel_id, tournament, "qualifier"))

        self.add_item(BetButton(guild_id, self.channel_id, tournament, matches, "qualifiers"))
        self.add_item(ViewBetsButton(guild_id, self.channel_id, tournament, matches, "qualifiers"))

        # Кнопки капитанов «Заполнить K/D» для незавершённых матчей
        from views.match_stats_view import CaptainFillButton
        for i, winner in enumerate(tournament.qualifier_winners):
            if winner is not None:
                continue
            match = matches[i]
            match_id = f"{tournament.id}_qualifier_{i}"
            for team_idx in match:
                if not team_match_stats_filled(tournament, match_id, team_idx):
                    self.add_item(CaptainFillButton(
                        guild_id, channel_id, tournament, "qualifier", i, team_idx
                    ))

        # Данные комнат (ID/пароль Free Fire) — участники и организаторы
        from views.room_view import room_buttons
        for btn in room_buttons(guild_id, channel_id):
            self.add_item(btn)


class SemifinalsView(discord.ui.View):
    """View с кнопками полуфиналов (классика: админ-панель,
    ставки, кнопки капитанов K/D)."""

    def __init__(self, guild_id: int, channel_id: int, matches: list[tuple[int, int]], winners: list, tournament):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament

        self.add_item(AdminPanelSelect(guild_id, channel_id, tournament, "semifinal"))

        self.add_item(BetButton(guild_id, self.channel_id, tournament, matches, "semifinal"))
        self.add_item(ViewBetsButton(guild_id, self.channel_id, tournament, matches, "semifinal"))

        from views.match_stats_view import CaptainFillButton
        for i, match in enumerate(matches):
            if tournament.semifinal_winners[i] is not None:
                continue
            match_id = f"{tournament.id}_semifinal_{i}"
            for team_idx in match:
                if not team_match_stats_filled(tournament, match_id, team_idx):
                    self.add_item(CaptainFillButton(
                        guild_id, channel_id, tournament, "semifinal", i, team_idx
                    ))

        # Данные комнат (ID/пароль Free Fire) — участники и организаторы
        from views.room_view import room_buttons
        for btn in room_buttons(guild_id, channel_id):
            self.add_item(btn)
