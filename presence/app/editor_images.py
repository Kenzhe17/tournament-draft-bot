"""Валидация и обработка пользовательских изображений Editor.

Pipeline загрузки:
  bytes → size cap → Pillow open/verify → whitelist форматов
  (PNG/JPEG/WebP по реальному содержимому, не по MIME/расширению)
  → лимит пикселей (decompression bomb) → re-encode без метаданных
  (EXIF и прочее отбрасываются) → store.put → строка в БД.

Клиентский URL никогда не используется: публичный URL генерирует
сервер (image_store.public_url) и Discord получает только его.
"""

from __future__ import annotations

import asyncio
import io
import logging
import secrets
from typing import Any

from PIL import Image

from . import db, image_store

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 5 * 1024 * 1024          # 5 MB
MAX_IMAGE_PIXELS = 4096 * 4096            # 16.7 MP — защита от bomb
MAX_IMAGE_DIMENSION = 8192                 # px по каждой стороне
MAX_IMAGES_PER_USER = 100
MAX_FILE_NAME = 255

# Формат Pillow → (расширение, MIME, PIL-формат для re-encode)
_FORMATS = {
    "PNG": (".png", "image/png", "PNG"),
    "JPEG": (".jpg", "image/jpeg", "JPEG"),
    "WEBP": (".webp", "image/webp", "WEBP"),
}


class ImageError(Exception):
    """Ошибка валидации/обработки изображения.

    detail — безопасный код для API-ответа, status_code — HTTP."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _decode_and_clean(data: bytes) -> tuple[bytes, str, str, int, int]:
    """Проверить и пересохранить изображение без метаданных.

    Возвращает (clean_bytes, ext, mime, width, height).
    """
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageError(413, "file_too_large")
    if not data:
        raise ImageError(422, "invalid_image")

    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = probe.format  # реальный формат по содержимому (magic)
            if fmt not in _FORMATS:
                raise ImageError(422, "unsupported_format")
            width, height = probe.size
            if width <= 0 or height <= 0:
                raise ImageError(422, "invalid_image")
            if (
                width > MAX_IMAGE_DIMENSION
                or height > MAX_IMAGE_DIMENSION
                or width * height > MAX_IMAGE_PIXELS
            ):
                raise ImageError(413, "image_too_large")
            probe.verify()  # проверка целостности структуры файла
    except ImageError:
        raise
    except Image.DecompressionBombError:
        raise ImageError(413, "image_too_large") from None
    except Exception:  # noqa: BLE001 — битый/неизвестный контент
        raise ImageError(422, "invalid_image") from None

    # Пересохраняем: EXIF/ICC/текстовые чанки не копируются —
    # сохраняем только пиксели в исходном формате.
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            if img.format == "JPEG" and img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            ext, mime, out_fmt = _FORMATS[img.format or fmt]
            buf = io.BytesIO()
            if out_fmt == "JPEG":
                img.save(buf, format="JPEG", quality=90)
            elif out_fmt == "WEBP":
                img.save(buf, format="WEBP", quality=90)
            else:
                img.save(buf, format="PNG")
    except ImageError:
        raise
    except Image.DecompressionBombError:
        raise ImageError(413, "image_too_large") from None
    except Exception:  # noqa: BLE001
        raise ImageError(422, "invalid_image") from None

    clean = buf.getvalue()
    if len(clean) > MAX_IMAGE_BYTES:
        raise ImageError(413, "file_too_large")
    return clean, ext, mime, width, height


def _safe_file_name(raw: str | None) -> str:
    """Имя файла — только метаданные, никогда не путь."""
    name = (raw or "image").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if c.isprintable()).strip()[:MAX_FILE_NAME]
    return name or "image"


async def upload_image(
    discord_id: str, data: bytes, file_name: str | None
) -> dict[str, Any]:
    """Обработать и сохранить изображение. Возвращает метаданные."""
    # Pillow decode — CPU-bound, выносим из event loop.
    clean, ext, mime, width, height = await asyncio.to_thread(
        _decode_and_clean, data
    )
    store = image_store.get_store()

    count = await db.fetch_val(
        "SELECT count(*) FROM presence.editor_images WHERE discord_id = $1",
        discord_id,
    )
    if int(count or 0) >= MAX_IMAGES_PER_USER:
        raise ImageError(429, "too_many_images")

    key = f"{secrets.token_urlsafe(24)}{ext}"
    url = image_store.public_url(key)
    await store.put(key, clean, mime)
    try:
        row = await db.fetch_one(
            """INSERT INTO presence.editor_images
                 (discord_id, storage_key, url, file_name, mime_type,
                  size_bytes, width, height)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
               RETURNING id""",
            discord_id,
            key,
            url,
            _safe_file_name(file_name),
            mime,
            len(clean),
            width,
            height,
        )
    except Exception:
        # Не оставляем осиротевший файл при сбое записи в БД.
        await store.delete(key)
        raise
    return {
        "id": str(row["id"]),
        "url": url,
        "size": len(clean),
        "format": mime.rsplit("/", 1)[-1],
        "width": width,
        "height": height,
        "file_name": _safe_file_name(file_name),
    }


async def list_images(discord_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch_all(
        """SELECT id, url, file_name, mime_type, size_bytes, width, height,
                  created_at
           FROM presence.editor_images
           WHERE discord_id = $1
           ORDER BY created_at DESC
           LIMIT 200""",
        discord_id,
    )
    return [
        {
            "id": str(r["id"]),
            "url": r["url"],
            "file_name": r["file_name"],
            "mime_type": r["mime_type"],
            "size": int(r["size_bytes"]),
            "width": int(r["width"]),
            "height": int(r["height"]),
            "created_at": r["created_at"].isoformat()
            if r["created_at"] is not None
            else None,
        }
        for r in rows
    ]


async def _image_in_use(discord_id: str, url: str) -> bool:
    """URL используется в активном Custom Presence, его activity-аудите
    или любом сохранённом пресете → удаление заблокировано."""
    row = await db.fetch_val(
        """SELECT 1 FROM (
             SELECT config::text AS t FROM presence.editor_presence
               WHERE discord_id = $1
             UNION ALL
             SELECT COALESCE(activity::text, '') FROM presence.editor_presence
               WHERE discord_id = $1
             UNION ALL
             SELECT config::text FROM presence.editor_presets
               WHERE discord_id = $1
           ) s WHERE strpos(s.t, $2) > 0 LIMIT 1""",
        discord_id,
        url,
    )
    return row is not None


async def delete_image(discord_id: str, image_id: str) -> str:
    """Удалить собственное изображение.

    Возвращает 'deleted' | 'not_found' | 'in_use'.
    """
    row = await db.fetch_one(
        """SELECT id, storage_key, url FROM presence.editor_images
           WHERE id = $1::uuid AND discord_id = $2""",
        image_id,
        discord_id,
    )
    if row is None:
        return "not_found"
    if await _image_in_use(discord_id, row["url"]):
        return "in_use"
    await db.execute(
        "DELETE FROM presence.editor_images WHERE id = $1::uuid",
        image_id,
    )
    await image_store.get_store().delete(row["storage_key"])
    return "deleted"


async def get_image_file(key: str) -> tuple[bytes, str] | None:
    """Публичная отдача: только зарегистрированные ключи."""
    if not image_store.valid_key(key):
        return None
    row = await db.fetch_one(
        "SELECT storage_key, mime_type FROM presence.editor_images "
        "WHERE storage_key = $1",
        key,
    )
    if row is None:
        return None
    return await image_store.get_store().get(row["storage_key"])
