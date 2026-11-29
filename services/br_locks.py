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


_ROLE_LOCKS: dict[int, asyncio.Lock] = {}


def get_guild_role_lock(guild_id: int) -> asyncio.Lock:
    """Сериализация role-операций BR внутри одного guild.

    Per-tournament lock не защищает общую роль уведомлений при
    двух одновременных BR на одном сервере (разные каналы →
    разные tournament locks). Порядок захвата всегда
    tournament → guild, чтобы не было deadlock.
    """
    return _ROLE_LOCKS.setdefault(int(guild_id), asyncio.Lock())
