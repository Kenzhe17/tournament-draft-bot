"""Профиль игрока 3.0 — компактный Components V2 (r!z3 CLASSIC).

Собирает данные через services.profile_card.collect_profile_data
(тот же источник, что у старой PNG-карточки) и рисует нативный
CV2-профиль: ник — единственный заголовок, аватар — Thumbnail
справа, ELO — главный числовой показатель, XP — полосой из
10 сегментов. Кнопка «Подробная статистика» открывает ephemeral
карточку того игрока, чей профиль показан (persistent DynamicItem).
"""

import logging

import discord
from discord.utils import escape_markdown

from utils.design.layouts import DesignView

logger = logging.getLogger(__name__)

_PROFILE_STATS_RE = r"profstats:(?P<gid>\d+):(?P<uid>\d+)"


def _default_stats(guild_id: int, user_id: int, display_name: str):
    """Пустая запись статистики для новых пользователей профиля."""
    from models.player_stats import PlayerStats

    return PlayerStats(
        guild_id=guild_id,
        user_id=user_id,
        name=display_name,
        elo=1000,
        wins=0,
        finals=0,
        games=0,
        current_streak=0,
        best_win_streak=0,
        best_loss_streak=0,
        total_kills=0,
        total_deaths=0,
        best_match_kills=0,
        total_elo_change=0,
        last_elo_change=0,
        xp=0,
        level=1,
        xp_to_next_level=250,
        total_earnings=0,
        tournament_participations=0,
        description="",
    )


def _esc(text) -> str:
    """Экранирование Discord Markdown для пользовательских строк.

    escape_markdown не трогает ``<``/``>`` — экранируем их сами,
    чтобы ``<@id>``/``<#id>`` в нике не превратились в mention.
    """
    return (
        escape_markdown(str(text))
        .replace("<", "\\<")
        .replace(">", "\\>")
    )


def _fmt_delta(delta: int) -> str:
    """+30 / −15 — знак изменения ELO."""
    if delta > 0:
        return f"+{delta}"
    if delta < 0:
        return f"−{abs(delta)}"
    return "0"


def _fmt_num(n) -> str:
    """Целое с разделителем тысяч (узкий неразрывный пробел)."""
    try:
        return f"{int(n):,}".replace(",", " ")
    except (TypeError, ValueError):
        return str(n)


def _fmt_ratio(value) -> str:
    """Число без хвостовых нулей: 5.04 / 1.5 / 60."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    if f == int(f):
        return str(int(f))
    return f"{f:.2f}".rstrip("0").rstrip(".")


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return few
    return many


def _streak_text(streak: int) -> str:
    if streak > 0:
        return f"{streak} {_plural(streak, 'победа', 'победы', 'побед')}"
    if streak < 0:
        n = abs(streak)
        return f"{n} {_plural(n, 'поражение', 'поражения', 'поражений')}"
    return "—"


def _avatar_url(user) -> str | None:
    """URL аватара с fallback на дефолтный (display_avatar никогда
    не бывает None — для пользователей без аватара отдаёт default)."""
    try:
        avatar = user.display_avatar
        return avatar.url if avatar else None
    except Exception:
        logger.debug("Avatar url unavailable", exc_info=True)
        return None


def _xp_bar(xp, xp_next) -> str:
    """Полоса прогресса XP из 10 сегментов. xp_next<=0 — без
    деления на ноль: уровень считается максимальным."""
    try:
        xp_f = float(xp or 0)
        nxt_f = float(xp_next or 0)
    except (TypeError, ValueError):
        xp_f, nxt_f = 0.0, 0.0
    if nxt_f <= 0:
        return "▰" * 10
    frac = min(1.0, max(0.0, xp_f / nxt_f))
    filled = round(frac * 10)
    return "▰" * filled + "▱" * (10 - filled)


def _wr_bar(winrate) -> str:
    """Полоса Win Rate из 10 сегментов (0–100)."""
    try:
        wr = min(100.0, max(0.0, float(winrate or 0)))
    except (TypeError, ValueError):
        wr = 0.0
    filled = round(wr / 10)
    return "▰" * filled + "▱" * (10 - filled)


def _personal_lines(data: dict) -> list[str]:
    """Персональный блок: только заполненные поля — без
    «Описание: Не указано» и пустых дат/партнёров."""
    lines: list[str] = []
    description = (data.get("description") or "").strip()
    if description:
        lines.append(_esc(description))
    birthday = (data.get("birthday") or "").strip()
    if birthday:
        lines.append(f"🎂 {_esc(birthday)}")
    partner = (data.get("partner") or "").strip()
    if partner:
        lines.append(f"💍 {_esc(partner)}")
    return lines


def _profile_blocks(data: dict) -> list[str]:
    """Текстовые блоки основной карточки: ранг/уровень → ELO → XP →
    статы → экономика. Разделители между блоками — нативные
    discord.ui.Separator через view.sep(), не текстовые линии."""
    from config import get_emoji

    elo = data.get("elo", 0)
    elo_delta = data.get("last_elo_change") or 0
    last_match = data.get("last_match_date")
    last_match_text = (last_match.strftime("%d.%m.%Y")
                       if hasattr(last_match, "strftime") else "")
    xp = data.get("xp", 0)
    xp_next = data.get("xp_to_next_level", 0)
    xp_text = (f"{_fmt_num(xp)} / {_fmt_num(xp_next)} XP"
               if xp_next else "MAX")

    top = [
        f"{_esc(data.get('rank_name', '—'))} · Уровень {data.get('level', 1)}",
        f"**{_fmt_num(elo)} ELO** `{_fmt_delta(elo_delta)}`",
        *( [f"Последний матч : {last_match_text}"] if last_match_text else [] ),
        _xp_bar(xp, xp_next),
        xp_text,
    ]
    top += _personal_lines(data)

    return [
        "\n".join(top),
        (f"{_fmt_ratio(data.get('skill_rating', 0))} SR · "
         f"{_fmt_ratio(data.get('kd', 0))} K/D · "
         f"{_fmt_ratio(data.get('winrate', 0))}% WR"),
        (f"{_fmt_num(data.get('matches', 0))} "
         f"{_plural(data.get('matches', 0), 'матч', 'матча', 'матчей')} · "
         f"{_fmt_num(data.get('wins', 0))} "
         f"{_plural(data.get('wins', 0), 'победа', 'победы', 'побед')} · "
         f"{_fmt_num(data.get('losses', 0))} "
         f"{_plural(data.get('losses', 0), 'поражение', 'поражения', 'поражений')}"),
        (f"{_fmt_ratio(data.get('avg_kills', 0))} AVG Kills · "
         f"{_fmt_num(data.get('max_kills', 0))} Max Kills"),
        (f"{get_emoji('money') or '💰'} {_fmt_num(data.get('balance', 0))} · "
         f"{get_emoji('star') or '⭐'} {data.get('reputation', 0)} REP · "
         f"{get_emoji('sword') or '🎒'} {_fmt_num(data.get('items', 0))}"),
    ]


async def build_profile_layout(
    guild: discord.Guild, user: discord.User
) -> DesignView:
    """CV2-профиль игрока 3.0: ник — заголовок, аватар справа,
    ELO — главный показатель, кнопка подробной статистики."""
    from services.profile_card import collect_profile_data

    data = await collect_profile_data(guild, user)
    name = _esc(data["name"])
    blocks = _profile_blocks(data)

    view = DesignView(title=name, timeout=180)

    avatar_url = _avatar_url(user)
    if avatar_url:
        view.component(
            discord.ui.Section(
                discord.ui.TextDisplay(content=blocks[0]),
                accessory=discord.ui.Thumbnail(media=avatar_url),
            )
        )
    else:
        view.text(blocks[0])

    view.sep()
    for block in blocks[1:4]:
        view.text(block)
    view.sep()
    view.text(blocks[4])

    view.row(
        discord.ui.Button(
            label="Подробная статистика",
            style=discord.ButtonStyle.secondary,
            custom_id=f"profstats:{guild.id}:{user.id}",
        )
    )
    return view


async def build_profile_stats_layout(
    guild: discord.Guild, user
) -> DesignView:
    """Ephemeral-карточка подробной статистики игрока."""
    from services.profile_card import collect_profile_data

    data = await collect_profile_data(guild, user)
    name = _esc(data["name"])

    matches = data.get("matches", 0)
    wins = data.get("wins", 0)
    losses = data.get("losses", 0)
    winrate = data.get("winrate", 0)

    body = "\n".join([
        (f"Матчи: {_fmt_num(matches)} · Победы: {_fmt_num(wins)} · "
         f"Поражения: {_fmt_num(losses)}"),
        f"Win Rate: {_fmt_ratio(winrate)}%\n{_wr_bar(winrate)}",
        (f"Убийства: {_fmt_num(data.get('kills', 0))} · "
         f"Смерти: {_fmt_num(data.get('deaths', 0))} · "
         f"K/D: {_fmt_ratio(data.get('kd', 0))}"),
        (f"AVG Kills: {_fmt_ratio(data.get('avg_kills', 0))} · "
         f"Max Kills: {_fmt_num(data.get('max_kills', 0))}"),
        f"Skill Rating: {_fmt_ratio(data.get('skill_rating', 0))}",
        f"Финалы: {_fmt_num(data.get('finals', 0))}",
        f"Текущая серия: {_streak_text(data.get('current_streak', 0))}",
        (f"Лучшая серия побед: {_fmt_num(data.get('best_win_streak', 0))} · "
         f"Лучшая серия поражений: "
         f"{_fmt_num(data.get('best_loss_streak', 0))}"),
    ])

    view = DesignView(title=name, timeout=None)
    avatar_url = _avatar_url(user)
    if avatar_url:
        view.component(
            discord.ui.Section(
                discord.ui.TextDisplay(content=body),
                accessory=discord.ui.Thumbnail(media=avatar_url),
            )
        )
    else:
        view.text(body)
    return view


async def handle_profile_stats(
    interaction: discord.Interaction, guild_id: int, user_id: int
) -> None:
    """«Подробная статистика»: ephemeral-карточка игрока из
    исходного профиля — не нажавшего пользователя.

    ACK до любых сетевых запросов: defer(ephemeral) сразу после
    проверки guild context, затем fetch member/user и сбор данных.
    Исходная публичная карточка не редактируется."""
    guild = interaction.guild or interaction.client.get_guild(guild_id)
    if guild is None or guild.id != guild_id:
        await _ephemeral(interaction, "Сервер профиля недоступен.")
        return
    # Ранний ACK: у Discord 3с на первый ответ, а fetch_member /
    # fetch_user / collect_profile_data — сетевые запросы.
    if not interaction.response.is_done():
        await interaction.response.defer(ephemeral=True, thinking=True)
    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except Exception:
            member = None
    user = member
    if user is None:
        try:
            user = await interaction.client.fetch_user(user_id)
        except Exception:
            user = None
    if user is None:
        await _ephemeral(interaction, "Игрок не найден.")
        return
    try:
        layout = await build_profile_stats_layout(guild, user)
    except Exception:
        logger.exception("profile stats build failed user=%s", user_id)
        await _ephemeral(interaction, "Не удалось загрузить статистику.")
        return
    try:
        await interaction.followup.send(
            view=layout,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except Exception:
        logger.exception("profile stats send failed user=%s", user_id)


async def _ephemeral(interaction: discord.Interaction, text: str) -> None:
    kwargs = {"ephemeral": True,
              "allowed_mentions": discord.AllowedMentions.none()}
    if interaction.response.is_done():
        await interaction.followup.send(text, **kwargs)
    else:
        await interaction.response.send_message(text, **kwargs)


class ProfileStatsButton(
    discord.ui.DynamicItem[discord.ui.Button], template=_PROFILE_STATS_RE
):
    """Persistent dispatch «Подробная статистика» — работает после
    рестарта по custom_id profstats:<guild>:<user>."""

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        guild_id = int(match.group("gid"))
        user_id = int(match.group("uid"))
        button = discord.ui.Button(
            label="Подробная статистика",
            style=discord.ButtonStyle.secondary,
            custom_id=item.custom_id,
        )

        async def callback(inter: discord.Interaction) -> None:
            await handle_profile_stats(inter, guild_id, user_id)

        button.callback = callback
        return cls(button)
