# ruff: noqa: BLE001, S110
"""Quiz Time V2 — media asset preparation pipeline for Discord.

Готовит SIQ-медиа к публикации как native Discord attachments ДО начала
игры (контракт §5 Assets, §6.4/§6.6/§6.8/§6.10):

- Pillow — изображения (JPG/PNG/GIF/WebP нативно, BMP/TIFF и прочие
  открываемые Pillow форматы -> PNG); метаданные (EXIF/комментарии)
  срезаются при пересохранении.
- FFmpeg/ffprobe — аудио и видео. Нативные для Discord форматы
  проходят stream-copy remux со снятием метаданных; несовместимые
  транскодируются (audio -> MP3, video -> H.264/AAC MP4).
- image+audio в одном parallel_group одной фазы -> композиция в MP4
  (статичная картинка + аудиодорожка). Никогда не смешиваются элементы
  разных фаз: будущие подсказки/ответы не запечатываются в перематываемое
  видео (контракт §6.4, §8.4).
- HTML никогда не исполняется и не загружается: извлекается только
  статический текст -> .txt attachment (контракт §6.8).
- Имена файлов для upload — безопасный ASCII ``a{sha256(asset_key)[:12]}.{ext}``:
  не содержат исходного имени из пакета и не могут утечь ответ
  (контракт §6.10).
- Измеряются реальные size/sha256/duration (ffprobe для A/V, Pillow для
  изображений).

Ресурсы: volume budget (default 500 MB, env ``QUIZ_V2_MEDIA_BUDGET_BYTES``),
квота резерваций, asset leases (защита файлов активной игры от LRU-очистки),
bounded LRU для подготовленных файлов. Оригиналы пакета (``originals/``)
и ``.siq``-архивы никогда не удаляются автоматически. Атомарные записи
(tmp + os.replace), лимиты RAM/CPU/disk, subprocess timeout, отмена.
FFmpeg запускается с ``-protocol_whitelist file,pipe`` — внешняя сеть
недоступна. Публичного медиасервера нет: наружу отдаются только
подготовленные локальные файлы.

Seam для Agent 03 (renderer): ``AssetResolver.attachments_for_plan(plan)``
(или ``attachments_for_step``) возвращает ``list[PreparedAttachment]``
для одного RenderPlan-шага — renderer превращает каждый в
``discord.File(str(att.path), filename=att.filename)``.

DNS rebinding в ``services/quiz_time/fetch.py`` — задокументированное
ограничение, чинится Agent 06/00 (connect-by-IP + SNI); данный модуль
внешние URL не скачивает вообще — источники только локальные файлы.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any

from services.quiz_time.v2 import contracts as C

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ env


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


# Эффективный лимит Discord attachments. Консервативный default 10 MiB
# (free tier); оператор поднимает env под Nitro/boosted guild.
DISCORD_UPLOAD_LIMIT_BYTES = _env_int("QUIZ_V2_UPLOAD_LIMIT_BYTES", 10 * 1024 * 1024)
MEDIA_BUDGET_BYTES = _env_int("QUIZ_V2_MEDIA_BUDGET_BYTES", 500 * 1024 * 1024)
MEDIA_CACHE_BYTES = _env_int("QUIZ_V2_MEDIA_CACHE_BYTES", 256 * 1024 * 1024)
MAX_IMAGE_PIXELS = _env_int("QUIZ_V2_MAX_IMAGE_PIXELS", 64_000_000)
FFMPEG_TIMEOUT_S = _env_int("QUIZ_V2_FFMPEG_TIMEOUT_S", 120)
FFPROBE_TIMEOUT_S = _env_int("QUIZ_V2_FFPROBE_TIMEOUT_S", 30)
FFMPEG_THREADS = max(1, _env_int("QUIZ_V2_FFMPEG_THREADS", 2))
FFMPEG_PRESET = os.getenv("QUIZ_V2_FFMPEG_PRESET", "veryfast")
MAX_PREPARED_FILE_BYTES = _env_int("QUIZ_V2_MAX_PREPARED_BYTES", 400 * 1024 * 1024)
MAX_CONCURRENT_PREPARE = max(1, _env_int("QUIZ_V2_MAX_PREPARE_WORKERS", 2))

# Нативные для Discord inline-playback форматы.
IMAGE_NATIVE_EXT = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})
AUDIO_NATIVE_EXT = frozenset({".mp3", ".ogg", ".oga", ".opus", ".flac"})
VIDEO_NATIVE_EXT = frozenset({".mp4"})
VIDEO_NATIVE_CODECS = frozenset({"h264", "mpeg4"})
# Аудио-кодеки, которые считаем совместимыми внутри MP4-контейнера.
MP4_AUDIO_OK = frozenset({"aac", "mp3", "mp4a", "opus", "flac", "pcm_s16le"})

MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".wma": "audio/x-ms-wma",
    ".aif": "audio/aiff",
    ".aiff": "audio/aiff",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".txt": "text/plain; charset=utf-8",
}

_SAFE_EXT_RE = re.compile(r"[^a-z0-9]")


# ------------------------------------------------------------------ errors


class AssetPrepareError(C.V2Error):
    """Сбой подготовки asset. ``reason`` — стабильный машинный код."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class QuotaExceeded(AssetPrepareError):
    """Превышен volume budget хранилища."""


class AssetPrepareCancelled(AssetPrepareError):
    """Подготовка отменена (cancel event / shutdown)."""


# ------------------------------------------------------------------ tools


@dataclass(frozen=True)
class MediaInfo:
    """Результат ffprobe: реальные размер/длительность/кодеки."""

    duration_ms: int | None = None
    width: int | None = None
    height: int | None = None
    video_codec: str = ""
    audio_codec: str = ""
    has_video: bool = False
    has_audio: bool = False
    format_name: str = ""


class MediaTools:
    """Тонкая обёртка над ffmpeg/ffprobe с лимитами и безопасностью.

    ffmpeg запускается с ``-protocol_whitelist file,pipe`` — сетевые
    протоколы (http/tcp/...) внутри ffmpeg недоступны. ``-nostdin``
    исключает зависание на интерактивных промптах. Все вызовы имеют
    timeout и опциональную отмену.
    """

    def __init__(
        self,
        *,
        ffmpeg_path: str | None = None,
        ffprobe_path: str | None = None,
        ffmpeg_timeout_s: int = FFMPEG_TIMEOUT_S,
        ffprobe_timeout_s: int = FFPROBE_TIMEOUT_S,
        threads: int = FFMPEG_THREADS,
        cancel: Callable[[], bool] | None = None,
        run_cmd: Callable[..., subprocess.CompletedProcess] | None = None,
    ) -> None:
        self.ffmpeg = self._resolve_tool(
            ffmpeg_path
            if ffmpeg_path is not None
            else os.getenv("QUIZ_V2_FFMPEG_PATH"),
            "ffmpeg",
        )
        self.ffprobe = self._resolve_tool(
            ffprobe_path
            if ffprobe_path is not None
            else os.getenv("QUIZ_V2_FFPROBE_PATH"),
            "ffprobe",
        )
        self.ffmpeg_timeout_s = ffmpeg_timeout_s
        self.ffprobe_timeout_s = ffprobe_timeout_s
        self.threads = threads
        self._cancel = cancel
        # run_cmd инъецируется тестами (fake ffmpeg/ffprobe).
        self._run_cmd = run_cmd or self._popen_run

    @staticmethod
    def _resolve_tool(explicit: str | None, name: str) -> str | None:
        """which() принимает и явный путь, и имя из PATH; несуществующий
        явный путь -> None (инструмент недоступен, не падаем позже)."""
        return shutil.which(explicit) if explicit else shutil.which(name)

    # -- availability -------------------------------------------------
    @property
    def ffmpeg_available(self) -> bool:
        return bool(self.ffmpeg)

    @property
    def ffprobe_available(self) -> bool:
        return bool(self.ffprobe)

    @property
    def av_available(self) -> bool:
        return bool(self.ffmpeg and self.ffprobe)

    def _check_cancel(self) -> None:
        if self._cancel is not None and self._cancel():
            raise AssetPrepareCancelled("cancelled")

    # -- subprocess ----------------------------------------------------
    def _popen_run(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float,
        capture: bool = True,
    ) -> subprocess.CompletedProcess:
        """Запуск с deadline + опрос cancel каждые ~200ms.

        При timeout/cancel процесс убивается, временные файлы чистятся
        вызывающей стороной.
        """
        env = dict(os.environ)
        # Минимизация окружения для ffmpeg: без прокси/секретов CI.
        for k in list(env):
            if k.upper().startswith(
                ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "QUIZ_V2_")
            ):
                env.pop(k, None)
        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
            env=env,
        )
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                out, err = proc.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if self._cancel is not None and self._cancel():
                    proc.kill()
                    proc.communicate()
                    raise AssetPrepareCancelled("cancelled")
                if time.monotonic() >= deadline:
                    proc.kill()
                    proc.communicate()
                    raise AssetPrepareError(
                        "subprocess_timeout", f"{Path(str(argv[0])).name} >{timeout_s}s"
                    )
        rc = proc.returncode
        cp = subprocess.CompletedProcess(list(argv), rc, out, err)
        self._check_cancel()
        return cp

    def _run(self, argv: Sequence[str], *, timeout_s: float) -> None:
        cp = self._run_cmd(argv, timeout_s=timeout_s)
        if cp.returncode != 0:
            err = (cp.stderr or b"")[-2000:].decode("utf-8", "replace").strip()
            raise AssetPrepareError("ffmpeg_failed", f"rc={cp.returncode} {err}")

    # -- ffmpeg/ffprobe wrappers ----------------------------------------
    def _ffmpeg_base(self) -> list[str]:
        assert self.ffmpeg
        return [
            self.ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-v",
            "error",
            "-y",
            # Только локальные протоколы: ffmpeg не имеет доступа к сети.
            "-protocol_whitelist",
            "file,pipe",
        ]

    def probe(self, path: Path) -> MediaInfo | None:
        """ffprobe -> MediaInfo. None при отсутствии ffprobe/ошибке."""
        if not self.ffprobe:
            return None
        cp = self._run_cmd(
            [
                self.ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            timeout_s=self.ffprobe_timeout_s,
        )
        if cp.returncode != 0:
            return None
        try:
            data = json.loads(cp.stdout or b"{}")
        except (ValueError, TypeError):
            return None
        duration_ms: int | None = None
        try:
            dur = float((data.get("format") or {}).get("duration") or 0)
            duration_ms = int(dur * 1000) if dur > 0 else None
        except (TypeError, ValueError):
            duration_ms = None
        width = height = None
        vcodec = acodec = ""
        has_v = has_a = False
        fmt = ""
        for s in data.get("streams") or []:
            codec = str(s.get("codec_name") or "")
            stype = str(s.get("codec_type") or "")
            if stype == "video" and not has_v:
                has_v = True
                vcodec = codec
                try:
                    width = int(s.get("width") or 0) or None
                    height = int(s.get("height") or 0) or None
                except (TypeError, ValueError):
                    pass
            elif stype == "audio" and not has_a:
                has_a = True
                acodec = codec
        fmt = str((data.get("format") or {}).get("format_name") or "")
        return MediaInfo(
            duration_ms=duration_ms,
            width=width,
            height=height,
            video_codec=vcodec,
            audio_codec=acodec,
            has_video=has_v,
            has_audio=has_a,
            format_name=fmt,
        )

    def remux_strip(self, src: Path, dst: Path, kind: str) -> None:
        """Stream-copy без перекодирования + снятие метаданных.

        Используется для нативно-совместимых A/V: контент не меняется,
        теги/обложки вырезаются.
        """
        if kind == "audio":
            maps = ["-map", "0:a:0?"]
            acodec = ["-c:a", "copy"]
        else:
            maps = ["-map", "0:v:0?", "-map", "0:a:0?"]
            acodec = ["-c:v", "copy", "-c:a", "copy"]
        self._run(
            self._ffmpeg_base()
            + [
                "-i",
                str(src),
                *maps,
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                *acodec,
                "-movflags",
                "+faststart",
                str(dst),
            ],
            timeout_s=self.ffmpeg_timeout_s,
        )

    def transcode_audio_mp3(self, src: Path, dst: Path) -> None:
        self._run(
            self._ffmpeg_base()
            + [
                "-i",
                str(src),
                "-map",
                "0:a:0?",
                "-vn",
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                "-c:a",
                "libmp3lame",
                "-q:a",
                "4",
                str(dst),
            ],
            timeout_s=self.ffmpeg_timeout_s,
        )

    def transcode_video_mp4(self, src: Path, dst: Path) -> None:
        """H.264/AAC MP4. БЕЗ -shortest/-t: длительность не обрезается."""
        self._run(
            self._ffmpeg_base()
            + [
                "-i",
                str(src),
                "-map",
                "0:v:0?",
                "-map",
                "0:a:0?",
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                "-c:v",
                "libx264",
                "-preset",
                FFMPEG_PRESET,
                "-crf",
                "23",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-threads",
                str(self.threads),
                "-movflags",
                "+faststart",
                str(dst),
            ],
            timeout_s=self.ffmpeg_timeout_s,
        )

    def compose_image_audio_mp4(
        self,
        image: Path,
        audio: Path,
        dst: Path,
    ) -> None:
        """Статичная картинка + аудио -> MP4. Длительность = длине аудио;
        картинка не обрезается (scale только до чётных размеров для
        yuv420p)."""
        self._run(
            self._ffmpeg_base()
            + [
                "-loop",
                "1",
                "-i",
                str(image),
                "-i",
                str(audio),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                "-c:v",
                "libx264",
                "-preset",
                FFMPEG_PRESET,
                "-tune",
                "stillimage",
                "-crf",
                "23",
                "-pix_fmt",
                "yuv420p",
                "-vf",
                "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-threads",
                str(self.threads),
                "-shortest",
                "-movflags",
                "+faststart",
                str(dst),
            ],
            timeout_s=self.ffmpeg_timeout_s,
        )


# ------------------------------------------------------------------ store


@dataclass(frozen=True)
class PreparedAttachment:
    """Готовый к upload файл. Seam для Agent 03:

    ``discord.File(str(att.path), filename=att.filename)``.

    ``filename`` — безопасный ASCII, уникальный, lowercase ext; не
    содержит исходных имён/ответов пакета.
    """

    asset_key: str
    path: Path
    filename: str
    mime: str
    size: int
    sha256: str
    kind: str  # image | audio | video | text
    duration_ms: int | None = None

    def open_binary(self):
        return open(self.path, "rb")


@dataclass
class _Reservation:
    n: int
    store: AssetStore
    done: bool = False

    def commit(self) -> None:
        if not self.done:
            self.done = True
            with self.store._lock:
                self.store._reserved = max(0, self.store._reserved - self.n)

    def release(self) -> None:
        self.commit()


class AssetStore:
    """Файловое хранилище подготовленных media на volume.

    - ``originals/`` — исходные файлы пакета: НИКОГДА не удаляются
      автоматически и не участвуют в LRU.
    - ``prepared/`` — подготовленные для upload файлы: bounded LRU,
      чистятся только если не leased и не превышают cache budget.
    - ``tmp/`` — временные файлы атомарных записей; чистятся при
      старте и на failure.
    - Volume budget — жёсткая квота: ``reservation()`` падает с
      ``QuotaExceeded`` до записи, если ``usage + reserved + n``
      превысит budget (никакой частичной записи — контракт §6.8).
    - Leases: ``acquire(asset_key)``/``release(asset_key)`` — активная
      игра держит lease на нужные assets; LRU их не трогает.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        budget_bytes: int = MEDIA_BUDGET_BYTES,
        cache_bytes: int = MEDIA_CACHE_BYTES,
        disk_free: Callable[[Path], int] | None = None,
    ) -> None:
        self.root = Path(root)
        self.originals_dir = self.root / "originals"
        self.prepared_dir = self.root / "prepared"
        self.tmp_dir = self.root / "tmp"
        for d in (self.originals_dir, self.prepared_dir, self.tmp_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.budget_bytes = budget_bytes
        self.cache_bytes = cache_bytes
        self._disk_free = disk_free or (lambda p: shutil.disk_usage(p).free)
        self._lock = threading.RLock()
        self._leases: dict[str, int] = {}
        self._lru: OrderedDict[str, None] = OrderedDict()
        self._key_by_path: dict[str, str] = {}
        self._reserved = 0
        self._usage_cache: int | None = None
        self._tmp_counter = 0
        self._clean_tmp()
        self._scan_prepared()

    # -- internals ------------------------------------------------------
    def _clean_tmp(self) -> None:
        try:
            for p in self.tmp_dir.iterdir():
                try:
                    if p.is_file():
                        p.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def _iter_files(self, *dirs: Path) -> Iterable[Path]:
        for d in dirs:
            try:
                for p in d.rglob("*"):
                    if p.is_file():
                        yield p
            except OSError:
                continue

    def _dir_size(self, d: Path) -> int:
        total = 0
        for p in self._iter_files(d):
            try:
                total += p.stat().st_size
            except OSError:
                pass
        return total

    def usage_bytes(self) -> int:
        """Фактическое занятое место (originals+prepared+tmp), кэшировано
        до ближайшей записи."""
        with self._lock:
            if self._usage_cache is None:
                self._usage_cache = sum(
                    self._dir_size(d)
                    for d in (self.originals_dir, self.prepared_dir, self.tmp_dir)
                )
            return self._usage_cache

    def _invalidate_usage(self) -> None:
        self._usage_cache = None

    @staticmethod
    def _is_meta(rel: str) -> bool:
        return rel.endswith(".meta.json")

    def _scan_prepared(self) -> None:
        """Построить LRU-индекс и key-map для уже существующих файлов.
        ``*.meta.json`` sidecar'ы — не media, в индекс не входят."""
        with self._lock:
            for p in self._iter_files(self.prepared_dir):
                rel = p.relative_to(self.prepared_dir).as_posix()
                # Скрытые файлы и оборванные tmp-остатки — не media.
                if self._is_meta(rel) or ".tmp-" in rel or rel.startswith("."):
                    continue
                self._lru[rel] = None
                # asset_key восстанавливаем из sidecar-манифеста,
                # если он есть; иначе по имени файла.
                sidecar = p.with_suffix(p.suffix + ".meta.json")
                key = ""
                try:
                    if sidecar.is_file():
                        key = str(
                            json.loads(sidecar.read_text("utf-8")).get("asset_key")
                            or ""
                        )
                except (OSError, ValueError):
                    key = ""
                self._key_by_path[rel] = key or rel

    # -- quota / reservations -------------------------------------------
    def usage_report(self) -> dict[str, int]:
        with self._lock:
            return {
                "used": self.usage_bytes(),
                "reserved": self._reserved,
                "budget": self.budget_bytes,
                "prepared": self._dir_size(self.prepared_dir),
                "originals": self._dir_size(self.originals_dir),
            }

    @contextmanager
    def reservation(self, n: int):
        """Зарезервировать n байт квоты до записи. На превышении —
        QuotaExceeded до любых записей (нет частичной записи)."""
        if n < 0:
            raise AssetPrepareError("bad_reservation", str(n))
        with self._lock:
            if self.usage_bytes() + self._reserved + n > self.budget_bytes:
                raise QuotaExceeded(
                    "quota_exceeded",
                    f"need={n} used={self.usage_bytes()} "
                    f"reserved={self._reserved} budget={self.budget_bytes}",
                )
            self._reserved += n
        res = _Reservation(n, self)
        try:
            yield res
        finally:
            res.release()

    # -- leases -----------------------------------------------------------
    def acquire(self, asset_key: str) -> None:
        """Lease на asset: файлы ключа не эвиктятся, пока lease активен.
        Идемпотентный подсчёт ссылок — concurrent leases безопасны."""
        with self._lock:
            self._leases[asset_key] = self._leases.get(asset_key, 0) + 1

    def release(self, asset_key: str) -> None:
        with self._lock:
            n = self._leases.get(asset_key, 0)
            if n <= 1:
                self._leases.pop(asset_key, None)
            else:
                self._leases[asset_key] = n - 1

    @contextmanager
    def lease(self, asset_key: str):
        self.acquire(asset_key)
        try:
            yield
        finally:
            self.release(asset_key)

    def leased_keys(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._leases)

    # -- LRU ---------------------------------------------------------------
    def _is_leased_path(self, rel: str) -> bool:
        key = self._key_by_path.get(rel, rel)
        return key in self._leases

    def touch(self, asset_key: str) -> None:
        """Отметить asset_key как использованный (для LRU)."""
        with self._lock:
            for rel, k in self._key_by_path.items():
                if k == asset_key and rel in self._lru:
                    self._lru.move_to_end(rel)

    def evict_lru(self, *, max_bytes: int | None = None) -> list[str]:
        """Удалить наименееRecentlyUsed prepared-файлы сверх cache
        budget. Leased и originals не трогаются. Возвращает список
        удалённых storage_path."""
        limit = self.cache_bytes if max_bytes is None else max_bytes
        removed: list[str] = []
        with self._lock:
            prepared_total = self._dir_size(self.prepared_dir)
            while prepared_total > limit and self._lru:
                rel = next(iter(self._lru))
                if self._is_leased_path(rel):
                    # Пропускаем leased: сдвигаем в конец, чтобы не
                    # блокировать эвикцию остальных.
                    self._lru.move_to_end(rel)
                    if all(self._is_leased_path(r) for r in self._lru):
                        break
                    continue
                p = self.prepared_dir / rel
                try:
                    size = p.stat().st_size if p.exists() else 0
                    p.unlink()
                    sidecar = p.with_suffix(p.suffix + ".meta.json")
                    if sidecar.exists():
                        sidecar.unlink()
                    self._lru.pop(rel, None)
                    self._key_by_path.pop(rel, None)
                    prepared_total -= size
                    removed.append(rel)
                except OSError:
                    self._lru.pop(rel, None)
            if removed:
                self._invalidate_usage()
        return removed

    # -- writes -------------------------------------------------------------
    def _atomic_write(self, dst: Path, write_fn) -> None:
        """Атомарная запись: tmp-файл в том же каталоге + os.replace.
        При ошибке tmp удаляется."""
        dst.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._tmp_counter += 1
            tmp = dst.with_name(f".{dst.name}.tmp-{os.getpid()}-{self._tmp_counter}")
        try:
            write_fn(tmp)
            os.replace(tmp, dst)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    def _check_disk(self, dst_dir: Path, needed: int) -> None:
        free = self._disk_free(dst_dir)
        if free < needed + 8 * 1024 * 1024:
            raise AssetPrepareError("disk_space", f"free={free} need={needed}")

    def put_original(self, rel_path: str, src: Path | bytes) -> Path:
        """Сохранить исходный файл пакета в originals/ (не LRU, не
        удаляется автоматически). Возвращает abs path."""
        rel = _safe_relpath(rel_path)
        if rel is None:
            raise AssetPrepareError("unsafe_path", rel_path)
        dst = self.originals_dir / Path(*PurePosixPath(rel).parts)
        size = src.stat().st_size if isinstance(src, Path) else len(src)
        with self.reservation(size):
            self._check_disk(self.originals_dir, size)

            def _w(tmp: Path) -> None:
                if isinstance(src, Path):
                    shutil.copyfile(src, tmp)
                else:
                    tmp.write_bytes(src)

            self._atomic_write(dst, _w)
        self._invalidate_usage()
        return dst

    def put_prepared(
        self,
        asset_key: str,
        src: Path,
        *,
        ext: str,
        mime: str,
        size_hint: int = 0,
    ) -> dict[str, Any]:
        """Атомарно положить подготовленный файл в prepared/.

        Имя — ``a{sha256(asset_key)[:12]}.{ext}``: ASCII, lowercase ext,
        без исходного имени (не может утечь ответ). Возвращает dict с
        storage_path/filename/size/sha256. Квота и disk проверяются
        до записи.
        """
        ext = _SAFE_EXT_RE.sub("", ext.lower().lstrip(".")) or "bin"
        fname = f"a{hashlib.sha256(asset_key.encode('utf-8')).hexdigest()[:12]}.{ext}"
        rel = fname
        dst = self.prepared_dir / rel
        src_size = src.stat().st_size if src.exists() else size_hint
        with self.reservation(src_size):
            self._check_disk(self.prepared_dir, src_size)

            def _w(tmp: Path) -> None:
                shutil.copyfile(src, tmp)

            self._atomic_write(dst, _w)
        # Sidecar с asset_key для восстановления lease/key-map после
        # рестарта; в storage_path не входит.
        meta = dst.with_suffix(dst.suffix + ".meta.json")
        try:
            payload = json.dumps({"asset_key": asset_key}).encode("utf-8")

            def _wm(tmp: Path) -> None:
                tmp.write_bytes(payload)

            self._atomic_write(meta, _wm)
        except OSError:
            pass
        size = dst.stat().st_size
        sha = _sha256_file(dst)
        with self._lock:
            self._lru[rel] = None
            self._lru.move_to_end(rel)
            self._key_by_path[rel] = asset_key
        self._invalidate_usage()
        self.evict_lru()
        return {
            "storage_path": rel,
            "filename": fname,
            "size": size,
            "sha256": sha,
            "mime": mime,
            "path": dst,
        }

    def prepared_path(self, storage_path: str) -> Path | None:
        """abs path подготовленного файла по storage_path; None если
        отсутствует/небезопасен."""
        rel = _safe_relpath(storage_path)
        if (
            rel is None
            or "/" in rel
            or self._is_meta(rel)
            or ".tmp-" in rel
            or rel.startswith(".")
        ):
            return None
        p = self.prepared_dir / rel
        return p if p.is_file() else None

    def remove_prepared(self, storage_path: str) -> None:
        """Принудительное удаление prepared-файла (не originals).
        Leased-файлы не удаляются — возвращает False."""
        rel = _safe_relpath(storage_path)
        if rel is None or "/" in rel:
            return
        with self._lock:
            if self._is_leased_path(rel):
                return
            p = self.prepared_dir / rel
            try:
                if p.exists():
                    p.unlink()
                meta = p.with_suffix(p.suffix + ".meta.json")
                if meta.exists():
                    meta.unlink()
            except OSError:
                return
            self._lru.pop(rel, None)
            self._key_by_path.pop(rel, None)
            self._invalidate_usage()


# ------------------------------------------------------------------ helpers


def _safe_relpath(rel: str) -> str | None:
    """Нормализовать относительный путь; None при попытке выхода."""
    if not rel:
        return None
    v = unicodedata.normalize("NFC", rel).replace("\\", "/")
    v = v.lstrip("/")
    p = PurePosixPath(v)
    if p.is_absolute() or ".." in p.parts or not v:
        return None
    return "/".join(p.parts)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _mime_for(ext: str, kind: str = "") -> str:
    e = ext.lower()
    if e in MIME_BY_EXT:
        return MIME_BY_EXT[e]
    if kind == "audio":
        return "audio/mpeg"
    if kind == "video":
        return "video/mp4"
    if kind == "text":
        return "text/plain; charset=utf-8"
    return "application/octet-stream"


def _ext_of(path_or_name: str) -> str:
    return Path(path_or_name).suffix.lower()


def _kind_of_ext(ext: str) -> str:
    if ext in IMAGE_NATIVE_EXT or ext in {".bmp", ".tif", ".tiff"}:
        return "image"
    if ext in AUDIO_NATIVE_EXT or ext in {
        ".wav",
        ".m4a",
        ".aac",
        ".wma",
        ".aif",
        ".aiff",
    }:
        return "audio"
    if ext in VIDEO_NATIVE_EXT or ext in {".webm", ".mov", ".mkv", ".avi"}:
        return "video"
    if ext in {".html", ".htm"}:
        return "html"
    if ext == ".txt":
        return "text"
    return ""


# ------------------------------------------------------------------ html


class _TextExtractor(HTMLParser):
    """Извлекает видимый текст из HTML. Теги/атрибуты/скрипты не
    исполняются и не сохраняются — только текст."""

    _SKIP = frozenset({"script", "style", "noscript", "template", "head"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() in self._SKIP:
            self._skip += 1
        elif tag.lower() in {
            "p",
            "div",
            "br",
            "li",
            "tr",
            "h1",
            "h2",
            "h3",
            "h4",
            "section",
            "article",
        }:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag.lower() in self._SKIP and self._skip:
            self._skip -= 1
        elif tag.lower() in {"p", "div", "li", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.parts.append(data)


def html_to_static_text(data: bytes, *, max_bytes: int = 512 * 1024) -> str:
    """HTML -> безопасный статический текст. Никакого исполнения,
    никакой разметки в результате."""
    try:
        text = data[:max_bytes].decode("utf-8", "replace")
    except Exception:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        pass
    out = " ".join("".join(parser.parts).split())
    return out[:20000]


# ------------------------------------------------------------------ images


def _image_out_ext(src: Path) -> str:
    """Целевое расширение: нативные Discord-форматы сохраняются,
    BMP/TIFF/прочие -> png."""
    ext = _ext_of(src.name).lstrip(".")
    if ext in ("jpg", "jpeg"):
        return "jpg"
    if ext in {"png", "gif", "webp"}:
        return ext
    return "png"


def _prepare_image(
    src: Path, dst_dir: Path, *, cancel: Callable[[], bool] | None = None
) -> tuple[Path, dict[str, Any]]:
    """Pillow: verify -> strip metadata -> PNG/JPEG/WEBP/GIF.

    BMP/TIFF/прочие -> PNG. Анимированный GIF сохраняется покадрово.
    Метаданные (EXIF/ICC/comment) не копируются — сохраняются только
    пиксели. Возвращает (path, {width,height,mime,out_ext,frames}).
    """
    from PIL import Image, ImageSequence  # local import: Pillow опционален

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        img = Image.open(src)
        img.load()
    except Exception as e:
        raise AssetPrepareError("bad_image", f"{src.name}: {e}") from e
    if cancel is not None and cancel():
        raise AssetPrepareCancelled("cancelled")
    width, height = img.size
    out_ext = _image_out_ext(src)
    target_fmt = {"png": "PNG", "jpg": "JPEG", "gif": "GIF", "webp": "WEBP"}[out_ext]
    out = dst_dir / f"image.{out_ext}"

    frames = getattr(img, "n_frames", 1) or 1
    # Сохраняем без EXIF/ICC/comment: Pillow пишет только пиксели.
    save_kwargs: dict[str, Any] = {}
    if target_fmt == "JPEG":
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        save_kwargs["quality"] = 92
        save_kwargs["optimize"] = True
    elif target_fmt == "PNG":
        if img.mode not in ("RGB", "RGBA", "L", "LA", "P"):
            img = img.convert("RGBA")
        save_kwargs["optimize"] = True
    elif target_fmt == "WEBP":
        if img.mode not in ("RGB", "RGBA", "L"):
            img = img.convert("RGB")
        save_kwargs["quality"] = 90
    elif target_fmt == "GIF" and frames > 1:
        save_kwargs["save_all"] = True
        save_kwargs["duration"] = [
            int(f.info.get("duration", 100)) for f in ImageSequence.Iterator(img)
        ]
        save_kwargs["loop"] = int(img.info.get("loop", 0) or 0)
        save_kwargs["disposal"] = 2
    elif target_fmt == "GIF" and img.mode not in ("P", "L"):
        img = img.convert("P", palette=Image.ADAPTIVE)

    img.save(out, format=target_fmt, **save_kwargs)
    return out, {
        "width": width,
        "height": height,
        "mime": _mime_for("." + out_ext),
        "out_ext": out_ext,
        "frames": frames,
    }


# ------------------------------------------------------------------ pipeline


@dataclass(frozen=True)
class PreparedPackage:
    """Результат prepare_package: обновлённый manifest + композиции.

    ``compositions`` — synthetic asset_key -> PreparedAttachment для
    image+audio MP4 (ключ ``av:{question_key}:{phase}:{group}``).
    ``entries`` — исходные AssetManifestEntry с заполненными
    storage_path/mime/size/sha256/status (status=stored только если
    файл реально готов и прошёл лимиты).
    """

    entries: tuple[C.AssetManifestEntry, ...] = ()
    compositions: Mapping[str, PreparedAttachment] = field(default_factory=dict)
    issues: tuple[C.CompatIssue, ...] = ()


class AssetResolver:
    """Резолвер asset_key -> PreparedAttachment для renderer'а (Agent 03).

    Строится из manifest entries (как в quiz_v2_assets) и optional
    compositions. ``attachments_for_phase`` — основной seam: отдаёт
    список файлов для публикации фазы, подменяя image+audio группы
    скомпонованным MP4, если он был подготовлен.
    """

    def __init__(
        self,
        store: AssetStore,
        entries: Iterable[C.AssetManifestEntry] | Iterable[dict[str, Any]],
        *,
        compositions: Mapping[str, PreparedAttachment] | None = None,
        upload_limit: int = DISCORD_UPLOAD_LIMIT_BYTES,
    ) -> None:
        self.store = store
        self.upload_limit = upload_limit
        self._by_key: dict[str, C.AssetManifestEntry] = {}
        for e in entries:
            entry = (
                e
                if isinstance(e, C.AssetManifestEntry)
                else C.AssetManifestEntry.from_dict(e)
            )
            self._by_key[entry.key] = entry
        self._compositions = dict(compositions or {})

    # -- single asset ----------------------------------------------------
    def resolve(self, asset_key: str) -> PreparedAttachment:
        """PreparedAttachment для asset_key. AssetNotReady если файл
        отсутствует/не stored/превышает upload limit."""
        if asset_key in self._compositions:
            return self._compositions[asset_key]
        entry = self._by_key.get(asset_key)
        if entry is None:
            raise C.AssetNotReady(f"unknown_asset:{asset_key}")
        if entry.status is not C.AssetStatus.STORED:
            raise C.AssetNotReady(f"asset_{entry.status.value}:{asset_key}")
        path = self.store.prepared_path(entry.storage_path)
        if path is None:
            raise C.AssetNotReady(f"asset_missing_file:{asset_key}")
        size = path.stat().st_size
        if size > self.upload_limit:
            raise C.AssetNotReady(f"asset_too_large:{size}>{self.upload_limit}")
        self.store.touch(asset_key)
        return PreparedAttachment(
            asset_key=asset_key,
            path=path,
            filename=_safe_filename(asset_key, entry.storage_path),
            mime=entry.mime or _mime_for(_ext_of(entry.storage_path), entry.kind.value),
            size=size,
            sha256=entry.sha256 or _sha256_file(path),
            kind=entry.kind.value if entry.kind != C.ItemKind.HTML else "text",
            duration_ms=entry.extra.get("duration_ms"),
        )

    # -- steps / plans (seam для Agent 03 renderer) ----------------------
    def _attachments_for_items(
        self,
        question_key: str,
        phase: C.PhaseKind,
        items: Iterable[C.ContentItem],
    ) -> list[PreparedAttachment]:
        """Attachments для набора items одного шага.

        Image/audio элементы parallel_group заменяются одним
        скомпонованным MP4 (composite key ``av:{qk}:{phase}:{group}``),
        если он подготовлен; html-элементы с asset_key отдают
        подготовленный .txt. Без композиции — каждый asset отдельно.
        """
        out: list[PreparedAttachment] = []
        emitted_groups: set[str] = set()
        for item in items:
            if item.kind is C.ItemKind.TEXT:
                continue
            if not item.asset_key:
                continue
            g = item.parallel_group
            # Подмена на скомпонованный MP4 — только для image/audio
            # элементов группы; html/text ассеты не «схлопываются».
            if g and item.kind in (C.ItemKind.IMAGE, C.ItemKind.AUDIO):
                ck = composition_key(question_key, phase, g)
                if ck in self._compositions:
                    if g not in emitted_groups:
                        emitted_groups.add(g)
                        out.append(self.resolve(ck))
                    continue
            out.append(self.resolve(item.asset_key))
        return out

    def attachments_for_plan(self, plan: C.RenderPlan) -> list[PreparedAttachment]:
        """SEAM для Agent 03: attachments одного RenderPlanшага.

        Renderer передаёт план шага (``build_render_plan`` output) —
        resolver отдаёт только файлы этого шага, без будущих шагов/
        фаз. Работает с обеими версиями contracts (items/phase/
        question_key есть всегда)."""
        return self._attachments_for_items(plan.question_key, plan.phase, plan.items)

    def attachments_for_step(
        self,
        question: C.QuestionIR,
        phase: C.PhaseKind,
        step_index: int,
    ) -> list[PreparedAttachment]:
        """Attachments одного шага ``step_index`` фазы (amended
        contract: parallel_group = один шаг)."""
        p = question.phase(phase)
        if p is None:
            raise C.UnsupportedScenario(
                "missing_phase", f"{question.question_key}:{phase.value}"
            )
        steps = _phase_steps(p)
        if step_index < 0 or step_index >= len(steps):
            raise C.UnsupportedScenario(
                "step_out_of_range",
                f"{question.question_key}:{phase.value}:{step_index}",
            )
        return self._attachments_for_items(
            question.question_key, phase, steps[step_index]
        )

    def attachments_for_phase(
        self,
        question: C.QuestionIR,
        phase: C.PhaseKind,
    ) -> list[PreparedAttachment]:
        """Convenience: attachments ВСЕХ шагов фазы подряд
        (question/answer/explanation). Для per-step публикации
        используйте ``attachments_for_step``/``attachments_for_plan``.
        """
        p = question.phase(phase)
        if p is None:
            raise C.UnsupportedScenario(
                "missing_phase", f"{question.question_key}:{phase.value}"
            )
        out: list[PreparedAttachment] = []
        for step in _phase_steps(p):
            out.extend(self._attachments_for_items(question.question_key, phase, step))
        return out


def _phase_steps(phase: C.Phase) -> tuple[tuple[C.ContentItem, ...], ...]:
    """Шаги фазы по parallel_group. Используем канонический
    ``contracts.phase_steps`` (amended contract), если он есть;
    иначе — локальная копия той же детерминированной семантики."""
    canonical = getattr(C, "phase_steps", None)
    if canonical is not None:
        return canonical(phase)
    steps: list[list[C.ContentItem]] = []
    groups: dict[str, list[C.ContentItem]] = {}
    for item in phase.items:
        g = item.parallel_group
        if g is None:
            steps.append([item])
        elif g in groups:
            groups[g].append(item)
        else:
            groups[g] = [item]
            steps.append(groups[g])
    return tuple(tuple(s) for s in steps)


def composition_key(question_key: str, phase: C.PhaseKind, group: str) -> str:
    return f"av:{question_key}:{phase.value}:{group}"


def _safe_filename(asset_key: str, storage_path: str) -> str:
    """Имя для Discord upload: ASCII, уникальное, lowercase ext,
    производное только от хэша asset_key — без исходных имён."""
    ext = _ext_of(storage_path) or ".bin"
    ext = _SAFE_EXT_RE.sub("", ext.lstrip(".")) or "bin"
    digest = hashlib.sha256(asset_key.encode("utf-8")).hexdigest()[:16]
    return f"a{digest}.{ext}"


# ------------------------------------------------------------------ pipeline


class AssetPipeline:
    """Подготовка manifest assets -> Discord-ready файлы.

    Источник — только локальные файлы (``media_root`` + archive_path/
    source_ref из manifest). Внешние URL не скачиваются никогда.
    """

    def __init__(
        self,
        store: AssetStore,
        *,
        tools: MediaTools | None = None,
        upload_limit: int = DISCORD_UPLOAD_LIMIT_BYTES,
        compose_av: bool = True,
        max_image_pixels: int = MAX_IMAGE_PIXELS,
    ) -> None:
        self.store = store
        self.tools = tools or MediaTools()
        self.upload_limit = upload_limit
        self.compose_av = compose_av
        self.max_image_pixels = max_image_pixels
        self._prepare_sem = threading.Semaphore(MAX_CONCURRENT_PREPARE)

    # -- source resolution ----------------------------------------------
    @staticmethod
    def _source_path(media_root: Path, entry: C.AssetManifestEntry) -> Path | None:
        rel = entry.archive_path or entry.source_ref
        rel = _safe_relpath(rel)
        if rel is None:
            return None
        p = (media_root / Path(*PurePosixPath(rel).parts)).resolve()
        root = media_root.resolve()
        if root not in p.parents and p != root:
            return None
        return p if p.is_file() else None

    def _check_upload_limit(self, size: int, key: str) -> None:
        if size > self.upload_limit:
            raise AssetPrepareError(
                "attachment_too_large", f"{key}: {size}>{self.upload_limit}"
            )

    # -- per-kind preparation ---------------------------------------------
    def _prepare_image_entry(
        self,
        entry: C.AssetManifestEntry,
        src: Path,
        tmp_dir: Path,
        cancel,
    ) -> tuple[Path, str, str, dict[str, Any]]:
        out, info = _prepare_image(src, tmp_dir, cancel=cancel)
        return (
            out,
            info["out_ext"],
            info["mime"],
            {
                "width": info["width"],
                "height": info["height"],
                "frames": info.get("frames", 1),
            },
        )

    def _prepare_audio_entry(
        self,
        entry: C.AssetManifestEntry,
        src: Path,
        tmp_dir: Path,
        cancel,
    ) -> tuple[Path, str, str, dict[str, Any]]:
        ext = _ext_of(src.name)
        extra: dict[str, Any] = {}
        info = self.tools.probe(src) if self.tools.ffprobe else None
        if info and info.duration_ms:
            extra["duration_ms"] = info.duration_ms
        native = ext in AUDIO_NATIVE_EXT
        # .oga/.opus нормализуем в .ogg — контейнер ogg для ffmpeg muxer.
        out_ext = "ogg" if ext in {".oga", ".opus"} else ext.lstrip(".")
        if native and self.tools.ffmpeg:
            out = tmp_dir / f"audio.{out_ext}"
            self.tools.remux_strip(src, out, "audio")
            return out, out_ext, _mime_for("." + out_ext, "audio"), extra
        if native and not self.tools.ffmpeg:
            # Нет ffmpeg: оригинал совместим — копируем как есть,
            # помечаем metadata как непроверенную.
            out = tmp_dir / f"audio{ext}"
            shutil.copyfile(src, out)
            extra["metadata"] = "unstripped_ffmpeg_missing"
            return out, ext.lstrip("."), _mime_for(ext, "audio"), extra
        if not self.tools.ffmpeg:
            raise AssetPrepareError("ffmpeg_unavailable", f"{entry.key}: audio {ext}")
        out = tmp_dir / "audio.mp3"
        self.tools.transcode_audio_mp3(src, out)
        if info is None:
            info = self.tools.probe(out)
        if info and info.duration_ms:
            extra["duration_ms"] = info.duration_ms
        return out, "mp3", "audio/mpeg", extra

    def _video_compatible(self, src: Path, info: MediaInfo | None) -> bool:
        if _ext_of(src.name) not in VIDEO_NATIVE_EXT:
            return False
        if info is None:
            return False
        return (
            info.has_video
            and info.video_codec in VIDEO_NATIVE_CODECS
            and (not info.has_audio or info.audio_codec in MP4_AUDIO_OK)
        )

    def _prepare_video_entry(
        self,
        entry: C.AssetManifestEntry,
        src: Path,
        tmp_dir: Path,
        cancel,
    ) -> tuple[Path, str, str, dict[str, Any]]:
        ext = _ext_of(src.name)
        extra: dict[str, Any] = {}
        info = self.tools.probe(src) if self.tools.ffprobe else None
        if info and info.duration_ms:
            extra["duration_ms"] = info.duration_ms
        if self._video_compatible(src, info) and self.tools.ffmpeg:
            out = tmp_dir / "video.mp4"
            self.tools.remux_strip(src, out, "video")
            if info and (info.width or info.height):
                extra["width"] = info.width
                extra["height"] = info.height
            return out, "mp4", "video/mp4", extra
        if not self.tools.ffmpeg:
            if ext in VIDEO_NATIVE_EXT:
                out = tmp_dir / f"video{ext}"
                shutil.copyfile(src, out)
                extra["metadata"] = "unstripped_ffmpeg_missing"
                return out, "mp4", "video/mp4", extra
            raise AssetPrepareError("ffmpeg_unavailable", f"{entry.key}: video {ext}")
        out = tmp_dir / "video.mp4"
        self.tools.transcode_video_mp4(src, out)
        new_info = self.tools.probe(out) if self.tools.ffprobe else None
        dur = (new_info.duration_ms if new_info else None) or (
            info.duration_ms if info else None
        )
        if dur:
            extra["duration_ms"] = dur
        return out, "mp4", "video/mp4", extra

    def _prepare_html_entry(
        self,
        entry: C.AssetManifestEntry,
        src: Path,
        tmp_dir: Path,
        cancel,
    ) -> tuple[Path, str, str, dict[str, Any]]:
        """HTML -> статический текст. Файл .html никогда не готовится
        к upload: только извлечённый текст."""
        text = html_to_static_text(src.read_bytes())
        if not text:
            raise AssetPrepareError("html_empty", entry.key)
        out = tmp_dir / "html.txt"
        out.write_text(text, encoding="utf-8")
        return (
            out,
            "txt",
            "text/plain; charset=utf-8",
            {
                "prepared_from": "html",
            },
        )

    # -- main per-entry ----------------------------------------------------
    def prepare_entry(
        self,
        entry: C.AssetManifestEntry,
        media_root: str | Path,
        *,
        cancel: Callable[[], bool] | None = None,
    ) -> C.AssetManifestEntry:
        """Подготовить один manifest entry. Возвращает updated entry
        (status=stored/rejected/missing, storage_path, mime, size,
        sha256, extra.duration_ms). Не бросает на битом media —
        статус rejected с reason в extra."""
        cancel = cancel or self.tools._cancel
        src = self._source_path(Path(media_root), entry)
        if src is None:
            return replace(
                entry,
                status=C.AssetStatus.MISSING,
                extra={**entry.extra, "reject_reason": "source_not_found"},
            )
        kind = entry.kind.value
        ext = _ext_of(src.name) or _ext_of(entry.source_ref)
        if kind == "html" or ext in {".html", ".htm"}:
            kind = "html"
        elif not kind or kind == "image":
            kind = "image" if _kind_of_ext(ext) in ("", "image") else _kind_of_ext(ext)
        elif kind in ("audio", "video") and _kind_of_ext(ext) not in ("", kind):
            kind = _kind_of_ext(ext) or kind

        with tempfile.TemporaryDirectory(
            prefix="qt2-asset-", dir=self.store.tmp_dir
        ) as td:
            tmp_dir = Path(td)
            try:
                if cancel is not None and cancel():
                    raise AssetPrepareCancelled("cancelled")
                with self._prepare_sem:
                    if kind == "image":
                        out, out_ext, mime, extra = self._prepare_image_entry(
                            entry, src, tmp_dir, cancel
                        )
                    elif kind == "audio":
                        out, out_ext, mime, extra = self._prepare_audio_entry(
                            entry, src, tmp_dir, cancel
                        )
                    elif kind == "video":
                        out, out_ext, mime, extra = self._prepare_video_entry(
                            entry, src, tmp_dir, cancel
                        )
                    elif kind == "html":
                        out, out_ext, mime, extra = self._prepare_html_entry(
                            entry, src, tmp_dir, cancel
                        )
                    else:
                        raise AssetPrepareError(
                            "unsupported_kind", f"{entry.key}:{kind}"
                        )
                    self._check_upload_limit(out.stat().st_size, entry.key)
                    if out.stat().st_size > MAX_PREPARED_FILE_BYTES:
                        raise AssetPrepareError("prepared_too_large", entry.key)
                    stored = self.store.put_prepared(
                        entry.key, out, ext=out_ext, mime=mime
                    )
            except AssetPrepareCancelled:
                raise
            except AssetPrepareError as e:
                logger.info(
                    "quiz_v2 asset rejected key=%s reason=%s", entry.key, e.reason
                )
                return replace(
                    entry,
                    status=C.AssetStatus.REJECTED,
                    extra={
                        **entry.extra,
                        "reject_reason": e.reason,
                        "reject_detail": e.detail,
                    },
                )
            except Exception as e:  # Pillow/ffmpeg/OS — не роняем пакет
                logger.warning("quiz_v2 asset error key=%s: %s", entry.key, e)
                return replace(
                    entry,
                    status=C.AssetStatus.REJECTED,
                    extra={
                        **entry.extra,
                        "reject_reason": "prepare_error",
                        "reject_detail": str(e)[:300],
                    },
                )
        return replace(
            entry,
            status=C.AssetStatus.STORED,
            storage_path=stored["storage_path"],
            mime=stored["mime"],
            size=stored["size"],
            sha256=stored["sha256"],
            extra={**entry.extra, **extra},
        )

    # -- package-level -----------------------------------------------------
    def prepare_manifest(
        self,
        entries: Sequence[C.AssetManifestEntry],
        media_root: str | Path,
        *,
        cancel: Callable[[], bool] | None = None,
    ) -> list[C.AssetManifestEntry]:
        return [self.prepare_entry(e, media_root, cancel=cancel) for e in entries]

    def prepare_package(
        self,
        ir: C.PackageIR,
        entries: Sequence[C.AssetManifestEntry],
        media_root: str | Path,
        *,
        cancel: Callable[[], bool] | None = None,
    ) -> PreparedPackage:
        """Полный prepare: manifest + композиции image+audio->MP4.

        Подготовка выполняется заранее, до начала игры. Композиции
        строятся только внутри одной фазы одного parallel_group —
        будущие ответы/подсказки никогда не попадают в перематываемое
        видео (контракт §6.4/§8.4).
        """
        prepared = self.prepare_manifest(entries, media_root, cancel=cancel)
        issues: list[C.CompatIssue] = []
        compositions: dict[str, PreparedAttachment] = {}
        if self.compose_av and self.tools.ffmpeg:
            compositions = self._prepare_compositions(ir, prepared, cancel=cancel)
        return PreparedPackage(
            entries=tuple(prepared),
            compositions=compositions,
            issues=tuple(issues),
        )

    def _prepare_compositions(
        self,
        ir: C.PackageIR,
        entries: Sequence[C.AssetManifestEntry],
        *,
        cancel,
    ) -> dict[str, PreparedAttachment]:
        by_key = {e.key: e for e in entries}
        out: dict[str, PreparedAttachment] = {}
        for q in ir.iter_questions():
            for phase in q.phases:
                # Группируем media-элементы фазы по parallel_group.
                groups: dict[str, list[C.ContentItem]] = {}
                order: list[str] = []
                for item in phase.items:
                    if (
                        item.kind in (C.ItemKind.IMAGE, C.ItemKind.AUDIO)
                        and item.parallel_group
                        and item.asset_key
                    ):
                        g = item.parallel_group
                        if g not in groups:
                            groups[g] = []
                            order.append(g)
                        groups[g].append(item)
                for g in order:
                    items = groups[g]
                    kinds = {i.kind for i in items}
                    if not ({C.ItemKind.IMAGE, C.ItemKind.AUDIO} <= kinds):
                        continue  # только image+audio -> MP4
                    ck = composition_key(q.question_key, phase.kind, g)
                    try:
                        att = self._compose_group(ck, items, by_key, cancel=cancel)
                    except AssetPrepareCancelled:
                        raise
                    except AssetPrepareError as e:
                        logger.info("quiz_v2 av-compose rejected %s: %s", ck, e.reason)
                        continue
                    if att is not None:
                        out[ck] = att
        return out

    def _compose_group(
        self,
        comp_key: str,
        items: Sequence[C.ContentItem],
        by_key: Mapping[str, C.AssetManifestEntry],
        *,
        cancel,
    ) -> PreparedAttachment | None:
        """image+audio -> MP4. Берёт ПЕРВЫЕ image и audio элементами
        группы (несколько картинок/аудио в одной группе — берём по
        одному, остальные рендерятся отдельно; silent truncation
        недопустим, поэтому не склеиваем несколько аудио)."""
        img_item = next((i for i in items if i.kind == C.ItemKind.IMAGE), None)
        aud_item = next((i for i in items if i.kind == C.ItemKind.AUDIO), None)
        if img_item is None or aud_item is None:
            return None
        img_entry = by_key.get(img_item.asset_key or "")
        aud_entry = by_key.get(aud_item.asset_key or "")
        if (
            img_entry is None
            or aud_entry is None
            or img_entry.status is not C.AssetStatus.STORED
            or aud_entry.status is not C.AssetStatus.STORED
        ):
            return None
        img_path = self.store.prepared_path(img_entry.storage_path)
        aud_path = self.store.prepared_path(aud_entry.storage_path)
        if img_path is None or aud_path is None:
            return None
        aud_info = self.tools.probe(aud_path)
        duration_ms = aud_info.duration_ms if aud_info else None
        self._check_cancel(cancel)
        with tempfile.TemporaryDirectory(
            prefix="qt2-av-", dir=self.store.tmp_dir
        ) as td:
            out = Path(td) / "av.mp4"
            self.tools.compose_image_audio_mp4(img_path, aud_path, out)
            self._check_upload_limit(out.stat().st_size, comp_key)
            stored = self.store.put_prepared(
                comp_key, out, ext="mp4", mime="video/mp4", size_hint=out.stat().st_size
            )
        return PreparedAttachment(
            asset_key=comp_key,
            path=stored["path"],
            filename=_safe_filename(comp_key, "av.mp4"),
            mime="video/mp4",
            size=stored["size"],
            sha256=stored["sha256"],
            kind="video",
            duration_ms=duration_ms,
        )

    @staticmethod
    def _check_cancel(cancel) -> None:
        if cancel is not None and cancel():
            raise AssetPrepareCancelled("cancelled")


def prepare_for_discord(
    entries: Sequence[C.AssetManifestEntry],
    media_root: str | Path,
    store_root: str | Path,
    *,
    budget_bytes: int = MEDIA_BUDGET_BYTES,
    upload_limit: int = DISCORD_UPLOAD_LIMIT_BYTES,
    cancel: Callable[[], bool] | None = None,
) -> tuple[list[C.AssetManifestEntry], AssetResolver]:
    """Удобный one-shot: store + pipeline + prepare + resolver.

    Возвращает (updated_entries, resolver). Renderer (Agent 03)
    использует resolver.attachments_for_plan(render_plan).
    """
    store = AssetStore(store_root, budget_bytes=budget_bytes)
    pipeline = AssetPipeline(store, upload_limit=upload_limit)
    prepared = pipeline.prepare_manifest(entries, media_root, cancel=cancel)
    resolver = AssetResolver(store, prepared, upload_limit=upload_limit)
    return prepared, resolver
