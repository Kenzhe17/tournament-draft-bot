"""Построение Discord Embed-сообщений для турнира."""

from __future__ import annotations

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



def _player_display(
    tournament: Tournament, player_name: str, guild_id: int | None = None
) -> str:
    """Отображаемое имя игрока в карточке турнира.

    Реальные пользователи (user_id > 0) показываются обычным
    именем с экипированной косметикой через ``format_player_name``:
    ``**[TAG]** Ник ICON``. Базовое имя — актуальный
    member.display_name, иначе сохранённое имя турнира.
    Упоминания ``<@id>`` в списках не используются; идентификация
    остаётся по user_id. Тестовые игроки (uid <= 0) и записи без
    ID показываются сохранённым текстовым именем.
    """
    user_id = tournament.player_user_ids.get(player_name)
    try:
        uid = int(user_id) if user_id is not None else 0
    except (TypeError, ValueError):
        uid = 0
    gid = guild_id or tournament.guild_id
    if uid > 0:
        from utils.cosmetics import display_name_for
        base = display_name_for(gid, uid, player_name)
        if gid:
            formatted = format_player_name(gid, uid, base)
            badge = role_badge_for(gid, uid)
            return f"{badge} {formatted}" if badge else formatted
        return base
    if gid and user_id:
        return format_player_name(gid, user_id, player_name)
    return player_name


def role_badge_for(guild_id: int, user_id: int) -> str:
    """Значок роли из services/role_catalog (emoji badge_<key>).

    Пустая строка — если у игрока нет каталоговой роли или эмодзи
    не настроен. Fallback — обычный ник без значка.
    """
    try:
        uid = int(user_id or 0)
        if not guild_id or uid <= 0:
            return ""
        from models.tournament import get_bot_instance
        bot = get_bot_instance()
        guild = bot.get_guild(int(guild_id)) if bot else None
        member = guild.get_member(uid) if guild else None
        if member is None:
            return ""
        from config import get_badge_emoji
        from services import role_catalog
        inv = {rid: key for key, rid in role_catalog.role_map(guild.id).items()}
        for role in member.roles:
            key = inv.get(role.id)
            if key:
                emoji = get_badge_emoji(f"badge_{key}")
                if emoji:
                    return emoji
        return ""
    except Exception:
        return ""


def _circle_line(players: list[str], elo_dict: dict[str, int] | None = None, tournament: Tournament = None, guild_id: int | None = None) -> str:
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

    return " ".join(player_strings)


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
    """Состав команды: имя + экипированная косметика.

    Формат как в остальных карточках турнира:
    ``**[TAG]** Ник ICON``. Идентификация — по user_id,
    отображение — по нику (без ``<@id>``).
    """
    from utils.cosmetics import display_name_for, format_player_name

    parts = []
    for name in team_roster_names(team_data):
        uid = tournament.player_user_ids.get(name)
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            uid = 0
        if uid > 0:
            base = display_name_for(tournament.guild_id, uid, name)
            badge = role_badge_for(tournament.guild_id, uid)
            formatted = format_player_name(tournament.guild_id, uid, base)
            parts.append(f"{badge} {formatted}" if badge else formatted)
        else:
            parts.append(name)
    return " ".join(parts)
async def _add_teams_block_to_embed(embed: discord.Embed, guild: discord.Guild, tournament: Tournament) -> None:
    """Вспомогательная функция для сквозного отображения команд красивым списком."""
    if not tournament.teams:
        return

    team_emojis = {1: "1️⃣", 2: "2️⃣", 3: "3️⃣", 4: "4️⃣", 5: "5️⃣", 6: "6️⃣", 7: "7️⃣", 8: "8️⃣"}
    teams_text = []

    for i, team in enumerate(tournament.teams):
        captain = team.get("captain", "Unknown")

        # Get team name or default to captain name
        team_name = tournament.team_names.get(i, captain)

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


async def build_setup_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed настройки турнира."""
    status_emoji = "" if tournament.registration == RegistrationState.OPEN else ""
    # Отображаем фактический режим из состояния турнира —
    # без fallback на RANDOM для draft/balanced-sr.
    formation_text = tournament.formation_mode.value.upper()
    if tournament.registration == RegistrationState.ISOLATED:
        status_text = "Изолирован"
    else:
        status_text = "Открыто" if tournament.registration == RegistrationState.OPEN else "Закрыто"

    # Get organizer info
    organizer_id = tournament.organizer_id
    organizer_mention = f"<@{organizer_id}>" if organizer_id else "Не указан"

    # Build description based on formation mode
    if tournament.formation_mode == FormationMode.RANDOM:
        # RANDOM mode: show players pool
        current = len(tournament.players_pool)
        limit = int(tournament.size.value)

        # Build player list
        player_strings = [
            _player_display(tournament, player_name, guild.id)
            for player_name in tournament.players_pool
        ]

        players_text = ", ".join(player_strings) if player_strings else "*"

        description = (
            f" **Организатор:** {organizer_mention}\n\n"
            f" **Информация о турнире:**\n"
            f" Размер: {tournament.size.value}\n"
            f" Режим формирования: {formation_text}\n"
            f" Статус регистрации: {status_text}\n"
            f" **Пул игроков:**\n"
            f" {players_text}\n\n"
            f" Участники с тегом {get_emoji('guild_tag')}r!z3 могут входить в закрытые турниры при наличии свободных мест."
        )
    else:
        # ELO/SKILL modes: show circles
        circle_counts = tournament.get_circle_counts()

        # Build circle sections
        circle_sections = []
        for circle in range(1, 5):
            circle_list = getattr(tournament, f"circle{circle}")
            circle_name = f"Круг {circle}"
            limit = tournament.circle_limit(circle)
            limit_enabled = tournament.circle_limits_enabled.get(circle, True) if circle != 1 else True
            count = circle_counts[circle]

            if circle == 1:
                limit_info = f" ({count}/{limit})"
            elif limit_enabled:
                limit_info = f" ({count}/{limit})"
            else:
                limit_info = f" ({count}/∞)"

            value = _circle_line(circle_list, tournament=tournament, guild_id=guild.id) or "*"
            circle_sections.append(f" **{circle_name}{limit_info}:**\n {value}")

        description = (
            f" **Организатор:** {organizer_mention}\n\n"
            f" **Информация о турнире:**\n"
            f" Размер: {tournament.size.value}\n"
            f" Режим формирования: {formation_text}\n"
            f" Статус регистрации: {status_text}\n"
            + "\n\n".join(circle_sections) + "\n\n"
            f" Участники с тегом {get_emoji('guild_tag')}r!z3 могут входить в закрытые турниры при наличии свободных мест."
        )

    embed = discord.Embed(
        title=f" {replace_emojis('winner')} {tournament.size.value} | {status_text} | {formation_text}",
        description=description,
        color=discord.Color.from_rgb(69, 69, 69)
    )

    return embed


async def build_draft_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed во время драфта."""
    # Get current picker
    current_picker_pos = tournament.current_picker_position()
    current_line = ""

    if current_picker_pos is not None:
        current_captain_name = tournament.captains[tournament.captain_order[current_picker_pos]]
        # Динамический дедлайн: Discord сам отсчитывает <t:...:R>
        # на клиенте — сообщение не редактируется каждую секунду.
        # Дедлайн вычисляется из сохранённого draft_pick_start_time
        # и не зависит от момента рендера embed.
        deadline = tournament.draft_pick_deadline_unix()
        if deadline is not None:
            timer_line = f"До окончания выбора: <t:{deadline}:R>"
        else:
            timer_line = "У вас есть 60 сек на выбор!"
        who = _player_display(tournament, current_captain_name, guild.id)
        current_line = f"**Сейчас выбирает:** {who}\n{timer_line}"
    else:
        current_line = "Драфт завершён"

    # Build picks table
    picks_sections = []
    for circle in range(2, 5):
        lines = []
        # Get pick order for this circle
        from models.tournament import PICK_ORDERS
        circle_orders = PICK_ORDERS.get(tournament.captain_count, {})
        order_data = circle_orders.get(str(circle), {})
        pick_order = order_data.get("order", list(range(tournament.captain_count)))

        for pos in pick_order:
            captain_name = tournament.captains[pos]
            pick = tournament.picks.get(str(pos), {}).get(str(circle))
            captain_display = _player_display(
                tournament, captain_name, guild.id)

            if circle > tournament.current_circle or not pick:
                lines.append(f"{captain_display} `[Ожидание]`")
            else:
                pick_display = _player_display(
                    tournament, pick, guild.id)
                lines.append(f"{captain_display} {pick_display}")

        status = ""
        if circle == tournament.current_circle:
            status = f"`[Текущий]`"

        picks_sections.append(f" **Круг {circle}:{status}**\n" + "\n".join(lines))

    # Warning if more than 25 players available
    warning = ""
    key = str(tournament.current_circle)
    available = tournament.available.get(key, [])
    if len(available) > 25:
        warning = f"\n\n**Внимание:** В пуле более 25 игроков! Выбор ограничен текущим кругом."

    description = (
        f"{replace_emojis(current_line)}\n\n"
        f" **Выборы по кругам:**\n"
        + "\n\n".join(picks_sections)
        + warning
    )

    embed = discord.Embed(
        title=f"Порядок капитанов | Фаза Драфта",
        description=description,
        color=discord.Color.from_rgb(69, 69, 69)
    )

    return embed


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
        name_a = tournament.team_names.get(team_a, captain_a)
        name_b = tournament.team_names.get(team_b, captain_b)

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
            f" **Отбор #{i + 1}:**  **{name_a}:** vs  **{name_b}:** {winner_info}"
            f"{_room_status_suffix(tournament, 'qualifier', i)}"
        )

    # Build footer
    footer = ""

    description = (
        f" **Организатор:** {organizer_mention}\n\n"
        f" **Отборочные матчи:**\n"
        + "\n\n".join(matches_section) + "\n\n\n"
    )

    embed = discord.Embed(
        title=f" {replace_emojis('winner')} ТУРНИРНАЯ СЕТКА — ОТБОР",
        description=description,
        color=discord.Color.from_rgb(69, 69, 69)
    )

    if footer:
        embed.set_footer(text=footer)

    # Add empty field for gap before teams section
    embed.add_field(name="\u200b", value="\u200b", inline=False)

    # Команды — компактные строки num_X <@...> в description
    # (поля-заголовки в CV2 превращаются в шапки — не используем их)
    team_lines = []
    for team_idx, team_data in enumerate(tournament.teams):
        mentions = team_roster_mentions(tournament, team_data)
        team_lines.append(
            f"{team_num_emoji(team_idx)} {mentions}" if mentions
            else f"{team_num_emoji(team_idx)} *"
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
        name_a = tournament.team_names.get(team_a, captain_a)
        name_b = tournament.team_names.get(team_b, captain_b)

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
            f" **Игра #{i + 1}:** {name_a} vs {name_b}{winner_info}"
            f"{_room_status_suffix(tournament, 'semifinal', i)}"
        )

    # Build footer
    footer = ""

    description = (
        f" **Организатор:** {organizer_mention}\n\n"
        f" **Полуфинальные матчи:**\n"
        + "\n\n".join(matches_section) + "\n\n\n"
    )

    embed = discord.Embed(
        title=f" {replace_emojis('winner')} ТУРНИРНАЯ СЕТКА — ПОЛУФИНАЛ",
        description=description,
        color=discord.Color.from_rgb(69, 69, 69)
    )

    if footer:
        embed.set_footer(text=footer)

    # Add empty field for gap before teams section
    embed.add_field(name="\u200b", value="\u200b", inline=False)

    # Команды — компактные строки num_X <@...> в description
    # (поля-заголовки в CV2 превращаются в шапки — не используем их)
    team_lines = []
    for team_idx, team_data in enumerate(tournament.teams):
        mentions = team_roster_mentions(tournament, team_data)
        team_lines.append(
            f"{team_num_emoji(team_idx)} {mentions}" if mentions
            else f"{team_num_emoji(team_idx)} *"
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
    name_a = tournament.team_names.get(team_a, captain_a)
    name_b = tournament.team_names.get(team_b, captain_b)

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

    # Build footer
    footer = ""

    description = (
        f" **Организатор:** {organizer_mention}\n\n"
        f" **Главная битва:**\n"
        f" **Финал:** {name_a} vs {name_b}{winner_info}"
        f"{_room_status_suffix(tournament, 'final', 0)}\n\n\n\n"
        f" **Участники команд:**\n"
    )

    embed = discord.Embed(
        title=f" {replace_emojis('winner')} ТУРНИРНАЯ СЕТКА — ФИНАЛ",
        description=description,
        color=discord.Color.from_rgb(69, 69, 69)
    )

    if footer:
        embed.set_footer(text=footer)

    # Add empty field for gap before teams section
    embed.add_field(name="\u200b", value="\u200b", inline=False)

    # Команды — компактные строки num_X <@...> в description
    # (поля-заголовки в CV2 превращаются в шапки — не используем их)
    final_team_lines = []
    for team_idx in [team_a, team_b]:
        team_data = tournament.teams[team_idx] if team_idx < len(tournament.teams) else {}
        mentions = team_roster_mentions(tournament, team_data)
        final_team_lines.append(
            f"{team_num_emoji(team_idx)} {mentions}" if mentions
            else f"{team_num_emoji(team_idx)} *"
        )
    embed.description = (
        (embed.description or "")
        + "\n".join(final_team_lines)
    )

    final_matches = [(team_a, team_b)]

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
            title=f" {replace_emojis('winner')} ПОБЕДИТЕЛЬ ТУРНИРА",
            description="Победитель не определен",
            color=discord.Color.from_rgb(69, 69, 69)
        )

    # Get winning team captain name and full roster
    winning_team = tournament.teams[idx] if idx < len(tournament.teams) else {}
    captain_name = winning_team.get("captain", "Unknown")
    winner_team_name = tournament.team_names.get(idx) or clean_tournament_nickname(captain_name)  # без мусорного ника капитана

    # Build full roster string
    players = []
    for circle in range(1, 5):
        p_name = winning_team.get(f"circle{circle}", "")
        if p_name:
            # Format name with cosmetics
            user_id = tournament.player_user_ids.get(p_name)
            if user_id:
                formatted_name = format_player_name(guild.id, user_id, p_name)
            else:
                formatted_name = p_name
            players.append(formatted_name)
    roster_str = ", ".join(players) if players else "Нет игроков"

    # Get captain name (no mention)
    captain_name = winning_team.get("captain", f"П{idx + 1}")

    description = (
        f" **Организатор:** {organizer_mention}\n\n"
        f" **Победитель:**\n"
        f" **{winner_team_name}** — {replace_emojis('winner')}  {roster_str}\n\n\n"
        f" **Список команд:**\n"
        f"{team_list}\n"
        f" **Статистика турнира:**\n"
        f" **Best K/D:** {best_kd_player if best_kd_player else 'Нет данных'} ({best_kd_display})\n"
        f" **Best AVG:** {best_avg_player if best_avg_player else 'Нет данных'} ({best_avg_display})\n"
        f" **Max Kills:** {best_kills_player if best_kills_player else 'Нет данных'} ({best_kills_display})\n"
        f" **Лудик:** {max_payout_player if max_payout_player else 'Нет данных'} ({max_payout_display} {get_emoji('money') if max_payout > 0 else ''})\n\n"
        f"Поздравляем победителей! Спасибо всем за участие"
    )

    embed = discord.Embed(
        title=f" {replace_emojis('winner')} ПОБЕДИТЕЛЬ ТУРНИРА",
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


