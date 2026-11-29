"""Shared per-tournament asyncio locks для BR.

Единый реестр: публикация комнат, ввод результатов, отмена,
публикация итогов, reconciliation — все сериализуются по
(guild_id, channel_id, tournament_id).
"""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models.br_tournament import BRTournament

_BR_LOCKS: dict[str, asyncio.Lock] = {}


def get_br_lock_key(guild_id: int, channel_id: int, tid: str) -> asyncio.Lock:
    return _BR_LOCKS.setdefault(f"{guild_id}:{channel_id}:{tid}",
                                asyncio.Lock())


def get_br_lock(tournament: "BRTournament") -> asyncio.Lock:
    return get_br_lock_key(tournament.guild_id, tournament.channel_id,
                           tournament.id)
