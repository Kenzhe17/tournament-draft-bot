"""Editor Images API: загрузка/список/удаление пользовательских
изображений + публичная отдача файлов для Discord.

POST   /api/editor/images          — upload (multipart, member required)
GET    /api/editor/images          — список своих (session, без member-check)
DELETE /api/editor/images/{id}     — удаление своего (member required)
GET    /api/images/{key}           — публичная отдача (без auth,
                                     только зарегистрированные ключи)

Публичные URL остаются доступными для Discord даже после потери
member-доступа: файл отдаётся по неугадываемому ключу без сессии.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import JSONResponse, Response

from .. import editor_images, image_store
from .editor import _rate_limited, _require_member, _require_session

logger = logging.getLogger(__name__)
router = APIRouter(tags=["editor-images"])


@router.post("/api/editor/images")
async def images_upload(request: Request, file: UploadFile) -> JSONResponse:
    if await _rate_limited(request, "images-upload", 20):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_member(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id

    # Читаем не больше лимита + 1 байт: больший файл отсекается до
    # полной загрузки в память.
    data = await file.read(editor_images.MAX_IMAGE_BYTES + 1)
    try:
        item = await editor_images.upload_image(
            discord_id, data, file.filename
        )
    except editor_images.ImageError as exc:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    except Exception:  # noqa: BLE001
        logger.exception("editor image upload failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    return JSONResponse(item, status_code=201)


@router.get("/api/editor/images")
async def images_list(request: Request) -> JSONResponse:
    if await _rate_limited(request, "images-read", 60):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    try:
        items = await editor_images.list_images(discord_id)
    except Exception:  # noqa: BLE001
        logger.exception("editor images list failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    return JSONResponse({"images": items})


@router.delete("/api/editor/images/{image_id}")
async def images_delete(request: Request, image_id: str) -> JSONResponse:
    if await _rate_limited(request, "images-write", 30):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_member(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    try:
        result = await editor_images.delete_image(discord_id, image_id)
    except Exception:  # noqa: BLE001
        logger.exception("editor image delete failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    if result == "not_found":
        return JSONResponse({"detail": "not_found"}, status_code=404)
    if result == "in_use":
        return JSONResponse({"detail": "image_in_use"}, status_code=409)
    return JSONResponse({"ok": True})


@router.get("/api/images/{key}", include_in_schema=False)
async def images_public(key: str) -> Response:
    """Публичная отдача файла. Без сессии — Discord должен забирать
    картинку из activity assets. Только ключи, зарегистрированные
    в editor_images (storage_key неугадываем)."""
    try:
        got = await editor_images.get_image_file(key)
    except Exception:  # noqa: BLE001
        logger.exception("editor image fetch failed")
        return Response(status_code=503)
    if got is None:
        return Response(status_code=404)
    data, mime = got
    return Response(
        content=data,
        media_type=mime,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
        },
    )
