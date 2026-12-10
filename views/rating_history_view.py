"""Личная история ELO / SR для карточки лидерборда.

ELO берётся из реальных изменений match_history. SR на каждом
сохранённом матче восстанавливается той же формулой PlayerStats.skill_rating
из агрегатов kills/deaths/games до и после этого матча.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import discord

from models.player_stats import calculate_sr
from storage.match_history_store import match_history_store
from storage.player_stats_store import player_stats_store
from utils.design.layouts import DesignView


def _date_label(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%d.%m.%Y")
    return "дата не указана"


def _signed(value: Any) -> str:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return "0"
    if number > 0:
        return f"+{number}"
    if number < 0:
        return f"−{abs(number)}"
    return "0"


async def build_rating_history_view(
    guild: discord.Guild,
    user: discord.Member | discord.User,
) -> discord.ui.LayoutView:
    """Последние 10 матчей участника с ELO delta и SR после каждого матча."""
    stats = await player_stats_store.get(guild.id, user.id)
    history = await match_history_store.get_user_history(
        guild.id, user.id, limit=10)
    history = list(reversed(history))  # хранилище возвращает новые → старые

    view = DesignView(title="◜ история ELO / SR", timeout=180.0)
    avatar = getattr(user, "display_avatar", None)
    avatar_url = getattr(avatar, "url", None) if avatar else None

    if stats is None:
        view.text("История рейтинга пока недоступна.")
        return view

    current_elo = int(getattr(stats, "elo", 0) or 0)
    current_sr = float(getattr(stats, "skill_rating", 0) or 0)
    summary = (
        f"текущие значения : **{current_elo} ELO** · "
        f"**SR {current_sr:.1f}**"
    )
    if avatar_url:
        view.section_text(summary, thumbnail=avatar_url)
    else:
        view.text(summary)
    view.sep()

    if not history:
        view.text("Сохранённых матчей пока нет.")
        return view

    history_kills = sum(
        max(0, int(getattr(match, "kills", 0) or 0))
        for match in history
    )
    history_deaths = sum(
        max(0, int(getattr(match, "deaths", 0) or 0))
        for match in history
    )
    history_elo_delta = sum(
        int(getattr(match, "elo_change", 0) or 0)
        for match in history
    )

    # Текущие агрегаты служат точной отправной точкой для последних
    # сохранённых матчей. Неизвестные старые матчи не реконструируются.
    games = max(0, int(getattr(stats, "games", 0) or 0) - len(history))
    kills = max(
        0, int(getattr(stats, "total_kills", 0) or 0) - history_kills)
    deaths = max(
        0, int(getattr(stats, "total_deaths", 0) or 0) - history_deaths)
    elo = current_elo - history_elo_delta

    view.text("-# последние сохранённые матчи · от старых к новым")
    lines: list[str] = []
    for index, match in enumerate(history, start=1):
        games += 1
        kills += max(0, int(getattr(match, "kills", 0) or 0))
        deaths += max(0, int(getattr(match, "deaths", 0) or 0))
        delta = int(getattr(match, "elo_change", 0) or 0)
        elo += delta
        sr = calculate_sr(kills, deaths, games)
        lines.append(
            f"**{index:02d}. {_date_label(getattr(match, 'date', None))}**\n"
            f"{_signed(delta)} ELO · SR {sr:.1f} · "
            f"{int(getattr(match, 'kills', 0) or 0)}K / "
            f"{int(getattr(match, 'deaths', 0) or 0)}D"
        )
    view.text("\n\n".join(lines))
    view.sep()
    view.text(f"-# показано матчей : {len(history)}")
    return view
