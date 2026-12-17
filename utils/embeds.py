"""Построение Discord Embed-сообщений для турнира."""

from __future__ import annotations

from utils.tournament_names import player_display, team_display, short_nickname

import discord

from config import ORGANIZER_THUMBNAIL_URL, replace_emojis, get_emoji
# ДОБАВЛЕНО: TournamentSize в список импорта
from models.tournament import FormationMode, RegistrationState, Tournament, TournamentPhase, TournamentSize
from utils.cosmetics import format_player_name, clean_tournament_nickname

# Helper функции для визуальных улучшений
def get_rarity_color(rarity: str) -> discord.Color:
    """Получить цвет по редкости предмета."""
    colors = {
        "common": discord.Color.light_grey(),
        "rare": discord.Color.blue(),
        "epic": discord.Color.purple(),
        "legendary": discord.Color.gold(),
        "mythic": discord.Color.from_rgb(255, 100, 100)
    }
    return colors.get(rarity, discord.Color.default())


def get_phase_color(phase: TournamentPhase) -> discord.Color:
    """Получить цвет по фазе турнира."""
    colors = {
        TournamentPhase.SETUP: discord.Color.dark_purple(),
        TournamentPhase.DRAFT: discord.Color.dark_blue(),
        TournamentPhase.QUALIFIERS: discord.Color.dark_green(),
        TournamentPhase.SEMIFINALS: discord.Color.dark_orange(),
        TournamentPhase.FINAL: discord.Color.dark_red(),
        TournamentPhase.COMPLETE: discord.Color.gold()
    }
    return colors.get(phase, discord.Color.default())


def _room_status_suffix(tournament, phase: str, index: int) -> str:
    """Публичный статус комнаты матча: только «готова»/«ожидаются».

    Пароль и ID публично не отображаются — детали видны участникам
    матча и организаторам через ephemeral-карточку.
    """
    try:
        from storage.room_store import match_key, room_store

        gid = getattr(tournament, "guild_id", 0)
        cid = getattr(tournament, "channel_id", 0)
        key = match_key(str(tournament.id), phase, index)
        if room_store.has_room(gid, cid, key):
            return " · Комната готова"
    except Exception:
        pass
    return " · Ожидаются данные"


def create_progress_bar(current: int, total: int, length: int = 10) -> str:
    """Создать текстовый прогресс-бар."""
    if total == 0:
        progress = 0
    else:
        progress = int((current / total) * length)

    filled = "█" * progress
    empty = "░" * (length - progress)
    return f"{filled}{empty} {current}/{total}"


def _player_display(tournament: Tournament, player_name: str, guild_id: int | None = None) -> str:
    """Display-only nickname cap, cosmetics after truncation."""
    return player_display(tournament, player_name, guild_id)


def _circle_line(players: list[str], tournament: Tournament = None, guild_id: int = None) -> str:
    """Строка игроков круга или пустой слот."""
    if not players:
        return ""

    player_strings = []
    for player_name in players:
        if tournament:
            formatted_name = _player_display(tournament, player_name, guild_id)
        else:
            formatted_name = player_name

        player_strings.append(formatted_name)

    return " ・ ".join(player_strings)


TEAM_NUM_EMOJI_NAMES = [
    "num_1", "num_2", "num_3", "num_4", "num_5", "num_6",
    "num_7", "num_8", "num_9", "num_ten", "num_eleven", "num_twelve",
]


def team_num_emoji(index: int) -> str:
    """Эмодзи номера команды по индексу (num_1..num_twelve)."""
    if index < len(TEAM_NUM_EMOJI_NAMES):
        return get_emoji(TEAM_NUM_EMOJI_NAMES[index])
    return f"{index + 1}"


def team_roster_names(team_data: dict) -> list[str]:
    """Имена состава команды: players[] или circle1-4."""
    players = []
    for p in team_data.get("players", []):
        name = p[0] if isinstance(p, tuple) else p
        if name:
            players.append(name)
    if players:
        return players
    return [
        team_data.get(f"circle{c}") for c in range(1, 5)
        if team_data.get(f"circle{c}")
    ]


def team_roster_mentions(tournament: Tournament, team_data: dict) -> str:
    """Compatibility name: roster uses ordinary nicknames, never mentions."""
    return " ・ ".join(_player_display(tournament, name) for name in team_roster_names(team_data))


async def _add_teams_block_to_embed(embed: discord.Embed, guild: discord.Guild, tournament: Tournament) -> None:
    """Вспомогательная функция для сквозного отображения команд красивым списком."""
    if not tournament.teams:
        return

    team_emojis = {1: "1️⃣", 2: "2️⃣", 3: "3️⃣", 4: "4️⃣", 5: "5️⃣", 6: "6️⃣", 7: "7️⃣", 8: "8️⃣"}
    teams_text = []

    for i, team in enumerate(tournament.teams):
        captain = team.get("captain", "Unknown")

        # Get team name or default to captain name
        team_name = team_display(tournament, i, captain)

        # Собираем игроков из кругов драфта (всегда круги 1-4)
        players = []
        for circle in range(1, 5):
            p_name = team.get(f"circle{circle}", "")
            # Handle both string and tuple cases
            if isinstance(p_name, tuple):
                p_name = p_name[0] if p_name else ""
            if p_name and isinstance(p_name, str):
                players.append(_player_display(tournament, p_name, guild.id))

        players_str = ", ".join(players) if players else "*Ожидание игроков...*"
        emoji = team_emojis.get(i + 1, "")
        captain_display = _player_display(tournament, captain, guild.id)

        teams_text.append(
            f"{emoji} **Команда {team_name}**\n"
            f"┣ **Капитан:** {captain_display}\n"
            f"┗ **Состав:** {players_str}\n"
        )

    # Добавляем блок команд в самый низ текущего Embed
    embed.add_field(name="\u200b", value="\n".join(teams_text), inline=False)


async def build_setup_embed(tournament: Tournament, guild: discord.Guild) -> discord.Embed:
    """Compact native presentation. Same model and callbacks."""
    from services.native_classic_style import registration_text
    sections = []
    if tournament.formation_mode in (FormationMode.RANDOM, FormationMode.BALANCED_SR):
        pool = tournament.players_pool
        count = len(pool)
        for start in range(0, max(1, count), 8):
            chunk = pool[start:start+8]
            line = _circle_line(chunk, tournament, guild.id) or "—"
            title = f"Участники ・ {count}/{tournament.size.value}" if start == 0 else "Участники ・ продолжение"
            sections.append(f"**{title}**\n{line}")
    else:
        counts = tournament.get_circle_counts()
        count = sum(counts.values())
        for circle in range(1, 5):
            players = getattr(tournament, f"circle{circle}")
            limit = tournament.circle_limit(circle)
            enabled = tournament.circle_limits_enabled.get(circle, True) if circle != 1 else True
            shown_limit = str(limit) if enabled else "∞"
            line = _circle_line(players, tournament, guild.id) or "—"
            sections.append(f"**Круг {circle} ・ {counts[circle]}/{shown_limit}**\n{line}")
    return discord.Embed(title="◜ битва отрядов", description=registration_text(tournament, sections, count), color=0x454545)


async def build_draft_embed(tournament: Tournament, guild: discord.Guild) -> discord.Embed:
    """Render original PICK_ORDERS and persisted deadline."""
    from models.tournament import PICK_ORDERS
    from services.native_classic_style import draft_text
    pos = tournament.current_picker_position()
    current = "Драфт завершён"
    if pos is not None:
        captain = tournament.captains[tournament.captain_order[pos]]
        who = _player_display(tournament, captain, guild.id)
        deadline = tournament.draft_pick_deadline_unix()
        timer = f"<t:{deadline}:R>" if deadline is not None else "60 сек"
        current = f"Сейчас выбирает : {who}\nДо окончания : {timer}"
    sections = []
    for circle in range(2, 5):
        orders = PICK_ORDERS.get(tournament.captain_count, {})
        order = orders.get(str(circle), {}).get("order", list(range(tournament.captain_count)))
        status = " ・ текущий" if circle == tournament.current_circle else ""
        lines = [f"**Круг {circle}**{status}"]
        for pos in order:
            captain = _player_display(tournament, tournament.captains[pos], guild.id)
            pick = tournament.picks.get(str(pos), {}).get(str(circle))
            player = _player_display(tournament, pick, guild.id) if pick and circle <= tournament.current_circle else "—"
            lines.append(f"{captain} → {player}")
        sections.append("\n".join(lines))
    available = tournament.available.get(str(tournament.current_circle), [])
    if len(available) > 25:
        sections.append("-# Выбор ограничен текущим кругом (25 вариантов).")
    return discord.Embed(title="◜ драфт", description=draft_text(tournament, sections, current), color=0x454545)


async def build_teams_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed с итоговыми командами (deprecated - skipped)."""
    # This function is kept for backward compatibility but shouldn't be used
    # since we skip the TEAMS phase now
    embed = discord.Embed(
        title="Сформированные Команды",
        color=discord.Color.dark_green(),
    )
    await _add_teams_block_to_embed(embed, guild, tournament)
    return embed


async def build_qualifiers_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed отборочных матчей."""
    # Get organizer info
    organizer_id = tournament.organizer_id
    organizer_mention = f"<@{organizer_id}>" if organizer_id else "Не указан"

    # Build matches section
    matches_section = []
    for i, (team_a, team_b) in enumerate(tournament.qualifier_matches):
        # Get team names or default to captain names
        team_a_data = tournament.teams[team_a] if team_a < len(tournament.teams) else {}
        team_b_data = tournament.teams[team_b] if team_b < len(tournament.teams) else {}
        captain_a = team_a_data.get("captain", f"П{team_a + 1}")
        captain_b = team_b_data.get("captain", f"П{team_b + 1}")
        name_a = team_display(tournament, team_a, captain_a)
        name_b = team_display(tournament, team_b, captain_b)

        # Get room info
        # Not added to description anymore - will be added as embed fields later

        # Check if winner is set (only show confirmed winners, not pending)
        winner_info = ""
        if i < len(tournament.qualifier_winners) and tournament.qualifier_winners[i] is not None:
            # Only show if confirmed (not pending for next phase)
            # Check if this match is already completed (moved to next phase)
            is_completed = False
            if tournament.phase.value in ["semifinals", "final", "complete"]:
                # If we're past qualifiers, show confirmed winners
                is_completed = True

            if is_completed:
                winner_idx = tournament.qualifier_winners[i]
                # Use team_names to get the custom team name
                winner_name = tournament.team_names.get(winner_idx, f"Team {winner_idx + 1}")
                winner_info = f"\n  **Победитель:** {winner_name}"

        matches_section.append(
            f"**Отбор {i + 1}** ・ **{name_a}** vs **{name_b}**{winner_info}"
            f"{_room_status_suffix(tournament, 'qualifier', i)}"
        )

    description = (
        f"-# 4×4 ・ {tournament.size.value} игроков ・ {int(tournament.size.value)//4} команд\n"
        f"Организатор : {organizer_mention}\n\n"
        f" **Отборочные матчи:**\n"
        + "\n\n".join(matches_section) + "\n\n"
    )

    embed = discord.Embed(
        title="◜ битва отрядов ・ отбор",
        description=description,
        color=discord.Color.from_rgb(69, 69, 69)
    )

    # Add empty field for gap before teams section

    # Команды — компактные строки num_X <@...> в description
    # (поля-заголовки в CV2 превращаются в шапки — не используем их)
    team_lines = []
    for team_idx, team_data in enumerate(tournament.teams):
        mentions = team_roster_mentions(tournament, team_data)
        team_lines.append(
            f"**{team_idx + 1:02d}** ・ {mentions}" if mentions
            else f"**{team_idx + 1:02d}** ・ —"
        )
    embed.description = (
        (embed.description or "")
        + "\n\n **Участники команд:**\n"
        + "\n".join(team_lines)
    )

    return embed


async def build_semifinals_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed полуфиналов."""
    # Get organizer info
    organizer_id = tournament.organizer_id
    organizer_mention = f"<@{organizer_id}>" if organizer_id else "Не указан"

    # Build matches section
    matches_section = []
    for i, (team_a, team_b) in enumerate(tournament.semifinal_matches):
        # Get team names or default to captain names
        team_a_data = tournament.teams[team_a] if team_a < len(tournament.teams) else {}
        team_b_data = tournament.teams[team_b] if team_b < len(tournament.teams) else {}
        captain_a = team_a_data.get("captain", f"П{team_a + 1}")
        captain_b = team_b_data.get("captain", f"П{team_b + 1}")
        name_a = team_display(tournament, team_a, captain_a)
        name_b = team_display(tournament, team_b, captain_b)

        # Get room info
        # Not added to description anymore - will be added as embed fields later

        # Check if winner is set (only show confirmed winners, not pending)
        winner_info = ""
        if i < len(tournament.semifinal_winners) and tournament.semifinal_winners[i] is not None:
            # Only show if confirmed (moved to final or complete)
            is_completed = False
            if tournament.phase.value in ["final", "complete"]:
                is_completed = True

            if is_completed:
                winner_idx = tournament.semifinal_winners[i]
                # Use team_names to get the custom team name
                winner_name = tournament.team_names.get(winner_idx, f"Team {winner_idx + 1}")
                winner_info = f"\n  **Победитель:** {winner_name}"

        matches_section.append(
            f"**Полуфинал {i + 1}** ・ **{name_a}** vs **{name_b}**{winner_info}"
            f"{_room_status_suffix(tournament, 'semifinal', i)}"
        )

    description = (
        f"-# 4×4 ・ {tournament.size.value} игроков ・ {int(tournament.size.value)//4} команд\n"
        f"Организатор : {organizer_mention}\n\n"
        f" **Полуфинальные матчи:**\n"
        + "\n\n".join(matches_section) + "\n\n"
    )

    embed = discord.Embed(
        title="◜ битва отрядов ・ полуфинал",
        description=description,
        color=discord.Color.from_rgb(69, 69, 69)
    )

    # Add empty field for gap before teams section

    # Команды — компактные строки num_X <@...> в description
    # (поля-заголовки в CV2 превращаются в шапки — не используем их)
    team_lines = []
    for team_idx, team_data in enumerate(tournament.teams):
        mentions = team_roster_mentions(tournament, team_data)
        team_lines.append(
            f"**{team_idx + 1:02d}** ・ {mentions}" if mentions
            else f"**{team_idx + 1:02d}** ・ —"
        )
    embed.description = (
        (embed.description or "")
        + "\n\n **Участники команд:**\n"
        + "\n".join(team_lines)
    )

    return embed


async def build_final_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed финала."""
    # Get organizer info
    organizer_id = tournament.organizer_id
    organizer_mention = f"<@{organizer_id}>" if organizer_id else "Не указан"

    team_a = tournament.final_teams[0]
    team_b = tournament.final_teams[1]

    # Get team names or default to captain names
    team_a_data = tournament.teams[team_a] if team_a < len(tournament.teams) else {}
    team_b_data = tournament.teams[team_b] if team_b < len(tournament.teams) else {}
    captain_a = team_a_data.get("captain", f"П{team_a + 1}")
    captain_b = team_b_data.get("captain", f"П{team_b + 1}")
    name_a = team_display(tournament, team_a, captain_a)
    name_b = team_display(tournament, team_b, captain_b)

    # Get room info (not displayed in embed, only sent via DM)
    room_data = tournament.final_room
    room_info = ""

    # Check if winner is set (only show confirmed winner when tournament is complete)
    winner_info = ""
    if tournament.winner_team_index is not None and tournament.phase.value == "complete":
        winner_idx = tournament.winner_team_index
        # Use team_names to get the custom team name
        winner_name = tournament.team_names.get(winner_idx, f"Team {winner_idx + 1}")
        winner_info = f"\n  **Победитель:** {winner_name}"

    description = (
        f"-# 4×4 ・ {tournament.size.value} игроков ・ {int(tournament.size.value)//4} команд\n"
        f"Организатор : {organizer_mention}\n\n"
        
        f"**Финал** ・ **{name_a}** vs **{name_b}**{winner_info}"
        f"{_room_status_suffix(tournament, 'final', 0)}\n\n"
        f" **Участники команд:**\n"
    )

    embed = discord.Embed(
        title="◜ битва отрядов ・ финал",
        description=description,
        color=discord.Color.from_rgb(69, 69, 69)
    )

    # Add empty field for gap before teams section

    # Команды — компактные строки num_X <@...> в description
    # (поля-заголовки в CV2 превращаются в шапки — не используем их)
    final_team_lines = []
    for team_idx in [team_a, team_b]:
        team_data = tournament.teams[team_idx] if team_idx < len(tournament.teams) else {}
        mentions = team_roster_mentions(tournament, team_data)
        final_team_lines.append(
            f"**{team_idx + 1:02d}** ・ {mentions}" if mentions
            else f"**{team_idx + 1:02d}** ・ —"
        )
    embed.description = (
        (embed.description or "")
        + "\n".join(final_team_lines)
    )

    return embed


async def build_winner_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed победителя турнира."""
    # Get organizer info
    organizer_id = tournament.organizer_id
    organizer_mention = f"<@{organizer_id}>" if organizer_id else "Не указан"

    idx = tournament.winner_team_index
    if idx is None:
        return discord.Embed(
            title="◜ битва отрядов ・ итоги",
            description="Победитель не определен",
            color=discord.Color.from_rgb(69, 69, 69)
        )

    # Get winning team captain name and full roster
    winning_team = tournament.teams[idx] if idx < len(tournament.teams) else {}
    captain_name = winning_team.get("captain", "Unknown")
    winner_team_name = tournament.team_names.get(idx) or short_nickname(captain_name)  # без мусорного ника капитана

    # Build full roster string
    players = []
    for circle in range(1, 5):
        p_name = winning_team.get(f"circle{circle}", "")
        if p_name:
            # Format name with cosmetics
            user_id = tournament.player_user_ids.get(p_name)
            if user_id:
                formatted_name = _player_display(tournament, p_name, guild.id)
            else:
                formatted_name = short_nickname(p_name)
            players.append(formatted_name)
    roster_str = ", ".join(players) if players else "Нет игроков"

    # Get captain name (no mention)
    captain_name = winning_team.get("captain", f"П{idx + 1}")

    # Build team list
    team_list = ""
    for team_idx, team_data in enumerate(tournament.teams):
        captain = team_data.get("captain", f"П{team_idx + 1}")
        team_name = tournament.team_names.get(team_idx) or short_nickname(captain)
        players = []
        for circle in range(1, 5):
            player = team_data.get(f"circle{circle}", "")
            if player:
                user_id = tournament.player_user_ids.get(player, 0)
                if user_id:
                    formatted_name = _player_display(tournament, player, guild.id)
                else:
                    formatted_name = short_nickname(player)
                players.append(formatted_name)
        if players:
            team_list += f" **{team_name}:** {', '.join(players)}\n"

    description = (
        f" **Организатор:** {organizer_mention}\n\n"
        f" **Победитель:**\n"
        f" **{winner_team_name}** — {replace_emojis('winner')}  {roster_str}\n\n\n"
        f" **Список команд:**\n"
        f"{team_list}\n"
        f"Поздравляем победителей! Спасибо всем за участие"
    )

    embed = discord.Embed(
        title="◜ битва отрядов ・ итоги",
        description=description,
        color=discord.Color.from_rgb(69, 69, 69)
    )



    return embed


async def build_embed_for_phase(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Выбрать нужный embed по текущей фазе."""
    phase = tournament.phase
    if phase in (TournamentPhase.SETUP, TournamentPhase.RULES_VOTING):
        return await build_setup_embed(tournament, guild)
    if phase == TournamentPhase.DRAFT:
        embed = await build_draft_embed(tournament, guild)
    # Skip TEAMS phase - go directly to bracket phases
    elif phase == TournamentPhase.QUALIFIERS:
        embed = await build_qualifiers_embed(tournament, guild)
    elif phase == TournamentPhase.SEMIFINALS:
        embed = await build_semifinals_embed(tournament, guild)
    elif phase == TournamentPhase.FINAL:
        embed = await build_final_embed(tournament, guild)
    elif phase == TournamentPhase.COMPLETE:
        embed = await build_winner_embed(tournament, guild)
    else:
        embed = discord.Embed(title="Ошибка", color=discord.Color.red())
    return embed
