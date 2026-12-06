"""Внутренние эндпоинты для основного бота и Control Center."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException

from .. import db
from ..config import SETTINGS

router = APIRouter(prefix="/api/internal")


async def require_internal(x_internal_token: str | None = Header(default=None)) -> None:
    if not SETTINGS.internal_token or x_internal_token != SETTINGS.internal_token:
        raise HTTPException(status_code=403, detail="forbidden")


@router.get("/status/{discord_id}", dependencies=[Depends(require_internal)])
async def user_status(discord_id: str) -> dict:
    """Статус presence-подключения пользователя для команды /status в боте."""
    row = await db.fetch_one(
        """SELECT template_id, enabled, status, session_at
           FROM presence.users WHERE discord_id = $1""",
        discord_id,
    )
    if row is None:
        return {"connected": False}
    connected = bool(
        row["enabled"] and row["status"] == "active" and row["session_at"] is not None
    )
    return {
        "connected": connected,
        "template_id": row["template_id"],
        "enabled": bool(row["enabled"]),
        "status": row["status"],
    }
