"""Админ-API: статистика, kill-switch, ссылка-приглашение."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..config import SETTINGS

router = APIRouter(prefix="/api/admin")


async def require_admin(x_admin_token: str | None = Header(default=None)) -> None:
    if not SETTINGS.admin_token or x_admin_token != SETTINGS.admin_token:
        raise HTTPException(status_code=403, detail="forbidden")


@router.get("/stats", dependencies=[Depends(require_admin)])
async def stats() -> dict[str, Any]:
    users_total = await db.fetch_val("SELECT count(*) FROM presence.users")
    users_enabled = await db.fetch_val(
        "SELECT count(*) FROM presence.users WHERE enabled = true"
    )
    users_active = await db.fetch_val(
        "SELECT count(*) FROM presence.users WHERE status = 'active' AND session_at IS NOT NULL"
    )
    users_error = await db.fetch_val(
        "SELECT count(*) FROM presence.users WHERE status = 'error'"
    )
    templates = await db.fetch_all(
        """SELECT template_id, count(*) AS installs
           FROM presence.users GROUP BY template_id"""
    )
    clicks = await db.fetch_all(
        """SELECT template_id, count(*) AS clicks
           FROM presence.events WHERE kind = 'click' GROUP BY template_id"""
    )
    publish_errors = await db.fetch_all(
        """SELECT last_error, count(*) AS n
           FROM presence.users WHERE last_error IS NOT NULL
           GROUP BY last_error ORDER BY n DESC LIMIT 10"""
    )
    return {
        "users_total": int(users_total or 0),
        "users_enabled": int(users_enabled or 0),
        "users_active": int(users_active or 0),
        "users_error": int(users_error or 0),
        "templates": {r["template_id"]: int(r["installs"]) for r in templates},
        "clicks": {r["template_id"] or "unknown": int(r["clicks"]) for r in clicks},
        "errors": {r["last_error"]: int(r["n"]) for r in publish_errors},
        "kill_switch": await db.kv_get("kill_switch", SETTINGS.kill_switch),
        "invite_url": await db.kv_get("invite_url"),
        "invite_uses": await db.kv_get("invite_uses"),
        "invite_joins_total": await db.kv_get("invite_joins_total", 0),
        "worker": {
            "kill_switch": await db.kv_get("kill_switch", SETTINGS.kill_switch),
            "last_tick": await db.kv_get("worker_last_tick"),
        },
    }


class KillSwitchBody(BaseModel):
    enabled: bool


@router.post("/kill-switch", dependencies=[Depends(require_admin)])
async def kill_switch(body: KillSwitchBody) -> dict:
    await db.kv_set("kill_switch", body.enabled)
    return {"ok": True, "kill_switch": body.enabled}


class InviteBody(BaseModel):
    invite_url: str = Field(min_length=10, max_length=300)


@router.put("/invite-url", dependencies=[Depends(require_admin)])
async def set_invite_url(body: InviteBody) -> dict:
    url = body.invite_url.strip()
    if not url.startswith("https://discord.gg/") and not url.startswith("https://discord.com/invite/"):
        raise HTTPException(status_code=400, detail="invite_url_must_be_discord_invite")
    await db.kv_set("invite_url", url)
    return {"ok": True}


@router.get("/invite-url", dependencies=[Depends(require_admin)])
async def get_invite_url() -> dict:
    return {"invite_url": await db.kv_get("invite_url")}
