"""Editor presets: валидация конфигурации и CRUD в presence.editor_presets.

Хранилище — PostgreSQL, источник истины. Лимит 20 пресетов на
пользователя enforced транзакционно: создание идёт под per-user
advisory lock (тот же приём, что publish в routers/internal.py),
поэтому параллельные запросы не создадут 21-й пресет.

Изоляция: все запросы фильтруют по discord_id серверной сессии;
чужой preset_id выглядит как 404.
"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import UTC, datetime
from typing import Any

from . import db, image_store

logger = logging.getLogger(__name__)

MAX_PRESETS_PER_USER = 20
NAME_MAX = 60
VISIBILITIES = {"private", "public"}
PUBLIC_PRESETS_LIMIT = 200
# Полный payload {config, settings}: текстовые поля ~128 символов,
# dataUrl-картинки — основная статья. 128 KiB с запасом.
MAX_PAYLOAD_BYTES = 128 * 1024
MAX_DEPTH = 8
MAX_STRING = 4096
MAX_DATA_URL = 200_000
MAX_ARRAY = 64
MAX_OBJECT_KEYS = 64
MEMBER_PRESETS_LIMIT = 500

# Ключи, похожие на секреты/токены, в payload не сохраняем.
_SECRET_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "session",
    "session_id",
    "session_token",
    "secret",
    "client_secret",
    "password",
    "authorization",
    "cookie",
    "code_verifier",
}

_ACTIVITY_TYPES = {"playing", "streaming", "listening", "watching", "competing"}
_PLATFORMS = {"desktop", "ios", "android", "xbox", "ps5", "ps4"}
_TIMER_MODES = {
    "count_up",
    "custom_elapsed",
    "countdown",
    "date_countdown",
    "progress_bar",
    "local_time",
    "off",
}
_STATUS_DISPLAYS = {"name", "state", "details"}

TEXT_FIELDS = ("name", "details", "state", "largeText", "smallText")
TEXT_MAX = 256
URL_MAX = 512
BUTTON_LABEL_MAX = 64
END_AT_MAX = 40
FILE_NAME_MAX = 200
NUMBER_MAX = 10_000_000
PARTY_MAX = 1_000_000


class PresetError(Exception):
    """Ошибка валидации/бизнес-логики пресета.

    detail — машинный код для frontend ('invalid_name', 'limit_reached', ...).
    """

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _check_generic(node: Any, depth: int = 0) -> None:
    """Рекурсивные ограничения: глубина, размеры, секретные ключи."""
    if depth > MAX_DEPTH:
        raise PresetError(422, "invalid_config")
    if isinstance(node, dict):
        if len(node) > MAX_OBJECT_KEYS:
            raise PresetError(422, "invalid_config")
        for key, value in node.items():
            if not isinstance(key, str):
                raise PresetError(422, "invalid_config")
            if key.strip().lower() in _SECRET_KEYS:
                raise PresetError(422, "invalid_config")
            _check_generic(value, depth + 1)
    elif isinstance(node, list):
        if len(node) > MAX_ARRAY:
            raise PresetError(422, "invalid_config")
        for item in node:
            _check_generic(item, depth + 1)
    elif isinstance(node, str):
        if len(node) > MAX_STRING:
            raise PresetError(422, "invalid_config")
    elif node is not None and not isinstance(node, (int, float, bool)):
        raise PresetError(422, "invalid_config")


def _opt_str(v: Any, max_len: int, field: str) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str) or len(v) > max_len:
        raise PresetError(422, "invalid_config")
    return v


def _opt_int(v: Any, max_val: int) -> int | None:
    if v is None:
        return None
    if not _is_int(v) or v < 0 or v > max_val:
        raise PresetError(422, "invalid_config")
    return v


def _opt_enum(v: Any, allowed: set[str], field: str) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str) or v not in allowed:
        raise PresetError(422, "invalid_config")
    return v


def _check_image(v: Any, field: str) -> None:
    if v is None:
        return
    if not isinstance(v, dict):
        raise PresetError(422, "invalid_config")
    url = _opt_str(v.get("url"), URL_MAX, field)
    if url is not None and url.strip() and not url.strip().startswith("https://"):
        raise PresetError(422, "invalid_config")
    upload = v.get("upload")
    if upload is not None:
        if not isinstance(upload, dict):
            raise PresetError(422, "invalid_config")
        data_url = upload.get("dataUrl")
        if (
            not isinstance(data_url, str)
            or not data_url.startswith("data:image/")
            or len(data_url) > MAX_DATA_URL
        ):
            raise PresetError(422, "invalid_config")
        _opt_str(upload.get("fileName"), FILE_NAME_MAX, field)


def _check_buttons(v: Any) -> None:
    if v is None:
        return
    if not isinstance(v, list) or len(v) > 2:
        raise PresetError(422, "invalid_config")
    for item in v:
        if not isinstance(item, dict):
            raise PresetError(422, "invalid_config")
        _opt_str(item.get("label"), BUTTON_LABEL_MAX, "buttons")


def _check_config(cfg: Any) -> None:
    """Точечная валидация известных полей PresenceConfig.

    Неизвестные поля не трогаем — frontend-модель будет расти, а
    generic-лимиты (_check_generic) уже ограничили размер/глубину.
    """
    if not isinstance(cfg, dict):
        raise PresetError(422, "invalid_config")
    _opt_enum(cfg.get("activityType"), _ACTIVITY_TYPES, "activityType")
    _opt_enum(cfg.get("platform"), _PLATFORMS, "platform")
    _opt_enum(cfg.get("statusDisplay"), _STATUS_DISPLAYS, "statusDisplay")
    for field in TEXT_FIELDS:
        _opt_str(cfg.get(field), TEXT_MAX, field)
    # config.name обязателен: build_custom_activity отклоняет пустое
    # имя, а apply_presence фиксирует 'publishing' до валидации —
    # без этой проверки невалидный конфиг застревал бы в publishing.
    name = cfg.get("name")
    if not isinstance(name, str) or not name.strip():
        raise PresetError(422, "empty_name")
    _check_image(cfg.get("largeImage"), "largeImage")
    _check_image(cfg.get("smallImage"), "smallImage")
    _check_buttons(cfg.get("buttons"))
    _opt_int(cfg.get("partyCurrent"), PARTY_MAX)
    _opt_int(cfg.get("partyMax"), PARTY_MAX)

    timer = cfg.get("timer")
    if timer is not None:
        if not isinstance(timer, dict):
            raise PresetError(422, "invalid_config")
        _opt_enum(timer.get("mode"), _TIMER_MODES, "timer.mode")
        _opt_int(timer.get("elapsedSeconds"), NUMBER_MAX)
        _opt_int(timer.get("durationSeconds"), NUMBER_MAX)
        _opt_str(timer.get("endAt"), END_AT_MAX, "timer.endAt")


def _check_settings(settings: Any) -> None:
    if settings is None:
        return
    if not isinstance(settings, dict):
        raise PresetError(422, "invalid_config")
    if "hideWhenOffline" in settings and not isinstance(
        settings["hideWhenOffline"], bool
    ):
        raise PresetError(422, "invalid_config")
    if "timezone" in settings:
        _opt_str(settings["timezone"], 64, "settings.timezone")


def validate_name(name: Any) -> str:
    if not isinstance(name, str):
        raise PresetError(422, "invalid_name")
    name = name.strip()
    if not name:
        raise PresetError(422, "empty_name")
    if len(name) > NAME_MAX:
        raise PresetError(422, "name_too_long")
    return name


def validate_visibility(value: Any) -> str:
    """'private' | 'public'. Default при отсутствии — 'private':
    новая кастомка никогда не публикуется без явного выбора."""
    if value is None:
        return "private"
    if not isinstance(value, str) or value not in VISIBILITIES:
        raise PresetError(422, "invalid_visibility")
    return value


def validate_payload(raw: Any) -> dict[str, Any]:
    """Проверить и нормализовать тело {config, settings?}. Возвращает
    payload для записи в jsonb."""
    if not isinstance(raw, dict):
        raise PresetError(422, "invalid_config")
    try:
        size = len(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise PresetError(422, "invalid_config") from None
    if size > MAX_PAYLOAD_BYTES:
        raise PresetError(413, "payload_too_large")
    _check_generic(raw)
    config = raw.get("config")
    settings = raw.get("settings")
    _check_config(config)
    _check_settings(settings)
    payload: dict[str, Any] = {"config": config}
    if settings is not None:
        payload["settings"] = settings
    return payload


# -------------------------------------------------------------------- rows


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()
    return str(value)


def _payload(row: Any) -> dict[str, Any]:
    raw = row["config"]
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    return raw


def _item(row: Any, author: str | None = None) -> dict[str, Any]:
    payload = _payload(row)
    item: dict[str, Any] = {
        "id": str(row["id"]),
        "name": row["name"],
        "config": payload.get("config"),
        "visibility": row.get("visibility") or "private",
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }
    if payload.get("settings") is not None:
        item["settings"] = payload["settings"]
    if author is not None:
        item["author"] = author
    return item


# -------------------------------------------------------------------- CRUD


async def list_presets(discord_id: str) -> list[dict[str, Any]]:
    rows = await db.fetch_all(
        """SELECT id, name, config, visibility, created_at, updated_at
           FROM presence.editor_presets
           WHERE discord_id = $1
           ORDER BY updated_at DESC""",
        discord_id,
    )
    return [_item(r) for r in rows]


async def get_preset(discord_id: str, preset_id: str) -> dict[str, Any] | None:
    row = await db.fetch_one(
        """SELECT id, name, config, visibility, created_at, updated_at
           FROM presence.editor_presets
           WHERE id = $1::uuid AND discord_id = $2""",
        preset_id,
        discord_id,
    )
    return _item(row) if row else None


async def get_preset_payload(
    discord_id: str, preset_id: str
) -> dict[str, Any] | None:
    """Сырой payload {"config","settings"} — для merge при PUT."""
    row = await db.fetch_one(
        """SELECT config FROM presence.editor_presets
           WHERE id = $1::uuid AND discord_id = $2""",
        preset_id,
        discord_id,
    )
    return _payload(row) if row else None


async def count_presets(discord_id: str) -> int:
    return int(
        await db.fetch_val(
            "SELECT count(*) FROM presence.editor_presets WHERE discord_id = $1",
            discord_id,
        )
        or 0
    )


async def create_preset(
    discord_id: str,
    name: str,
    payload: dict[str, Any],
    visibility: str = "private",
) -> dict[str, Any]:
    """Создать пресет. Лимит 20 проверяется под advisory lock —
    параллельные create не пробьют лимит."""
    visibility = validate_visibility(visibility)
    lock_key = f"editor-presets:{discord_id}"
    pool = db.pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)", lock_key
        )
        try:
            async with conn.transaction():
                # Image-lock протокол (6.6): ссылки на hosted-изображения
                # сериализуются с их удалением. Под lock'ом проверяем,
                # что все ключи ещё существуют — иначе пресет получил
                # бы битую ссылку на только что удалённый blob.
                from . import editor_images  # noqa: PLC0415

                missing = await editor_images.lock_and_check_payload_images(
                    conn, payload
                )
                if missing:
                    raise PresetError(422, "image_not_found")
                count = await conn.fetchval(
                    "SELECT count(*) FROM presence.editor_presets WHERE discord_id = $1",
                    discord_id,
                )
                if int(count or 0) >= MAX_PRESETS_PER_USER:
                    raise PresetError(409, "limit_reached")
                row = await conn.fetchrow(
                    """INSERT INTO presence.editor_presets
                         (discord_id, name, config, visibility)
                       VALUES ($1, $2, $3::jsonb, $4)
                       RETURNING id, name, config, visibility,
                                 created_at, updated_at""",
                    discord_id,
                    name,
                    json.dumps(payload, ensure_ascii=False),
                    visibility,
                )
        finally:
            await conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
            )
    return _item(row)


async def update_preset(
    discord_id: str,
    preset_id: str,
    *,
    name: str | None = None,
    payload: dict[str, Any] | None = None,
    visibility: str | None = None,
) -> dict[str, Any] | None:
    """Обновить имя, конфигурацию и/или видимость. None — пресет
    не найден/чужой. visibility=None — не менять."""
    if visibility is not None:
        visibility = validate_visibility(visibility)
    update_sql = """UPDATE presence.editor_presets
           SET name = COALESCE($3, name),
               config = COALESCE($4::jsonb, config),
               visibility = COALESCE($5, visibility),
               updated_at = now()
           WHERE id = $1::uuid AND discord_id = $2
           RETURNING id, name, config, visibility, created_at, updated_at"""
    args = (
        preset_id,
        discord_id,
        name,
        json.dumps(payload, ensure_ascii=False) if payload is not None else None,
        visibility,
    )
    if payload is None:
        # Без смены config новых ссылок не появляется — image-lock
        # не нужен (name/visibility обновляются атомарно одним
        # statement'ом, как раньше).
        row = await db.fetch_one(update_sql, *args)
    else:
        # Image-lock протокол (6.6): config заменяется целиком —
        # все hosted-ключи лочим и проверяем существование под
        # lock'ом до UPDATE.
        pool = db.pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                from . import editor_images  # noqa: PLC0415

                missing = await editor_images.lock_and_check_payload_images(
                    conn, payload
                )
                if missing:
                    raise PresetError(422, "image_not_found")
                row = await conn.fetchrow(update_sql, *args)
    return _item(row) if row else None


async def delete_preset(discord_id: str, preset_id: str) -> bool:
    result = await db.execute(
        """DELETE FROM presence.editor_presets
           WHERE id = $1::uuid AND discord_id = $2""",
        preset_id,
        discord_id,
    )
    # asyncpg возвращает команду вида "DELETE 1".
    return result.endswith("1")


_AUTHOR_EXPR = """COALESCE(NULLIF(a.global_name, ''),
                         NULLIF(a.username, ''), 'Участник')"""


async def list_member_presets() -> list[dict[str, Any]]:
    """Публичные пресеты всех editor-пользователей (диалог
    «Пресеты участников» и каталог «Кастомки»). Только чтение —
    member-check в роутере. visibility='private' НИКОГДА не
    возвращается: приватные кастомки не покидают контур владельца."""
    rows = await db.fetch_all(
        f"""SELECT p.id, p.name, p.config, p.visibility,
                   p.created_at, p.updated_at,
                   {_AUTHOR_EXPR} AS author
            FROM presence.editor_presets p
            JOIN presence.editor_auth a ON a.discord_id = p.discord_id
            WHERE p.visibility = 'public'
            ORDER BY p.updated_at DESC
            LIMIT $1""",
        MEMBER_PRESETS_LIMIT,
    )
    return [_item(r, author=r["author"]) for r in rows]


# ------------------------------------------------------- public catalog


async def list_public_presets() -> list[dict[str, Any]]:
    """Публичный каталог «Кастомки»: только метаданные + preview-поля
    для карточки. Полный config отдаётся отдельным detail-endpoint'ом
    (get_public_preset) — список не раздувается jsonb-payload'ами."""
    rows = await db.fetch_all(
        f"""SELECT p.id, p.name, p.created_at, p.updated_at,
                   p.config #>> '{{config,activityType}}' AS activity_type,
                   p.config #>> '{{config,name}}'        AS activity_name,
                   p.config #>> '{{config,details}}'     AS activity_details,
                   p.config #>> '{{config,state}}'       AS activity_state,
                   {_AUTHOR_EXPR} AS author,
                   (SELECT count(DISTINCT ep.discord_id)
                      FROM presence.editor_presence ep
                     WHERE ep.state IN ('active','paused_offline')
                       AND (ep.source_preset_id = p.id
                            OR (ep.source_preset_id IS NULL
                                AND ep.config -> 'config'
                                    = p.config -> 'config'))
                   ) AS usage_count
            FROM presence.editor_presets p
            JOIN presence.editor_auth a ON a.discord_id = p.discord_id
            WHERE p.visibility = 'public'
            ORDER BY p.updated_at DESC
            LIMIT $1""",
        PUBLIC_PRESETS_LIMIT,
    )
    return [
        {
            "id": str(r["id"]),
            "name": r["name"],
            "author": r["author"],
            "usage_count": int(r["usage_count"] or 0),
            "created_at": _iso(r["created_at"]),
            "updated_at": _iso(r["updated_at"]),
            "preview": {
                "activityType": r["activity_type"],
                "name": r["activity_name"],
                "details": r["activity_details"],
                "state": r["activity_state"],
            },
        }
        for r in rows
    ]


async def get_public_preset(preset_id: str) -> dict[str, Any] | None:
    """Полная публичная кастомка для превью/копирования. Private и
    несуществующие id неотличимы — оба дают None (404 снаружи)."""
    row = await db.fetch_one(
        f"""SELECT p.id, p.name, p.config, p.visibility,
                   p.created_at, p.updated_at,
                   {_AUTHOR_EXPR} AS author,
                   (SELECT count(DISTINCT ep.discord_id)
                      FROM presence.editor_presence ep
                     WHERE ep.state IN ('active','paused_offline')
                       AND (ep.source_preset_id = p.id
                            OR (ep.source_preset_id IS NULL
                                AND ep.config -> 'config'
                                    = p.config -> 'config'))
                   ) AS usage_count
            FROM presence.editor_presets p
            JOIN presence.editor_auth a ON a.discord_id = p.discord_id
            WHERE p.id = $1::uuid AND p.visibility = 'public'""",
        preset_id,
    )
    item = _item(row, author=row["author"]) if row else None
    if item is not None:
        item["usage_count"] = int(row["usage_count"] or 0)
    return item


# ------------------------------------------------------------- copying


_IMAGE_FIELDS = ("largeImage", "smallImage")


def _image_key_from_url(url: str) -> str | None:
    """storage_key из URL нашего image-endpoint'а. Чужие/внешние URL
    → None: их не трогаем и не клонируем. Делегировано
    editor_images.image_key_from_url — единый разбор URL."""
    from . import editor_images  # noqa: PLC0415

    return editor_images.image_key_from_url(url)


class _CloneFailed(Exception):
    """Внутренний маркер: hosted-изображение нельзя склонировать
    (нет строки/ blob). Копия целиком откатывается — она не должна
    ссылаться на чужой или мёртвый URL."""


async def _rollback_clones(
    created: list[tuple[str, str]], discord_id: str
) -> None:
    """Удалить ранее созданные клоны (строка editor_images + blob).

    Best-effort inline-откат. Если удаление строки или blob падает,
    остаток ставится в durable-очередь editor_image_cleanup — worker
    повторит с backoff (6.5). Ошибки enqueue логируются: это
    последняя линия защиты от утечки, complete silent failure
    недопустим."""
    from . import editor_images  # noqa: PLC0415

    store = image_store.get_store()
    for key, row_id in created:
        ok = True
        try:
            await db.execute(
                "DELETE FROM presence.editor_images WHERE id = $1::uuid",
                row_id,
            )
        except Exception:  # noqa: BLE001
            ok = False
            logger.warning(
                "clone rollback: image row delete failed", exc_info=True
            )
        try:
            await store.delete(key)
        except Exception:  # noqa: BLE001
            ok = False
            logger.warning("clone rollback: blob delete failed %s", key)
        if ok:
            continue
        try:
            await editor_images.enqueue_image_cleanup(
                discord_id, key, row_id
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "clone rollback: cleanup enqueue failed key=%s", key
            )


async def _clone_owned_image(
    url: str, discord_id: str, created: list[tuple[str, str]]
) -> str:
    """Клонировать наш hosted-blob (/api/images/{key}) в аккаунт
    копирующего: новый storage_key, новая строка editor_images.

    Возвращает новый публичный URL. Сбой → _CloneFailed или
    исключение store/db (вызывающий код откатывает created).
    Успешный клон регистрируется в created для отката.
    """
    key = _image_key_from_url(url)
    if key is None:
        raise _CloneFailed("not our image url")
    row = await db.fetch_one(
        """SELECT id, storage_key, file_name, mime_type, size_bytes,
                  width, height
           FROM presence.editor_images WHERE storage_key = $1""",
        key,
    )
    if row is None:
        raise _CloneFailed(f"no image row for {key}")
    store = image_store.get_store()
    got = await store.get(row["storage_key"])
    if got is None:
        raise _CloneFailed(f"blob missing for {key}")
    data, mime = got
    ext = "." + row["storage_key"].rsplit(".", 1)[-1]
    new_key = f"{secrets.token_urlsafe(24)}{ext}"
    new_url = image_store.public_url(new_key)
    await store.put(new_key, data, mime)
    try:
        new_row = await db.fetch_one(
            """INSERT INTO presence.editor_images
                 (discord_id, storage_key, url, file_name, mime_type,
                  size_bytes, width, height)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
               RETURNING id""",
            discord_id,
            new_key,
            new_url,
            row["file_name"],
            row["mime_type"],
            row["size_bytes"],
            row["width"],
            row["height"],
        )
    except Exception:
        # Blob без строки — удаляем, чтобы не остался orphan.
        # Если и это падает — durable cleanup-очередь (6.5).
        try:
            await store.delete(new_key)
        except Exception:  # noqa: BLE001
            logger.warning("clone orphan blob delete failed: %s", new_key)
            try:
                from . import editor_images  # noqa: PLC0415

                await editor_images.enqueue_image_cleanup(
                    discord_id, new_key
                )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "clone orphan cleanup enqueue failed: %s", new_key
                )
        raise
    created.append((new_key, str(new_row["id"])))
    return new_url


async def _clone_preset_images(
    payload: dict[str, Any], discord_id: str
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """All-or-nothing клонирование изображений копии.

    Наши /api/images URL → обязательный клон в аккаунт копирующего:
    удаление оригинала/изображения автора не ломает копию. Внешние
    https URL и data URL (upload.dataUrl) не зависят от владельца
    исходника — сохраняются как есть, не клонируются.

    Возвращает (payload, created) — created нужен для отката, если
    последующая вставка пресета упадёт (лимит/БД). При сбое клона
    созданные клоны откатываются здесь, затем бросается PresetError.
    """
    config = payload.get("config")
    if not isinstance(config, dict):
        return payload, []
    from . import editor_images  # локальный импорт: лимит константой

    # Сколько hosted-ключей реально нужно (distinct — одна картинка
    # может стоять и в large, и в small).
    needed_keys = set()
    for field in _IMAGE_FIELDS:
        img = config.get(field)
        if not isinstance(img, dict):
            continue
        url = img.get("url")
        if not isinstance(url, str) or not url.strip():
            continue
        key = _image_key_from_url(url)
        if key is not None:
            needed_keys.add(key)
    if needed_keys:
        count = await db.fetch_val(
            "SELECT count(*) FROM presence.editor_images WHERE discord_id = $1",
            discord_id,
        )
        if int(count or 0) + len(needed_keys) > editor_images.MAX_IMAGES_PER_USER:
            raise PresetError(429, "too_many_images")

    created: list[tuple[str, str]] = []
    cache: dict[str, str] = {}
    try:
        for field in _IMAGE_FIELDS:
            img = config.get(field)
            if not isinstance(img, dict):
                continue
            url = img.get("url")
            if not isinstance(url, str) or not url.strip():
                continue
            if url in cache:
                img["url"] = cache[url]
                continue
            if _image_key_from_url(url) is None:
                cache[url] = url  # внешний URL — owner-зависимости нет
                continue
            new_url = await _clone_owned_image(url, discord_id, created)
            img["url"] = new_url
            cache[url] = new_url
    except _CloneFailed as exc:
        await _rollback_clones(created, discord_id)
        logger.warning("preset copy: image clone failed: %s", exc)
        raise PresetError(409, "image_clone_failed") from None
    except Exception:
        await _rollback_clones(created, discord_id)
        raise
    return payload, created


async def copy_preset(
    discord_id: str, preset_id: str
) -> dict[str, Any] | None:
    """Скопировать публичную кастомку в аккаунт пользователя.

    Создаётся НЕЗАВИСИМАЯ приватная запись: правки/удаление оригинала
    не влияют на копию, hosted-изображения клонируются all-or-nothing
    в хранилище копирующего (сбой → PresetError, клоны откачены,
    пресет не создаётся). Лимит 20 — под тем же advisory lock, что и
    create; при его срабатывании клоны тоже откатываются.
    None — оригинал не публичный/не существует (404 снаружи).
    """
    src = await db.fetch_one(
        """SELECT id, name, config, created_at, updated_at
           FROM presence.editor_presets
           WHERE id = $1::uuid AND visibility = 'public'""",
        preset_id,
    )
    if src is None:
        return None
    payload = _payload(src)
    payload, clones = await _clone_preset_images(payload, discord_id)

    lock_key = f"editor-presets:{discord_id}"
    pool = db.pool()
    row = None
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                "SELECT pg_advisory_lock(hashtext($1)::bigint)", lock_key
            )
            try:
                count = await conn.fetchval(
                    "SELECT count(*) FROM presence.editor_presets WHERE discord_id = $1",
                    discord_id,
                )
                if int(count or 0) >= MAX_PRESETS_PER_USER:
                    raise PresetError(409, "limit_reached")
                row = await conn.fetchrow(
                    """INSERT INTO presence.editor_presets
                         (discord_id, name, config, visibility)
                       VALUES ($1, $2, $3::jsonb, 'private')
                       RETURNING id, name, config, visibility,
                                 created_at, updated_at""",
                    discord_id,
                    src["name"],
                    json.dumps(payload, ensure_ascii=False),
                )
            finally:
                await conn.execute(
                    "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
                )
    except Exception:
        # Сбой до/при вставке — клоны не должны остаться сиротами.
        # Если INSERT уже закоммитился (строка есть), откатывать
        # нельзя: пресет ссылается на клоны — оставляем как есть.
        if row is None:
            await _rollback_clones(clones, discord_id)
        raise
    return _item(row)
