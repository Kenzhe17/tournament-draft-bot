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
import re
import secrets
import uuid
from typing import Any

from PIL import Image

from . import db, image_store
from .config import SETTINGS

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


async def _image_in_use_conn(
    conn: Any, discord_id: str, url: str
) -> bool:
    """URL используется в активном Custom Presence, его activity-аудите
    или любом сохранённом пресете → удаление заблокировано.

    Conn-вариант: вызывается внутри транзакции, удерживающей
    image-lock (6.6) — проверка и DELETE сериализованы с
    созданием ссылок."""
    row = await conn.fetchval(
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


# --------------------------------------- image reference locks (6.6)
#
# Протокол сериализации «ссылка vs удаление»: и reference-creating
# писатели (create/update пресета, apply presence), и destructive
# пути (delete_image, cleanup sweep) берут ОДИН И ТОТ ЖЕ
# transaction-scoped advisory lock на storage_key:
#
#   SELECT pg_advisory_xact_lock(hashtextextended('editor-image:<key>', 0))
#
# Писатель: lock всех ключей из payload (отсортированных —
# детерминированный порядок, deadlock-free) → проверка существования
# строк editor_images → INSERT/UPDATE. Cleanup/delete: lock ключа →
# повторная проверка владельца и ВСЕХ источников ссылок внутри той же
# транзакции → DELETE строки → commit → blob delete вне транзакции
# (идемпотентно, retryable через cleanup-очередь).
#
# Blob-delete сознательно ВНЕ DB-транзакции: PG↔object-storage
# атомарности нет, поэтому порядок «строка → blob» даёт безопасное
# восстановление — после commit строки новый писатель под lock'ом
# видит отсутствие строки и отклоняет ссылку (image_not_found), а
# retry зачищает осиротевший blob.

_IMAGE_URL_RE = re.compile(r"/api/images/([A-Za-z0-9_.-]+)$")
# substring-вариант: _image_in_use ищет ПОЛНЫЙ url через strpos по
# всему config::text — тот же ключ может встретиться в любом строковом
# поле (включая текстовые). Для lock-множества берём все вхождения —
# over-inclusion безопасен (лишняя сериализация), under-inclusion —
# гонка.
_IMAGE_URL_IN_TEXT_RE = re.compile(r"/api/images/([A-Za-z0-9_.-]+)")
_IMAGE_FIELDS = ("largeImage", "smallImage")


def image_key_from_url(url: str) -> str | None:
    """storage_key из URL нашего image-endpoint'а. Чужие/внешние URL
    → None (тот же разбор, что editor_presets._image_key_from_url)."""
    m = _IMAGE_URL_RE.search(url)
    key = m.group(1) if m else None
    if key is None:
        base = (SETTINGS.image_public_base or "").rstrip("/")
        if base and url.startswith(base + "/"):
            key = url[len(base) + 1 :]
    if key and image_store.valid_key(key):
        return key
    return None


def _keys_in_string(value: str) -> set[str]:
    """Все hosted storage_keys, встречающиеся в строке —
    superset того, что заметит strpos-проверка _image_in_use.
    Покрывает оба формата public_url: /api/images/{key} и
    {image_public_base}/{key} (CDN-база без /api/images/)."""
    keys = {
        m.group(1)
        for m in _IMAGE_URL_IN_TEXT_RE.finditer(value)
        if image_store.valid_key(m.group(1))
    }
    base = (SETTINGS.image_public_base or "").rstrip("/")
    if base:
        for m in re.finditer(
            re.escape(base) + r"/([A-Za-z0-9_.-]+)", value
        ):
            if image_store.valid_key(m.group(1)):
                keys.add(m.group(1))
    return keys


def _walk_strings(node: Any):
    """Все строковые значения payload рекурсивно (dict/list/str)."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _walk_strings(v)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_strings(item)


def payload_lock_keys(payload: Any) -> list[str]:
    """Sorted distinct ключи для image-lock'ов: ЛЮБОЕ вхождение
    hosted image URL в payload (рендеримые поля + строки, которые
    заметит _image_in_use). Sorted — детерминированный порядок
    захвата (deadlock-free)."""
    keys: set[str] = set()
    for s in _walk_strings(payload):
        keys.update(_keys_in_string(s))
    return sorted(keys)


def payload_image_keys(payload: Any) -> list[str]:
    """Sorted distinct storage_keys из рендеримых полей
    config.largeImage/smallImage.url — именно они создают
    видимую Discord-ссылку на изображение и проверяются на
    существование строки editor_images."""
    if not isinstance(payload, dict):
        return []
    config = payload.get("config")
    if not isinstance(config, dict):
        return []
    keys = set()
    for field in _IMAGE_FIELDS:
        img = config.get(field)
        if not isinstance(img, dict):
            continue
        url = img.get("url")
        if not isinstance(url, str) or not url.strip():
            continue
        key = image_key_from_url(url)
        if key is not None:
            keys.add(key)
    return sorted(keys)


async def lock_image_keys(conn: Any, keys: list[str]) -> None:
    """Взять image-lock'и внутри текущей транзакции conn.
    keys должен быть отсортирован (payload_*_keys уже sorted)."""
    for key in keys:
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
            f"editor-image:{key}",
        )


async def missing_image_keys(conn: Any, keys: list[str]) -> list[str]:
    """Ключи без строки editor_images (любого владельца — URL
    глобален). Вызывается ПОД lock'ом: отсутствие строки означает,
    что изображение уже удалено и ссылаться на него нельзя."""
    if not keys:
        return []
    rows = await conn.fetch(
        "SELECT storage_key FROM presence.editor_images "
        "WHERE storage_key = ANY($1::text[])",
        keys,
    )
    have = {str(r["storage_key"]) for r in rows}
    return [k for k in keys if k not in have]


async def lock_and_check_payload_images(
    conn: Any, payload: Any
) -> list[str]:
    """Полный writer-протокол для reference-creating записи:
    lock ВСЕХ ключей, встречающихся в payload, → вернуть missing
    рендеримых image-полей (вызывающий бросает свою ошибку).
    Должно вызываться внутри conn.transaction()."""
    await lock_image_keys(conn, payload_lock_keys(payload))
    return await missing_image_keys(conn, payload_image_keys(payload))


async def delete_image(discord_id: str, image_id: str) -> str:
    """Удалить собственное изображение.

    Возвращает 'deleted' | 'not_found' | 'in_use'.
    Протокол 6.6: image-lock → повторный in_use-check → DELETE
    строки в одной транзакции; blob удаляется после commit
    (идемпотентно; сбой → durable cleanup-очередь).
    """
    row = await db.fetch_one(
        """SELECT id, storage_key, url FROM presence.editor_images
           WHERE id = $1::uuid AND discord_id = $2""",
        image_id,
        discord_id,
    )
    if row is None:
        return "not_found"
    key = str(row["storage_key"])
    pool = db.pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                f"editor-image:{key}",
            )
            if await _image_in_use_conn(conn, discord_id, row["url"]):
                return "in_use"
            await conn.execute(
                "DELETE FROM presence.editor_images "
                "WHERE id = $1::uuid AND discord_id = $2",
                image_id,
                discord_id,
            )
    try:
        await image_store.get_store().delete(key)
    except Exception:  # noqa: BLE001
        # Строка уже удалена — осиротевший blob не должен пропасть
        # бесследно: durable cleanup-очередь повторит удаление.
        logger.warning(
            "image blob delete failed after row delete key=%s",
            key, exc_info=True,
        )
        try:
            await enqueue_image_cleanup(discord_id, key, image_id)
        except Exception:  # noqa: BLE001
            logger.exception(
                "image cleanup enqueue failed key=%s", key
            )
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


# ------------------------------------------- durable cleanup queue (6.5)
#
# Копирование пресета клонирует hosted-изображения all-or-nothing.
# Если откат клона падает (store.delete / DELETE editor_images),
# остатки не должны исчезнуть бесследно: enqueue_image_cleanup
# пишет durable-задачу, worker.sweep_image_cleanup выполняет её
# с bounded backoff. Все операции идемпотентны — повторный прогон
# безопасен после process restart.
#
# Захват задачи — атомарный lease (6.5.1): один UPDATE с
# CTE+FOR UPDATE SKIP LOCKED переводит due-строки в
# state='processing' с уникальным claim_token и lease_until ДО
# коммита транзакции. Пока lease жив, ни один другой worker не
# выберет задачу. После падения worker'а lease истекает, и задача
# становится снова выбираемой (at-least-once). Все финальные
# UPDATE'ы привязаны к claim_token — устаревший worker не может
# перезаписать результат нового владельца lease.

CLEANUP_MAX_ATTEMPTS = 10
CLEANUP_BATCH = 50
# Lease захваченной задачи: заметно больше времени обработки
# (blob+row delete — секунды), но ограничивает задержку reclaim
# после падения worker'а.
CLEANUP_LEASE_SECONDS = 300
# Backoff: 30s, 60s, 120s, ... cap 1h. После 10 попыток — 'failed'.


async def enqueue_image_cleanup(
    discord_id: str, storage_key: str, image_row_id: str | None = None
) -> None:
    """Поставить blob/строку в очередь зачистки. Идемпотентно по
    storage_key: повторный enqueue того же ключа — no-op."""
    await db.execute(
        """INSERT INTO presence.editor_image_cleanup
             (discord_id, storage_key, image_row_id)
           VALUES ($1, $2, $3::uuid)
           ON CONFLICT (storage_key) DO NOTHING""",
        discord_id,
        storage_key,
        image_row_id,
    )


async def _claim_cleanup_jobs(limit: int, token: str) -> list[Any]:
    """Атомарно захватить до `limit` due-задач под claim `token`.

    Одна транзакция: CTE выбирает кандидатов (pending с наступившим
    next_retry_at ИЛИ processing с истёкшим lease — reclaim после
    падения worker'а) с FOR UPDATE SKIP LOCKED, затем UPDATE
    переводит их в 'processing' с новым claim_token и lease_until.
    Параллельный sweep видит уже 'processing' строки и пропускает
    их; истёкший lease делает строку снова кандидатом.
    """
    pool = db.pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            return await conn.fetch(
                """WITH picked AS (
                     SELECT id
                     FROM presence.editor_image_cleanup
                     WHERE (state = 'pending' AND next_retry_at <= now())
                        OR (state = 'processing'
                            AND lease_until <= now())
                     ORDER BY next_retry_at
                     LIMIT $1
                     FOR UPDATE SKIP LOCKED
                   )
                   UPDATE presence.editor_image_cleanup c
                   SET state = 'processing',
                       claim_token = $2::uuid,
                       claimed_at = now(),
                       lease_until = now() + make_interval(secs => $3),
                       updated_at = now()
                   FROM picked
                   WHERE c.id = picked.id
                   RETURNING c.id, c.discord_id, c.storage_key,
                             c.image_row_id, c.attempts, c.claim_token""",
                limit,
                token,
                float(CLEANUP_LEASE_SECONDS),
            )


async def _cleanup_finish(
    cleanup_id: str, token: str, state: str, error: str | None = None
) -> bool:
    """Завершить задачу — только если claim `token` всё ещё актуален.

    Возвращает True, если строка обновлена. False = lease уже
    перехвачен другим worker'ом: результат этого worker'а
    игнорируется, destructive-операции уже выполнены и
    идемпотентны, новый владелец доведёт задачу до конца.
    """
    status = await db.execute(
        """UPDATE presence.editor_image_cleanup
           SET state = $3, last_error = $4,
               claim_token = NULL, claimed_at = NULL,
               lease_until = NULL, updated_at = now()
           WHERE id = $1::uuid AND claim_token = $2::uuid
             AND state = 'processing'""",
        cleanup_id,
        token,
        state,
        error,
    )
    return status.endswith(" 1")


async def _cleanup_retry(row: Any, token: str, exc: BaseException) -> bool:
    """Отметить неудачную попытку: backoff или terminal 'failed'.

    Guarded по claim_token+state='processing': если lease уже
    перехвачен, устаревший worker не испортит attempts/backoff
    нового владельца. Возвращает True при успешной записи.
    """
    attempts = int(row["attempts"]) + 1
    terminal = attempts >= CLEANUP_MAX_ATTEMPTS
    delay = min(30 * (2 ** attempts), 3600)
    status = await db.execute(
        """UPDATE presence.editor_image_cleanup
           SET attempts = $2,
               state = CASE WHEN $3 THEN 'failed' ELSE 'pending' END,
               next_retry_at = CASE WHEN $3 THEN next_retry_at
                   ELSE now() + make_interval(secs => $4) END,
               last_error = $5,
               claim_token = NULL, claimed_at = NULL,
               lease_until = NULL,
               updated_at = now()
           WHERE id = $1::uuid AND claim_token = $6::uuid
             AND state = 'processing'""",
        row["id"],
        attempts,
        terminal,
        float(delay),
        type(exc).__name__[:200],
        token,
    )
    updated = status.endswith(" 1")
    if updated and terminal:
        logger.error(
            "image cleanup %s reached %s attempts, marked failed "
            "(key=%s owner=%s)",
            row["id"], attempts, row["storage_key"], row["discord_id"],
        )
    return updated


async def _cleanup_delete_txn(
    discord_id: str, key: str, row_id: Any
) -> str:
    """Защищённая транзакция удаления строки editor_images (6.6).

    image-lock на storage_key → повторные проверки владельца и
    ссылок (все источники, внутри lock'а) → DELETE строки → commit.
    Писатель, создающий ссылку, ждёт тот же lock: либо его ссылка
    уже committed и видна повторной проверке (→ 'referenced',
    ничего не удаляем), либо cleanup успел первым — тогда у писателя
    missing_image_keys вернёт ключ и он отклонит запись.

    Возвращает 'owner_mismatch' | 'referenced' | 'deleted' |
    'row_absent'. Blob НЕ трогается — удаляется после commit
    вызывающим кодом (идемпотентно, retryable).
    """
    pool = db.pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                f"editor-image:{key}",
            )
            if row_id is not None:
                image_row = await conn.fetchrow(
                    "SELECT id, discord_id, storage_key, url "
                    "FROM presence.editor_images WHERE id = $1::uuid",
                    row_id,
                )
            else:
                # Blob-only задача: если строка с этим ключом всё же
                # есть — работаем с ней (те же проверки), а не
                # оставляем её указывать на удалённый blob.
                image_row = await conn.fetchrow(
                    "SELECT id, discord_id, storage_key, url "
                    "FROM presence.editor_images WHERE storage_key = $1",
                    key,
                )
            if image_row is None:
                return "row_absent"
            if str(image_row["discord_id"]) != discord_id:
                # Строка принадлежит другому владельцу — не трогаем.
                return "owner_mismatch"
            if await _image_in_use_conn(conn, discord_id, image_row["url"]):
                return "referenced"
            await conn.execute(
                "DELETE FROM presence.editor_images "
                "WHERE id = $1::uuid AND discord_id = $2",
                image_row["id"],
                discord_id,
            )
            return "deleted"


async def _process_cleanup_row(row: Any) -> None:
    """Одна задача зачистки под активным lease. Протокол 6.6:
    защищённая транзакция (image-lock + re-check + DELETE строки),
    затем идемпотентный blob-delete вне транзакции. Повторное
    выполнение после reclaim безопасно на каждой границе."""
    discord_id = str(row["discord_id"])
    key = str(row["storage_key"])
    row_id = row["image_row_id"]
    token = str(row["claim_token"])
    cleanup_id = str(row["id"])

    outcome = await _cleanup_delete_txn(discord_id, key, row_id)
    if outcome == "owner_mismatch":
        await _cleanup_finish(
            cleanup_id, token, "done", "owner_mismatch"
        )
        return
    if outcome == "referenced":
        # URL уже используется конфигом/пресетом — картинка нужна,
        # cleanup считается выполненной без удаления.
        await _cleanup_finish(cleanup_id, token, "done", "referenced")
        return

    # 'deleted' | 'row_absent': blob удаляем после commit строки.
    # Если DELETE blob падает — _cleanup_retry вернёт задачу в
    # pending, повторный прогон пройдёт по row_absent-ветке.
    await image_store.get_store().delete(key)
    if not await _cleanup_finish(cleanup_id, token, "done"):
        logger.warning(
            "image cleanup %s: stale claim, lease already reclaimed",
            cleanup_id,
        )


async def sweep_image_cleanup(limit: int = CLEANUP_BATCH) -> int:
    """Захватить и выполнить due-задачи очистки.

    Claim — один атомарный UPDATE (CTE + FOR UPDATE SKIP LOCKED):
    строки переходят в 'processing' с claim_token/lease_until до
    коммита, поэтому параллельные worker'ы никогда не обрабатывают
    одну задачу одновременно. Истёкший lease делает задачу снова
    доступной (crash recovery). Обработка вне claim-транзакции
    (store.delete — сетевой IO); все финальные UPDATE'ы привязаны
    к claim_token — at-least-once, не exactly-once: side effects
    идемпотентны.
    Возвращает число захваченных задач.
    """
    token = str(uuid.uuid4())
    rows = await _claim_cleanup_jobs(limit, token)
    for row in rows:
        try:
            await _process_cleanup_row(row)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "image cleanup %s attempt failed: %s",
                row["id"], type(exc).__name__,
            )
            try:
                await _cleanup_retry(row, token, exc)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "image cleanup %s retry-mark failed", row["id"]
                )
    return len(rows)
