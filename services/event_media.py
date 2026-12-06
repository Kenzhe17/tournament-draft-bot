"""Общая media pipeline спонтанных событий (EVENTS EXPANSION).

НЕ arbitrary URL runtime: ассеты — только bundled-файлы внутри
пакета ``content/events/media/<game_id>/`` с манифестом
``manifest.json``. На каждое медиа:

- ``rights`` — обязательные metadata прав (source/license/owner);
- ``mime`` — allowlist MIME (image/png|jpeg|webp, image/gif);
- ``bytes`` — размер в пределах лимита (default 8 MiB);
- ``sha256`` — checksum содержимого, проверяется при resolve;
- имя файла — opaque (``<sha256[:16]>.<ext>``), никогда не
  пользовательский ввод и не URL.

Fail-closed: отсутствующий/битый ассет → ``resolve`` возвращает
None → engine исключает тип из выбора (prepare fails) и
освобождает резервацию каталога. Ошибка одного ассета не роняет
бота и не ломает остальные игры.

Хранилище: bundled в образе (Docker), БЕЗ новых томов и секретов.
Discord-вложения собираются в cogs/coin_drop.py /
services/event_card_ui.py из ``AssetRef.path`` — этот модуль
Discord не импортирует.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MEDIA_ROOT = "content/events/media"
MANIFEST_NAME = "manifest.json"

ALLOWED_MIME = frozenset({
    "image/png", "image/jpeg", "image/webp", "image/gif",
})
_MIME_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
}
MAX_ASSET_BYTES_DEFAULT = 8 * 1024 * 1024
MAX_MANIFEST_ASSETS = 500
ASSET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,80}$")
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")


@dataclass(frozen=True)
class AssetRef:
    """Разрешённый ассет: opaque-имя, реальный путь, MIME."""
    game_id: str
    asset_id: str
    path: Path
    mime: str
    filename: str          # opaque: <sha256[:16]>.<ext>
    sha256: str
    bytes: int
    rights: dict[str, str]


def _media_dir(game_id: str) -> Path | None:
    p = Path(__file__).resolve().parents[1] / MEDIA_ROOT / game_id
    return p if p.is_dir() else None


def _import_media_file(game_id: str, rel: str):
    """Чтение bundled-файла: importlib.resources → fs fallback
    (тот же паттерн, что services/event_content._import_file)."""
    from importlib import resources
    try:
        return resources.files("content.events.media") \
            .joinpath(game_id, rel).open("rb")
    except Exception:
        base = _media_dir(game_id)
        if base is None:
            raise FileNotFoundError(rel)
        return (base / rel).open("rb")


def _load_manifest_file(game_id: str) -> dict[str, Any] | None:
    try:
        with _import_media_file(game_id, MANIFEST_NAME) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


@cache
def bundled_manifest(game_id: str) -> dict[str, Any] | None:
    """Манифест bundled-медиа игры (кэш — статика образа)."""
    data = _load_manifest_file(game_id)
    if data is None:
        return None
    errors = validate_manifest(data, game_id)
    if errors:
        logger.error("media manifest %s invalid: %s",
                     game_id, errors[:10])
        return None
    return data


def manifest_assets(manifest: dict[str, Any] | None
                    ) -> dict[str, dict[str, Any]]:
    if not manifest:
        return {}
    assets = manifest.get("assets")
    return assets if isinstance(assets, dict) else {}


def validate_manifest(data: Any, game_id: str) -> list[str]:
    """Структурная валидация манифеста. [] = валиден."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["manifest is not an object"]
    if data.get("game") != game_id:
        errors.append(f"game mismatch: {data.get('game')!r}")
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    assets = data.get("assets")
    if not isinstance(assets, dict) or not assets:
        return errors + ["assets must be a non-empty object"]
    if len(assets) > MAX_MANIFEST_ASSETS:
        errors.append(f"too many assets: {len(assets)}")
    for aid, meta in assets.items():
        tag = f"assets[{aid!r}]"
        if not isinstance(aid, str) or not ASSET_ID_RE.match(aid):
            errors.append(f"{tag}: bad asset_id")
            continue
        if not isinstance(meta, dict):
            errors.append(f"{tag}: not an object")
            continue
        fname = meta.get("file")
        if not isinstance(fname, str) or "/" in fname \
                or "\\" in fname or fname in ("", ".", ".."):
            errors.append(f"{tag}: unsafe file name {fname!r}")
        mime = meta.get("mime")
        if mime not in ALLOWED_MIME:
            errors.append(f"{tag}: mime not allowed {mime!r}")
        size = meta.get("bytes")
        if not isinstance(size, int) or size <= 0 \
                or size > MAX_ASSET_BYTES_DEFAULT:
            errors.append(f"{tag}: bad bytes {size!r}")
        sha = meta.get("sha256")
        if not isinstance(sha, str) or not _SHA256_RE.match(sha):
            errors.append(f"{tag}: bad sha256")
        rights = meta.get("rights")
        if not isinstance(rights, dict):
            errors.append(f"{tag}: rights required")
        else:
            for rk in ("source", "license"):
                if not str(rights.get(rk) or "").strip():
                    errors.append(f"{tag}: rights.{rk} required")
    return errors


def build_manifest(game_id: str, files: dict[str, bytes],
                   rights: dict[str, dict[str, str]]) -> dict:
    """Построить манифест из {asset_id: bytes} (для tooling/tests).

    Имя файла — opaque ``<sha256[:16]>.<ext>`` по MIME-маппингу
    из ``mime`` записи ``rights``-map: rights[aid] должен
    содержать ``mime``. Возвращает {"manifest":..., "files":
    {fname: bytes}} — вызывающий пишет файлы сам."""
    assets: dict[str, Any] = {}
    out_files: dict[str, bytes] = {}
    for aid, blob in files.items():
        meta = rights.get(aid) or {}
        mime = str(meta.get("mime") or "")
        ext = _MIME_EXT.get(mime)
        if ext is None:
            raise ValueError(f"{aid}: mime {mime!r} not allowed")
        sha = hashlib.sha256(blob).hexdigest()
        fname = f"{sha[:16]}.{ext}"
        assets[aid] = {
            "file": fname, "mime": mime, "bytes": len(blob),
            "sha256": sha,
            "rights": {k: str(v) for k, v in meta.items()
                       if k != "mime"},
        }
        out_files[fname] = blob
    return {"manifest": {"schema_version": 1, "game": game_id,
                         "assets": assets},
            "files": out_files}


def resolve(game_id: str, asset_id: str) -> AssetRef | None:
    """Fail-closed разрешение asset_id → AssetRef.

    Проверяет: манифест валиден, запись есть, файл существует,
    размер/MIME/sha256 совпадают. None при любой проблеме —
    caller обязан исключить игру из выбора."""
    manifest = bundled_manifest(game_id)
    if manifest is None:
        return None
    meta = manifest_assets(manifest).get(str(asset_id))
    if not isinstance(meta, dict):
        return None
    fname = str(meta.get("file") or "")
    if "/" in fname or "\\" in fname or not fname:
        return None
    mime = str(meta.get("mime") or "")
    if mime not in ALLOWED_MIME:
        return None
    try:
        size = int(meta.get("bytes") or 0)
    except (TypeError, ValueError):
        return None
    if size <= 0 or size > MAX_ASSET_BYTES_DEFAULT:
        return None
    sha = str(meta.get("sha256") or "")
    if not _SHA256_RE.match(sha):
        return None
    try:
        with _import_media_file(game_id, fname) as fh:
            blob = fh.read(MAX_ASSET_BYTES_DEFAULT + 1)
    except Exception:
        return None
    if len(blob) != size or len(blob) > MAX_ASSET_BYTES_DEFAULT:
        return None
    if hashlib.sha256(blob).hexdigest() != sha:
        logger.warning("media checksum mismatch game=%s asset=%s",
                       game_id, asset_id)
        return None
    rights = meta.get("rights")
    return AssetRef(
        game_id=game_id, asset_id=str(asset_id),
        path=_resolve_fs_path(game_id, fname), mime=mime,
        filename=fname, sha256=sha, bytes=size,
        rights=dict(rights) if isinstance(rights, dict) else {})


def _resolve_fs_path(game_id: str, fname: str) -> Path:
    """Файловый путь для discord.File (BytesIO не нужен —
    discord.py читает path лениво; bundled-файл стабилен)."""
    base = _media_dir(game_id)
    if base is not None and (base / fname).is_file():
        return base / fname
    # Fallback для wheel/zip-окружения: распаковать в temp —
    # редкий случай, данные те же байты (sha256 проверен выше).
    import tempfile
    data = _import_media_file_bytes(game_id, fname)
    fd, tmp = tempfile.mkstemp(prefix="riz3ev_", suffix="_" + fname)
    import os
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    return Path(tmp)


def _import_media_file_bytes(game_id: str, fname: str) -> bytes:
    with _import_media_file(game_id, fname) as fh:
        return fh.read()


def entry_asset_ids(entry: Mapping[str, Any]) -> list[str]:
    """asset_id, на которые ссылается запись каталога.

    Контракт: ``entry["media"]`` — dict {slot: asset_id} или
    ``entry["assets"]`` — list[asset_id]."""
    out: list[str] = []
    media = entry.get("media")
    if isinstance(media, dict):
        out.extend(str(v) for v in media.values() if v)
    elif isinstance(media, str) and media:
        out.append(media)
    assets = entry.get("assets")
    if isinstance(assets, list):
        out.extend(str(a) for a in assets if a)
    elif isinstance(assets, str) and assets:
        out.append(assets)
    return list(dict.fromkeys(out))


def verify_entry_assets(game_id: str, entry: Mapping[str, Any]
                        ) -> list[str]:
    """Fail-closed проверка ассетов записи каталога.

    Возвращает список отсутствующих/битых asset_id (пустой = ok).
    Запись с битыми ассетами не должна выбираться для события."""
    ids = entry_asset_ids(entry)
    if not ids:
        return []
    if bundled_manifest(game_id) is None:
        return ids  # манифест отсутствует → все ссылки биты
    bad = []
    for aid in ids:
        if resolve(game_id, aid) is None:
            bad.append(aid)
    return bad


def verify_config_assets(game_id: str, config: Mapping[str, Any],
                         content: Mapping[str, Any] | None = None
                         ) -> list[str]:
    """Проверка ассетов, задействованных в prepared config.

    ``config["media"]`` (dict slot→asset_id) и/или поля записи
    каталога ``content``. Битая ссылка → id в списке."""
    ids: list[str] = []
    cfg_media = config.get("media")
    if isinstance(cfg_media, dict):
        ids.extend(str(v) for v in cfg_media.values() if v)
    if content:
        ids.extend(entry_asset_ids(content))
    ids = list(dict.fromkeys(ids))
    if not ids:
        return []
    return [aid for aid in ids if resolve(game_id, aid) is None]
