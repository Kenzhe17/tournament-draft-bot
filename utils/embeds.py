"""Построение Discord Embed-сообщений для турнира.

Minimal Manga: единая карточка «MODE #NNN» —
заголовок, монохромная манга-иллюстрация стадии
(utils/tournament_art) и текстовые блоки, которые
compose() раскладывает по секциям.
"""

from __future__ import annotations

import discord

from config import ORGANIZER_THUMBNAIL_URL, replace_emojis, get_emoji
# ДОБАВЛЕНО: TournamentSize в список импорта
from models.tournament import FormationMode, RegistrationState, Tournament, TournamentPhase, TournamentSize
from utils import tournament_art
from utils.cosmetics import format_player_name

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



# ---------------------------------------------------------------------------
# Minimal Manga: общая шапка карточки
# ---------------------------------------------------------------------------

# Тёмный нейтральный цвет Embed — в CV2 цвет не даёт цветной полосы,
# но сохраняет единый вид в классических клиентах/фолбэках.
_CARD_COLOR = discord.Color.from_rgb(24, 24, 28)

_MODE_TITLES = {
    FormationMode.DRAFT: "DRAFT",
    FormationMode.BALANCED_SR: "DRAFT",
    FormationMode.RANDOM: "RANDOM",
    FormationMode.RANDOM_AUTO: "RANDOM",
    FormationMode.SKILL: "SKILL",
    FormationMode.ELO: "ELO",
}

def _mode_title(tournament: Tournament) -> str:
    return _MODE_TITLES.get(tournament.formation_mode, "DRAFT")


def _tournament_number(tournament: Tournament) -> int | None:
    """Порядковый номер турнира на сервере для заголовка #NNN.

    Архивные турниры нумеруются по позиции в архиве гильдии;
    активный — архивные + позиция среди активных по
    creation_time. При любой ошибке — None (номер опускается).
    """
    try:
        gid = int(getattr(tournament, "guild_id", 0) or 0)
        if not gid:
            return None
        from storage.tournament_archive import tournament_archive
        archived = tournament_archive.list(gid)
        if tournament.phase == TournamentPhase.COMPLETE:
            for i, e in enumerate(archived, 1):
                if str(e.get("tournament_id", "")) == str(tournament.id):
                    return i
            return len(archived) or None
        from storage.json_store import store
        earlier = 0
        for other in store.get_by_guild(gid):
            if str(getattr(other, "id", "")) == str(tournament.id):
                continue
            if str(getattr(other, "creation_time", "0")) < str(
                getattr(tournament, "creation_time", "0")
            ):
                earlier += 1
        return len(archived) + earlier + 1
    except Exception:
        return None


def _title(tournament: Tournament) -> str:
    num = _tournament_number(tournament)
    suffix = f" #{num:03d}" if num else ""
    return f"{_mode_title(tournament)}{suffix}"


class _MangaEmbed(discord.Embed):
    """Embed с доп. атрибутами для compose() (_top_media/_top_media_inside).

    У discord.Embed есть __slots__, поэтому атрибуты вешаем на
    подкласс без __slots__ (у него появляется __dict__).
    """


def _base_card(
    tournament: Tournament,
    *,
    title: str | None = None,
) -> discord.Embed:
    """Embed-карточка Minimal Manga: заголовок + иллюстрация.

    Без author-строки — единый стандарт: только «MODE #NNN»."""
    embed = _MangaEmbed(
        title=title or _title(tournament),
        color=_CARD_COLOR,
    )
    # Minimal Manga: без '>'-полосок перед каждым блоком —
    # иерархия задаётся заголовками и разделителями.
    embed._no_quote_blocks = True
    media = tournament_art.media_for(tournament)
    if media:
        # compose() подхватывает _top_media/_top_media_inside и
        # ставит MediaGallery первым компонентом карточки.
        embed._top_media = media
        embed._top_media_inside = True
    return embed


def _team_custom(tournament: Tournament, index: int) -> str:
    """Кастомное имя команды — только после переименования
    организатором (team_names_changed_teams)."""
    custom = tournament.team_names.get(index)
    if custom and index in tournament.team_names_changed_teams:
        return str(custom)
    return ""


def _team_label(tournament: Tournament, index: int) -> str:
    """Метка команды без markdown: «N» или «N · Имя»."""
    custom = _team_custom(tournament, index)
    return f"{index + 1} · {custom}" if custom else str(index + 1)


def _team_tag(tournament: Tournament, index: int) -> str:
    """Метка команды с markdown: номер — отдельное выделение,
    имя команды не смешивается с номером: ``**N** · Имя``."""
    custom = _team_custom(tournament, index)
    tag = f"**{index + 1}**"
    return f"{tag} · {custom}" if custom else tag


def _team_line(
    tournament: Tournament,
    index: int,
    team: dict,
    guild: discord.Guild | None = None,
) -> str:
    """Строка команды единого стандарта:
    ``**N** · имя имя ...``."""
    return (
        f"{_team_tag(tournament, index)} · "
        f"{team_roster_mentions(tournament, team)}"
    )


def _active_team_indices(tournament: Tournament, phase_key: str) -> set[int] | None:
    """Команды, продолжающие турнир на текущей стадии.

    None — показывать все (отбор: играют все команды).
    """
    try:
        if phase_key == "semifinal":
            return {
                idx for m in (tournament.semifinal_matches or [])
                for idx in m
            }
        if phase_key == "final":
            return {int(i) for i in (tournament.final_teams or [])}
        return None
    except Exception:
        return None


def _teams_text(
    tournament: Tournament,
    guild: discord.Guild | None = None,
    indices: set[int] | None = None,
) -> str:
    """Список команд: ``**N** · состав`` — по одной строке на команду.

    indices — только команды активной стадии (исходная нумерация
    сохраняется); None — все команды."""
    if not tournament.teams:
        return ""
    pairs = [
        (i, team) for i, team in enumerate(tournament.teams)
        if indices is None or i in indices
    ]
    return "\n".join(
        _team_line(tournament, i, team, guild)
        for i, team in pairs
    )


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


# ---------------------------------------------------------------------------
# Карточки фаз
# ---------------------------------------------------------------------------

async def build_setup_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed регистрации — Minimal Manga."""
    embed = _base_card(tournament)

    if tournament.formation_mode == FormationMode.RANDOM:
        # RANDOM: единый пул участников.
        player_strings = [
            _player_display(tournament, player_name, guild.id)
            for player_name in tournament.players_pool
        ]
        players_text = " ".join(player_strings) if player_strings else "—"
        embed.description = f"**УЧАСТНИКИ**\n{players_text}"
    else:
        # Draft/legacy: круги с лимитами и свободными местами.
        circle_counts = tournament.get_circle_counts()
        circle_sections: list[str] = []
        for circle in range(1, 5):
            circle_list = getattr(tournament, f"circle{circle}")
            circle_name = f"Круг {circle}"
            climit = tournament.circle_limit(circle)
            limit_enabled = (
                tournament.circle_limits_enabled.get(circle, True)
                if circle != 1
                else True
            )
            count = circle_counts[circle]
            if circle == 1 or limit_enabled:
                limit_info = f"{count}/{climit}"
            else:
                limit_info = f"{count}/∞"
            value = (
                _circle_line(
                    circle_list, tournament=tournament, guild_id=guild.id
                )
                or "*свободно*"
            )
            circle_sections.append(
                f"**{circle_name} · {limit_info}**\n{value}"
            )
        embed.description = (
            "**УЧАСТНИКИ**\n\n" + "\n\n".join(circle_sections)
        )
    embed.set_footer(
        text=(
            f"Участники с тегом {get_emoji('guild_tag')}r!z3 "
            "могут входить в закрытые турниры при наличии свободных мест."
        )
    )
    return embed


async def build_draft_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed во время драфта — Minimal Manga."""
    current_picker_pos = tournament.current_picker_position()

    if current_picker_pos is not None:
        current_captain_name = tournament.captains[
            tournament.captain_order[current_picker_pos]
        ]
        # Динамический дедлайн: Discord сам отсчитывает <t:...:R>
        # на клиенте — сообщение не редактируется каждую секунду.
        deadline = tournament.draft_pick_deadline_unix()
        if deadline is not None:
            timer_line = f"**Таймер:** <t:{deadline}:R>"
        else:
            timer_line = "**Таймер:** таймер на 1 минуту от ДС"
        who = _player_display(tournament, current_captain_name, guild.id)
        turn_block = (
            f"**ХОД**\n**Сейчас выбирает:** {who}\n{timer_line}"
        )
    else:
        turn_block = "**ХОД**\nДрафт завершён"

    # Таблица выборов по кругам (данные без изменений).
    picks_sections = []
    for circle in range(2, 5):
        lines = []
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
                lines.append(f"{captain_display} ···")
            else:
                pick_display = _player_display(
                    tournament, pick, guild.id)
                lines.append(f"{captain_display} → {pick_display}")

        status = " — текущий круг" if circle == tournament.current_circle else ""
        picks_sections.append(f"**Круг {circle}**{status}\n" + "\n".join(lines))

    # Предупреждение если более 25 игроков доступно
    warning = ""
    key = str(tournament.current_circle)
    available = tournament.available.get(key, [])
    if len(available) > 25:
        warning = (
            "\n\n**Внимание:** В пуле более 25 игроков! "
            "Выбор ограничен текущим кругом."
        )

    description = (
        turn_block
        + "\n\n**ВЫБОРЫ ПО КРУГАМ**\n"
        + "\n\n".join(picks_sections)
        + warning
    )

    embed = _base_card(tournament)
    embed.description = description
    return embed


async def build_teams_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed с итоговыми командами после формирования."""
    embed = _base_card(tournament)
    teams = _teams_text(tournament, guild)
    embed.description = (
        "**КОМАНДЫ**\n" + teams
        if teams
        else "-# команды ещё не сформированы"
    )
    return embed


def _bracket_block(
    tournament: Tournament,
    guild: discord.Guild,
    matches: list,
    winners: list,
    phase_key: str,
) -> str:
    """Блок матчей сетки: пары команд + статус комнат + победители."""
    matches_section = []
    for i, (team_a, team_b) in enumerate(matches):
        winner_info = ""
        if i < len(winners) and winners[i] is not None:
            is_completed = tournament.phase.value in (
                "semifinals", "final", "complete"
            ) if phase_key == "qualifier" else tournament.phase.value in (
                "final", "complete"
            )
            if is_completed:
                winner_info = (
                    f"\n  **Победитель:** "
                    f"{_team_tag(tournament, winners[i])}"
                )

        matches_section.append(
            f"**{i + 1}.** {_team_tag(tournament, team_a)} vs "
            f"{_team_tag(tournament, team_b)}"
            f"{winner_info}"
            f"{_room_status_suffix(tournament, phase_key, i)}"
        )
    return "\n\n".join(matches_section)


def _bracket_card(
    tournament: Tournament,
    guild: discord.Guild,
    block_title: str,
    matches_block: str,
    phase_key: str = "qualifier",
) -> discord.Embed:
    """Embed-карточка фазы сетки: матчи + команды активной стадии."""
    embed = _base_card(tournament)
    parts = [
        f"**{block_title}**\n{matches_block}",
    ]
    teams = _teams_text(
        tournament, guild, _active_team_indices(tournament, phase_key))
    if teams:
        parts.append("**КОМАНДЫ**\n" + teams)
    embed.description = "\n\n".join(parts)
    return embed


async def build_qualifiers_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed отборочных матчей — Minimal Manga."""
    block = _bracket_block(
        tournament, guild,
        tournament.qualifier_matches,
        tournament.qualifier_winners,
        "qualifier",
    )
    return _bracket_card(
        tournament, guild, "ОТБОР", block)


async def build_semifinals_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed полуфиналов — Minimal Manga."""
    block = _bracket_block(
        tournament, guild,
        tournament.semifinal_matches,
        tournament.semifinal_winners,
        "semifinal",
    )
    return _bracket_card(
        tournament, guild, "ПОЛУФИНАЛ", block, "semifinal")


async def build_final_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed финала — Minimal Manga."""
    team_a = tournament.final_teams[0]
    team_b = tournament.final_teams[1]
    matches = [(team_a, team_b)]

    winners: list = []
    if tournament.winner_team_index is not None and tournament.phase.value == "complete":
        winners = [tournament.winner_team_index]
    else:
        winners = [None]

    block = _bracket_block(
        tournament, guild, matches, winners,
        "final",
    )
    return _bracket_card(
        tournament, guild, "ФИНАЛ", block, "final")


async def build_winner_embed(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Embed итогов турнира — финальная карточка Minimal Manga.

    Единый стандарт: статус → строка победителя ``:winner:`` →
    разделитель → общий список «КОМАНДЫ» (все команды, без
    дублирования и без маркеров внутри списка).
    """
    idx = tournament.winner_team_index
    embed = _base_card(tournament)

    blocks: list[str] = ["Турнир завершён"]

    if idx is not None and 0 <= idx < len(tournament.teams or []):
        # Кастомный эмодзи winner (EMOJI_WINNER), иначе unicode 🏆.
        badge = get_emoji("winner") or "🏆"
        blocks += [
            "",
            f"{badge} - {_team_line(tournament, idx, tournament.teams[idx], guild)}",
        ]

    teams = _teams_text(tournament, guild)
    blocks += [
        "",
        "---",
        "",
        "**КОМАНДЫ**",
        teams if teams else "—",
    ]
    embed.description = "\n".join(blocks)
    embed.set_footer(text="Спасибо всем за участие.")
    return embed


async def build_embed_for_phase(
    tournament: Tournament, guild: discord.Guild
) -> discord.Embed:
    """Выбрать нужный embed по текущей фазе."""
    phase = tournament.phase
    if phase in (TournamentPhase.SETUP, TournamentPhase.RULES_VOTING):
        return await build_setup_embed(tournament, guild)
    if phase == TournamentPhase.DRAFT:
        return await build_draft_embed(tournament, guild)
    if phase == TournamentPhase.TEAMS:
        return await build_teams_embed(tournament, guild)
    # Skip TEAMS phase - go directly to bracket phases
    elif phase == TournamentPhase.QUALIFIERS:
        return await build_qualifiers_embed(tournament, guild)
    elif phase == TournamentPhase.SEMIFINALS:
        return await build_semifinals_embed(tournament, guild)
    elif phase == TournamentPhase.FINAL:
        return await build_final_embed(tournament, guild)
    elif phase == TournamentPhase.COMPLETE:
        return await build_winner_embed(tournament, guild)
    else:
        return discord.Embed(title="Ошибка", color=discord.Color.red())
