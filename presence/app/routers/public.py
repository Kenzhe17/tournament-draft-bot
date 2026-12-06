"""Публичные эндпоинты: только редирект «Заглянуть в r!z3» из Rich Presence.

Веб-галерея, редактор и dashboard удалены по финальному ТЗ — вся работа в /status.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from .. import db
from ..config import SETTINGS
from ..worker import _refresh_invite_link

router = APIRouter()


@router.get("/go/{template_id}")
async def go(template_id: str, request: Request, u: str | None = None) -> RedirectResponse:
    """Клик по ссылке в Rich Presence → лог события + редирект на инвайт."""
    discord_id = u if u and u.isdigit() else None
    await db.execute(
        "INSERT INTO presence.events (discord_id, template_id, kind) VALUES ($1, $2, 'click')",
        discord_id,
        template_id,
    )
    target = await _refresh_invite_link() or SETTINGS.public_url
    return RedirectResponse(url=target, status_code=302)
