"""Editor Auto-switch API: правила автоматического применения пресетов.

GET /api/editor/autoswitch — настройки (session, без member-check — как
                          чтение пресетов).
PUT /api/editor/autoswitch — сохранить (member: автоматизация может
                          инициировать публикации).

Переключение выполняет worker через editor_autoswitch.maybe_switch —
здесь только CRUD настроек и валидация ссылок на пресеты.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .. import editor_autoswitch
from .editor import (
    _json_body,
    _rate_limited,
    _require_member,
    _require_session,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["editor-autoswitch"])


@router.get("/api/editor/autoswitch")
async def autoswitch_get(request: Request) -> JSONResponse:
    if await _rate_limited(request, "autoswitch-read", 60):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    try:
        settings = await editor_autoswitch.get_settings(discord_id)
    except Exception:  # noqa: BLE001
        logger.exception("autoswitch get failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    return JSONResponse(settings)


@router.put("/api/editor/autoswitch")
async def autoswitch_put(request: Request) -> JSONResponse:
    if await _rate_limited(request, "autoswitch-write", 30):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_member(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body
    try:
        settings = await editor_autoswitch.save_settings(discord_id, body)
    except editor_autoswitch.AutoswitchError as exc:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    except Exception:  # noqa: BLE001
        logger.exception("autoswitch save failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    return JSONResponse(settings)
