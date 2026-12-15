
"""View для полуфиналов — кнопки победителей и генерации матчей."""

from __future__ import annotations

from config import replace_emojis

import logging
from typing import TYPE_CHECKING

import discord
from utils.design import compose, text_card

from models.tournament import TournamentPhase, FormationMode, TournamentStateError
from storage.json_store import store
from utils.permissions import can_manage_channel_tournament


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
        # повторно — иначе история/подтверждение обработались бы дважды.
        if fresh.phase == TournamentPhase.COMPLETE:
            await interaction.response.send_message(
                replace_emojis("Результат турнира уже подтверждён."),
                ephemeral=True
            )
            return

        # Идемпотентность per match для ВСЕХ фаз: повторный
        # interaction (двойной клик/гонка) не должен дублировать
        # match history и повторно менять состояние (eliminate,
        # генерация следующей фазы). Маркер ставится синхронно —
        # до первого await — поэтому параллельный второй вызов
        # уже увидит processed match_id.
        match_id = f"{fresh.id}_{self.match_type}_{self.match_index}"
        if match_id in fresh.processed_elo_matches:
            await interaction.response.send_message(
                replace_emojis("Результат этого матча уже подтверждён."),
                ephemeral=True
            )
            return
        fresh.processed_elo_matches.add(match_id)
        try:
            store.set(fresh)
        except Exception:
            # Хранилище недоступно — не помечаем match обработанным
            # в памяти без персиста: лучше повторная безопасная
            # попытка, чем потерянный маркер после рестарта.
            fresh.processed_elo_matches.discard(match_id)
            raise
        try:
            await self._confirm_impl(interaction, fresh, match_id)
        except Exception:
            # Сбой до завершения — снимаем claim, чтобы организатор
            # мог повторить; параллельный дубль при этом уже отсечён
            # синхронным маркером.
            fresh.processed_elo_matches.discard(match_id)
            try:
                store.set(fresh)
            except Exception:
                pass
            raise

    async def _confirm_impl(self, interaction, fresh, match_id):
        # Get match teams
        if self.match_type == "qualifier":
            match = self.tournament.qualifier_matches[self.match_index]
        elif self.match_type == "semifinal":
            match = self.tournament.semifinal_matches[self.match_index]
        else:  # final
            match = (self.tournament.final_teams[0], self.tournament.final_teams[1])

        team_a_index, team_b_index = match

        # Минимальная версия: статистика K/D и ELO удалены —
        # победитель подтверждается без их заполнения. Здесь только
        # маркер идемпотентности и очистка временных данных матча.
        match_id = f"{self.tournament.id}_{self.match_type}_{self.match_index}"
        temp_stats = self.tournament.temp_match_stats.get(match_id, {})

        if match_id not in self.tournament.processed_elo_matches:
            self.tournament.processed_elo_matches.add(match_id)
        self.tournament.temp_match_stats.setdefault(match_id, temp_stats)
        if hasattr(self.tournament, "temp_kd_data"):
            self.tournament.temp_kd_data = {}
        if hasattr(self.tournament, "pending_match_result"):
            self.tournament.pending_match_result = None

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

        # Prepare teammates and opponents (без K/D — статистика удалена)
        def prepare_players_data(team_data: dict, temp_stats: dict, user_ids: dict) -> list:
            players = []
            names = [p for p in (team_data.get("players") or []) if p]
            if not names:
                names = [
                    team_data.get(f"circle{c}") for c in range(1, 5)
                    if team_data.get(f"circle{c}")
                ]
            captain = team_data.get("captain")
            if captain and captain not in names:
                names.insert(0, captain)
            for player in names:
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

        # Save history for each player — без K/D (статистика удалена);
        # записи истории сохраняются для всех участников матча.
        _roster_names = [p["name"] for p in team_a_players + team_b_players]
        for player_name in _roster_names:
            kd_data = {}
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
        team_a_index, team_b_index = self.match
        team_a_data = self.tournament.teams[team_a_index] if team_a_index < len(self.tournament.teams) else {}
        team_b_data = self.tournament.teams[team_b_index] if team_b_index < len(self.tournament.teams) else {}
        team_a_name = self.tournament.team_names.get(team_a_index, team_a_data.get("captain", f"Team {team_a_index}"))
        team_b_name = self.tournament.team_names.get(team_b_index, team_b_data.get("captain", f"Team {team_b_index}"))

        embed = discord.Embed(
            title="Выбор победителя",
            description=f"{team_a_name} vs {team_b_name}",
            color=discord.Color.blue()
        )

        # Create view with winner selection buttons
        teams = [(team_a_index, team_a_name), (team_b_index, team_b_name)]
        team_view = TeamWinnerSelectView(self.guild_id, self.channel_id, self.tournament, self.match_type, self.match_index, teams, self.match)

        await interaction.response.edit_message( view=compose(embed, team_view))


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

    team_a_index, team_b_index = match
    team_a_data = tournament.teams[team_a_index] if team_a_index < len(tournament.teams) else {}
    team_b_data = tournament.teams[team_b_index] if team_b_index < len(tournament.teams) else {}
    team_a_name = tournament.team_names.get(team_a_index, team_a_data.get("captain", f"Team {team_a_index}"))
    team_b_name = tournament.team_names.get(team_b_index, team_b_data.get("captain", f"Team {team_b_index}"))

    embed = discord.Embed(
        title=replace_emojis("Результат матча"),
        description=f"{team_a_name} vs {team_b_name}",
        color=discord.Color.blue()
    )
    if not temp_stats:
        embed.description = (
            f"{team_a_name} vs {team_b_name}\n\n"
            "-# Статистика не ведётся — выберите победителя."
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
            # Статистика K/D удалена из минимальной версии —
            # ветка сохранена для совместимости со старыми
            # persistent-сообщениями, но не предлагает действий.
            await interaction.response.send_message(
                replace_emojis("Ввод статистики отключён в этой версии."),
                ephemeral=True,
            )


class QualifiersView(discord.ui.View):
    """View с кнопками отборочных матчей (админ-панель выбора
    победителя, кнопки комнат)."""

    def __init__(self, guild_id: int, channel_id: int, matches: list[tuple[int, int]], winners: list, tournament):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament

        self.add_item(AdminPanelSelect(guild_id, channel_id, tournament, "qualifier"))


        # Данные комнат (ID/пароль Free Fire) — участники и организаторы
        from views.room_view import room_buttons
        for btn in room_buttons(guild_id, channel_id):
            self.add_item(btn)


class SemifinalsView(discord.ui.View):
    """View с кнопками полуфиналов (админ-панель выбора
    победителя, кнопки комнат)."""

    def __init__(self, guild_id: int, channel_id: int, matches: list[tuple[int, int]], winners: list, tournament):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament

        self.add_item(AdminPanelSelect(guild_id, channel_id, tournament, "semifinal"))


        # Данные комнат (ID/пароль Free Fire) — участники и организаторы
        from views.room_view import room_buttons
        for btn in room_buttons(guild_id, channel_id):
            self.add_item(btn)
