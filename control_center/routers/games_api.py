"""Control Center: read-only game parameters, explicit availability only.
Existing catalog and permission/CSRF dependencies are retained.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool

from control_center import rbac
from control_center.auth import PanelUser, require_perm, verify_csrf
from storage.db import get_pool

router = APIRouter(prefix="/api/games", tags=["games"])


class GameBody(BaseModel):
    # Do not silently accept old clients attempting to update payout inputs.
    model_config = ConfigDict(extra="forbid")
    is_active: StrictBool


def _ser(r: dict[str, Any]) -> dict[str, Any]:
    return {k: r[k] for k in (
        "id", "command_name", "name", "description", "category",
        "difficulty", "min_bet", "max_bet", "multiplier",
        "is_pvp", "is_pve", "is_active",
    ) if k in r}


@router.get("/minigames")
async def list_games(
    include_inactive: bool = False,
    user: PanelUser = Depends(require_perm(rbac.PERM_SETTINGS_VIEW)),
) -> dict[str, Any]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        if include_inactive:
            rows = await conn.fetch(
                "SELECT * FROM minigames ORDER BY category, name")
        else:
            rows = await conn.fetch(
                "SELECT * FROM minigames WHERE is_active = TRUE"
                " ORDER BY category, name")
    return {"games": [_ser(dict(r)) for r in rows]}


@router.put("/minigames/{game_id}")
async def update_game(
    game_id: str,
    body: GameBody,
    user: PanelUser = Depends(require_perm("games.manage")),
    _csrf: None = Depends(verify_csrf),
) -> dict[str, Any]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "UPDATE minigames SET is_active = $1 WHERE id = $2 RETURNING *",
            body.is_active, game_id,
        )
    if row is None:
        raise HTTPException(404, "game not found")
    return {"game": _ser(dict(row))}
