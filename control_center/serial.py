"""Snowflake-safe JSON serialization for Control Center API responses.

Discord IDs (user_id, guild_id, channel_id, role_id, actor_id, …) are
19-digit integers that exceed JS Number.MAX_SAFE_INTEGER. They must be
serialized as strings end-to-end: PostgreSQL bigint → Python int →
JSON string → TypeScript string. This module provides the single
boundary helper used by all panel routers.

Rules:
- Keys in ``ID_KEYS`` (or ending in ``_id``) holding an int are
  converted to ``str``.
- Any int with absolute value > 2**53 is stringified regardless of
  key — a safety net for IDs we did not enumerate.
- Recurses through dicts and lists. Tuples/sets are not expected in
  API payloads and are left untouched.
"""

from __future__ import annotations

from typing import Any

# Discord-ID-bearing field names seen across panel endpoints.
ID_KEYS = frozenset({
    "user_id", "guild_id", "actor_id", "target_id", "reporter_id",
    "organizer_id", "spouse_id", "updated_by", "resolved_by",
    "created_by", "owner_id", "role_id", "channel_id", "discord_id",
    "entity_id", "subject_id", "player_id", "member_id",
})

_SAFE_INT = 2**53 - 1


def _is_id_key(key: str) -> bool:
    return key in ID_KEYS or key.endswith("_id")


def _conv(key: str, value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if _is_id_key(key) or abs(value) > _SAFE_INT:
            return str(value)
        return value
    return value


def ser_ids(obj: Any) -> Any:
    """Recursively stringify Discord snowflakes in an API payload."""
    if isinstance(obj, dict):
        return {k: ser_ids(_conv(str(k), v)) if not isinstance(v, (dict, list))
                else ser_ids(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [ser_ids(v) for v in obj]
    return obj
