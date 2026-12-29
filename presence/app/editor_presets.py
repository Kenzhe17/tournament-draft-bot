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
from datetime import UTC, datetime
from typing import Any

from . import db

logger = logging.getLogger(__name__)

MAX_PRESETS_PER_USER = 20
NAME_MAX = 60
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
        """SELECT id, name, config, created_at, updated_at
           FROM presence.editor_presets
           WHERE discord_id = $1
           ORDER BY updated_at DESC""",
        discord_id,
    )
    return [_item(r) for r in rows]


async def get_preset(discord_id: str, preset_id: str) -> dict[str, Any] | None:
    row = await db.fetch_one(
        """SELECT id, name, config, created_at, updated_at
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
    discord_id: str, name: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """Создать пресет. Лимит 20 проверяется под advisory lock —
    параллельные create не пробьют лимит."""
    lock_key = f"editor-presets:{discord_id}"
    pool = db.pool()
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
                """INSERT INTO presence.editor_presets (discord_id, name, config)
                   VALUES ($1, $2, $3::jsonb)
                   RETURNING id, name, config, created_at, updated_at""",
                discord_id,
                name,
                json.dumps(payload, ensure_ascii=False),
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
) -> dict[str, Any] | None:
    """Обновить имя и/или конфигурацию. None — пресет не найден/чужой."""
    row = await db.fetch_one(
        """UPDATE presence.editor_presets
           SET name = COALESCE($3, name),
               config = COALESCE($4::jsonb, config),
               updated_at = now()
           WHERE id = $1::uuid AND discord_id = $2
           RETURNING id, name, config, created_at, updated_at""",
        preset_id,
        discord_id,
        name,
        json.dumps(payload, ensure_ascii=False) if payload is not None else None,
    )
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


async def list_member_presets() -> list[dict[str, Any]]:
    """Пресеты всех авторизованных editor-пользователей (диалог
    «Пресеты участников»). Только чтение — буст не требуется."""
    rows = await db.fetch_all(
        """SELECT p.id, p.name, p.config, p.created_at, p.updated_at,
                  COALESCE(NULLIF(a.global_name, ''),
                           NULLIF(a.username, ''), 'Участник') AS author
           FROM presence.editor_presets p
           JOIN presence.editor_auth a ON a.discord_id = p.discord_id
           ORDER BY p.updated_at DESC
           LIMIT $1""",
        MEMBER_PRESETS_LIMIT,
    )
    return [_item(r, author=r["author"]) for r in rows]
