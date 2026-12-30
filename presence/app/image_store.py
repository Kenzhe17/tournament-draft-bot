"""Хранилище пользовательских изображений Editor.

Абстракция ImageStore с двумя backend'ами:

- LocalImageStore — файловая система (dev, тесты, single-node deploy
  с персистентным volume). Корень: PRESENCE_IMAGE_DIR / DATA_DIR/images.
- S3ImageStore — S3-compatible object storage (Railway Buckets,
  Cloudflare R2, AWS S3). Включается PRESENCE_IMAGE_S3_BUCKET.
  boto3 импортируется лениво — зависимость не нужна локальному
  backend'у и не замедляет запуск.

Публичный URL файла: {PRESENCE_PUBLIC_URL}{base}/api/images/{key}
(собственный endpoint, Discord забирает без авторизации) либо
PRESENCE_IMAGE_PUBLIC_BASE/{key} при явном override (CDN/bucket).
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Protocol

from .config import SETTINGS, base_path

logger = logging.getLogger(__name__)

# Плоское безопасное имя: без разделителей пути, только
# [A-Za-z0-9_-] и расширение из whitelist. Никакого path traversal —
# ключ никогда не интерпретируется как путь с '../'.
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}\.(png|jpe?g|webp)$")

EXT_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def valid_key(key: str) -> bool:
    return bool(KEY_RE.match(key))


class ImageStore(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...
    async def get(self, key: str) -> tuple[bytes, str] | None: ...
    async def delete(self, key: str) -> None: ...


class LocalImageStore:
    """Файлы на диске: {root}/{key}. Чтение/запись через to_thread —
    FS-вызовы синхронны и не должны блокировать event loop."""

    def __init__(self, root: str) -> None:
        self._root = Path(root)

    def _path(self, key: str) -> Path:
        # valid_key гарантирует отсутствие разделителей; дополнительно
        # сверяем resolved-путь с root — защита от любой ошибки выше.
        p = (self._root / key).resolve()
        if self._root.resolve() not in p.parents and p != self._root.resolve():
            raise ValueError("invalid storage key")
        return p

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        def _w() -> None:
            path = self._path(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        await asyncio.to_thread(_w)

    async def get(self, key: str) -> tuple[bytes, str] | None:
        def _r() -> tuple[bytes, str] | None:
            try:
                path = self._path(key)
                data = path.read_bytes()
            except (OSError, ValueError):
                return None
            ext = path.suffix.lower()
            return data, EXT_MIME.get(ext, "application/octet-stream")
        return await asyncio.to_thread(_r)

    async def delete(self, key: str) -> None:
        def _d() -> None:
            try:
                self._path(key).unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
        await asyncio.to_thread(_d)


class S3ImageStore:
    """S3-compatible backend (boto3, sync-вызовы через to_thread)."""

    def __init__(self, bucket: str, prefix: str, endpoint: str) -> None:
        self._bucket = bucket
        self._prefix = prefix.strip("/")
        self._endpoint = endpoint or None
        self._client = None

    def _s3key(self, key: str) -> str:
        return f"{self._prefix}/{key}" if self._prefix else key

    def _c(self):
        if self._client is None:
            import boto3  # ленивый импорт: не нужен для local backend
            kwargs: dict = {"region_name": "auto"}
            if self._endpoint:
                kwargs["endpoint_url"] = self._endpoint
            self._client = boto3.client("s3", **kwargs)
        return self._client

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(
            self._c().put_object,
            Bucket=self._bucket,
            Key=self._s3key(key),
            Body=data,
            ContentType=content_type,
            CacheControl="public, max-age=31536000, immutable",
        )

    async def get(self, key: str) -> tuple[bytes, str] | None:
        try:
            obj = await asyncio.to_thread(
                self._c().get_object, Bucket=self._bucket, Key=self._s3key(key)
            )
            data = await asyncio.to_thread(obj["Body"].read)
        except Exception:  # noqa: BLE001 — NoSuchKey/сеть → 404 на уровне роута
            return None
        ctype = obj.get("ContentType") or EXT_MIME.get(
            Path(key).suffix.lower(), "application/octet-stream"
        )
        return data, ctype

    async def delete(self, key: str) -> None:
        try:
            await asyncio.to_thread(
                self._c().delete_object,
                Bucket=self._bucket,
                Key=self._s3key(key),
            )
        except Exception:  # noqa: BLE001 — best-effort
            logger.warning("s3 image delete failed for %s", key)


_store: ImageStore | None = None


def get_store() -> ImageStore:
    """Единственный экземпляр backend'а на процесс (lazily)."""
    global _store
    if _store is None:
        if SETTINGS.image_s3_bucket:
            _store = S3ImageStore(
                SETTINGS.image_s3_bucket,
                SETTINGS.image_s3_prefix,
                SETTINGS.image_s3_endpoint,
            )
        else:
            _store = LocalImageStore(SETTINGS.image_dir)
        logger.info(
            "editor image store: %s",
            "s3:%s" % SETTINGS.image_s3_bucket
            if SETTINGS.image_s3_bucket
            else f"local:{SETTINGS.image_dir}",
        )
    return _store


def reset_store() -> None:
    """Сброс singleton'а — для тестов с monkeypatch env."""
    global _store
    _store = None


def public_url(key: str) -> str:
    """Публичный HTTPS URL изображения для Discord activity assets."""
    if SETTINGS.image_public_base:
        return f"{SETTINGS.image_public_base}/{key}"
    return f"{SETTINGS.public_url}{base_path()}/api/images/{key}"
