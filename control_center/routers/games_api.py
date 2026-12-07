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
    from services import game_rules
    out = {k: r[k] for k in (
        "id", "command_name", "name", "description", "category",
        "difficulty", "min_bet", "max_bet", "multiplier",
        "is_pvp", "is_pve", "is_active",
    ) if k in r}
    # I8.7/G3: авторитетные коэффициенты и лимиты — read-only оверлей
    # поверх каталога. Вне состава G3 — retired (выведена из эксплуатации).
    rule = game_rules.RULES.get(out.get("id"))
    if rule is not None:
        out["rules_version"] = game_rules.RULES_VERSION
        out["g3_max_bet"] = rule.max_bet
        out["gross_percent"] = rule.gross_percent
        out["rtp"] = rule.rtp
        out["g3_min_bet"] = game_rules.MIN_BET
        out["retired"] = False
    else:
        out["retired"] = True
    return out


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
    # I8.7: реактивация игр вне состава G3 запрещена — их команды
    # и сессии выведены из эксплуатации.
    from services import game_rules
    if body.is_active and game_id not in game_rules.RULES:
        raise HTTPException(409, "game is retired (outside G3 set)")
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "UPDATE minigames SET is_active = $1 WHERE id = $2 RETURNING *",
            body.is_active, game_id,
        )
    if row is None:
        raise HTTPException(404, "game not found")
    return {"game": _ser(dict(row))}
