"""Монохромные манга-иллюстрации турнирных карточек (Minimal Manga).

Одна серия из пяти баннеров 1200x320 в assets/tournament/:

- tourney_register.png — регистрация (соревнование, старт);
- tourney_random.png   — режим Random (кости, распределение);
- tourney_draft.png    — драфт (скрещённые катаны, выбор);
- tourney_rooms.png    — игровые комнаты (арена);
- tourney_final.png    — завершение (кубок, финал).

Иллюстрация — часть карточки: встраивается в Container как
MediaGallery первым компонентом через embed._top_media
(см. utils/design/adapter.compose). Файл прикрепляется к
сообщению при создании и при edit — только если вложение
с нужным именем отсутствует или устарело (как utils/banner).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import discord

if TYPE_CHECKING:
    from models.tournament import Tournament

_DIR = Path(__file__).resolve().parents[1] / "assets" / "tournament"

REGISTER = "tourney_register.png"
RANDOM = "tourney_random.png"
DRAFT = "tourney_draft.png"
ROOMS = "tourney_rooms.png"
FINAL = "tourney_final.png"

_ALL = (REGISTER, RANDOM, DRAFT, ROOMS, FINAL)


def _path(filename: str) -> Path:
    return _DIR / filename


def available(filename: str) -> bool:
    return filename in _ALL and _path(filename).exists()


def art_file(filename: str) -> discord.File | None:
    """discord.File для attachment:// (None — файла нет на диске)."""
    if available(filename):
        return discord.File(str(_path(filename)), filename=filename)
    return None


def stage_art(tournament: "Tournament") -> str | None:
    """Имя файла иллюстрации для текущей стадии турнира.

    SETUP/RULES_VOTING: registration (random-режим — своя
    иллюстрация распределения). DRAFT/TEAMS — иллюстрация
    соответствующего формирования. QUALIFIERS/SEMIFINALS/
    FINAL — арена. COMPLETE — финал.
    """
    from models.tournament import (
        FormationMode,
        TournamentPhase,
    )

    phase = tournament.phase
    if phase in (TournamentPhase.SETUP, TournamentPhase.RULES_VOTING):
        if tournament.formation_mode == FormationMode.RANDOM:
            return RANDOM
        return REGISTER
    if phase == TournamentPhase.DRAFT:
        return DRAFT
    if phase == TournamentPhase.TEAMS:
        if tournament.formation_mode == FormationMode.RANDOM:
            return RANDOM
        return DRAFT
    if phase in (
        TournamentPhase.QUALIFIERS,
        TournamentPhase.SEMIFINALS,
        TournamentPhase.FINAL,
    ):
        return ROOMS
    if phase == TournamentPhase.COMPLETE:
        return FINAL
    return REGISTER


def media_for(tournament: "Tournament") -> str | None:
    """attachment://-URL иллюстрации стадии (None — нет файла)."""
    filename = stage_art(tournament)
    if filename and available(filename):
        return f"attachment://{filename}"
    return None


def file_for(tournament: "Tournament") -> discord.File | None:
    """discord.File иллюстрации стадии для send(file=...)."""
    filename = stage_art(tournament)
    if filename:
        return art_file(filename)
    return None


# ---------------------------------------------------------------------------
# Карточки игровых комнат (services/room_publisher) — всегда арена.
# ---------------------------------------------------------------------------

ROOM_MEDIA = f"attachment://{ROOMS}"


def room_file() -> discord.File | None:
    return art_file(ROOMS)


def room_edit_attachments(message) -> list[discord.File] | None:
    """Вложения для edit карточки комнаты: None — уже есть,
    [file] — прикрепить/заменить, None — файла нет на диске."""
    if not available(ROOMS):
        return None
    if has_art(message, ROOMS):
        return None
    f = art_file(ROOMS)
    return [f] if f is not None else None


def has_art(message, filename: str) -> bool:
    """Вложение с именем иллюстрации уже есть на сообщении."""
    for att in getattr(message, "attachments", None) or []:
        if getattr(att, "filename", "") == filename:
            return True
    return False


def edit_attachments(
    message, tournament: "Tournament"
) -> list[discord.File] | None:
    """Вложения для edit сообщения.

    None — не трогать вложения (нужная иллюстрация уже есть);
    [file] — прикрепить/заменить иллюстрацию (отсутствует,
    устарела или стадия сменилась); [] не возвращаем — при
    отсутствии файла на диске вложения не трогаем.
    """
    filename = stage_art(tournament)
    if not filename or not available(filename):
        return None
    if has_art(message, filename):
        return None
    f = art_file(filename)
    return [f] if f is not None else None
