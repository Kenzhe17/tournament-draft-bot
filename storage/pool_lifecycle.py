"""Conservative pool config checks, and cancellation-safe disposal."""
from __future__ import annotations
import asyncio
import os


def pool_options() -> dict:
    defaults = {"PG_POOL_MIN": 2, "PG_POOL_MAX": 10,
                "PG_COMMAND_TIMEOUT": 30, "PG_POOL_MAX_INACTIVE": 300,
                "PG_CONNECT_TIMEOUT": 10}
    values = {}
    for name, default in defaults.items():
        raw = os.getenv(name, "")
        try:
            values[name] = int(raw or default)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid integer setting: {name}") from None
    lo, hi = values["PG_POOL_MIN"], values["PG_POOL_MAX"]
    if not 0 <= lo <= hi or hi < 1:
        raise ValueError("Require 0 <= PG_POOL_MIN <= PG_POOL_MAX and max >= 1")
    if values["PG_COMMAND_TIMEOUT"] <= 0 or values["PG_CONNECT_TIMEOUT"] <= 0:
        raise ValueError("PostgreSQL timeouts must be positive")
    if values["PG_POOL_MAX_INACTIVE"] < 0:
        raise ValueError("PG_POOL_MAX_INACTIVE must be non-negative")
    return dict(min_size=lo, max_size=hi,
                command_timeout=values["PG_COMMAND_TIMEOUT"],
                max_inactive_connection_lifetime=values["PG_POOL_MAX_INACTIVE"],
                timeout=values["PG_CONNECT_TIMEOUT"])


async def dispose_pool(pool, timeout: float = 15.0) -> None:
    """Bound shutdown; terminate only on failed/cancelled graceful close."""
    try:
        await asyncio.wait_for(pool.close(), timeout)
    except BaseException:
        pool.terminate()
        raise
