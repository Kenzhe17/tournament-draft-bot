
"""View for managing K/D input for match teams."""

from __future__ import annotations

import asyncio
import logging

from config import replace_emojis, get_emoji

from typing import TYPE_CHECKING

import discord

if TYPE_CHECKING:
    from models.tournament import Tournament

logger = logging.getLogger(__name__)


class KDInputView(discord.ui.View):
    """View for inputting K/D statistics for both teams in a match."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_info: dict):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_info = match_info

        # Add buttons for each team
        team1_name = match_info.get('team1_name', 'Team 1')
        team2_name = match_info.get('team2_name', 'Team 2')
        
        self.add_item(TeamKDButton(guild_id, channel_id, tournament, match_info, 0, team1_name))
        self.add_item(TeamKDButton(guild_id, channel_id, tournament, match_info, 1, team2_name))
        self.add_item(ProcessMatchButton(guild_id, channel_id, tournament, match_info))


class TeamKDButton(discord.ui.Button):
    """Button to open K/D input modal for a team."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_info: dict, team_number: int, team_name: str):
        super().__init__(
            label=f"{team_name} K/D",
            style=discord.ButtonStyle.primary,
            custom_id=f"team_kd:{guild_id}:{channel_id}:{team_number}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_info = match_info
        self.team_number = team_number  # 0 or 1
        self.team_name = team_name

    async def callback(self, interaction: discord.Interaction) -> None:
        # Get players for this team
        if self.team_number == 0:
            players = self.match_info.get('team1_players', [])
        else:
            players = self.match_info.get('team2_players', [])

        from views.kd_input_modal import TeamKDInputModal
        modal = TeamKDInputModal(self.guild_id, self.channel_id, self.team_number, self.team_name, players)
        
        # Store the view reference in the modal so it can update buttons
        view = self.view
        # В Components V2 self.view — _ComposedLayoutView-обёртка;
        # исходный View берём через source_view.
        source = getattr(view, "source_view", None)
        if source is not None:
            view = source
        if isinstance(view, KDInputView):
            modal.parent_view = view
            modal.interaction = interaction  # Store interaction for editing
        
        await interaction.response.send_modal(modal)


class ProcessMatchButton(discord.ui.Button):
    """Button to process the match result after K/D is entered."""

    def __init__(self, guild_id: int, channel_id: int, tournament: Tournament, match_info: dict):
        super().__init__(
            label="Обработать результат",
            style=discord.ButtonStyle.success,
            custom_id=f"process_match:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament = tournament
        self.match_info = match_info

    async def callback(self, interaction: discord.Interaction) -> None:
        # Get fresh tournament data with K/D
        from storage.json_store import store
        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            await interaction.response.send_message(
                replace_emojis("Турнир не найден."),
                ephemeral=True
            )
            return

        # Get match stats from temp_match_stats
        match_id = f"{self.tournament.id}_{self.match_info.get('match_type', 'unknown')}_{self.match_info.get('match_index', 0)}"
        temp_stats = tournament.temp_match_stats.get(match_id, {})

        if not temp_stats:
            await interaction.response.send_message(
                replace_emojis("Нет данных статистики для обработки. Сначала заполните статистику для обеих команд."),
                ephemeral=True
            )
            return

        # Check if we have stats for all players
        team1_players = self.match_info.get('team1_players', [])
        team2_players = self.match_info.get('team2_players', [])
        all_players = [p[0] for p in team1_players + team2_players]

        missing_players = [p for p in all_players if p not in temp_stats]
        if missing_players:
            await interaction.response.send_message(
                replace_emojis(f"Отсутствует статистика для: {', '.join(missing_players)}"),
                ephemeral=True
            )
            return

        await interaction.response.defer()

        # Update match_info with stats data from tournament
        self.match_info['temp_kd_data'] = temp_stats

        # Process the match result with new rating system
        try:
            processed = await process_match_result(
                self.guild_id, tournament, self.match_info, interaction)
        except Exception:
            logger.exception(
                "process_match_result failed for match %s",
                match_id)
            await interaction.followup.send(
                replace_emojis(
                    "Ошибка при обработке результата — данные не "
                    "сохранены, можно повторить."),
                ephemeral=True
            )
            return

        if not processed:
            await interaction.followup.send(
                replace_emojis("Результат этого матча уже был обработан."),
                ephemeral=True
            )
            return

        # Update the tournament message
        from bot import TournamentBot
        bot: TournamentBot = interaction.client  # type: ignore[assignment]
        await bot.update_tournament_message(interaction.guild, tournament)

        await interaction.followup.send(
            replace_emojis("Результат матча обработан!"),
            ephemeral=True
        )


async def process_match_result(guild_id: int, tournament: Tournament, match_info: dict, interaction: discord.Interaction = None) -> bool:
    """Process match result — сериализованная обёртка.

    Все проверки идемпотентности и начисления выполняются под
    per-match asyncio.Lock: параллельные callback'и (двойной клик,
    кнопки в разных сообщениях) не могут одновременно пройти
    проверку processed_elo_matches и начислить дважды.
    """
    match_type = match_info.get('match_type')
    match_index = match_info.get('match_index')
    match_id = f"{tournament.id}_{match_type}_{match_index}"

    # Lock живёт на объекте турнира (store.get возвращает тот же
    # экземпляр) — ограничен числом матчей активного турнира.
    locks = getattr(tournament, "_process_locks", None)
    if locks is None:
        locks = {}
        tournament._process_locks = locks
    lock = locks.setdefault(match_id, asyncio.Lock())

    async with lock:
        return await _process_match_result_locked(
            guild_id, tournament, match_info, interaction, match_id)


async def _process_match_result_locked(
    guild_id: int,
    tournament: Tournament,
    match_info: dict,
    interaction: discord.Interaction,
    match_id: str,
) -> bool:
    """Process match result — классическая система ELO (commit 831874f).

    Начисляет ELO один раз на матч (processed_elo_matches), XP и монеты.
    Возвращает True, если статистика/ELO реально применены в этом вызове;
    False — матч уже обработан (идемпотентный пропуск).
    """
    from storage.player_stats_store import player_stats_store
    from storage.json_store import store
    from models.player_stats import PlayerStats
    from utils.rating_calculator import (
        calculate_team_position,
        calculate_balanced_elo_change,
        update_player_stats_from_match,
        get_server_average_elo,
        get_leaderboard_rank,
    )

    match_type = match_info.get('match_type')
    match_index = match_info.get('match_index')
    winning_team_index = match_info.get('winning_team_index')
    team1_index = match_info.get('team1_index')
    team2_index = match_info.get('team2_index')

    finalize_mid = match_info.get("finalize_match_id")

    # DB-authoritative маркер финализации: set_many пишет
    # match_finalizations('stats_done') в той же транзакции, что и
    # статистика. Если процесс упал между коммитом и store.set,
    # после рестарта processed_elo_matches пуст — без этой проверки
    # ELO/статистика начислились бы повторно. 'done' — финализация
    # полностью завершена. Ошибки БД пробрасываются: «нет записи»
    # и «БД недоступна» нельзя смешивать.
    if finalize_mid:
        from storage import finalize_store
        fstatus = await finalize_store.get_status(guild_id, finalize_mid)
        if fstatus in ("stats_done", "done"):
            logger.warning(
                "Finalize %s уже применён (status=%s) — ELO пропущен",
                finalize_mid, fstatus,
            )
            return False

    # Idempotency: один подтверждённый матч начисляет ELO только один раз
    if match_id in tournament.processed_elo_matches:
        logger.warning("ELO already processed for match %s — skipping", match_id)
        return False
    tournament.processed_elo_matches.add(match_id)
    try:

        # Get K/D data
        temp_kd_data = match_info.get('temp_kd_data', {})

        # ---- Сбор данных ВСЕХ игроков матча до любых записей ----
        # team_key -> won; stats_by_name для всех участников матча
        stats_by_name: dict[str, PlayerStats] = {}
        user_id_by_name: dict[str, int] = {}
        match_players: list[dict] = []
        level_up_notifications: list[tuple] = []

        for team_index, team_key in ((team1_index, "a"), (team2_index, "b")):
            won = team_index == winning_team_index
            team_data = tournament.teams[team_index] if team_index < len(tournament.teams) else {}

            if tournament.formation_mode == "random-auto":
                member_names = [n for n in team_data.get("players", []) if n]
            else:
                member_names = [
                    team_data.get(f"circle{c}") for c in range(1, 5)
                ]
                member_names = [n for n in member_names if n]

            for name in member_names:
                user_id = tournament.player_user_ids.get(name, 0)
                user_id_by_name[name] = user_id
                stats = await player_stats_store.get(guild_id, user_id)
                if stats is None:
                    stats = PlayerStats(
                        guild_id=guild_id, user_id=user_id, name=name, elo=1000
                    )
                stats_by_name[name] = stats

                kd = temp_kd_data.get(name)
                if kd is None:
                    continue  # Нет введённой статистики — ELO не начисляем

                match_players.append({
                    "name": name,
                    "team": team_key,
                    "won": won,
                    "kills": kd.get('kills', 0),
                    "deaths": kd.get('deaths', 0),
                })

        # ---- Классическая система ELO (как в коммите 831874f) ----
        # Средний ELO сервера для catch-up бонуса — строго ДО начислений
        avg_server_elo = await get_server_average_elo(guild_id)

        # Средний ELO лобби (параметр формулы, на результат не влияет)
        lobby_elos = [s.elo for s in stats_by_name.values()]
        lobby_avg_elo = sum(lobby_elos) / len(lobby_elos) if lobby_elos else 0.0

        elo_change_by_name: dict[str, int] = {}

        for team_key, team_index in (("a", team1_index), ("b", team2_index)):
            team_won = team_index == winning_team_index
            team_players = [p for p in match_players if p["team"] == team_key]

            # Позиции внутри команды по K/D и текущему ELO
            players_for_position = [
                (p["name"], p["kills"], p["deaths"], stats_by_name[p["name"]].elo)
                for p in team_players
            ]
            positions = calculate_team_position(players_for_position)
            position_map = {name: pos for name, pos in positions}

            for p in team_players:
                name = p["name"]
                stats = stats_by_name[name]
                user_id = user_id_by_name.get(name, 0)

                # Ранг ELO-лидерборда — строго ДО начисления за этот матч
                leaderboard_rank = await get_leaderboard_rank(guild_id, user_id)

                elo_change_by_name[name] = calculate_balanced_elo_change(
                    position=position_map.get(name, 1),
                    team_won=team_won,
                    kills=p["kills"],
                    deaths=p["deaths"],
                    current_elo=stats.elo,
                    avg_kills=stats.avg_kills if stats.games > 0 else 0.0,
                    avg_deaths=stats.avg_deaths if stats.games > 0 else 0.0,
                    avg_server_elo=avg_server_elo,
                    lobby_avg_elo=lobby_avg_elo,
                    leaderboard_rank=leaderboard_rank,
                )

                logger.info(
                    "ELO calc %s: won=%s pos=%s rank=%s elo=%s "
                    "kd=%d/%d avg=%.2f/%.2f -> %+d",
                    name, team_won, position_map.get(name, 1), leaderboard_rank,
                    stats.elo, p["kills"], p["deaths"],
                    stats.avg_kills, stats.avg_deaths,
                    elo_change_by_name[name],
                )

        # ---- Применение: статистика → баланс ----
        pending_stats: list = []
        for p in match_players:
            name = p["name"]
            user_id = user_id_by_name.get(name, 0)
            stats = stats_by_name[name]
            won = p["won"]
            elo_change = elo_change_by_name[name]

            # Update stats
            updated_stats = update_player_stats_from_match(
                stats=stats,
                kills=p["kills"],
                deaths=p["deaths"],
                elo_change=elo_change,
                team_won=won,
            )

            # Pet ELO bonus removed — pet ability no longer affects ELO
            updated_stats.last_pet_elo_bonus = 0

            # Increment games count for this match
            updated_stats.games += 1

            # Add XP rewards
            xp_reward = 30  # Base XP for participation
            if won:
                xp_reward += 30  # Bonus XP for winning
            new_level, old_level = updated_stats.add_xp(xp_reward)
            if new_level > old_level:
                level_up_notifications.append((name, user_id, updated_stats, old_level, new_level))

            # Add coin rewards (50-100 per match). Идемпотентно по
            # match_id: повторная финализация после частичного сбоя
            # не начислит монеты дважды; total_earnings учитывает
            # фактически выданную (или ранее выданную) сумму.
            import random
            coin_reward = random.randint(50, 100)
            if won:
                coin_reward += 50  # Bonus coins for winning

            from storage.user_balance_store import user_balance_store
            try:
                credited_coins = await user_balance_store.add_balance_once(
                    guild_id, user_id, coin_reward,
                    match_info.get("finalize_match_id") or match_id,
                )
            except Exception as exc:
                # Монеты — экономика: их сбой не должен ломать
                # завершение матча (на minimal-схеме таблицы
                # user_balance может не быть).
                logger.warning(
                    "Coin grant failed for %s (match %s): %s",
                    name, match_id, exc)
                credited_coins = 0
            updated_stats.total_earnings += credited_coins

            logger.info(
                f"Saving stats for {name}: elo={updated_stats.elo}, elo_change={elo_change}, "
                f"games={updated_stats.games}, coins={coin_reward}"
            )

            pending_stats.append(updated_stats)

        # Статистика всех игроков — одной транзакцией: сбой не оставляет
        # половину команды с начисленным ELO. Монеты уже выданы
        # идемпотентно через match_coin_grants (add_balance_once) —
        # повторный прогон вернёт те же суммы без двойного начисления.
        # Сбой записи — фатален: матч НЕ подтверждается (флаг
        # processed_elo_matches откатывается во внешнем except,
        # match_finalizations не получает stats_done → повтор возможен).
        if pending_stats:
            try:
                await player_stats_store.set_many(
                    pending_stats,
                    finalize_match_id=match_info.get("finalize_match_id"),
                    guild_id_for_finalize=guild_id,
                )
            except Exception:
                logger.error(
                    "Player stats persistence failed for match %s",
                    match_id, exc_info=True)
                raise

        # Уведомления о повышении уровня — в канал турнира
        if level_up_notifications and interaction is not None:
            try:
                from utils.embeds import build_level_up_embed
                from utils.design import compose as _compose

                guild = interaction.guild
                channel = guild.get_channel(tournament.channel_id) if guild else None
                if channel is None and guild is not None:
                    try:
                        channel = await guild.fetch_channel(tournament.channel_id)
                    except Exception:
                        channel = None
                if channel is not None:
                    for _name, uid, st, old_lv, new_lv in level_up_notifications:
                        embed, badge_file = build_level_up_embed(st, old_lv, new_lv)
                        mention = f"<@{uid}> " if uid else ""
                        await channel.send(
                            content=f"{mention}**{_name}**",
                            view=_compose(embed),
                            file=badge_file,
                        )
            except Exception as exc:
                logger.warning("Level-up notification failed: %s", exc)

        # Clear temporary data
        if hasattr(tournament, 'temp_kd_data'):
            del tournament.temp_kd_data
        if hasattr(tournament, 'pending_match_result'):
            del tournament.pending_match_result

        # Copy stats to temp_match_stats for winner embed display
        if match_id not in tournament.temp_match_stats:
            tournament.temp_match_stats[match_id] = {}
        # Remove circle from stats for cleaner storage
        for player, kd in temp_kd_data.items():
            tournament.temp_match_stats[match_id][player] = {
                "kills": kd.get("kills", 0),
                "deaths": kd.get("deaths", 0),
            }
        store.set(tournament)
        return True
    except Exception:
        # Откатываем in-memory флаг: статистика не применилась,
        # повторная попытка должна быть возможна (DB-маркер
        # match_finalizations — авторитетен при перезапуске).
        tournament.processed_elo_matches.discard(match_id)
        raise
