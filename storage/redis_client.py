"""Bounded optional Redis cache; PostgreSQL remains authoritative."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from config import REDIS_URL

_redis_client: Optional[Any] = None
_lock = asyncio.Lock()
# These limits apply to this process, not the entire deployment.
_MAX_CONNECTIONS = 16
_SOCKET_TIMEOUT = 2.0
_CONNECT_TIMEOUT = 2.0
_CALL_TIMEOUT = 3.0


async def get_redis():
    """Create lazily, without network I/O. Missing configuration is disabled."""
    global _redis_client
    if not REDIS_URL:
        return None
    async with _lock:
        if _redis_client is None:
            try:
                import redis.asyncio as redis
                _redis_client = redis.from_url(
                    REDIS_URL, encoding="utf-8", decode_responses=True,
                    max_connections=_MAX_CONNECTIONS,
                    socket_timeout=_SOCKET_TIMEOUT,
                    socket_connect_timeout=_CONNECT_TIMEOUT,
                    retry_on_timeout=False, health_check_interval=30,
                )
            except Exception:
                return None
        return _redis_client


async def set_cache(key: str, value: Any, ttl: int = 300) -> bool:
    """Preserve the existing serialization contract, including booleans."""
    if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl <= 0:
        return False
    try:
        client = await get_redis()
        if client is None:
            return False
        if isinstance(value, (dict, list, bool)):
            value = json.dumps(value)
        await asyncio.wait_for(client.set(key, value, ex=ttl), _CALL_TIMEOUT)
        return True
    except Exception:
        return False


async def get_cache(key: str) -> Optional[Any]:
    try:
        client = await get_redis()
        if client is None:
            return None
        value = await asyncio.wait_for(client.get(key), _CALL_TIMEOUT)
        if value:
            try:
                return json.loads(value)
            except (json.JSONDecodeError, TypeError):
                return value
        return None
    except Exception:
        return None


async def delete_cache(key: str) -> bool:
    try:
        client = await get_redis()
        if client is None:
            return False
        await asyncio.wait_for(client.delete(key), _CALL_TIMEOUT)
        return True
    except Exception:
        return False


async def set_leaderboard(guild_id: int, leaderboard_type: str, data: list, ttl: int = 60) -> bool:
    return await set_cache(f"leaderboard:{guild_id}:{leaderboard_type}", data, ttl)


async def get_leaderboard(guild_id: int, leaderboard_type: str) -> Optional[list]:
    return await get_cache(f"leaderboard:{guild_id}:{leaderboard_type}")


async def set_minigame_session(session_id: str, data: dict, ttl: int = 300) -> bool:
    return await set_cache(f"minigame_session:{session_id}", data, ttl)


async def get_minigame_session(session_id: str) -> Optional[dict]:
    return await get_cache(f"minigame_session:{session_id}")


async def delete_minigame_session(session_id: str) -> bool:
    return await delete_cache(f"minigame_session:{session_id}")


async def set_cooldown(guild_id: int, user_id: int, command: str, ttl: int) -> bool:
    return await set_cache(f"cooldown:{guild_id}:{user_id}:{command}", True, ttl)


async def get_cooldown(guild_id: int, user_id: int, command: str) -> bool:
    # Legacy optional cache semantics. Never use as the sole financial guard.
    return await get_cache(f"cooldown:{guild_id}:{user_id}:{command}") is not None


async def close_redis() -> None:
    global _redis_client
    async with _lock:
        client, _redis_client = _redis_client, None
        if client is not None:
            close = getattr(client, "aclose", None) or client.close
            await asyncio.wait_for(close(), _CALL_TIMEOUT)
