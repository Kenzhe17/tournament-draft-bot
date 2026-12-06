"""Управление активностью: смена шаблона, текст, вкл/выкл, удаление данных."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .. import catalog, db, presence, session
from ..config import SETTINGS, base_path
from .public import require_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/user", dependencies=[Depends(require_user)])


class TemplateBody(BaseModel):
    template_id: str = Field(min_length=1, max_length=40)


class TextBody(BaseModel):
    details: str | None = Field(default=None, max_length=128)
    state: str | None = Field(default=None, max_length=128)


class ToggleBody(BaseModel):
    enabled: bool


async def _publish_now(discord_id: str) -> dict:
    user = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
    )
    if user is None:
        raise HTTPException(status_code=404)
    result = await presence.publish_user(dict(user), SETTINGS.public_url)
    return {"ok": result["ok"], "error": result["error"]}


@router.post("/template")
async def set_template(body: TemplateBody, request: Request) -> dict:
    discord_id = await require_user(request)
    if not catalog.exists(body.template_id):
        raise HTTPException(status_code=400, detail="unknown_template")
    await db.execute(
        "UPDATE presence.users SET template_id = $2, updated_at = now() WHERE discord_id = $1",
        discord_id,
        body.template_id,
    )
    enabled_row = await db.fetch_one(
        "SELECT enabled FROM presence.users WHERE discord_id = $1", discord_id
    )
    if enabled_row and enabled_row["enabled"]:
        result = await _publish_now(discord_id)
    else:
        result = {"ok": True, "error": None}
    return {"ok": True, **result}


@router.post("/text")
async def set_text(body: TextBody, request: Request) -> dict:
    discord_id = await require_user(request)
    details = (body.details or "").strip()[:128] or None
    state = (body.state or "").strip()[:128] or None
    await db.execute(
        """UPDATE presence.users
           SET details_override = $2, state_override = $3, updated_at = now()
           WHERE discord_id = $1""",
        discord_id,
        details,
        state,
    )
    enabled_row = await db.fetch_one(
        "SELECT enabled FROM presence.users WHERE discord_id = $1", discord_id
    )
    if enabled_row and enabled_row["enabled"]:
        result = await _publish_now(discord_id)
    else:
        result = {"ok": True, "error": None}
    return {"ok": True, **result}


@router.post("/toggle")
async def toggle(body: ToggleBody, request: Request) -> dict:
    discord_id = await require_user(request)
    if body.enabled:
        await db.execute(
            "UPDATE presence.users SET enabled = true, status = 'active', updated_at = now() WHERE discord_id = $1",
            discord_id,
        )
        result = await _publish_now(discord_id)
        return {"ok": result["ok"], "error": result["error"]}
    await presence.disable_user(discord_id)
    return {"ok": True, "error": None}


@router.post("/revoke")
async def revoke(request: Request) -> dict:
    """Отозвать доступ и удалить все данные пользователя."""
    discord_id = await require_user(request)
    await presence.delete_user_data(discord_id)
    from fastapi.responses import JSONResponse

    resp = JSONResponse({"ok": True})
    resp.delete_cookie(session.COOKIE_NAME, path=base_path() or "/")
    return resp
