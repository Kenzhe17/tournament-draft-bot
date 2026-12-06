"""Публичные эндпоинты: каталог, /me, редирект «Заглянуть в r!z3»."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import catalog, db, session, worker
from ..config import SETTINGS

router = APIRouter()


def current_user_id(request: Request) -> str | None:
    return session.read_cookie_value(request.cookies.get(session.COOKIE_NAME))


async def require_user(request: Request) -> str:
    uid = current_user_id(request)
    if not uid:
        raise HTTPException(status_code=401, detail="not_authenticated")
    row = await db.fetch_one(
        "SELECT discord_id FROM presence.users WHERE discord_id = $1", uid
    )
    if row is None:
        raise HTTPException(status_code=401, detail="not_authenticated")
    return uid


@router.get("/api/catalog")
async def get_catalog() -> dict:
    return {
        "templates": catalog.public_list(SETTINGS.public_url),
        "invite_url": await _invite_url(),
        "kill_switch": await db.kv_get("kill_switch", SETTINGS.kill_switch),
    }


async def _invite_url() -> str | None:
    return await worker._refresh_invite_link()


@router.get("/api/me")
async def me(request: Request) -> dict:
    uid = current_user_id(request)
    if not uid:
        return {"authenticated": False}
    row = await db.fetch_one("SELECT * FROM presence.users WHERE discord_id = $1", uid)
    if row is None:
        return {"authenticated": False}
    user = dict(row)
    tpl = catalog.get(user["template_id"])
    return {
        "authenticated": True,
        "discord_id": user["discord_id"],
        "username": user["username"],
        "avatar": user["avatar"],
        "template_id": user["template_id"],
        "details": user["details_override"] or tpl.details,
        "state": user["state_override"] or tpl.state,
        "enabled": bool(user["enabled"]),
        "status": user["status"],
        "last_error": user["last_error"],
        "session_active": user["session_at"] is not None,
        "kill_switch": await db.kv_get("kill_switch", SETTINGS.kill_switch),
    }


@router.get("/go/{template_id}")
async def go(template_id: str, request: Request, u: str | None = None) -> RedirectResponse:
    """Клик по ссылке в Rich Presence → лог + редирект на инвайт."""
    tpl_ok = catalog.exists(template_id)
    discord_id = u if u and u.isdigit() else None
    await db.execute(
        "INSERT INTO presence.events (discord_id, template_id, kind) VALUES ($1, $2, 'click')",
        discord_id,
        template_id if tpl_ok else None,
    )
    target = await _invite_url() or SETTINGS.public_url
    return RedirectResponse(url=target, status_code=302)
