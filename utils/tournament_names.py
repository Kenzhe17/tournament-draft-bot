"""Classic tournament presentation. Never use short names as identity keys."""
from __future__ import annotations

MAX_NICK_LENGTH = 10


def short_nickname(name: str, fallback: str = "Игрок") -> str:
    from utils.cosmetics import clean_tournament_nickname
    return (clean_tournament_nickname(name) or fallback)[:MAX_NICK_LENGTH]


def needs_warning(raw: str) -> bool:
    return len(str(raw or "")) > MAX_NICK_LENGTH


def player_nickname(tournament, stored_name: str, guild_id=None) -> str:
    from utils.cosmetics import display_name_for
    try:
        uid = int(tournament.player_user_ids.get(stored_name) or 0)
    except (TypeError, ValueError):
        uid = 0
    gid = guild_id or tournament.guild_id
    return short_nickname(display_name_for(gid, uid, stored_name) if uid > 0 else stored_name)


def player_display(tournament, stored_name: str, guild_id=None) -> str:
    from utils.cosmetics import format_player_name
    try:
        uid = int(tournament.player_user_ids.get(stored_name) or 0)
    except (TypeError, ValueError):
        uid = 0
    gid = guild_id or tournament.guild_id
    base = player_nickname(tournament, stored_name, gid)
    return format_player_name(gid, uid, base) if gid and uid > 0 else base


def team_display(tournament, idx: int, captain: str) -> str:
    return tournament.team_names.get(idx) or player_nickname(tournament, captain)
