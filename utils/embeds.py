"""Построение Discord Embed-сообщений для турнира."""

from __future__ import annotations

import discord

from config import ORGANIZER_THUMBNAIL_URL, replace_emojis, get_emoji
# ДОБАВЛЕНО: TournamentSize в список импорта
from models.tournament import FormationMode, RegistrationState, Tournament, TournamentPhase, TournamentSize
from storage.bet_store import bet_store
from storage.player_stats_store import player_stats_store
from utils.cosmetics import format_player_name, clean_tournament_nickname
from utils.design import colors as design_colors, rz_em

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
    """Получить цвет по фазе турнира (Social 5.0 competitive tokens)."""
    colors = {
        TournamentPhase.SETUP: discord.Color(design_colors.MIST),
        TournamentPhase.DRAFT: discord.Color(design_colors.SIGNATURE),
        TournamentPhase.QUALIFIERS: discord.Color(design_colors.MIST),
        TournamentPhase.SEMIFINALS: discord.Color(design_colors.SIGNATURE),
        TournamentPhase.FINAL: discord.Color(design_colors.SIGNATURE),
        TournamentPhase.COMPLETE: discord.Color(design_colors.CHAMPAGNE),
    }
    return colors.get(phase, discord.Color(design_colors.MIST))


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


def _registered_count(tournament: Tournament) -> int:
    """Фактическое число зарегистрированных участников."""
    pool = getattr(tournament, "players_pool", None) or []
    all_players = getattr(tournament, "all_players", None)
    if all_players is None:
        # Тестовые double без property — собираем из кругов напрямую.
        all_players = set()
        for circle in range(1, 5):
            all_players |= set(getattr(tournament, f"circle{circle}", []) or [])
    return len(set(all_players) | set(pool))


def _team_name(tournament: Tournament, team_index: int) -> str:
    team = tournament.teams[team_index] if team_index < len(tournament.teams) else {}
    captain = team.get("captain", f"П{team_index + 1}")
    return tournament.team_names.get(team_index, captain)


def _kd_text(kills: int, deaths: int) -> str:
    """Реальный K/D без выдуманных показателей."""
    return f"{int(kills or 0)}/{int(deaths or 0)}"


def _match_kd_line(tournament: Tournament, match_id: str) -> str:
    """Компактная строка K/D по уже введённой статистике матча."""
    stats = tournament.temp_match_stats.get(match_id, {})
    if not stats:
        return ""
    parts = []
    for name in sorted(stats):
        stat = stats.get(name) or {}
        display = _player_display(tournament, name, tournament.guild_id)
        parts.append(f"{display} {_kd_text(stat.get('kills', 0), stat.get('deaths', 0))}")
    return " · K/D " + ", ".join(parts) if parts else ""


def _team_roster_members(team: dict) -> list[str]:
    return [
        team.get(f"circle{c}") for c in range(1, 5)
        if team.get(f"circle{c}")
    ]


def _match_kd_block(
    tournament: Tournament,
    match_id: str,
    team_a: dict,
    team_b: dict,
    name_a: str,
    name_b: str,
) -> str:
    """K/D матча, сгруппированный по командам (компактно для 4×4/32).

    Только реальные kills/deaths из temp_match_stats. Детальная
    статистика остаётся в существующей приватной навигации.
    """
    stats = tournament.temp_match_stats.get(match_id) or {}
    if not stats:
        return ""
    members_a = set(_team_roster_members(team_a))
    members_b = set(_team_roster_members(team_b))

    def _line(label: str, members: set[str]) -> str:
        parts = []
        for name in sorted(members):
            stat = stats.get(name)
            if isinstance(stat, dict):
                parts.append(
                    f"{name} {_kd_text(stat.get('kills', 0), stat.get('deaths', 0))}"
                )
        return f"{label}: " + " · ".join(parts) if parts else ""

    line_a = _line(name_a, members_a)
    line_b = _line(name_b, members_b)
    # Статистика вне ростеров команд — отдельной строкой, не теряем.
    rest = sorted(set(stats) - members_a - members_b)
    rest_parts = []
    for name in rest:
        stat = stats.get(name) or {}
        rest_parts.append(
            f"{name} {_kd_text(stat.get('kills', 0), stat.get('deaths', 0))}"
        )
    if rest_parts:
        rest_line = "Прочие: " + " · ".join(rest_parts)
    else:
        rest_line = ""
    lines = [x for x in (line_a, line_b, rest_line) if x]
    return "\n  " + "\n  ".join(lines) if lines else ""


def _winner_mark(name: str) -> str:
    return f" {rz_em('check')} **{name}**"


def create_progress_bar(current: int, total: int, length: int = 10) -> str:
    """Создать текстовый прогресс-бар."""
    if total == 0:
        progress = 0
    else:
        progress = int((current / total) * length)

    filled = "█" * progress
    empty = "░" * (length - progress)
    return f"{filled}{empty} {current}/{total}"


def build_help_category_embed(category: str) -> discord.Embed:
    """Создать embed для категории справки."""
    categories = {
        "tournament": {
            "emoji": "",
            "title": "Турниры",
            "color": discord.Color.dark_purple(),
            "commands": [
                {
                    "name": "/tournament create",
                    "description": "Создать новый турнир",
                    "params": "size (8/16/32), formation (skill/elo/random)",
                    "example": "/tournament create size=16 formation=elo",
                    "access": "орг"
                },
                {
                    "name": "/tournament start",
                    "description": "Запустить турнир",
                    "params": "нет",
                    "example": "/tournament start",
                    "access": "орг"
                },
                {
                    "name": "/tournament close",
                    "description": "Закрыть турнир",
                    "params": "нет",
                    "example": "/tournament close",
                    "access": "орг"
                },
                {
                    "name": "/tournament delete",
                    "description": "Удалить турнир",
                    "params": "нет",
                    "example": "/tournament delete",
                    "access": "орг"
                },
                {
                    "name": "/top",
                    "description": "Лидерборды",
                    "params": "type (level/money/elo)",
                    "example": "/top type=level",
                    "access": "все"
                },
                {
                    "name": "/leaderboard",
                    "description": "Лидерборд ELO",
                    "params": "нет",
                    "example": "/leaderboard",
                    "access": "все"
                },
                {
                    "name": "/test",
                    "description": "Тестовый запуск",
                    "params": "нет",
                    "example": "/test",
                    "access": "орг"
                }
            ]
        },
        "economy": {
            "emoji": "",
            "title": "Экономика",
            "color": discord.Color.dark_green(),
            "commands": [
                {
                    "name": "/balance",
                    "description": "Показать баланс",
                    "params": "нет",
                    "example": "/balance",
                    "access": "все"
                },
                {
                    "name": "/daily",
                    "description": "Ежедневный бонус",
                    "params": "нет",
                    "example": "/daily",
                    "access": "все"
                },
                {
                    "name": "/moneytop",
                    "description": "Лидерборд по монетам",
                    "params": "page (номер страницы)",
                    "example": "/moneytop page=1",
                    "access": "все"
                },
                {
                    "name": "/bet",
                    "description": "Статистика ставок",
                    "params": "нет",
                    "example": "/bet",
                    "access": "все"
                }
            ]
        },
        "shop": {
            "emoji": "",
            "title": "Магазин",
            "color": discord.Color.dark_gold(),
            "commands": [
                {
                    "name": "/shop",
                    "description": "Магазин косметики и ролей",
                    "params": "нет",
                    "example": "/shop",
                    "access": "все"
                },
                {
                    "name": "/inventory",
                    "description": "Инвентарь",
                    "params": "нет",
                    "example": "/inventory",
                    "access": "все"
                },
                {
                    "name": "/cases",
                    "description": "Кейсы",
                    "params": "нет",
                    "example": "/cases",
                    "access": "все"
                }
            ]
        },
        "profile": {
            "emoji": "",
            "title": "Профиль",
            "color": discord.Color.dark_blue(),
            "commands": [
                {
                    "name": "/profile",
                    "description": "Профиль игрока",
                    "params": "player (опционально)",
                    "example": "/profile player=@User",
                    "access": "все"
                },
                {
                    "name": "/rank",
                    "description": "Ранг и прогресс",
                    "params": "нет",
                    "example": "/rank",
                    "access": "все"
                },
                {
                    "name": "/setbio",
                    "description": "Установить описание",
                    "params": "bio (текст)",
                    "example": "/setbio bio=Pro player",
                    "access": "все"
                },
                {
                    "name": "/setavatar",
                    "description": "Установить аватар",
                    "params": "url (ссылка на изображение)",
                    "example": "/setavatar url=https://example.com/image.png",
                    "access": "все"
                }
            ]
        },
        "admin": {
            "emoji": "",
            "title": "Админ",
            "color": discord.Color.dark_red(),
            "commands": [
                {
                    "name": "/edit",
                    "description": "Изменить ELO/монеты",
                    "params": "player, type (elo/coins), value",
                    "example": "/edit player=@User type=elo value=1500",
                    "access": "админ"
                },
                {
                    "name": "/replace",
                    "description": "Заменить игрока",
                    "params": "current_player, new_player",
                    "example": "/replace current_player=Old new_player=New",
                    "access": "орг"
                },
                {
                    "name": "/delete_player",
                    "description": "Удалить игрока",
                    "params": "name",
                    "example": "/delete_player name=PlayerName",
                    "access": "орг"
                },
                {
                    "name": "/limit",
                    "description": "Лимиты кругов",
                    "params": "circle (2/3/4), status (on/off)",
                    "example": "/limit circle=2 status=on",
                    "access": "орг"
                },
                {
                    "name": "/reset_leaderboard",
                    "description": "Сброс лидерборда",
                    "params": "нет",
                    "example": "/reset_leaderboard",
                    "access": "админ"
                }
            ]
        }
    }

    cat_data = categories.get(category, categories["tournament"])
    embed = discord.Embed(
        title=cat_data['title'],
        color=cat_data['color']
    )

    for cmd in cat_data['commands']:
        embed.add_field(
            name=f"**{cmd['name']}**",
            value=f"{cmd['description']}\n"
                   f"Параметры: {cmd['params']}\n"
                   f"Пример: `{cmd['example']}`\n"
                   f"Доступ: {cmd['access']}",
            inline=False
        )

    return embed


async def _tournament_stats_map(tournament: Tournament) -> dict:
    """{user_id: PlayerStats} для всех участников турнира — один
    пакетный запрос вместо N+1 get() на игрока."""
    uids = [
        uid for uid in (tournament.player_user_ids or {}).values() if uid
    ]
    return await player_stats_store.get_many(tournament.guild_id, uids)


async def get_team_avg_elo(
    team: dict,
    tournament: Tournament,
    stats_by_uid: dict | None = None,
) -> int:
    """Рассчитать среднее ELO команды."""
    total_elo = 0
    player_count = 0

    for circle in range(1, 5):
        player_name = team.get(f"circle{circle}", "")
        if player_name:
            user_id = tournament.player_user_ids.get(player_name)
            if user_id:
                if stats_by_uid is not None:
                    try:
                        stats = stats_by_uid.get(int(user_id))
                    except (TypeError, ValueError):
                        stats = None
                else:
                    stats = await player_stats_store.get(
                        tournament.guild_id, user_id
                    )
                if stats:
                    total_elo += stats.elo
                    player_count += 1
                else:
                    total_elo += 1000  # Default ELO for new players
                    player_count += 1

    # If no players found, return default ELO
    if player_count == 0:
        return 1000

    avg_elo = total_elo // player_count
    return avg_elo


async def get_team_avg_skill(
    team: dict,
    tournament: Tournament,
    stats_by_uid: dict | None = None,
) -> float:
    """Рассчитать средний skill rating команды."""
    total_skill = 0.0
    player_count = 0

    for circle in range(1, 5):
        player_name = team.get(f"circle{circle}", "")
        if player_name:
            user_id = tournament.player_user_ids.get(player_name)
            if user_id:
                if stats_by_uid is not None:
                    try:
                        stats = stats_by_uid.get(int(user_id))
                    except (TypeError, ValueError):
                        stats = None
                else:
                    stats = await player_stats_store.get(
                        tournament.guild_id, user_id
                    )
                if stats:
                    total_skill += stats.skill_rating
                    player_count += 1
                else:
                    total_skill += 5.0  # Default skill for new players (middle of 1.0-10.0)
                    player_count += 1

    # If no players found, return default skill
    if player_count == 0:
        return 5.0

    avg_skill = total_skill / player_count
    return round(avg_skill, 1)


async def build_player_stats_embed(guild_id: int, user: discord.Member) -> discord.Embed:
    """Создать embed с детальной статистикой игрока."""
    stats = await player_stats_store.get(guild_id, user.id)

    if not stats:
        embed = discord.Embed(
            title=f"Статистика {user.display_name}",
            description="Статистика не найдена. Игрок ещё не участвовал в турнирах.",
            color=discord.Color.red()
        )
        return embed

    # Calculate win rate
    total_matches = stats.wins + stats.losses
    win_rate = (stats.wins / total_matches * 100) if total_matches > 0 else 0

    # Calculate average K/D
    avg_kd = stats.kills / stats.deaths if stats.deaths > 0 else stats.kills

    # Get server average ELO for comparison
    server_avg_elo = await get_server_average_elo(guild_id)
    elo_diff = stats.elo - server_avg_elo
    elo_diff_text = f"+{elo_diff}" if elo_diff > 0 else str(elo_diff)

    embed = discord.Embed(
        title=f"Статистика {user.display_name}",
        color=discord.Color.dark_blue()
    )

    # Basic stats
    embed.add_field(
        name="Текущий ELO",
        value=f"{int(stats.elo)} ({elo_diff_text} от среднего)",
        inline=True
    )
    embed.add_field(
        name="Матчи",
        value=f"{total_matches}",
        inline=True
    )
    embed.add_field(
        name="Победы",
        value=f"{stats.wins}",
        inline=True
    )

    # Performance stats
    embed.add_field(
        name="Убийства",
        value=f"{stats.kills}",
        inline=True
    )
    embed.add_field(
        name="Смерти",
        value=f"{stats.deaths}",
        inline=True
    )
    embed.add_field(
        name="K/D",
        value=f"{avg_kd:.2f}",
        inline=True
    )

    # Win rate
    embed.add_field(
        name="Винрейт",
        value=f"{win_rate:.1f}%",
        inline=False
    )

    # Losses
    embed.add_field(
        name="Поражения",
        value=f"{stats.losses}",
        inline=True
    )

    return embed


async def get_server_average_elo(guild_id: int) -> int:
    """Рассчитать средний ELO по серверу."""
    from storage.db import get_pool

    if not player_stats_store._use_db:
        return 1000  # Default ELO

    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.fetchval(
            "SELECT AVG(elo) FROM player_stats WHERE guild_id = $1",
            guild_id
        )
        return int(result) if result else 1000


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
            return format_player_name(gid, uid, base)
        return base
    if gid and user_id:
        return format_player_name(gid, user_id, player_name)
    return player_name


def _circle_line(players: list[str], elo_dict: dict[str, int] | None = None, tournament: Tournament = None, guild_id: int = None) -> str:
    """Строка игроков круга с ELO или пустой слот."""
    if not players:
        return ""

    player_strings = []
    for player_name in players:
        if tournament:
            formatted_name = _player_display(tournament, player_name, guild_id)
        else:
            formatted_name = player_name

        if elo_dict and player_name in elo_dict:
            player_strings.append(f"{formatted_name} ({int(elo_dict[player_name])})")
        else:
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
            parts.append(
                format_player_name(tournament.guild_id, uid, base)
            )
        else:
            parts.append(name)
    return " ".join(parts)


async def _add_betting_section_to_embed(embed: discord.Embed, tournament: Tournament, matches: list[tuple[int, int]], match_type: str) -> None:
    """Добавить секцию ставок в embed с детальной информацией."""
    # MM/тестовые турниры: ставки отключены — не засоряем карточку
    # строками коэффициентов.
    if getattr(tournament, "is_test", False):
        return
    # Check if betting is open for this phase
    is_open = tournament.is_betting_open() and tournament.betting_phase == match_type

    bet_lines: list[str] = []
    stats_by_uid = None  # ленивая загрузка — только если нужен fallback
    for i, (team_a, team_b) in enumerate(matches):
        # Get team names
        team_a_data = tournament.teams[team_a] if team_a < len(tournament.teams) else {}
        team_b_data = tournament.teams[team_b] if team_b < len(tournament.teams) else {}
        captain_a = team_a_data.get("captain", f"П{team_a + 1}")
        captain_b = team_b_data.get("captain", f"П{team_b + 1}")
        name_a = tournament.team_names.get(team_a, captain_a)
        name_b = tournament.team_names.get(team_b, captain_b)

        # Get current odds from bet_store (dynamic odds system)
        match_id = f"{tournament.id}_{match_type}_{i}"
        current_odds = await bet_store.get_current_odds_sync(match_id)

        if current_odds:
            odds_a = current_odds.team_a_odds
            odds_b = current_odds.team_b_odds
        else:
            # Fallback to skill-based calculation if odds not initialized
            if stats_by_uid is None:
                stats_by_uid = await _tournament_stats_map(tournament)
            avg_skill_a = await get_team_avg_skill(
                team_a_data, tournament, stats_by_uid=stats_by_uid
            )
            avg_skill_b = await get_team_avg_skill(
                team_b_data, tournament, stats_by_uid=stats_by_uid
            )
            skill_diff = avg_skill_b - avg_skill_a
            # 1.0 skill difference = 0.1x odds difference
            odds_diff = skill_diff * 0.1
            base_odds = 1.9

            if skill_diff >= 0:
                # Team B has higher skill -> Team B gets lower odds
                odds_a = base_odds + odds_diff
                odds_b = base_odds - odds_diff
            else:
                # Team A has higher skill -> Team A gets lower odds
                odds_a = base_odds + odds_diff  # odds_diff is negative
                odds_b = base_odds - odds_diff

            odds_a = max(1.1, min(2.7, odds_a))
            odds_b = max(1.1, min(2.7, odds_b))

        # Inline line — не заголовок-поле (иначе CV2 рисует 'Игра #N' шапкой)
        bet_lines.append(
            f" **Игра #{i + 1}:**  **{name_a}** {odds_a:.2f}x vs **{name_b}** {odds_b:.2f}x"
        )

    if bet_lines:
        embed.description = (embed.description or "") + "\n\n" + "\n".join(bet_lines)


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

    # Build ELO dictionary for all registered players — один
    # пакетный запрос вместо N+1 get() на каждого игрока.
    stats_by_uid = await _tournament_stats_map(tournament)
    elo_dict = {}
    for player_name, user_id in tournament.player_user_ids.items():
        try:
            stats = stats_by_uid.get(int(user_id))
        except (TypeError, ValueError):
            stats = None
        if stats:
            elo_dict[player_name] = int(stats.elo)

    # Build description based on formation mode
    if tournament.formation_mode == FormationMode.RANDOM:
        # RANDOM mode: show players pool
        current = len(tournament.players_pool)
        limit = int(tournament.size.value)

        # Build player list with ELO
        player_strings = []
        for player_name in tournament.players_pool:
            formatted_name = _player_display(tournament, player_name, guild.id)

            if player_name in elo_dict:
                player_strings.append(f"{formatted_name} ({int(elo_dict[player_name])} ELO)")
            else:
                player_strings.append(formatted_name)

        players_text = ", ".join(player_strings) if player_strings else "*"

        description = (
            f" **Организатор:** {organizer_mention}\n\n"
            f" **Информация о турнире:**\n"
            f" Формат: Classic Clash Squad\n"
            f" Размер: {tournament.size.value}\n"
            f" Регистрация: {_registered_count(tournament)}/{int(tournament.size.value)}\n"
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

            value = _circle_line(circle_list, elo_dict, tournament, guild.id) or "*"
            circle_sections.append(f" **{circle_name}{limit_info}:**\n {value}")

        description = (
            f" **Организатор:** {organizer_mention}\n\n"
            f" **Информация о турнире:**\n"
            f" Формат: Classic Clash Squad\n"
            f" Размер: {tournament.size.value}\n"
            f" Регистрация: {_registered_count(tournament)}/{int(tournament.size.value)}\n"
            f" Режим формирования: {formation_text}\n"
            f" Статус регистрации: {status_text}\n"
            + "\n\n".join(circle_sections) + "\n\n"
            f" Участники с тегом {get_emoji('guild_tag')}r!z3 могут входить в закрытые турниры при наличии свободных мест."
        )

    embed = discord.Embed(
        title=f"битва отрядов · регистрация · {status_text.lower()}",
        description=description,
        color=get_phase_color(getattr(tournament, "phase", None))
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

    available_names = [
        _player_display(tournament, name, guild.id)
        for name in available[:12]
    ]
    available_text = ", ".join(available_names)
    if len(available) > len(available_names):
        available_text += f" … (+{len(available) - len(available_names)})"
    if not available_text:
        available_text = "нет"

    description = (
        f"{replace_emojis(current_line)}\n\n"
        f"**Доступные игроки:** {available_text}\n\n"
        f" **Выборы по кругам:**\n"
        + "\n\n".join(picks_sections)
        + warning
    )

    embed = discord.Embed(
        title="битва отрядов · драфт",
        description=description,
        color=get_phase_color(tournament.phase)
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

    # Пакетная загрузка статистики — один запрос на все матчи фазы.
    stats_by_uid = await _tournament_stats_map(tournament)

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

        # Get average skill rating for each team
        avg_skill_a = await get_team_avg_skill(
            team_a_data, tournament, stats_by_uid=stats_by_uid
        )
        avg_skill_b = await get_team_avg_skill(
            team_b_data, tournament, stats_by_uid=stats_by_uid
        )

        # Get room info
        # Not added to description anymore - will be added as embed fields later

        # Подтверждённый победитель этого конкретного матча —
        # независимо от того, завершена ли вся фаза.
        winner_info = ""
        match_state = "Ожидается"
        if i < len(tournament.qualifier_winners) and tournament.qualifier_winners[i] is not None:
            winner_idx = tournament.qualifier_winners[i]
            winner_name = tournament.team_names.get(winner_idx, f"Team {winner_idx + 1}")
            winner_info = f"\n  {_winner_mark(winner_name)}"
            match_state = "Завершён"

        kd_block = _match_kd_block(
            tournament, f"{tournament.id}_qualifier_{i}",
            team_a_data, team_b_data, name_a, name_b,
        )
        matches_section.append(
            f" **Отбор #{i + 1}:** **{name_a}** vs **{name_b}** "
            f"`{match_state}`{winner_info}{kd_block}"
            f"{_room_status_suffix(tournament, 'qualifier', i)}"
        )

    # Build footer
    footer = ""
    if tournament.is_betting_open() and tournament.betting_phase == "qualifiers":
        footer = "СТАВКИ ОТКРЫТЫ\nУ вас есть 3 минуты на ставку"
    elif tournament.betting_phase == "qualifiers":
        footer = "СТАВКИ ЗАКРЫТЫ"

    description = (
        f" **Организатор:** {organizer_mention}\n\n"
        f" **Отборочные матчи:**\n"
        + "\n\n".join(matches_section) + "\n\n\n"
    )

    embed = discord.Embed(
        title="битва отрядов · отбор",
        description=description,
        color=get_phase_color(tournament.phase)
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

    # Add empty field for gap before betting section
    embed.add_field(name="\u200b", value="\u200b", inline=False)

    # Add betting section with detailed info AFTER teams
    await _add_betting_section_to_embed(embed, tournament, tournament.qualifier_matches, "qualifiers")

    return embed


async def build_semifinals_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed полуфиналов."""
    # Get organizer info
    organizer_id = tournament.organizer_id
    organizer_mention = f"<@{organizer_id}>" if organizer_id else "Не указан"

    # Пакетная загрузка статистики — один запрос на все матчи фазы.
    stats_by_uid = await _tournament_stats_map(tournament)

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

        # Get average skill rating for each team
        avg_skill_a = await get_team_avg_skill(
            team_a_data, tournament, stats_by_uid=stats_by_uid
        )
        avg_skill_b = await get_team_avg_skill(
            team_b_data, tournament, stats_by_uid=stats_by_uid
        )

        # Get room info
        # Not added to description anymore - will be added as embed fields later

        # Статус конкретного матча: подтверждённый победитель,
        # pending-подтверждение или ожидание — независимо от
        # состояния соседних матчей фазы.
        winner_info = ""
        match_state = "Ожидается"
        pend = getattr(tournament, "semifinal_pending_winners", [])
        if i < len(tournament.semifinal_winners) and tournament.semifinal_winners[i] is not None:
            winner_idx = tournament.semifinal_winners[i]
            winner_name = tournament.team_names.get(winner_idx, f"Team {winner_idx + 1}")
            winner_info = f"\n  {_winner_mark(winner_name)}"
            match_state = "Завершён"
        elif i < len(pend) and pend[i] is not None:
            pend_idx = pend[i]
            pend_name = tournament.team_names.get(pend_idx, f"Team {pend_idx + 1}")
            winner_info = f"\n  ⏳ {pend_name} — ожидает подтверждения"
            match_state = "Подтверждение"

        kd_block = _match_kd_block(
            tournament, f"{tournament.id}_semifinal_{i}",
            team_a_data, team_b_data, name_a, name_b,
        )
        matches_section.append(
            f" **Полуфинал #{i + 1}:** **{name_a}** vs **{name_b}** "
            f"`{match_state}`{winner_info}{kd_block}"
            f"{_room_status_suffix(tournament, 'semifinal', i)}"
        )

    # Build footer
    footer = ""
    if tournament.is_betting_open() and tournament.betting_phase == "semifinal":
        footer = "СТАВКИ ОТКРЫТЫ\nУ вас есть 3 минуты на ставку"
    elif tournament.betting_phase == "semifinal":
        footer = "СТАВКИ ЗАКРЫТЫ"

    description = (
        f" **Организатор:** {organizer_mention}\n\n"
        f" **Полуфинальные матчи:**\n"
        + "\n\n".join(matches_section) + "\n\n\n"
    )

    embed = discord.Embed(
        title="битва отрядов · полуфинал",
        description=description,
        color=get_phase_color(tournament.phase)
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

    # Add empty field for gap before betting section
    embed.add_field(name="\u200b", value="\u200b", inline=False)

    # Add betting section with detailed info AFTER teams
    await _add_betting_section_to_embed(embed, tournament, tournament.semifinal_matches, "semifinal")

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

    # Пакетная загрузка статистики финалистов — один запрос.
    stats_by_uid = await _tournament_stats_map(tournament)

    # Get team names or default to captain names
    team_a_data = tournament.teams[team_a] if team_a < len(tournament.teams) else {}
    team_b_data = tournament.teams[team_b] if team_b < len(tournament.teams) else {}
    captain_a = team_a_data.get("captain", f"П{team_a + 1}")
    captain_b = team_b_data.get("captain", f"П{team_b + 1}")
    name_a = tournament.team_names.get(team_a, captain_a)
    name_b = tournament.team_names.get(team_b, captain_b)

    # Get average skill rating for each team
    avg_skill_a = await get_team_avg_skill(
        team_a_data, tournament, stats_by_uid=stats_by_uid
    )
    avg_skill_b = await get_team_avg_skill(
        team_b_data, tournament, stats_by_uid=stats_by_uid
    )

    # Get room info (not displayed in embed, only sent via DM)
    room_data = tournament.final_room
    room_info = ""

    # Check if winner is set (only show confirmed winner when tournament is complete)
    winner_info = ""
    match_state = "Ожидается"
    if tournament.winner_team_index is not None and tournament.phase.value == "complete":
        winner_idx = tournament.winner_team_index
        # Use team_names to get the custom team name
        winner_name = tournament.team_names.get(winner_idx, f"Team {winner_idx + 1}")
        winner_info = f"\n  {_winner_mark(winner_name)}"
        match_state = "Завершён"
    elif getattr(tournament, "final_pending_winner", None) is not None:
        winner_info = "\n  ⏳ Победитель ожидает подтверждения"
        match_state = "Подтверждение"

    # Build footer
    footer = ""
    if tournament.is_betting_open() and tournament.betting_phase == "final":
        footer = "СТАВКИ ОТКРЫТЫ\nУ вас есть 3 минуты на ставку"
    elif tournament.betting_phase == "final":
        footer = "СТАВКИ ЗАКРЫТЫ"

    kd_block = _match_kd_block(
        tournament, f"{tournament.id}_final_0",
        team_a_data, team_b_data, name_a, name_b,
    )
    description = (
        f" **Организатор:** {organizer_mention}\n\n"
        f" **Финал:** **{name_a}** vs **{name_b}** "
        f"`{match_state}`{winner_info}{kd_block}"
        f"{_room_status_suffix(tournament, 'final', 0)}\n\n"
        f" **Участники команд:**\n"
    )

    embed = discord.Embed(
        title="битва отрядов · финал",
        description=description,
        color=get_phase_color(tournament.phase)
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

    # Add empty field for gap before betting section
    embed.add_field(name="\u200b", value="\u200b", inline=False)

    # Add betting section with detailed info AFTER teams
    final_matches = [(team_a, team_b)]
    await _add_betting_section_to_embed(embed, tournament, final_matches, "final")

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
            title="битва отрядов · победитель",
            description="Победитель не определён",
            color=discord.Color(design_colors.CHAMPAGNE)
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

    # Calculate real tournament statistics
    total_kills = 0
    total_deaths = 0
    total_matches = 0
    total_rounds = 0
    best_kd_player = ""
    best_kd = 0
    best_kills_player = ""
    best_kills = 0
    best_avg_player = ""
    best_avg = 0
    max_payout_player = ""
    max_payout = 0

    # Get all player stats from this tournament
    from storage.bet_store import bet_store

    # Track player stats across all matches for overall calculations
    player_total_kills = {}
    player_total_deaths = {}
    player_match_count = {}

    # Calculate from tournament match stats using temp_match_stats
    for match_idx in range(len(tournament.qualifier_matches)):
        match_stats = tournament.temp_match_stats.get(f"{tournament.id}_qualifier_{match_idx}", {})
        if match_stats:
            total_matches += 1
            for player_name, stat in match_stats.items():
                # Track for overall stats
                if player_name not in player_total_kills:
                    player_total_kills[player_name] = 0
                    player_total_deaths[player_name] = 0
                    player_match_count[player_name] = 0
                player_total_kills[player_name] += stat.get('kills', 0)
                player_total_deaths[player_name] += stat.get('deaths', 0)
                player_match_count[player_name] += 1

                # Max kills in a single match
                if stat.get('kills', 0) > best_kills:
                    best_kills = stat.get('kills', 0)
                    best_kills_player = player_name

    for match_idx in range(len(tournament.semifinal_matches)):
        match_stats = tournament.temp_match_stats.get(f"{tournament.id}_semifinal_{match_idx}", {})
        if match_stats:
            total_matches += 1
            for player_name, stat in match_stats.items():
                # Track for overall stats
                if player_name not in player_total_kills:
                    player_total_kills[player_name] = 0
                    player_total_deaths[player_name] = 0
                    player_match_count[player_name] = 0
                player_total_kills[player_name] += stat.get('kills', 0)
                player_total_deaths[player_name] += stat.get('deaths', 0)
                player_match_count[player_name] += 1

                # Max kills in a single match
                if stat.get('kills', 0) > best_kills:
                    best_kills = stat.get('kills', 0)
                    best_kills_player = player_name

    # Get final match stats from temp_match_stats
    final_stats = tournament.temp_match_stats.get(f"{tournament.id}_final_0", {})
    if final_stats:
        total_matches += 1
        for player_name, stat in final_stats.items():
            # Track for overall stats
            if player_name not in player_total_kills:
                player_total_kills[player_name] = 0
                player_total_deaths[player_name] = 0
                player_match_count[player_name] = 0
            player_total_kills[player_name] += stat.get('kills', 0)
            player_total_deaths[player_name] += stat.get('deaths', 0)
            player_match_count[player_name] += 1

            # Max kills in a single match
            if stat.get('kills', 0) > best_kills:
                best_kills = stat.get('kills', 0)
                best_kills_player = player_name

    # Calculate best K/D (overall across all matches)
    for player_name in player_total_kills:
        kills = player_total_kills[player_name]
        deaths = player_total_deaths[player_name]
        kd = kills / deaths if deaths > 0 else kills
        if kd > best_kd:
            best_kd = kd
            best_kd_player = player_name

    # Calculate best AVG (average kills per match)
    for player_name in player_total_kills:
        kills = player_total_kills[player_name]
        matches = player_match_count[player_name]
        if matches > 0:
            avg = kills / matches
            if avg > best_avg:
                best_avg = avg
                best_avg_player = player_name

    # Calculate max actual payout from betting results for this tournament
    # Use tournament.betting_results which stores actual payouts from resolved matches
    for user_name, payout in tournament.betting_results.items():
        if payout > max_payout:
            max_payout = payout
            max_payout_player = user_name

    # Build team list
    team_list = ""
    for team_idx, team_data in enumerate(tournament.teams):
        captain = team_data.get("captain", f"П{team_idx + 1}")
        team_name = tournament.team_names.get(team_idx) or clean_tournament_nickname(captain)
        players = []
        for circle in range(1, 5):
            player = team_data.get(f"circle{circle}", "")
            if player:
                user_id = tournament.player_user_ids.get(player, 0)
                if user_id:
                    formatted_name = format_player_name(guild.id, user_id, player)
                else:
                    formatted_name = player
                players.append(formatted_name)
        if players:
            team_list += f" **{team_name}:** {', '.join(players)}\n"

    total_kills = sum(player_total_kills.values())
    total_deaths = sum(player_total_deaths.values())
    best_kd_display = _kd_text(
        player_total_kills.get(best_kd_player, 0),
        player_total_deaths.get(best_kd_player, 0),
    ) if best_kd_player else "—"

    description = (
        f" **Организатор:** {organizer_mention}\n\n"
        f" **Победитель:** **{winner_team_name}** {rz_em('crown')}\n"
        f" **Капитан:** {captain_name}\n"
        f" **Состав:** {roster_str}\n\n"
        f" **Команды:**\n{team_list}\n"
        f" **Итоги:** матчей с K/D — {total_matches}; "
        f"K/D турнира — {_kd_text(total_kills, total_deaths)}\n"
        f" **Best K/D:** {best_kd_player or 'Нет данных'} ({best_kd_display})\n\n"
        f"Поздравляем победителей! Спасибо всем за участие"
    )

    embed = discord.Embed(
        title="битва отрядов · победитель",
        description=description,
        color=discord.Color(design_colors.CHAMPAGNE)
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


def build_level_up_embed(stats, old_level: int, new_level: int) -> tuple[discord.Embed, discord.File | None]:
    """Embed для уведомления о повышении уровня (+ файл бейджа ранга)."""
    rank_title = stats.get_rank_title()
    current_xp, xp_needed = stats.get_level_progress()
    progress_bar = create_progress_bar(current_xp, xp_needed)

    embed = discord.Embed(
        title="ПОВЫШЕНИЕ УРОВНЯ!",
        color=discord.Color.gold(),
    )
    embed.add_field(
        name=f"{rank_title} {old_level} → {new_level}",
        value=f"XP: {progress_bar}",
        inline=False,
    )
    embed.set_footer(text=f"Поздравляем с новым уровнем!")

    rank_file = None
    from utils.ranks import rank_badge_path

    badge_path = rank_badge_path(new_level)
    if badge_path is not None:
        embed.set_image(url=f"attachment://{badge_path.name}")
        rank_file = discord.File(str(badge_path), filename=badge_path.name)

    return embed, rank_file


async def build_leaderboard_embed(guild_id: int, page: int = 1, leaderboard_type: str = "elo", user_id: int = None) -> discord.Embed:
    """Embed лидерборда с пагинацией."""
    from storage.player_stats_store import player_stats_store
    from storage.user_balance_store import user_balance_store
    from storage.redis_client import get_leaderboard, set_leaderboard
    from cogs.tournament import get_rank_emoji
    from config import replace_emojis
    from ultimatum.elo import ult_elo_store as elo_store

    # Try to get from cache first
    cached_data = await get_leaderboard(guild_id, leaderboard_type)

    if cached_data and page == 1:  # Only cache first page for now
        players = cached_data
    else:
        # Get players based on type
        if leaderboard_type == "level":
            players = await player_stats_store.get_leaderboard_by_level(guild_id, page, per_page=10)
        elif leaderboard_type == "money":
            players = await player_stats_store.get_leaderboard_by_earnings(guild_id, page, per_page=10)
        elif leaderboard_type == "ulti_elo":
            players = await elo_store.get_leaderboard("solo", limit=10, offset=(page - 1) * 10)
        elif leaderboard_type == "rep":
            from storage.reputation_store import reputation_store
            players = await reputation_store.get_rep_leaderboard(guild_id, page, per_page=10)
        else:  # elo
            players = await player_stats_store.get_leaderboard(guild_id, page, per_page=10)

        # Cache the result if it's the first page
        if page == 1:
            await set_leaderboard(guild_id, leaderboard_type, players, ttl=60)  # Cache for 1 minute

    # Set title and color based on type
    if leaderboard_type == "level":
        title = f"ЛИДЕРЫ СЕРВЕРА | УРОВЕНЬ И ОПЫТ"
        color = discord.Color.from_rgb(155, 89, 182)  # Пастельно-фиолетовый
    elif leaderboard_type == "money":
        title = f"ЛИДЕРЫ СЕРВЕРА | БАЛАНС МОНЕТ"
        color = discord.Color.from_rgb(241, 196, 15)  # Пастельно-золотой
    elif leaderboard_type == "ulti_elo":
        title = f"ЛИДЕРЫ СЕРВЕРА | ULTIMATUM ELO"
        color = discord.Color.from_rgb(46, 204, 113)  # Пастельно-зеленый
    elif leaderboard_type == "rep":
        title = f"ЛИДЕРЫ СЕРВЕРА | РЕПУТАЦИЯ"
        color = discord.Color.from_rgb(142, 68, 173)  # Пастельно-фиолетовый
    else:  # elo
        title = f"ЛИДЕРЫ СЕРВЕРА | ELO"
        color = discord.Color.from_rgb(231, 76, 60)  # Пастельно-красный

    # Get total pages based on type
    if leaderboard_type == "ulti_elo":
        total_pages = await elo_store.get_leaderboard_count("solo")
        total_pages = (total_pages + 9) // 10  # Round up
    elif leaderboard_type == "rep":
        from storage.reputation_store import reputation_store
        total_count = await reputation_store.get_rep_leaderboard_count(guild_id)
        total_pages = max(1, (total_count + 9) // 10)
    else:
        total_pages = await player_stats_store.get_total_pages(guild_id, per_page=10)

    embed = discord.Embed(
        title=title,
        color=color,
    )

    if not players:
        embed.description = replace_emojis("• Пока нет данных. Сыграйте хотя бы один турнир!")
        return embed

    # For money leaderboard, get balances for display (SQL already sorted by balance)
    if leaderboard_type == "money":
        # Get balances for all players (for display only)
        player_balances = []
        for player in players:
            balance = await user_balance_store.get_balance(guild_id, player.user_id)
            player_balances.append((player, balance))

    lines = []
    global_rank = (page - 1) * 10

    # For money leaderboard, use the pre-fetched balances
    if leaderboard_type == "money":
        for i, (player, balance) in enumerate(player_balances):
            rank = global_rank + i + 1

            # Highlight top 3 with custom medals
            if rank == 1:
                rank_emoji = get_emoji("gold_medal") or "🥇"
            elif rank == 2:
                rank_emoji = get_emoji("silver_medal") or "🥈"
            elif rank == 3:
                rank_emoji = get_emoji("bronze_medal") or "🥉"
            else:
                rank_emoji = f"{rank}."

            # Format name with cosmetics
            formatted_name = format_player_name(guild_id, player.user_id, player.name)

            line = f"{rank_emoji} {formatted_name} — {balance:,} {get_emoji('money')}"
            lines.append(line)
    elif leaderboard_type == "ulti_elo":
        # Ultimatum Elo has different structure (dict from elo_store)
        for i, player in enumerate(players):
            rank = global_rank + i + 1

            # Highlight top 3 with custom medals
            if rank == 1:
                rank_emoji = get_emoji("gold_medal") or "🥇"
            elif rank == 2:
                rank_emoji = get_emoji("silver_medal") or "🥈"
            elif rank == 3:
                rank_emoji = get_emoji("bronze_medal") or "🥉"
            else:
                rank_emoji = f"{rank}."

            # Ultimatum Elo players are dicts with 'discord_id' and 'elo'
            uid = player.get('discord_id')
            username = (
                clean_tournament_nickname(player.get('username') or "")
                or (f"Игрок-{int(uid) % 10000:04d}" if uid else "Unknown")
            )
            elo = player.get('elo', 0)

            line = f"{rank_emoji} {username} — {elo} Elo"
            lines.append(line)
    elif leaderboard_type == "rep":
        for i, player in enumerate(players):
            rank = global_rank + i + 1
            if rank == 1:
                rank_emoji = get_emoji("gold_medal") or "🥇"
            elif rank == 2:
                rank_emoji = get_emoji("silver_medal") or "🥈"
            elif rank == 3:
                rank_emoji = get_emoji("bronze_medal") or "🥉"
            else:
                rank_emoji = f"{rank}."

            formatted_name = format_player_name(
                guild_id, player["user_id"], player.get("name", "")
            )
            lines.append(f"{rank_emoji} {formatted_name} — {int(player['reputation'])} REP")
    else:
        for i, player in enumerate(players):
            rank = global_rank + i + 1

            # Highlight top 3 with custom medals
            if rank == 1:
                rank_emoji = get_emoji("gold_medal") or "🥇"
            elif rank == 2:
                rank_emoji = get_emoji("silver_medal") or "🥈"
            elif rank == 3:
                rank_emoji = get_emoji("bronze_medal") or "🥉"
            else:
                rank_emoji = f"{rank}."

            # Format name with cosmetics - use stored name from stats
            formatted_name = format_player_name(guild_id, player.user_id, player.name)

            # Get rank emoji for level leaderboard
            player_rank = get_rank_emoji(player.level)

            if leaderboard_type == "level":
                line = f"{rank_emoji} {formatted_name} | {player_rank} — lvl {player.level}"
            else:  # elo
                line = f"{rank_emoji} {formatted_name} — {int(player.elo)} ELO"

            lines.append(line)

    embed.description = "\n".join(lines)

    # Add user rank info if user_id is provided
    if user_id:
        user_stats = await player_stats_store.get(guild_id, user_id)
        if user_stats:
            if leaderboard_type == "level":
                user_rank = await player_stats_store.get_player_rank_by_level(guild_id, user_id)
                user_value = f"lvl {user_stats.level}"
            elif leaderboard_type == "money":
                user_balance = await user_balance_store.get_balance(guild_id, user_id)
                user_rank = await player_stats_store.get_player_rank_by_earnings(guild_id, user_id)
                user_value = f"{user_balance:,} {get_emoji('money')}"
            elif leaderboard_type == "rep":
                from storage.reputation_store import reputation_store
                user_rank = await reputation_store.get_player_rep_rank(guild_id, user_id)
                user_value = f"{int(user_stats.reputation or 0)} REP"
            else:  # elo
                user_rank = await player_stats_store.get_player_rank(guild_id, user_id)
                user_value = f"{int(user_stats.elo)} ELO"

            if user_rank:
                embed.description += f"\n\n───\n **Ваше место:** **`#{user_rank}`** | **{user_value}**"
            else:
                embed.description += f"\n\n───\n Вы пока не в рейтинге. Сыграйте хотя бы один турнир!"

    embed.set_footer(text=f"Страница {page}/{total_pages}")

    return embed