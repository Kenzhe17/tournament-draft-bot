# ruff: noqa: BLE001, S110
"""Quiz Time V2 — media asset preparation pipeline for Discord.

Готовит SIQ-медиа к публикации как native Discord attachments ДО начала
игры (контракт §5 Assets, §6.4/§6.6/§6.8/§6.10). Media Engine
Hardening (PR #90 review):

- **No silent media loss**: image+audio->MP4 композиция создаётся
  только для строго совместимой группы (ровно 1 image + 1 audio,
  неанимированная картинка). Все остальные элементы группы/фазы
  резолвятся как native attachments; ``member_keys`` в
  ``PreparedAttachment`` гарантирует, что resolver подавляет только
  реально запечённые элементы.
- **Decoder isolation**: ffmpeg/ffprobe — минимальное окружение
  (allowlist, без секретов бота), ``-protocol_whitelist file,pipe`` +
  ``-format_whitelist`` (playlist/concat/hls/dash и вложенные ссылки
  на посторонние локальные файлы отсекаются), stdout/stderr —
  ограниченные temp-файлы, ``-fs`` output cap, ``-timelimit``/
  ``-max_alloc``/``-threads``, timeout+cancel с гарантированным kill.
- **Metadata secrecy (fail-closed)**: native passthrough без ffmpeg
  ЗАПРЕЩЁН — A/V без инструментов очистки rejected. После remux/
  transcode/compose метаданные верифицируются ffprobe: tags, chapters,
  attached_pic (cover art), non-AV streams (subtitles/data/attachments)
  и публичные URL в tag-значениях обязаны отсутствовать. Изображения
  всегда пересохраняются через Pillow (EXIF/XMP/комментарии/PNG
  text-чанки срезаются, info-ключи — allowlist) + post-check.
  HTML/interactive контент gameplay'ю не допускается (§12.1) —
  entry rejected с каноническим ``unsupported_media_kind``.
- **Volume safety**: shared reservation ledger (``.quota_ledger.json``
  + lockfile) — общая квота 500 MB для ВСЕХ AssetStore-инстансов и
  workers на одном root, включая ``external_usage_bytes`` (legacy
  media). Ресурс резервируется ДО конвертации; ffmpeg ``-fs``
  ограничивает рост output; атомарная публикация (stage->os.replace);
  temp-файлы чистятся при старте и на любой ошибке.
- **LRU & immutable assets**: content-addressed storage names
  (``a{keyhash}-{contentsha}.{ext}``) — новый импорт не перезаписывает
  prepared-файлы старых ревизий; LRU трогает только prepared/,
  originals/ и .siq не удаляются; leases — ОБЩИЙ file-based registry
  (``.leases.json`` + lockfile) для всех AssetStore-инстансов на
  root: активная игра на одном worker'е защищает файлы на всех.
  ``put_prepared`` верифицирует опубликованный файл до возврата и
  держит lease на publish; ``AssetPipeline.manifest_leases(keys)``
  держит lease от prepare до commit manifest. ``_clean_tmp`` удаляет
  только temp-артефакты старше TMP_STALE_S — активные tmp-каталоги
  других workers не трогаются. ``resolve`` проверяет
  существование/размер/integrity (probe для A/V, опционально sha256
  через ``verify_hashes``/``verify_all``) — STORED для удалённого
  файла не возвращается. ``ensure_entry`` — regeneration missing
  stored assets. Восстановление leases после рестарта — обязанность
  engine (Agent 04/06): leases в shared registry с ts-heartbeat,
  re-acquire через ``leases()``.
- **Path contract (Agents 01/02/06)**: ``storage_path`` — путь
  распакованного ОРИГИНАЛА внутри media_dir (posix rel, никогда не
  удаляется); ``prepared_path`` — путь prepared-производного в
  store.prepared (LRU). size/sha256/mime — prepared-файла;
  ``extra.original_*`` — исходника.
- **Composition phase safety**: MP4-композиция эмитится только если
  ВСЕ member_keys присутствуют в текущем RenderPlan/step и member
  entries STORED с файлом на месте — иначе native fallback
  (delayed hints/sequential steps не раскрывают контент раньше).
- **Protocol whitelist — НЕ filesystem sandbox**: ``file,pipe`` +
  format_whitelist отсекают сеть/playlists/nested refs, но ffmpeg
  технически может читать любой локальный путь, который мы ему
  передадим — поэтому на вход идут ТОЛЬКО пути внутри media_root
  (``_source_path``) и store tmp/prepared; внешние URL не
  скачиваются никогда.
- **Compatibility**: animated GIF/WebP и multipage -> GIF (кадры не
  теряются), EXIF orientation, codec/container checks, adaptive
  compression для превышающих upload limit файлов (качество ->
  размер, без обрезания контента), проверка длительности результата,
  порядок элементов сохраняется. Анимации проходят post-prepare
  re-decode валидацию (frame count/durations/loop/transparency/
  disposal/визуальная последовательность) — потеря ->
  ``animation_not_preserved``.

Seam для Agent 03 (renderer): ``AssetResolver.attachments_for_plan(plan)``
(или ``attachments_for_step``/``attachments_for_phase``) возвращает
``list[PreparedAttachment]`` для одного RenderPlanшага — renderer
превращает каждый в ``discord.File(str(att.path),
filename=att.filename)``. Manifest в БД пишется ПОСЛЕ prepare
(atomic publication: файлы -> manifest); resolver fail-closed на
отсутствующих файлах, поэтому частично опубликованный manifest не
отдаёт битые attachments.

DNS rebinding в ``fetch.py`` закрыт upstream (``_PinnedPublicResolver``);
данный модуль внешние URL не скачивает вообще — источники только
локальные файлы внутри ``media_root``.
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
import uuid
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
DISCORD_UPLOAD_LIMIT_BYTES = _env_int(
    "QUIZ_V2_UPLOAD_LIMIT_BYTES", 10 * 1024 * 1024)
MEDIA_BUDGET_BYTES = _env_int(
    "QUIZ_V2_MEDIA_BUDGET_BYTES", 500 * 1024 * 1024)
MEDIA_CACHE_BYTES = _env_int(
    "QUIZ_V2_MEDIA_CACHE_BYTES", 256 * 1024 * 1024)
MAX_IMAGE_PIXELS = _env_int("QUIZ_V2_MAX_IMAGE_PIXELS", 64_000_000)
FFMPEG_TIMEOUT_S = _env_int("QUIZ_V2_FFMPEG_TIMEOUT_S", 120)
FFPROBE_TIMEOUT_S = _env_int("QUIZ_V2_FFPROBE_TIMEOUT_S", 30)
FFMPEG_THREADS = max(1, _env_int("QUIZ_V2_FFMPEG_THREADS", 2))
FFMPEG_PRESET = os.getenv("QUIZ_V2_FFMPEG_PRESET", "veryfast")
FFMPEG_TIMELIMIT_S = max(1, _env_int("QUIZ_V2_FFMPEG_TIMELIMIT_S", 110))
FFMPEG_MAX_ALLOC_MB = max(16, _env_int("QUIZ_V2_FFMPEG_MAX_ALLOC_MB", 512))
MAX_PREPARED_FILE_BYTES = _env_int(
    "QUIZ_V2_MAX_PREPARED_BYTES", 400 * 1024 * 1024)
MAX_CONCURRENT_PREPARE = max(1, _env_int("QUIZ_V2_MAX_PREPARE_WORKERS", 2))
LEDGER_STALE_S = _env_int("QUIZ_V2_LEDGER_STALE_S", 3600)
LEASE_STALE_S = _env_int("QUIZ_V2_LEASE_STALE_S", 12 * 3600)
TMP_STALE_S = _env_int("QUIZ_V2_TMP_STALE_S", 1800)
MAX_CAPTURE_BYTES = 16 * 1024 * 1024       # stdout ffprobe JSON cap
STDERR_TAIL_BYTES = 8 * 1024
SUBPROCESS_OUT_HARD_CAP = 4 * 1024 * 1024  # stdout kill threshold
SUBPROCESS_ERR_HARD_CAP = 1024 * 1024      # stderr kill threshold
# Virtual address-space cap для ffmpeg/ffprobe (POSIX RLIMIT_AS).
# x264 на больших исходниках запрашивает >1.2GB VA и на
# gVisor/ограниченных контейнерах получает SIGKILL вместо
# graceful-ошибки — лимит превращает kill в обычный nonzero rc
# (asset -> rejected), не трогая процесс бота. 0/отрицательное —
# выключено. Windows игнорирует (preexec_fn недоступен).
# Live E2E (pack 6/rev 5): 1280MB VA cap ломал libx264 init на
# Debian ffmpeg 7.1 — «Error while opening encoder» rc=187,
# все композиции падали ffmpeg_failed. 4GB VA достаточно для
# x264 1080p; RSS всё равно ограничен контейнером + -max_alloc.
FFMPEG_RLIMIT_AS_MB = _env_int("QUIZ_V2_FFMPEG_RLIMIT_AS_MB", 4096)
MAX_IMAGE_FRAMES = _env_int("QUIZ_V2_MAX_IMAGE_FRAMES", 500)
MAX_TOTAL_PIXELS = _env_int(
    "QUIZ_V2_MAX_TOTAL_PIXELS", 150_000_000)
DURATION_TOLERANCE_MS = 750                # +10% проверяется отдельно

# Нативные для Discord inline-playback форматы.
IMAGE_NATIVE_EXT = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})
AUDIO_NATIVE_EXT = frozenset({".mp3", ".ogg", ".oga", ".opus", ".flac"})
VIDEO_NATIVE_EXT = frozenset({".mp4"})
VIDEO_NATIVE_CODECS = frozenset({"h264", "mpeg4"})
# Аудио-кодеки, которые считаем совместимыми внутри MP4-контейнера.
MP4_AUDIO_OK = frozenset({"aac", "mp3", "mp4a", "opus", "flac", "pcm_s16le"})
# Codec-whitelist для native audio remux: контейнер совместим только
# если аудиокодек реально тот, что ожидается от расширения.
AUDIO_EXT_CODECS: dict[str, frozenset[str]] = {
    ".mp3": frozenset({"mp3"}),
    ".ogg": frozenset({"vorbis", "opus", "flac", "speex"}),
    ".oga": frozenset({"vorbis", "opus", "flac", "speex"}),
    ".opus": frozenset({"opus", "vorbis"}),
    ".flac": frozenset({"flac"}),
}
# Демоутеры/контейнеры, которые ffmpeg/ffprobe вообще могут открыть.
# Намеренно НЕТ: concat, hls, dash, data, hash, tty, sub-* — playlists
# и вложенные ссылки на посторонние локальные файлы не пройдут.
ALLOWED_FORMATS = (
    # A/V контейнеры и кодеки.
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,rm,"
    "wav,w64,rf64,aiff,aifc,au,mp3,mp2,mp1,aac,adts,ogg,flac,"
    "amr,ac3,eac3,mlp,truehd,dts,dca,sbc,flv,mpegts,mpegtsraw,"
    "mpegvideo,"
    # Изображения (нужны для image+audio->MP4 композиции).
    "image2,image2pipe,"
    "png_pipe,jpeg_pipe,jpegls_pipe,gif,gif_pipe,bmp_pipe,"
    "tiff_pipe,webp_pipe,webp_anim,apng,jpegxl_pipe,jpegxl_anim,"
    "pam_pipe,pgm_pipe,pgmyuv_pipe,ppm_pipe,sunrast_pipe,"
    "dds_pipe,exr_pipe,hdr_pipe,xbm_pipe,xpm_pipe,ico"
)
ALLOWED_PROTOCOLS = "file,pipe"
# Теги, которые допустимы в «очищенном» файле (технические, не
# пользовательские метаданные). ID3 text-keys (ICMT/IART/ICRD/...) —
# пользовательские метаданные, ЗАПРЕЩЕНЫ.
ALLOWED_AV_TAGS = frozenset({
    "encoder", "major_brand", "minor_version", "compatible_brands",
    "isft", "tsse", "language", "handler_name", "vendor_id",
})
# Ключи image.info, разрешённые после prepare. Всё остальное
# (EXIF/XMP/комментарии/PNG tEXt-чанки Title/Author/...) —
# пользовательские метаданные, ЗАПРЕЩЕНЫ (fail-closed allowlist).
SAFE_IMAGE_INFO_KEYS = frozenset({
    # PNG
    "gamma", "srgb", "transparency", "duration", "loop", "background",
    "dpi", "aspect", "chromaticity",
    # JPEG
    "jfif", "jfif_version", "jfif_unit", "jfif_density",
    "progression", "progressive",
    # GIF/WebP технические
    "version", "extension", "quality", "method", "exact",
    "use_sharp_yuv", "alpha_quality", "timestamp",
})
# Ключи image.info, запрещённые после prepare (метаданные).
FORBIDDEN_IMAGE_INFO = frozenset({
    "exif", "comment", "icc_profile", "photoshop", "xmp",
    "xml:com.adobe.xmp", "XML:com.adobe.xmp",
})
# Публичные URL в метаданных — запрещены (утечка внешних ссылок).
_URL_RE = re.compile(r"(?:https?://|www\.)", re.IGNORECASE)
# Минимальное окружение для subprocess: allowlist, без секретов бота.
_ENV_ALLOW = frozenset({
    "PATH", "PATHEXT", "COMSPEC", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE",
    "OS", "TEMP", "TMP", "TMPDIR", "NUMBER_OF_PROCESSORS",
    "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "PUBLIC", "PROGRAMDATA",
    "ALLUSERSPROFILE", "APPDATA", "LOCALAPPDATA",
})

MIME_BY_EXT = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".tif": "image/tiff", ".tiff": "image/tiff",
    ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".oga": "audio/ogg",
    ".opus": "audio/ogg", ".wav": "audio/wav", ".flac": "audio/flac",
    ".m4a": "audio/mp4", ".aac": "audio/aac", ".wma": "audio/x-ms-wma",
    ".aif": "audio/aiff", ".aiff": "audio/aiff",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".mkv": "video/x-matroska", ".avi": "video/x-msvideo",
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
    """Результат ffprobe: реальные размер/длительность/кодеки/теги."""

    duration_ms: int | None = None
    width: int | None = None
    height: int | None = None
    video_codec: str = ""
    audio_codec: str = ""
    has_video: bool = False
    has_audio: bool = False
    format_name: str = ""
    tags: Mapping[str, str] = field(default_factory=dict)
    chapters: int = 0
    attached_pic: bool = False
    # Стримы не-A/V типов (subtitle/data/attachment/timed_id3/...):
    # в prepared-файле запрещены — могут нести субтитры, имена
    # вложений и скрытые дорожки.
    non_av_streams: int = 0


def _minimal_env() -> dict[str, str]:
    """Окружение subprocess: только allowlist — секреты/токены бота
    и CI-переменные не наследуются."""
    env = {k: v for k, v in os.environ.items() if k.upper() in _ENV_ALLOW}
    # Windows: ffmpeg.exe может требовать SYSTEMROOT для DLL; PATH
    # обязателен для возможных внешних зависимостей.
    env.setdefault("PATH", os.defpath)
    return env


class MediaTools:
    """Обёртка над ffmpeg/ffprobe: decoder isolation, лимиты, cancel.

    - ``-protocol_whitelist file,pipe`` — сетевые протоколы внутри
      ffmpeg недоступны; ``-format_whitelist`` отсекает playlist/
      concat/hls/dash и вложенные ссылки на посторонние файлы.
    - ``-nostdin``, минимальное env, stdout/stderr — ограниченные
      temp-файлы (не PIPE: нет unbounded buffer / deadlock).
    - ``-fs`` output cap, ``-timelimit``, ``-max_alloc``, ``-threads``.
    - timeout + cancel с гарантированным ``proc.kill()`` + reap.
    """

    def __init__(
        self,
        *,
        ffmpeg_path: str | None = None,
        ffprobe_path: str | None = None,
        ffmpeg_timeout_s: int = FFMPEG_TIMEOUT_S,
        ffprobe_timeout_s: int = FFPROBE_TIMEOUT_S,
        threads: int = FFMPEG_THREADS,
        fs_limit: int = MAX_PREPARED_FILE_BYTES,
        cancel: Callable[[], bool] | None = None,
        run_cmd: Callable[..., subprocess.CompletedProcess] | None = None,
    ) -> None:
        self.ffmpeg = self._resolve_tool(
            ffmpeg_path if ffmpeg_path is not None
            else os.getenv("QUIZ_V2_FFMPEG_PATH"), "ffmpeg")
        self.ffprobe = self._resolve_tool(
            ffprobe_path if ffprobe_path is not None
            else os.getenv("QUIZ_V2_FFPROBE_PATH"), "ffprobe")
        self.ffmpeg_timeout_s = ffmpeg_timeout_s
        self.ffprobe_timeout_s = ffprobe_timeout_s
        self.threads = threads
        self.fs_limit = fs_limit
        self._cancel = cancel
        # run_cmd инъецируется тестами (fake ffmpeg/ffprobe).
        self._run_cmd = run_cmd or self._popen_run

    @staticmethod
    def _resolve_tool(explicit: str | None, name: str) -> str | None:
        """which() принимает и явный путь, и имя из PATH; несуществующий
        явный путь -> None (инструмент недоступен, не падаем позже).
        Fallback — static_ffmpeg (dev-зависимость, как в
        scripts/ffmpeg_smoke.py)."""
        found = shutil.which(explicit) if explicit else shutil.which(name)
        if found:
            return found
        if explicit:
            return None
        try:
            import static_ffmpeg  # type: ignore
            static_ffmpeg.add_paths()
        except Exception:
            return None
        return shutil.which(name)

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
    @staticmethod
    def _rlimit_preexec() -> None:
        """RLIMIT_AS для дочернего ffmpeg/ffprobe (POSIX only).

        См. FFMPEG_RLIMIT_AS_MB: cap VA переводит host-level SIGKILL
        больших x264-энкодов в контролируемый nonzero exit."""
        if FFMPEG_RLIMIT_AS_MB <= 0:
            return
        try:
            import resource
            cap = FFMPEG_RLIMIT_AS_MB * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        except Exception:  # лимит best-effort, не должен ломать run
            pass

    def _popen_run(
        self, argv: Sequence[str], *, timeout_s: float
    ) -> subprocess.CompletedProcess:
        """Запуск с deadline, минимальным env, stdout/stderr в
        ограниченные temp-файлы. При timeout/cancel процесс убивается
        и reap'ится — subprocess не остаётся жить."""
        env = _minimal_env()
        proc: subprocess.Popen | None = None
        preexec = (self._rlimit_preexec
                   if os.name == "posix" else None)
        with tempfile.TemporaryFile() as out_f, \
                tempfile.TemporaryFile() as err_f:
            try:
                proc = subprocess.Popen(
                    list(argv),
                    stdin=subprocess.DEVNULL,
                    stdout=out_f,
                    stderr=err_f,
                    env=env,
                    # PLW1509: preexec_fn безопасен здесь — child
                    # делает только setrlimit до exec, без
                    # Python-объектов; вызов из event loop'а
                    # stdlib-совместим (subprocess сам fork+exec).
                    preexec_fn=preexec,  # noqa: PLW1509
                )
                deadline = time.monotonic() + timeout_s
                while True:
                    try:
                        proc.wait(timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        if self._cancel is not None and self._cancel():
                            proc.kill()
                            proc.wait()
                            raise AssetPrepareCancelled("cancelled")
                        # Реальный лимит роста stdout/stderr ВО ВРЕМЯ
                        # работы: потомок не можетно писать в
                        # temp-файлы (defense vs hostile/buggy output).
                        try:
                            if (os.fstat(out_f.fileno()).st_size
                                    > SUBPROCESS_OUT_HARD_CAP
                                    or os.fstat(err_f.fileno()).st_size
                                    > SUBPROCESS_ERR_HARD_CAP):
                                proc.kill()
                                proc.wait()
                                raise AssetPrepareError(
                                    "subprocess_output_overflow",
                                    f"{Path(str(argv[0])).name}")
                        except AssetPrepareError:
                            raise
                        except OSError:
                            pass
                        if time.monotonic() >= deadline:
                            proc.kill()
                            proc.wait()
                            raise AssetPrepareError(
                                "subprocess_timeout",
                                f"{Path(str(argv[0])).name} >{timeout_s}s")
                rc = proc.returncode
                # Post-run проверка: быстрый процесс мог закончиться
                # между опросами — лимит действует и на финальный
                # размер захваченного вывода.
                if (os.fstat(out_f.fileno()).st_size
                        > SUBPROCESS_OUT_HARD_CAP
                        or os.fstat(err_f.fileno()).st_size
                        > SUBPROCESS_ERR_HARD_CAP):
                    raise AssetPrepareError(
                        "subprocess_output_overflow",
                        f"{Path(str(argv[0])).name}")
                out_bytes = self._read_capped(out_f, MAX_CAPTURE_BYTES)
                err_bytes = self._read_tail(err_f, STDERR_TAIL_BYTES)
                cp = subprocess.CompletedProcess(
                    list(argv), rc if rc is not None else -1,
                    out_bytes, err_bytes)
                self._check_cancel()
                return cp
            finally:
                # Гарантия: процесс не остаётся жить ни при каком выходе.
                if proc is not None and proc.poll() is None:
                    try:
                        proc.kill()
                        proc.wait(timeout=5)
                    except Exception:
                        pass

    @staticmethod
    def _read_capped(f, cap: int) -> bytes:
        try:
            f.seek(0)
            return f.read(cap)
        except OSError:
            return b""

    @staticmethod
    def _read_tail(f, cap: int) -> bytes:
        try:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - cap))
            return f.read(cap)
        except OSError:
            return b""

    def _run(self, argv: Sequence[str], *, timeout_s: float) -> None:
        cp = self._run_cmd(argv, timeout_s=timeout_s)
        if cp.returncode != 0:
            err = (cp.stderr or b"")[-2000:].decode(
                "utf-8", "replace").strip()
            raise AssetPrepareError(
                "ffmpeg_failed", f"rc={cp.returncode} {err}")

    # -- ffmpeg/ffprobe wrappers ----------------------------------------
    def _ffmpeg_base(self) -> list[str]:
        assert self.ffmpeg
        return [
            self.ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y",
            # Только локальные протоколы и разрешённые контейнеры:
            # playlists/concat/hls/dash и вложенные ссылки на
            # посторонние локальные файлы отсекаются ещё до декодирования.
            "-protocol_whitelist", ALLOWED_PROTOCOLS,
            "-format_whitelist", ALLOWED_FORMATS,
            "-threads", str(self.threads),
            "-timelimit", str(FFMPEG_TIMELIMIT_S),
            "-max_alloc", str(FFMPEG_MAX_ALLOC_MB * 1024 * 1024),
        ]

    def _ffprobe_base(self) -> list[str]:
        assert self.ffprobe
        return [
            self.ffprobe, "-v", "error",
            "-protocol_whitelist", ALLOWED_PROTOCOLS,
            "-format_whitelist", ALLOWED_FORMATS,
        ]

    def _fs_args(self, limit: int | None) -> list[str]:
        n = self.fs_limit if limit is None else min(limit, self.fs_limit)
        return ["-fs", str(max(1, n))]

    def probe(self, path: Path) -> MediaInfo | None:
        """ffprobe -> MediaInfo (длительность/кодеки/теги/chapters/
        attached_pic). None при отсутствии ffprobe/ошибке/не-whitelisted
        формате."""
        if not self.ffprobe:
            return None
        cp = self._run_cmd(
            self._ffprobe_base()
            + ["-print_format", "json",
               "-show_format", "-show_streams", "-show_chapters",
               str(path)],
            timeout_s=self.ffprobe_timeout_s)
        if cp.returncode != 0:
            return None
        try:
            raw = cp.stdout or b"{}"
            if isinstance(raw, str):
                raw = raw.encode("utf-8", "replace")
            data = json.loads(raw[:MAX_CAPTURE_BYTES])
        except (ValueError, TypeError):
            return None
        return self._parse_probe(data)

    @staticmethod
    def _parse_probe(data: dict[str, Any]) -> MediaInfo:
        duration_ms: int | None = None
        try:
            dur = float((data.get("format") or {}).get("duration") or 0)
            duration_ms = int(dur * 1000) if dur > 0 else None
        except (TypeError, ValueError):
            duration_ms = None
        width = height = None
        vcodec = acodec = ""
        has_v = has_a = False
        attached_pic = False
        for s in data.get("streams") or []:
            codec = str(s.get("codec_name") or "")
            stype = str(s.get("codec_type") or "")
            disp = s.get("disposition") or {}
            if disp.get("attached_pic"):
                attached_pic = True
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
        tags: dict[str, str] = {}
        for src in [data.get("format") or {}, *(data.get("streams") or [])]:
            for k, v in (src.get("tags") or {}).items():
                tags[str(k)] = str(v)
        chapters = len(data.get("chapters") or [])
        non_av = sum(
            1 for s in (data.get("streams") or [])
            if str(s.get("codec_type") or "") not in ("video", "audio"))
        return MediaInfo(
            duration_ms=duration_ms, width=width, height=height,
            video_codec=vcodec, audio_codec=acodec, has_video=has_v,
            has_audio=has_a, format_name=fmt, tags=tags,
            chapters=chapters, attached_pic=attached_pic,
            non_av_streams=non_av)

    def remux_strip(
        self, src: Path, dst: Path, kind: str, *,
        fs_limit: int | None = None,
    ) -> None:
        """Stream-copy без перекодирования + снятие метаданных/глав.
        Контент не меняется; теги/обложки/chapters вырезаются."""
        if kind == "audio":
            maps = ["-map", "0:a:0?"]
            codecs = ["-c:a", "copy"]
        else:
            maps = ["-map", "0:v:0?", "-map", "0:a:0?"]
            codecs = ["-c:v", "copy", "-c:a", "copy"]
        self._run(
            self._ffmpeg_base()
            + ["-i", str(src), *maps,
               "-map_metadata", "-1", "-map_chapters", "-1",
               *codecs, *self._fs_args(fs_limit),
               "-movflags", "+faststart", str(dst)],
            timeout_s=self.ffmpeg_timeout_s)

    def transcode_audio_mp3(
        self, src: Path, dst: Path, *, quality: int = 4,
        fs_limit: int | None = None,
    ) -> None:
        """quality: VBR q (0 best .. 9 worst)."""
        self._run(
            self._ffmpeg_base()
            + ["-i", str(src), "-map", "0:a:0?", "-vn",
               "-map_metadata", "-1", "-map_chapters", "-1",
               "-c:a", "libmp3lame", "-q:a", str(quality),
               *self._fs_args(fs_limit), str(dst)],
            timeout_s=self.ffmpeg_timeout_s)

    def transcode_video_mp4(
        self, src: Path, dst: Path, *, crf: int = 23,
        max_width: int | None = None,
        fs_limit: int | None = None,
    ) -> None:
        """H.264/AAC MP4. БЕЗ -shortest/-t: длительность не обрезается.
        ``max_width`` — опциональный downscale (не crop)."""
        vf = ["-vf", f"scale='min(iw,{max_width})':-2"] \
            if max_width else []
        self._run(
            self._ffmpeg_base()
            + ["-i", str(src),
               "-map", "0:v:0?", "-map", "0:a:0?",
               "-map_metadata", "-1", "-map_chapters", "-1",
               "-c:v", "libx264", "-preset", FFMPEG_PRESET,
               "-crf", str(crf), "-pix_fmt", "yuv420p",
               *vf,
               "-c:a", "aac", "-b:a", "128k",
               *self._fs_args(fs_limit),
               "-movflags", "+faststart",
               str(dst)],
            timeout_s=self.ffmpeg_timeout_s)

    def compose_image_audio_mp4(
        self, image: Path, audio: Path, dst: Path, *,
        fs_limit: int | None = None,
    ) -> None:
        """Статичная картинка + аудио -> MP4. Длительность = длине аудио;
        картинка не обрезается. Вызывается только для неанимированных
        изображений.

        Resolution bounded 1280x720 (AR preserved, even dims):
        Railway container cgroup ≈ 953MB — полный 4K re-encode
        libx264OOM-killed контейнер (live probe). Декодирование
        ограничено ffmpeg-входом, энкод — этим scale."""
        self._run(
            self._ffmpeg_base()
            + ["-loop", "1", "-i", str(image), "-i", str(audio),
               "-map", "0:v:0", "-map", "1:a:0",
               "-map_metadata", "-1", "-map_chapters", "-1",
               "-c:v", "libx264", "-preset", FFMPEG_PRESET,
               "-tune", "stillimage", "-crf", "23",
               "-pix_fmt", "yuv420p",
               "-vf", ("scale=w='min(iw\\,1280)':h='min(ih\\,720)'"
                       ":force_original_aspect_ratio=decrease"
                       ":force_divisible_by=2"),
               "-c:a", "aac", "-b:a", "128k",
               *self._fs_args(fs_limit),
               "-shortest", "-movflags", "+faststart",
               str(dst)],
            timeout_s=self.ffmpeg_timeout_s)

    # -- sequential media composition (single-message модель) ------
    # concat demuxer НЕ используется (format_whitelist invariant):
    # последовательности склеиваются filter_complex'ом — каждый
    # вход остаётся обычным -i под теми же whitelist-ограничениями.

    def compose_slideshow_mp4(
        self, inputs: Sequence[tuple[Path, int]], dst: Path, *,
        fs_limit: int | None = None,
    ) -> None:
        """Последовательность изображений -> MP4-слайдшоу.

        ``inputs`` = [(path, duration_ms)]; кадр нормализуется в
        холст 640x360 (aspect preserved, pad) — порядок и тайминг
        исходных элементов сохраняются. MP4 выбран вместо GIF:
        единый inline video player, точные длительности кадров,
        нет palette-артефактов."""
        if not inputs:
            raise AssetPrepareError("slideshow_empty", "no inputs")
        args: list[str] = []
        fc: list[str] = []
        for i, (path, dur_ms) in enumerate(inputs):
            dur_s = max(0.2, (dur_ms or 2000) / 1000.0)
            args += ["-loop", "1", "-framerate", "10", "-i", str(path)]
            fc.append(
                f"[{i}:v]scale=640:360:force_original_aspect_ratio="
                f"decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2:color=black,"
                f"setsar=1,trim=duration={dur_s:.2f},"
                f"setpts=PTS-STARTPTS[v{i}]")
        n = len(inputs)
        ins = "".join(f"[v{i}]" for i in range(n))
        fc.append(f"{ins}concat=n={n}:v=1:a=0[vcat]")
        fc.append("[vcat]fps=10,format=yuv420p[vout]")
        self._run(
            self._ffmpeg_base()
            + args
            + ["-filter_complex", ";".join(fc),
               "-map", "[vout]", "-an",
               "-map_metadata", "-1", "-map_chapters", "-1",
               "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "23", "-pix_fmt", "yuv420p",
               *self._fs_args(fs_limit),
               "-movflags", "+faststart",
               str(dst)],
            timeout_s=self.ffmpeg_timeout_s)

    def compose_audio_concat_mp3(
        self, inputs: Sequence[Path], dst: Path, *,
        fs_limit: int | None = None,
    ) -> None:
        """Последовательные аудио -> один MP3 (filter_complex concat;
        разные codec/params входов нормализуются aresample/aformat)."""
        if not inputs:
            raise AssetPrepareError("audio_concat_empty", "no inputs")
        args: list[str] = []
        fc: list[str] = []
        for i, path in enumerate(inputs):
            args += ["-i", str(path)]
            fc.append(
                f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:"
                f"channel_layouts=stereo[a{i}]")
        ins = "".join(f"[a{i}]" for i in range(len(inputs)))
        fc.append(f"{ins}concat=n={len(inputs)}:v=0:a=1[aout]")
        self._run(
            self._ffmpeg_base()
            + args
            + ["-filter_complex", ";".join(fc),
               "-map", "[aout]",
               "-map_metadata", "-1", "-map_chapters", "-1",
               "-c:a", "libmp3lame", "-q:a", "4",
               *self._fs_args(fs_limit), str(dst)],
            timeout_s=self.ffmpeg_timeout_s)

    def compose_video_concat_mp4(
        self, inputs: Sequence[Path], dst: Path, *,
        with_audio: bool = False,
        fs_limit: int | None = None,
    ) -> None:
        """Последовательные видео -> один MP4 (filter_complex concat;
        безопасный re-encode: h264/yuv420p/aac, холст 1280x720,
        fps=30, faststart). ``with_audio`` — только если ВСЕ входы
        имеют аудиодорожку (вызывающий probe'ит заранее)."""
        if not inputs:
            raise AssetPrepareError("video_concat_empty", "no inputs")
        args: list[str] = []
        fc: list[str] = []
        for i, path in enumerate(inputs):
            args += ["-i", str(path)]
            fc.append(
                f"[{i}:v]scale=1280:720:force_original_aspect_ratio="
                f"decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2:color=black,"
                f"setsar=1,fps=30,format=yuv420p[v{i}]")
            if with_audio:
                fc.append(
                    f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:"
                    f"channel_layouts=stereo[a{i}]")
        n = len(inputs)
        if with_audio:
            ins = "".join(f"[v{i}][a{i}]" for i in range(n))
            fc.append(f"{ins}concat=n={n}:v=1:a=1[vout][aout]")
            maps = ["-map", "[vout]", "-map", "[aout]"]
            audio_args = ["-c:a", "aac", "-b:a", "128k"]
        else:
            ins = "".join(f"[v{i}]" for i in range(n))
            fc.append(f"{ins}concat=n={n}:v=1:a=0[vout]")
            maps = ["-map", "[vout]", "-an"]
            audio_args = []
        self._run(
            self._ffmpeg_base()
            + args
            + ["-filter_complex", ";".join(fc),
               *maps,
               "-map_metadata", "-1", "-map_chapters", "-1",
               "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "23", "-pix_fmt", "yuv420p",
               *audio_args,
               *self._fs_args(fs_limit),
               "-movflags", "+faststart",
               str(dst)],
            timeout_s=self.ffmpeg_timeout_s)


# ------------------------------------------------------------------ store

@dataclass(frozen=True)
class PreparedAttachment:
    """Готовый к upload файл. Seam для Agent 03:

    ``discord.File(str(att.path), filename=att.filename)``.

    ``filename`` — безопасный ASCII, уникальный, lowercase ext; не
    содержит исходных имён/ответов пакета. ``member_keys`` — asset_key
    элементов, запечённых в этот файл (для image+audio MP4): resolver
    подавляет только их, остальные элементы группы/фазы отдаются
    native attachments — silent media loss исключён.
    """

    asset_key: str
    path: Path
    filename: str
    mime: str
    size: int
    sha256: str
    kind: str                       # image | audio | video | text
    duration_ms: int | None = None
    member_keys: tuple[str, ...] = ()
    # Относительный путь в prepared/-сторе (для manifest persistence);
    # пусто у prepared-записей, восстановимых только in-memory.
    storage_path: str = ""

    def open_binary(self):
        return open(self.path, "rb")


@dataclass
class _Reservation:
    token: str
    store: AssetStore
    done: bool = False

    def commit(self) -> None:
        if not self.done:
            self.done = True
            self.store._release_reservation(self.token)

    def release(self) -> None:
        self.commit()


class _SharedLedger:
    """File-based shared reservation ledger для НЕСКОЛЬКИХ
    AssetStore-инстансов/workers на одном root.

    ``reservations`` — JSON {id: {bytes,pid,ts}}; ``ts`` heartbeat'ится
    держателем reservation (см. AssetStore.reservation) — активная
    долгая конвертация НЕ теряет резерв по возрасту записи. Запись
    стареет только если heartbeat прекратился (worker умер).
    Все read-modify-write — под lockfile (msvcrt/fcntl).
    Повреждённый ledger = fail closed: новые резервы отклоняются,
    usage_report считает бюджет исчерпанным."""

    def __init__(self, root: Path, *, stale_s: int = LEDGER_STALE_S
                 ) -> None:
        self.dir = root
        self.ledger_path = root / ".quota_ledger.json"
        self.lock_path = root / ".quota.lock"
        self.stale_s = stale_s

    @contextmanager
    def _locked(self):
        self.lock_path.touch(exist_ok=True)
        with self.lock_path.open("r+b") as f:
            if os.name == "nt":
                import msvcrt
                deadline = time.monotonic() + 30
                while True:
                    try:
                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise AssetPrepareError(
                                "quota_lock_timeout", "ledger lock")
                        time.sleep(0.1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                try:
                    if os.name == "nt":
                        import msvcrt
                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass

    def _read(self) -> dict[str, dict[str, Any]]:
        """Fail closed: файл есть, но не читается/не JSON -> ошибка,
        а НЕ «пустой ledger» (иначе квота молча пробивается)."""
        if not self.ledger_path.exists():
            return {}
        try:
            data = json.loads(self.ledger_path.read_text("utf-8"))
        except (OSError, ValueError) as e:
            raise AssetPrepareError(
                "quota_ledger_corrupt", str(e)[:200]) from e
        if not isinstance(data, dict):
            raise AssetPrepareError("quota_ledger_corrupt", "not a dict")
        return data

    def _write(self, data: dict[str, dict[str, Any]]) -> None:
        tmp = self.ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, self.ledger_path)

    def _prune(self, d: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        now = time.time()
        return {k: v for k, v in d.items()
                if now - float(v.get("ts") or 0) <= self.stale_s}

    def acquire(
        self,
        n: int,
        usage: int | Callable[[], int],
        budget: int,
    ) -> str:
        """Атомарно (под lock): проверить used+reserved+n <= budget и
        записать резерв. ``usage`` может быть callable — вычисляется
        ВНУТРИ критической секции, чтобы снимок диска не устаревал
        между проверкой и записью."""
        with self._locked():
            d = self._prune(self._read())
            u = usage() if callable(usage) else usage
            reserved = sum(int(v.get("bytes") or 0) for v in d.values())
            if u + reserved + n > budget:
                self._write(d)
                raise QuotaExceeded(
                    "quota_exceeded",
                    f"need={n} used={u} reserved={reserved} "
                    f"budget={budget}")
            token = uuid.uuid4().hex[:16]
            d[token] = {"bytes": n, "pid": os.getpid(), "ts": time.time()}
            self._write(d)
            return token

    def refresh(self, token: str) -> None:
        """Heartbeat: обновить ts активной reservation."""
        with self._locked():
            d = self._read()
            if token in d:
                d[token]["ts"] = time.time()
                self._write(d)

    def release(self, token: str) -> None:
        with self._locked():
            d = self._prune(self._read())
            if token in d:
                del d[token]
                self._write(d)

    def reserved_total(self) -> int:
        try:
            with self._locked():
                d = self._prune(self._read())
                total = sum(int(v.get("bytes") or 0) for v in d.values())
                self._write(d)
                return total
        except AssetPrepareError:
            # Corrupt ledger -> fail closed: считаем квоту занятой.
            return 10**15
        except OSError:
            return 0


class _SharedLeases:
    """File-based shared lease registry для НЕСКОЛЬКИХ AssetStore
    на одном root: активная игра на одном инстансе защищает файлы
    от LRU на всех остальных.

    ``leases`` — JSON {asset_key: {count, pid, ts}}; ``ts``
    обновляется при каждом acquire/release/touch — запись старше
    LEASE_STALE_S считается мёртвой (engine обязан re-acquire после
    рестарта, Agent 04/06). Все операции под lockfile."""

    def __init__(self, root: Path, *, stale_s: int = LEASE_STALE_S
                 ) -> None:
        self.dir = root
        self.leases_path = root / ".leases.json"
        self.lock_path = root / ".leases.lock"
        self.stale_s = stale_s

    @contextmanager
    def _locked(self):
        self.lock_path.touch(exist_ok=True)
        with self.lock_path.open("r+b") as f:
            if os.name == "nt":
                import msvcrt
                deadline = time.monotonic() + 30
                while True:
                    try:
                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise AssetPrepareError(
                                "lease_lock_timeout", "leases lock")
                        time.sleep(0.1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                try:
                    if os.name == "nt":
                        import msvcrt
                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass

    def _read(self) -> dict[str, dict[str, Any]]:
        if not self.leases_path.exists():
            return {}
        try:
            data = json.loads(self.leases_path.read_text("utf-8"))
        except (OSError, ValueError):
            # Corrupt leases -> fail closed: считаем ВСЕ файлы занятыми?
            # Нет — leases только защищают от eviction; безопасный
            # дефолт: пусто (eviction возможен, но orphaned leases не
            # должны вечно блокировать LRU). Логируем.
            logger.warning("quiz_v2 leases file corrupt: %s",
                           self.leases_path)
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, data: dict[str, dict[str, Any]]) -> None:
        tmp = self.leases_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, self.leases_path)

    def _prune(self, d: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        now = time.time()
        return {k: v for k, v in d.items()
                if now - float(v.get("ts") or 0) <= self.stale_s}

    def acquire(self, asset_key: str) -> None:
        with self._locked():
            d = self._prune(self._read())
            cur = d.get(asset_key) or {"count": 0}
            cur["count"] = int(cur.get("count") or 0) + 1
            cur["pid"] = os.getpid()
            cur["ts"] = time.time()
            d[asset_key] = cur
            self._write(d)

    def release(self, asset_key: str) -> None:
        with self._locked():
            d = self._prune(self._read())
            cur = d.get(asset_key)
            if cur is None:
                return
            n = int(cur.get("count") or 0) - 1
            if n <= 0:
                d.pop(asset_key, None)
            else:
                cur["count"] = n
                cur["ts"] = time.time()
            self._write(d)

    def touch(self, asset_key: str) -> None:
        """Refresh ts — вызывается при реальном использовании asset."""
        with self._locked():
            d = self._read()
            if asset_key in d:
                d[asset_key]["ts"] = time.time()
                self._write(d)

    def leased_keys(self) -> frozenset[str]:
        try:
            with self._locked():
                d = self._prune(self._read())
                if len(d) != len(self._read()):
                    self._write(d)
                return frozenset(d)
        except OSError:
            return frozenset()


class AssetStore:
    """Файловое хранилище подготовленных media на volume.

    - ``originals/`` — исходные файлы пакета: НИКОГДА не удаляются
      автоматически и не участвуют в LRU.
    - ``prepared/`` — content-addressed файлы ``a{keyhash}-{sha}.{ext}``:
      новый импорт с другим контентом НЕ перезаписывает файлы старых
      immutable ревизий; LRU чистит только unleased prepared-файлы.
    - ``tmp/`` — временные файлы/каталоги; чистятся при старте.
    - Budget — СОВМЕСТНАЯ квота через ``_SharedLedger`` (все инстансы
      на одном root): ``external_usage_bytes`` учитывает legacy media
      вне root. Резервирование — ДО начала конвертации.
    - Leases: ``acquire/release/lease/leases(keys)`` — активная игра
      держит lease на asset_keys; LRU их не трогает. После рестарта
      leases теряются — engine обязан re-acquire (Agent 04/06).
    """

    def __init__(
        self,
        root: str | Path,
        *,
        budget_bytes: int = MEDIA_BUDGET_BYTES,
        cache_bytes: int = MEDIA_CACHE_BYTES,
        external_usage_bytes: int = 0,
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
        self.external_usage = max(0, int(external_usage_bytes))
        self._disk_free = disk_free or (
            lambda p: shutil.disk_usage(p).free)
        self._ledger = _SharedLedger(self.root)
        self._leases_shared = _SharedLeases(self.root)
        self._lock = threading.RLock()
        self._lru: OrderedDict[str, None] = OrderedDict()
        self._key_by_path: dict[str, str] = {}
        self._tmp_counter = 0
        # Per-worker temp dir: _clean_tmp НЕ трогает активные временные
        # файлы других workers — удаляет только записи старше TMP_STALE_S.
        self.work_dir = self.tmp_dir / f"w{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self._clean_tmp()
        self._scan_prepared()

    # -- internals ------------------------------------------------------
    def _clean_tmp(self) -> None:
        """Удалить только ПРОСРОЧЕННЫЕ temp-артефакты (старше
        TMP_STALE_S): активные tmp/worker-каталоги других workers
        не трогаем — их конвертации могут идти прямо сейчас."""
        cutoff = time.time() - TMP_STALE_S
        try:
            entries = list(self.tmp_dir.iterdir())
        except OSError:
            return
        for p in entries:
            if p == self.work_dir:
                continue
            try:
                if p.stat().st_mtime > cutoff:
                    continue  # свежий — возможно активный worker
            except OSError:
                continue
            try:
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p, ignore_errors=True)
                elif p.is_file() or p.is_symlink():
                    p.unlink()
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

    def _fresh_usage(self) -> int:
        return sum(
            self._dir_size(d)
            for d in (self.originals_dir, self.prepared_dir,
                      self.tmp_dir))

    def usage_bytes(self) -> int:
        with self._lock:
            return self._fresh_usage()

    def effective_budget(self) -> int:
        return max(0, self.budget_bytes - self.external_usage)

    @staticmethod
    def _is_meta(rel: str) -> bool:
        return rel.endswith(".meta.json")

    def rescan(self) -> None:
        """Пересканировать prepared/ — нужен вторичным инстансам на
        том же root после чужих put_prepared/внешних изменений
        (engine вызывает периодически или после restore)."""
        with self._lock:
            self._lru.clear()
            self._key_by_path.clear()
        self._scan_prepared()

    def _scan_prepared(self) -> None:
        """LRU-индекс и key-map для уже существующих файлов.
        ``*.meta.json`` и ``*.tmp-*`` — не media."""
        with self._lock:
            for p in self._iter_files(self.prepared_dir):
                rel = p.relative_to(self.prepared_dir).as_posix()
                if (self._is_meta(rel) or ".tmp-" in rel
                        or rel.startswith(".")):
                    continue
                self._lru[rel] = None
                sidecar = p.with_suffix(p.suffix + ".meta.json")
                key = ""
                try:
                    if sidecar.is_file():
                        key = str(json.loads(
                            sidecar.read_text("utf-8"))
                            .get("asset_key") or "")
                except (OSError, ValueError):
                    key = ""
                self._key_by_path[rel] = key or rel

    # -- quota / reservations -------------------------------------------
    def usage_report(self) -> dict[str, int]:
        with self._lock:
            return {
                "used": self.usage_bytes(),
                "reserved": self._ledger.reserved_total(),
                "budget": self.effective_budget(),
                "external": self.external_usage,
                "prepared": self._dir_size(self.prepared_dir),
                "originals": self._dir_size(self.originals_dir),
            }

    @contextmanager
    def reservation(self, n: int):
        """Зарезервировать n байт СОВМЕСТНОЙ квоты (все инстансы store
        на этом root) до записи/конвертации. Usage считается внутри
        ledger lock; heartbeat не даёт живой долической записи
        состариться. На превышении — QuotaExceeded до любых записей."""
        if n < 0:
            raise AssetPrepareError("bad_reservation", str(n))
        budget = self.effective_budget()
        token = self._ledger.acquire(n, self._fresh_usage, budget)
        res = _Reservation(token, self)
        # Heartbeat: пока reservation активна, ts обновляется —
        # prune по возрасту не сработает на живом worker'е.
        stop = threading.Event()

        def _beat() -> None:
            interval = max(5.0, LEDGER_STALE_S / 3)
            while not stop.wait(interval):
                try:
                    self._ledger.refresh(token)
                except Exception:
                    break

        beat = threading.Thread(target=_beat, daemon=True)
        beat.start()
        try:
            yield res
        finally:
            stop.set()
            res.release()

    def _release_reservation(self, token: str) -> None:
        self._ledger.release(token)

    # -- leases -----------------------------------------------------------
    def acquire(self, asset_key: str) -> None:
        """Lease на asset_key: файлы ключа не эвиктятся, пока lease
        активен. Реестр ОБЩИЙ для всех AssetStore на этом root —
        активная игра на одном инстансе защищает файлы на всех."""
        self._leases_shared.acquire(asset_key)

    def release(self, asset_key: str) -> None:
        self._leases_shared.release(asset_key)

    @contextmanager
    def lease(self, asset_key: str):
        self.acquire(asset_key)
        try:
            yield
        finally:
            self.release(asset_key)

    @contextmanager
    def leases(self, asset_keys: Iterable[str]):
        """Мульти-lease на набор asset_keys (активная игра): все ключи
        держатся до выхода из контекста."""
        keys = list(dict.fromkeys(asset_keys))
        for k in keys:
            self.acquire(k)
        try:
            yield
        finally:
            for k in reversed(keys):
                self.release(k)

    def leased_keys(self) -> frozenset[str]:
        return self._leases_shared.leased_keys()

    # -- LRU ---------------------------------------------------------------
    def _is_leased_path(self, rel: str, leased: frozenset[str]) -> bool:
        key = self._key_by_path.get(rel, rel)
        return key in leased

    def touch(self, asset_key: str) -> None:
        """Отметить asset_key как использованный (для LRU) и
        продлить lease ts, если ключ сейчас арендован."""
        self._leases_shared.touch(asset_key)
        with self._lock:
            for rel, k in self._key_by_path.items():
                if k == asset_key and rel in self._lru:
                    self._lru.move_to_end(rel)

    def evict_lru(self, *, max_bytes: int | None = None) -> list[str]:
        """Удалить LRU prepared-файлы сверх cache budget. Leased
        (shared registry — видны всем инстансам на root) и originals
        не трогаются. Возвращает список удалённых storage_path."""
        limit = self.cache_bytes if max_bytes is None else max_bytes
        removed: list[str] = []
        leased = self.leased_keys()
        with self._lock:
            prepared_total = self._dir_size(self.prepared_dir)
            while prepared_total > limit and self._lru:
                rel = next(iter(self._lru))
                if self._is_leased_path(rel, leased):
                    self._lru.move_to_end(rel)
                    if all(self._is_leased_path(r, leased)
                           for r in self._lru):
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
                pass
        return removed

    # -- writes -------------------------------------------------------------
    def _atomic_write(self, dst: Path, write_fn) -> None:
        """Атомарная запись: tmp-файл в том же каталоге + os.replace.
        При ошибке tmp удаляется."""
        dst.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._tmp_counter += 1
            tmp = dst.with_name(
                f".{dst.name}.tmp-{os.getpid()}-{self._tmp_counter}")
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
            raise AssetPrepareError(
                "disk_space", f"free={free} need={needed}")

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
        return dst

    @staticmethod
    def _prepared_name(asset_key: str, content_sha: str, ext: str) -> str:
        """Content-addressed имя: ``a{keyhash8}-{contentsha12}.{ext}``.
        Одинаковый ключ + другой контент = другой файл — immutable
        ревизии не перезаписывают друг друга."""
        ext = _SAFE_EXT_RE.sub("", ext.lower().lstrip(".")) or "bin"
        key_hash = hashlib.sha256(
            asset_key.encode("utf-8")).hexdigest()[:8]
        return f"a{key_hash}-{content_sha[:12]}.{ext}"

    def put_prepared(
        self,
        asset_key: str,
        src: Path,
        *,
        ext: str,
        mime: str,
        size_hint: int = 0,
        reservation: _Reservation | None = None,
    ) -> dict[str, Any]:
        """Атомарно опубликовать подготовленный файл в prepared/.

        Сначала файл стейджится в tmp/ с подсчётом sha256, затем
        os.replace в content-addressed имя — частичного файла в
        prepared/ не бывает. ``reservation`` — внешний резерв
        (pipeline резервирует ДО конвертации); без него резервируется
        фактический размер здесь. После записи — enforce: при
        превышении budget файл удаляется и QuotaExceeded.
        """
        ext = _SAFE_EXT_RE.sub("", ext.lower().lstrip(".")) or "bin"
        src_size = src.stat().st_size if src.exists() else size_hint

        def _stage_and_publish(res: _Reservation | None) -> dict[str, Any]:
            with self._lock:
                self._tmp_counter += 1
                stage = self.work_dir / (
                    f"stage-{os.getpid()}-{self._tmp_counter}")
            h = hashlib.sha256()
            size = 0
            try:
                with src.open("rb") as fi, stage.open("wb") as fo:
                    for chunk in iter(lambda: fi.read(1024 * 1024), b""):
                        h.update(chunk)
                        size += len(chunk)
                        fo.write(chunk)
            except BaseException:
                try:
                    stage.unlink()
                except OSError:
                    pass
                raise
            content_sha = h.hexdigest()
            rel = self._prepared_name(asset_key, content_sha, ext)
            dst = self.prepared_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            # Lease на asset_key на время публикации: файл не может
            # быть эвиктнут между os.replace и регистрацией в LRU.
            # Долгосрочную защиту до commit manifest обеспечивает
            # AssetPipeline.manifest_leases (см. docstring).
            self.acquire(asset_key)
            try:
                os.replace(stage, dst)
                # Verify: put_prepared не должен вернуть отсутствующий
                # файл — publisher проверяет результат до возврата.
                if (not dst.is_file()
                        or dst.stat().st_size != size):
                    raise AssetPrepareError(
                        "publish_verify_failed", asset_key)
                meta = dst.with_suffix(dst.suffix + ".meta.json")
                try:
                    payload = json.dumps(
                        {"asset_key": asset_key}).encode("utf-8")

                    def _wm(tmp: Path) -> None:
                        tmp.write_bytes(payload)
                    self._atomic_write(meta, _wm)
                except OSError:
                    pass
                with self._lock:
                    self._lru[rel] = None
                    self._lru.move_to_end(rel)
                    self._key_by_path[rel] = asset_key
            finally:
                self.release(asset_key)
            self.evict_lru()
            # Enforce: даже при оценочном промахе prepared не раздувает
            # volume сверх budget — файл удаляется, импорт отклоняется.
            if self.usage_bytes() > self.effective_budget():
                self.remove_prepared(rel)
                raise QuotaExceeded(
                    "quota_exceeded_post_write",
                    f"{asset_key} usage={self.usage_bytes()}")
            return {
                "storage_path": rel,
                "filename": rel,
                "size": size,
                "sha256": content_sha,
                "mime": mime,
                "path": dst,
            }

        if reservation is not None:
            self._check_disk(self.prepared_dir, src_size)
            return _stage_and_publish(reservation)
        with self.reservation(src_size):
            self._check_disk(self.prepared_dir, src_size)
            return _stage_and_publish(None)

    def prepared_path(self, storage_path: str) -> Path | None:
        """abs path подготовленного файла по storage_path; None если
        отсутствует/небезопасен."""
        rel = _safe_relpath(storage_path)
        if (rel is None or "/" in rel or self._is_meta(rel)
                or ".tmp-" in rel or rel.startswith(".")):
            return None
        p = self.prepared_dir / rel
        return p if p.is_file() else None

    def remove_prepared(self, storage_path: str) -> None:
        """Принудительное удаление prepared-файла (не originals).
        Leased-файлы не удаляются."""
        rel = _safe_relpath(storage_path)
        if rel is None or "/" in rel:
            return
        leased = self.leased_keys()
        with self._lock:
            if self._is_leased_path(rel, leased):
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
    if ext in IMAGE_NATIVE_EXT or ext in {
            ".bmp", ".tif", ".tiff", ".jpe", ".jfif"}:
        return "image"
    if ext in AUDIO_NATIVE_EXT or ext in {
            ".wav", ".m4a", ".aac", ".wma", ".aif", ".aiff", ".mpeg"}:
        return "audio"
    if ext in VIDEO_NATIVE_EXT or ext in {
            ".webm", ".mov", ".mkv", ".avi", ".wmv", ".m4v", ".3gp"}:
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
        elif tag.lower() in {"p", "div", "br", "li", "tr", "h1", "h2",
                             "h3", "h4", "section", "article"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag.lower() in self._SKIP and self._skip:
            self._skip -= 1
        elif tag.lower() in {"p", "div", "li", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.parts.append(data)


def html_to_static_text(data: bytes, *, max_bytes: int = 512 * 1024
                        ) -> str:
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

def _image_out_ext(src: Path, animated: bool) -> str:
    """Целевое расширение. Анимированные не-gif/webp -> gif (кадры
    сохраняются, статичный кадр НЕ теряет контент)."""
    ext = _ext_of(src.name).lstrip(".")
    if ext in ("jpg", "jpeg"):
        base = "jpg"
    elif ext in {"png", "gif", "webp"}:
        base = ext
    else:
        base = "png"
    if animated and base not in ("gif", "webp"):
        return "gif"
    return base


def _save_image_candidate(img, out_ext: str, out: Path,
                          *, quality: int = 92,
                          frames: list | None = None,
                          durations: list[int] | None = None,
                          loop: int = 0,
                          disposals: list | None = None) -> None:
    """Сохранить Pillow-изображение без метаданных. ``frames`` — все
    кадры анимации (первый = ``img``); сохраняются ВСЕ, без потерь.
    ``disposals`` — per-frame GIF disposal methods исходника."""
    from PIL import Image

    target_fmt = {"png": "PNG", "jpg": "JPEG", "gif": "GIF",
                  "webp": "WEBP"}[out_ext]
    work = img
    kwargs: dict[str, Any] = {}
    animated = frames is not None and len(frames) > 1
    if target_fmt == "JPEG":
        if work.mode not in ("RGB", "L"):
            work = work.convert("RGB")
        kwargs.update(quality=quality, optimize=True)
    elif target_fmt == "PNG":
        if work.mode not in ("RGB", "RGBA", "L", "LA", "P"):
            work = work.convert("RGBA")
        kwargs["optimize"] = True
    elif target_fmt == "WEBP":
        if work.mode not in ("RGB", "RGBA", "L"):
            work = work.convert("RGB")
        kwargs["quality"] = min(quality, 90)
        if animated:
            kwargs.update(save_all=True, append_images=frames[1:],
                          duration=durations or [100] * len(frames),
                          loop=loop)
    elif target_fmt == "GIF":
        if work.mode not in ("P", "L"):
            work = work.convert("P", palette=Image.ADAPTIVE)
        if animated:
            kwargs.update(save_all=True, append_images=frames[1:],
                          duration=durations or [100] * len(frames),
                          loop=loop,
                          # Исходные disposal-методы сохраняем; без
                          # данных — безопасный restore-to-bg (2).
                          disposal=(disposals if disposals
                                    and len(disposals) == len(frames)
                                    else 2))

    # Fail-closed strip: Pillow save автоматически переносит
    # info["exif"]/info["icc_profile"]/text-chunks в output —
    # оставляем только allowlisted технические ключи, иначе
    # _assert_clean_image отклонит результат (metadata_residue).
    _safe = {k.lower() for k in SAFE_IMAGE_INFO_KEYS}
    for im in [work, *(frames or [])]:
        info = getattr(im, "info", None)
        if info:
            for k in list(info):
                if str(k).lower() not in _safe:
                    info.pop(k, None)
        try:
            exif = im.getexif()
            if exif:
                exif.clear()
        except Exception:
            pass

    work.save(out, format=target_fmt, **kwargs)


def _resample():
    from PIL import Image
    return Image.Resampling.LANCZOS


def _frame_has_transparency(f) -> bool:
    """Кадр несёт прозрачность: P-режим с transparency-индексом,
    alpha-канал (RGBA/LA/PA) или GIF transparency info."""
    if "transparency" in f.info:
        return True
    return f.mode in ("RGBA", "LA", "PA")


def _load_image_frames(src: Path, *, cancel=None):
    """Открыть изображение, применить EXIF orientation, вернуть
    (first_frame, all_frames|None, n_frames, width, height, anim).
    ``anim`` — метаданные анимации {durations, loop, disposals,
    transparency} или None для статичных."""
    from PIL import Image, ImageOps, ImageSequence

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        img = Image.open(src)
        img.load()
    except Exception as e:
        raise AssetPrepareError("bad_image", f"{src.name}: {e}") from e
    if cancel is not None and cancel():
        raise AssetPrepareCancelled("cancelled")
    # n_frames фиксируем ДО exif_transpose — transpose возвращает
    # новый image и теряет n_frames/is_animated у multi-frame.
    n_frames = getattr(img, "n_frames", 1) or 1
    # Бюджет декодирования: кадров и суммарных пикселей — защита от
    # decompression-bomb анимаций (GIF/WebP/TIFF с тысячами кадров).
    if n_frames > MAX_IMAGE_FRAMES:
        raise AssetPrepareError(
            "image_too_complex", f"{src.name}: frames={n_frames}")
    frames = None
    anim = None
    if n_frames > 1:
        frames = []
        for f in ImageSequence.Iterator(img):
            if cancel is not None and cancel():
                raise AssetPrepareCancelled("cancelled")
            fc = f.copy()
            fc = ImageOps.exif_transpose(fc)
            frames.append(fc)
        img = frames[0]
        try:
            _disp = [getattr(f, "disposal_method", None)
                     for f in frames]
            anim = {
                "durations": [
                    int(f.info.get("duration") or 100)
                    for f in frames],
                "loop": int(img.info.get("loop") or 0),
                # None-элементы ломают Pillow save — храним список
                # только если ВСЕ кадры отдают метод (GIF).
                "disposals": (_disp if all(d is not None for d in _disp)
                              else None),
                "transparency": any(
                    _frame_has_transparency(f) for f in frames),
            }
        except Exception:
            anim = {"durations": None, "loop": 0, "disposals": None,
                    "transparency": False}
    else:
        img = ImageOps.exif_transpose(img)
    width, height = img.size
    if width * height * max(1, n_frames) > MAX_TOTAL_PIXELS:
        raise AssetPrepareError(
            "image_too_complex",
            f"{src.name}: {width}x{height}x{n_frames}")
    return img, frames, n_frames, width, height, anim


def _assert_clean_image(path: Path) -> None:
    """Post-check: в подготовленном изображении нет EXIF/XMP/
    комментариев/ICC/PNG text-чанков/URL — утечка метаданных
    исключена (fail-closed allowlist info-ключей)."""
    from PIL import Image

    try:
        with Image.open(path) as img:
            img.load()
            info_keys = {str(k).lower() for k in img.info}
            bad = info_keys - {k.lower() for k in SAFE_IMAGE_INFO_KEYS}
            bad |= {k for k in info_keys
                    if k in {f.lower() for f in FORBIDDEN_IMAGE_INFO}}
            if bad:
                raise AssetPrepareError(
                    "metadata_residue", f"image:{sorted(bad)}")
            if img.getexif():
                raise AssetPrepareError("metadata_residue", "image:exif")
            url_keys = [k for k, v in img.info.items()
                        if isinstance(v, str) and _URL_RE.search(v)]
            if url_keys:
                raise AssetPrepareError(
                    "metadata_residue", f"image:url:{url_keys[:3]}")
            text_chunks = getattr(img, "text", None)
            if text_chunks:
                raise AssetPrepareError(
                    "metadata_residue", "image:text_chunks")
    except AssetPrepareError:
        raise
    except Exception as e:
        raise AssetPrepareError("bad_image_output", str(e)[:200]) from e


def _sanitize_gif(data: bytes) -> bytes:
    """Побайтовая очистка GIF: удаляет Comment (0xFE), Plain Text
    (0x01) и произвольные Application extensions (XMP Data и пр.),
    сохраняя NETSCAPE2.0/ANIMEXTS loop-данные, GCE (delay/disposal/
    transparency), кадры и trailer bit-exact. Никакого re-encode —
    fidelity анимации не страдает."""
    if len(data) < 13 or data[:6] not in (b"GIF87a", b"GIF89a"):
        raise AssetPrepareError("bad_image", "not a gif")
    out = bytearray(data[:13])
    packed = data[10]
    pos = 13
    if packed & 0x80:  # global color table
        pos += 3 * (2 ** ((packed & 0x07) + 1))
    out += data[13:pos]

    def _skip_subblocks(p: int) -> int:
        while p < len(data):
            n = data[p]
            p += 1
            if n == 0:
                return p
            p += n
        raise AssetPrepareError("bad_image", "gif_truncated")

    while pos < len(data):
        b = data[pos]
        if b == 0x3B:  # trailer
            out += data[pos:]
            return bytes(out)
        if b == 0x21:  # extension
            if pos + 1 >= len(data):
                raise AssetPrepareError("bad_image", "gif_truncated")
            label = data[pos + 1]
            drop = label in (0xFE, 0x01)  # comment / plain text
            if label == 0xFF and not drop:  # application ext
                # Первый sub-block — app identifier; сохраняем только
                # NETSCAPE (loop) и ANIMEXTS, остальное (XMP и пр.)
                # — метаданные, удаляем.
                p = pos + 2
                if p >= len(data):
                    raise AssetPrepareError("bad_image", "gif_truncated")
                n1 = data[p]
                app_id = data[p + 1:p + 1 + n1] \
                    if p + 1 + n1 <= len(data) else b""
                drop = not app_id.startswith(
                    (b"NETSCAPE", b"ANIMEXTS"))
            if drop:
                pos = _skip_subblocks(pos + 2)
                continue
            end = _skip_subblocks(pos + 2)
            out += data[pos:end]
            pos = end
            continue
        if b == 0x2C:  # image descriptor
            if pos + 10 > len(data):
                raise AssetPrepareError("bad_image", "gif_truncated")
            desc = data[pos + 1:pos + 10]
            p = pos + 10
            if desc[8] & 0x80:  # local color table
                p += 3 * (2 ** ((desc[8] & 0x07) + 1))
            if p >= len(data):
                raise AssetPrepareError("bad_image", "gif_truncated")
            p += 1  # LZW min code size
            while p < len(data):
                n = data[p]
                p += 1
                if n == 0:
                    break
                p += n
            else:
                raise AssetPrepareError("bad_image", "gif_truncated")
            out += data[pos:p]
            pos = p
            continue
        raise AssetPrepareError("bad_image", f"gif_block_{b:#x}")
    raise AssetPrepareError("bad_image", "gif_no_trailer")


def _prepare_image(
    src: Path, dst_dir: Path, *, upload_limit: int,
    cancel: Callable[[], bool] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Pillow: verify -> EXIF transpose -> strip metadata ->
    PNG/JPEG/WEBP/GIF. Анимированные сохраняют ВСЕ кадры (gif/webp
    нативно, прочие -> gif). Animated GIF берёт byte-sanitize путь
    (fidelity bit-exact, Pillow не умеет per-frame transparency).
    Adaptive fit под upload_limit: качество -> разрешение, без
    обрезания контента."""
    img, frames, n_frames, width, height, anim = _load_image_frames(
        src, cancel=cancel)
    animated = n_frames > 1
    out_ext = _image_out_ext(src, animated)
    durations = anim["durations"] if anim else None
    loop = anim["loop"] if anim else 0
    disposals = anim["disposals"] if anim else None

    out = dst_dir / f"image.{out_ext}"
    extra: dict[str, Any] = {
        "width": width, "height": height, "frames": n_frames,
    }
    if animated and durations:
        extra["duration_ms"] = int(sum(durations))

    # Animated GIF -> byte-sanitize: bit-exact fidelity (кадры,
    # durations, disposal, transparency, loop), comment/plaintext/
    # XMP-extensions удалены. Влезает в upload limit — готово;
    # иначе — Pillow adaptive path ниже.
    if animated and _ext_of(src.name) == ".gif":
        try:
            out.write_bytes(_sanitize_gif(src.read_bytes()))
        except AssetPrepareError:
            raise
        except Exception as e:
            raise AssetPrepareError("bad_image", str(e)[:200]) from e
        if out.stat().st_size <= upload_limit:
            _assert_clean_image(out)
            _assert_animation_preserved(out, frames, anim)
            return out, {
                "mime": _mime_for(".gif"),
                "out_ext": "gif",
                **{k: v for k, v in extra.items() if v is not None},
            }
        # Превышает лимит -> Pillow re-encode (может отклонить
        # transparency — fail-closed через validator).

    # Кандидат 1: полное качество.
    _save_image_candidate(
        img, out_ext, out, frames=frames, durations=durations, loop=loop,
        disposals=disposals)
    size = out.stat().st_size
    saved_frames = frames

    if size > upload_limit:
        fitted, scale, quality, saved_frames = _fit_image_under_limit(
            img, frames, durations, loop, out_ext, out, upload_limit,
            disposals=disposals)
        if not fitted:
            raise AssetPrepareError(
                "attachment_too_large",
                f"image:{size}>{upload_limit}")
        extra["downscaled"] = scale < 1.0
        if quality is not None:
            extra["quality"] = quality

    _assert_clean_image(out)
    if animated:
        # Post-prepare re-decode: анимация обязана сохраниться
        # (кадры/длительности/loop/transparency/disposal/визуальная
        # последовательность) — иначе animation_not_preserved.
        _assert_animation_preserved(out, saved_frames or frames, anim)
    return out, {
        "mime": _mime_for("." + out_ext),
        "out_ext": out_ext,
        **{k: v for k, v in extra.items() if v is not None},
    }


def _resize_frames(frames: list, scale: float) -> list:
    rs = _resample()
    return [
        f.resize((max(16, int(f.width * scale)),
                  max(16, int(f.height * scale))), rs)
        for f in frames]


def _fit_image_under_limit(
    img, frames, durations, loop, out_ext: str, out: Path,
    upload_limit: int, *, disposals=None,
) -> tuple[bool, float, int | None, list | None]:
    """Adaptive compression под upload_limit: JPEG/WebP — quality
    ladder, затем resize; GIF/PNG — resize всех кадров. Кадры и
    контент не обрезаются. Возвращает (fitted, scale, quality,
    saved_frames) — кадры, реально записанные в последний save."""
    animated = frames is not None and len(frames) > 1
    scale = 1.0
    quality: int | None = None
    saved_frames = frames
    # Фаза 1: для jpg/webp — понижение quality до минимума.
    if out_ext in ("jpg", "webp"):
        for q in (85, 70, 55, 40):
            _save_image_candidate(
                img, out_ext, out, quality=q, frames=frames,
                durations=durations, loop=loop, disposals=disposals)
            if out.stat().st_size <= upload_limit:
                return True, 1.0, q, saved_frames
        quality = 40
    # Фаза 2: resize 0.85^n (мин. размер 64px по большей стороне,
    # максимум 8 итераций).
    for _ in range(8):
        scale *= 0.85
        if animated and frames:
            rf = _resize_frames(frames, scale)
            saved_frames = rf
            _save_image_candidate(
                rf[0], out_ext, out, quality=quality or 85,
                frames=rf, durations=durations, loop=loop,
                disposals=disposals)
        else:
            rs = _resample()
            nw = max(64, int(img.width * scale))
            nh = max(64, int(img.height * scale))
            small = img.resize((nw, nh), rs)
            _save_image_candidate(
                small, out_ext, out, quality=quality or 85)
        if out.stat().st_size <= upload_limit:
            return True, scale, quality, saved_frames
        if min(img.width, img.height) * scale < 96:
            break
    return False, scale, quality, saved_frames


# ------------------------------------------------- animation fidelity

_ANIM_DIFF_EPS = 4.0       # mean-abs diff порог «кадр изменился»
_ANIM_DIFF_REL_TOL = 0.2   # допустимое относительное расхождение


def _frame_sig(f, size: int = 16) -> bytes:
    """Грубая сигнатура кадра для сравнения визуальной
    последовательности (независимо от итогового разрешения)."""
    return f.convert("L").resize((size, size)).tobytes()


def _sig_diff(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / max(1, len(a))


def _changed_count(sigs: list[bytes]) -> int:
    return sum(
        1 for i in range(1, len(sigs))
        if _sig_diff(sigs[i], sigs[i - 1]) > _ANIM_DIFF_EPS)


def _assert_animation_preserved(
    out: Path, src_frames: list, anim: dict | None,
) -> None:
    """Post-prepare re-decode анимации: кадры, длительности, loop,
    transparency, disposal и визуальная последовательность обязаны
    сохраниться. Иначе — animation_not_preserved (fail-closed)."""
    from PIL import Image, ImageSequence

    try:
        im = Image.open(out)
        im.load()
        out_loop = int(im.info.get("loop", 0) or 0)
        out_frames = [f.copy() for f in ImageSequence.Iterator(im)]
        im.close()
    except Exception as e:
        raise AssetPrepareError(
            "animation_not_preserved", f"redecode:{e}") from e

    n = len(src_frames)
    if n < 2 or len(out_frames) != n:
        raise AssetPrepareError(
            "animation_not_preserved",
            f"frame_count:{len(out_frames)}!={n}")

    anim = anim or {}
    # Длительности покадрово (GIF квантует в centiseconds -> допуск).
    exp_d = anim.get("durations")
    if exp_d and len(exp_d) == n:
        got_d = [int(f.info.get("duration", 0) or 0)
                 for f in out_frames]
        for i, (e, g) in enumerate(zip(exp_d, got_d)):
            tol = max(25, int(e * 0.20) + 15)
            if abs(g - e) > tol:
                raise AssetPrepareError(
                    "animation_not_preserved",
                    f"duration[{i}]:{g}!={e}")
    # Loop count.
    if out_loop != int(anim.get("loop", 0) or 0):
        raise AssetPrepareError(
            "animation_not_preserved",
            f"loop:{out_loop}!={anim.get('loop')}")
    # Transparency: потеря недопустима, появление — нет.
    if anim.get("transparency") and not any(
            _frame_has_transparency(f) for f in out_frames):
        raise AssetPrepareError(
            "animation_not_preserved", "transparency_lost")
    # Disposal (GIF): сравниваем, если обе стороны его отдают.
    exp_disp = anim.get("disposals")
    if exp_disp and len(exp_disp) == n and any(
            d is not None for d in exp_disp):
        got_disp = [getattr(f, "disposal_method", None)
                    for f in out_frames]
        if all(d is not None for d in got_disp) and got_disp != [
                int(d or 0) for d in exp_disp]:
            raise AssetPrepareError(
                "animation_not_preserved",
                f"disposal:{got_disp}!={exp_disp}")
    # Визуальная последовательность: паттерн «кадр изменился»
    # и first/last кадры обязаны совпадать по структуре.
    src_sigs = [_frame_sig(f) for f in src_frames]
    out_sigs = [_frame_sig(f) for f in out_frames]
    src_changed = _changed_count(src_sigs)
    out_changed = _changed_count(out_sigs)
    tol = max(2, int(src_changed * _ANIM_DIFF_REL_TOL) + 1)
    if abs(out_changed - src_changed) > tol:
        raise AssetPrepareError(
            "animation_not_preserved",
            f"sequence:{out_changed}vs{src_changed}")
    if _sig_diff(src_sigs[0], out_sigs[0]) > 60 or _sig_diff(
            src_sigs[-1], out_sigs[-1]) > 60:
        raise AssetPrepareError(
            "animation_not_preserved", "sequence:edge_frames")


# ------------------------------------------------------------------ A/V checks

def _assert_clean_av(path: Path, tools: MediaTools) -> MediaInfo:
    """Fail-closed проверка очищенного A/V файла: tags/chapters/
    attached_pic/non-AV streams (subtitles, data, attachments)
    обязаны отсутствовать (кроме технического allowlist), а
    публичные URL в tag-значениях — запрещены."""
    info = tools.probe(path)
    if info is None:
        raise AssetPrepareError("probe_failed", path.name)
    bad_tags = [t for t in info.tags
                if str(t).lower() not in ALLOWED_AV_TAGS]
    url_tags = [k for k, v in info.tags.items()
                if _URL_RE.search(str(v))]
    if (bad_tags or info.chapters or info.attached_pic
            or info.non_av_streams or url_tags):
        raise AssetPrepareError(
            "metadata_residue",
            f"tags={bad_tags[:5]} url_tags={url_tags[:3]} "
            f"chapters={info.chapters} cover={info.attached_pic} "
            f"non_av={info.non_av_streams}")
    return info


def _verify_duration(path: Path, tools: MediaTools,
                     expected_ms: int | None, *, kind: str) -> int | None:
    """Проверить, что итоговый файл реально имеет ожидаемую длительность
    (±10% или DURATION_TOLERANCE_MS). None expected -> probe only."""
    info = tools.probe(path)
    if info is None or info.duration_ms is None:
        raise AssetPrepareError("duration_unknown", path.name)
    dur = info.duration_ms
    if expected_ms:
        tol = max(DURATION_TOLERANCE_MS, int(expected_ms * 0.10))
        if abs(dur - expected_ms) > tol:
            raise AssetPrepareError(
                "duration_mismatch",
                f"{dur} vs {expected_ms} ({kind})")
    return dur


def _require_av_tools(tools: MediaTools, key: str) -> None:
    """Fail-closed: без ffmpeg+ffprobe A/V не готовим вообще —
    passthrough без гарантированной очистки метаданных запрещён."""
    if not tools.av_available:
        raise AssetPrepareError(
            "av_tools_unavailable",
            f"{key}: ffmpeg/ffprobe required")


# ------------------------------------------------------------------ resolver

def composition_key(question_key: str, phase: C.PhaseKind,
                    group: str) -> str:
    return f"av:{question_key}:{phase.value}:{group}"


# Версия политики композиции: cached/protected артефакты чужой версии
# не переиспользуются молча (owner mandate: versioned composition
# policy). При смене семантики bump → старые записи игнорируются.
COMPOSITION_POLICY_VERSION = 2
_COMP_EXTRA_KEY = "qt2_comp"


def composition_manifest_entries(
    compositions: Mapping[str, PreparedAttachment],
    composition_groups: Mapping[tuple[str, str, str], str],
) -> list[dict[str, Any]]:
    """Сериализуемые asset_manifest-записи для PreparedPackage.

    Композиции durable: файл уже лежит в prepared/-сторе под
    content-addressed именем (``att.storage_path``), manifest-запись
    хранит ссылку + member_keys + policy — runtime восстанавливает
    ``composition_groups``/``compositions`` через
    ``compositions_from_entries``. Без этого шага композиции
    терялись после prepare (live E2E: Q11 seq -> два image вместо
    MP4, Q09 image+audio -> native attachments)."""
    inv = {ck: (qk, ph, g)
           for (qk, ph, g), ck in composition_groups.items()}
    kind_by_att = {"video": C.ItemKind.VIDEO, "audio": C.ItemKind.AUDIO,
                   "image": C.ItemKind.IMAGE}
    out: list[dict[str, Any]] = []
    for ck, att in compositions.items():
        qk, ph, g = inv.get(ck, ("", "", ""))
        if not att.storage_path:
            continue
        out.append({
            "key": ck,
            "kind": kind_by_att.get(att.kind, C.ItemKind.VIDEO).value,
            "storage_path": "",
            "prepared_path": att.storage_path,
            "mime": att.mime or "",
            "size": int(att.size or 0),
            "sha256": att.sha256 or "",
            "status": C.AssetStatus.STORED.value,
            "extra": {
                _COMP_EXTRA_KEY: {
                    "policy": COMPOSITION_POLICY_VERSION,
                    "question_key": qk, "phase": ph, "group": g,
                    "member_keys": [str(k) for k in att.member_keys],
                    "duration_ms": att.duration_ms,
                },
                "duration_ms": att.duration_ms or 0,
            },
        })
    return out


def compositions_from_entries(
    store: AssetStore,
    entries: Iterable[C.AssetManifestEntry | dict[str, Any]],
) -> tuple[dict[tuple[str, str, str], str],
           dict[str, PreparedAttachment]]:
    """Восстановить (composition_groups, compositions) из manifest.

    Читает только записи с ``extra.qt2_comp`` актуальной policy-версии
    и существующим prepared-файлом; остальное молча пропускается
    (native fallback — preflight решает судьбу вопроса)."""
    comp_groups: dict[tuple[str, str, str], str] = {}
    comps: dict[str, PreparedAttachment] = {}
    for e in entries:
        entry = (e if isinstance(e, C.AssetManifestEntry)
                 else C.AssetManifestEntry.from_dict(e))
        meta = (entry.extra or {}).get(_COMP_EXTRA_KEY)
        if not isinstance(meta, dict):
            continue
        try:
            policy = int(meta.get("policy") or 0)
        except (TypeError, ValueError):
            continue
        if policy != COMPOSITION_POLICY_VERSION:
            continue
        rel = entry.prepared_path or entry.storage_path
        path = store.prepared_path(rel) if rel else None
        if path is None or not path.is_file():
            continue
        comps[entry.key] = PreparedAttachment(
            asset_key=entry.key, path=path,
            filename=_safe_filename(entry.key, rel),
            mime=entry.mime or "application/octet-stream",
            size=entry.size or path.stat().st_size,
            sha256=entry.sha256 or "",
            kind=(entry.kind.value
                  if entry.kind != C.ItemKind.HTML else "text"),
            duration_ms=(meta.get("duration_ms")
                         or entry.extra.get("duration_ms")),
            member_keys=tuple(str(k) for k in
                              (meta.get("member_keys") or ())),
            storage_path=rel)
        qk = str(meta.get("question_key") or "")
        ph = str(meta.get("phase") or "")
        g = str(meta.get("group") or "")
        if qk and ph and g:
            comp_groups[(qk, ph, g)] = entry.key
    return comp_groups, comps


def _draw_neutral_cover(path: Path) -> None:
    """Нейтральная обложка audio-only MP4: Soft Dark фон + приглушённая
    акцентная панель по центру. Без текста/баннеров — исключает утечку
    ответа через визуал и не требует fontconfig в контейнере."""
    from PIL import Image, ImageDraw
    w, h = 640, 360
    img = Image.new("RGB", (w, h), (30, 32, 36))       # Soft Dark bg
    d = ImageDraw.Draw(img)
    # Приглушённая акцентная панель (GAME purple 0x8E6FF0 @ ~20%).
    pw, ph = 220, 140
    x0, y0 = (w - pw) // 2, (h - ph) // 2
    d.rounded_rectangle(
        [x0, y0, x0 + pw, y0 + ph], radius=18,
        fill=(56, 52, 72))
    img.save(path, "PNG")


def _safe_filename(asset_key: str, storage_path: str) -> str:
    """Имя для Discord upload: ASCII, уникальное, lowercase ext,
    производное только от хэша asset_key — без исходных имён."""
    ext = _ext_of(storage_path) or ".bin"
    ext = _SAFE_EXT_RE.sub("", ext.lstrip(".")) or "bin"
    digest = hashlib.sha256(
        asset_key.encode("utf-8")).hexdigest()[:16]
    return f"a{digest}.{ext}"


class AssetResolver:
    """Резолвер asset_key -> PreparedAttachment для renderer'а (Agent 03).

    Строится из manifest entries (как в quiz_v2_assets), optional
    compositions и ``composition_groups`` — отображение
    ``(question_key, phase_value, parallel_group) -> comp_key``.
    ``attachments_for_plan`` — основной seam: отдаёт список файлов
    для публикации одного RenderPlanшага.

    Integrity: resolve проверяет существование файла, размер и
    (для A/V при переданном ``tools``) реальный probe — STORED для
    удалённого/подменённого файла не возвращается.
    """

    def __init__(
        self,
        store: AssetStore,
        entries: Iterable[C.AssetManifestEntry] | Iterable[dict[str, Any]],
        *,
        compositions: Mapping[str, PreparedAttachment] | None = None,
        composition_groups: Mapping[tuple[str, str, str], str] | None = None,
        upload_limit: int = DISCORD_UPLOAD_LIMIT_BYTES,
        tools: MediaTools | None = None,
        media_root: str | Path | None = None,
        verify_hashes: bool = False,
    ) -> None:
        self.store = store
        self.tools = tools
        self.upload_limit = upload_limit
        self.media_root = (Path(media_root).resolve()
                           if media_root is not None else None)
        # verify_hashes=True: resolve пересчитывает sha256 файла —
        # медленнее, но ловит подмену prepared-файла. Preflight
        # (verify_all) проверяет хэши всегда — вызывать перед commit
        # manifest.
        self.verify_hashes = verify_hashes
        self._by_key: dict[str, C.AssetManifestEntry] = {}
        for e in entries:
            entry = (e if isinstance(e, C.AssetManifestEntry)
                     else C.AssetManifestEntry.from_dict(e))
            self._by_key[entry.key] = entry
        self._compositions = dict(compositions or {})
        self._comp_groups: dict[tuple[str, str, str], str] = {}
        for k, v in (composition_groups or {}).items():
            self._comp_groups[k] = v
        # Fallback: выводим mapping из comp_key "av:{qk}:{phase}:{group}"
        # — qk может содержать ':', поэтому фазу ищем как известный
        # маркер ":{phase}:" справа.
        for ck in self._compositions:
            for ph in ("question", "answer", "explanation"):
                marker = f":{ph}:"
                idx = ck.rfind(marker)
                if idx > 3 and ck.startswith("av:"):
                    qk = ck[3:idx]
                    grp = ck[idx + len(marker):]
                    self._comp_groups.setdefault((qk, ph, grp), ck)
                    break

    # -- single asset ----------------------------------------------------
    def _entry_file(self, entry: C.AssetManifestEntry) -> Path | None:
        """abs path файла entry: prepared_path -> store.prepared;
        fallback storage_path -> store.prepared (legacy flat name) или
        media_root/storage_path (оригинал без prepared)."""
        rel = entry.prepared_path or ""
        if rel:
            return self.store.prepared_path(rel)
        p = self.store.prepared_path(entry.storage_path)
        if p is not None:
            return p
        if self.media_root is not None and entry.storage_path:
            rel = _safe_relpath(entry.storage_path)
            if rel:
                cand = self.media_root.joinpath(
                    *PurePosixPath(rel).parts)
                try:
                    cand = cand.resolve()
                    if (self.media_root in cand.parents
                            and cand.is_file()):
                        return cand
                except OSError:
                    return None
        return None

    def _entry_ready(self, entry: C.AssetManifestEntry) -> bool:
        """Member-entry композиции «разрешён»: STORED и файл на месте."""
        if entry.status is not C.AssetStatus.STORED:
            return False
        p = self._entry_file(entry)
        return p is not None and p.stat().st_size > 0

    def _comp_ready(
        self, comp: PreparedAttachment,
        present_keys: frozenset[str],
    ) -> bool:
        """P0.3 phase safety: композиция эмитится только если ВСЕ
        member_keys присутствуют в текущем разрешённом RenderPlan
        (present_keys) И каждый member-entry STORED с файлом на месте.
        Иначе — native attachments fallback (ничего не теряется,
        нет преждевременного раскрытия запечённых элементов)."""
        members = comp.member_keys
        if not members:
            return False
        if not all(mk in present_keys for mk in members):
            return False
        return all(
            self._entry_ready(self._by_key[mk])
            for mk in members if mk in self._by_key) \
            and all(mk in self._by_key for mk in members)

    def verify_all(self) -> dict[str, str]:
        """Preflight (P1): для каждого STORED entry проверить
        существование, размер и ФАКТИЧЕСКИЙ sha256 prepared-файла.
        Возвращает {asset_key: error} — пустой dict = всё чисто.
        Вызывать до commit manifest / при restore."""
        problems: dict[str, str] = {}
        prev = self.verify_hashes
        self.verify_hashes = True
        try:
            for key, entry in self._by_key.items():
                if entry.status is not C.AssetStatus.STORED:
                    continue
                try:
                    att = self.resolve(key)
                except C.V2Error as e:
                    problems[key] = str(e)
                    continue
                if entry.sha256 and att.sha256 != entry.sha256:
                    problems[key] = "sha256_mismatch"
        finally:
            self.verify_hashes = prev
        return problems

    def _verify_file(self, att: PreparedAttachment) -> None:
        """Integrity: файл существует, размер совпадает, upload limit,
        для A/V — реальный probe (если tools передан)."""
        if not att.path.is_file():
            raise C.AssetNotReady(f"asset_file_gone:{att.asset_key}")
        size = att.path.stat().st_size
        if size <= 0:
            raise C.AssetNotReady(f"asset_empty:{att.asset_key}")
        if att.size and size != att.size:
            raise C.AssetNotReady(
                f"asset_size_mismatch:{att.asset_key}")
        if size > self.upload_limit:
            raise C.AssetNotReady(
                f"asset_too_large:{size}>{self.upload_limit}")
        if (self.tools is not None and att.kind in ("audio", "video")
                and self.tools.probe(att.path) is None):
            raise C.AssetNotReady(
                f"asset_probe_failed:{att.asset_key}")

    def resolve(self, asset_key: str) -> PreparedAttachment:
        """PreparedAttachment для asset_key. AssetNotReady если файл
        отсутствует/не stored/повреждён/превышает upload limit."""
        if asset_key in self._compositions:
            att = self._compositions[asset_key]
            self._verify_file(att)
            return att
        entry = self._by_key.get(asset_key)
        if entry is None:
            raise C.AssetNotReady(f"unknown_asset:{asset_key}")
        if entry.status is not C.AssetStatus.STORED:
            raise C.AssetNotReady(
                f"asset_{entry.status.value}:{asset_key}")
        path = self._entry_file(entry)
        if path is None:
            raise C.AssetNotReady(f"asset_missing_file:{asset_key}")
        size = path.stat().st_size
        if size <= 0:
            raise C.AssetNotReady(f"asset_empty:{asset_key}")
        # size/sha256 описывают prepared-файл — проверяем только когда
        # resolved файл и есть prepared (prepared_path задан).
        is_prepared = bool(entry.prepared_path) or \
            self.store.prepared_path(entry.storage_path) is not None
        if is_prepared and entry.size and size != entry.size:
            raise C.AssetNotReady(f"asset_size_mismatch:{asset_key}")
        if size > self.upload_limit:
            raise C.AssetNotReady(
                f"asset_too_large:{size}>{self.upload_limit}")
        if (self.tools is not None
                and entry.kind in (C.ItemKind.AUDIO, C.ItemKind.VIDEO)
                and self.tools.probe(path) is None):
            raise C.AssetNotReady(f"asset_probe_failed:{asset_key}")
        actual_sha = ""
        if is_prepared and (self.verify_hashes or not entry.sha256):
            actual_sha = _sha256_file(path)
            if (self.verify_hashes and entry.sha256
                    and actual_sha != entry.sha256):
                raise C.AssetNotReady(f"asset_hash_mismatch:{asset_key}")
        self.store.touch(asset_key)
        ext_ref = entry.prepared_path or entry.storage_path
        return PreparedAttachment(
            asset_key=asset_key, path=path,
            filename=_safe_filename(asset_key, ext_ref),
            mime=entry.mime or _mime_for(
                _ext_of(ext_ref), entry.kind.value),
            size=size,
            sha256=actual_sha or entry.sha256 or _sha256_file(path),
            kind=entry.kind.value if entry.kind != C.ItemKind.HTML
            else "text",
            duration_ms=entry.extra.get("duration_ms"),
        )

    def _comp_for(self, question_key: str, phase: C.PhaseKind,
                  group: str) -> str | None:
        return self._comp_groups.get((question_key, phase.value, group))

    # -- steps / plans (seam для Agent 03 renderer) ----------------------
    def _attachments_for_items(
        self,
        question_key: str,
        phase: C.PhaseKind,
        items: Iterable[C.ContentItem],
    ) -> list[PreparedAttachment]:
        """Attachments для items одного шага. Порядок сохраняется.

        Для группы с подготовленной image+audio->MP4: MP4 эмитится на
        позиции ПЕРВОГО member-элемента; только member_keys
        подавляются — все остальные элементы (включая лишние
        image/audio группы) резолвятся как native attachments.
        """
        out: list[PreparedAttachment] = []
        emitted_comps: set[str] = set()
        blocked_comps: set[str] = set()
        items = list(items)
        # asset_keys, реально присутствующие в ЭТОМ RenderPlan/step —
        # композиция эмитится только если все её member_keys здесь.
        present_keys = frozenset(
            i.asset_key for i in items if i.asset_key)
        for item in items:
            if item.kind is C.ItemKind.TEXT:
                continue
            if not item.asset_key:
                continue
            g = item.parallel_group
            ck = (self._comp_for(question_key, phase, g)
                  if g and item.kind in (C.ItemKind.IMAGE,
                                         C.ItemKind.AUDIO,
                                         C.ItemKind.VIDEO)
                  else None)
            if ck is not None and ck not in blocked_comps:
                comp = self._compositions.get(ck)
                if comp is not None and item.asset_key in comp.member_keys:
                    if not self._comp_ready(comp, present_keys):
                        # Не все members в текущем плане или member
                        # не готов -> native fallback для всей группы.
                        blocked_comps.add(ck)
                    elif ck not in emitted_comps:
                        emitted_comps.add(ck)
                        out.append(self.resolve(ck))
                        continue
                    else:
                        continue
                # Не member — native attachment, не подавляем.
            out.append(self.resolve(item.asset_key))
        return out

    def attachments_for_plan(
        self, plan: C.RenderPlan
    ) -> list[PreparedAttachment]:
        """SEAM для Agent 03: attachments одного RenderPlanшага."""
        return self._attachments_for_items(
            plan.question_key, plan.phase, plan.items)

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
            # Amended contract: ANSWER без фазы — reveal-only план
            # (items=()) — attachments нет, но и ошибки нет.
            if phase is C.PhaseKind.ANSWER:
                return []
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
            question.question_key, phase, steps[step_index])

    def attachments_for_phase(
        self,
        question: C.QuestionIR,
        phase: C.PhaseKind,
    ) -> list[PreparedAttachment]:
        """Convenience: attachments ВСЕХ шагов фазы подряд."""
        p = question.phase(phase)
        if p is None:
            if phase is C.PhaseKind.ANSWER:
                return []
            raise C.UnsupportedScenario(
                "missing_phase", f"{question.question_key}:{phase.value}"
            )
        out: list[PreparedAttachment] = []
        for step in _phase_steps(p):
            out.extend(self._attachments_for_items(
                question.question_key, phase, step))
        return out


def _phase_steps(phase: C.Phase) -> tuple[tuple[C.ContentItem, ...], ...]:
    """Шаги фазы по parallel_group. Канонический
    ``contracts.phase_steps`` если есть, иначе локальная копия."""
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


# ------------------------------------------------------------------ pipeline

@dataclass(frozen=True)
class PreparedPackage:
    """Результат prepare_package: обновлённый manifest + композиции.

    ``compositions`` — synthetic asset_key -> PreparedAttachment для
    image+audio MP4 (``member_keys`` = запечённые asset_keys).
    ``composition_groups`` — ``(question_key, phase, group) -> comp_key``
    для resolver. ``entries`` — AssetManifestEntry с заполненными
    storage_path/mime/size/sha256/status.
    """

    entries: tuple[C.AssetManifestEntry, ...] = ()
    compositions: Mapping[str, PreparedAttachment] = field(
        default_factory=dict)
    composition_groups: Mapping[tuple[str, str, str], str] = field(
        default_factory=dict)
    issues: tuple[C.CompatIssue, ...] = ()


class AssetPipeline:
    """Подготовка manifest assets -> Discord-ready файлы.

    Источник — только локальные файлы (``media_root`` + archive_path/
    source_ref из manifest, безопасный resolve внутри root). Внешние
    URL не скачиваются никогда.
    """

    def __init__(
        self,
        store: AssetStore,
        *,
        tools: MediaTools | None = None,
        upload_limit: int = DISCORD_UPLOAD_LIMIT_BYTES,
        compose_av: bool = True,
    ) -> None:
        self.store = store
        self.tools = tools or MediaTools()
        self.upload_limit = upload_limit
        self.compose_av = compose_av
        self._prepare_sem = threading.Semaphore(MAX_CONCURRENT_PREPARE)

    # -- source resolution ----------------------------------------------
    @staticmethod
    def _source_path(media_root: Path, entry: C.AssetManifestEntry
                     ) -> Path | None:
        root = media_root.resolve()
        candidates: list[str] = []
        for rel in (entry.storage_path, entry.archive_path,
                    entry.source_ref):
            safe = _safe_relpath(rel)
            if safe and safe not in candidates:
                candidates.append(safe)
        for rel in candidates:
            p = (media_root / Path(*PurePosixPath(rel).parts)).resolve()
            if root not in p.parents and p != root:
                continue
            if p.is_file():
                return p
        return None

    def _check_upload_limit(self, size: int, key: str) -> None:
        if size > self.upload_limit:
            raise AssetPrepareError(
                "attachment_too_large",
                f"{key}: {size}>{self.upload_limit}")

    def _estimate_reservation(self, src_size: int) -> int:
        """Оценка выхода для резерва ДО конвертации: source + headroom,
        ограничено MAX_PREPARED_FILE_BYTES. ffmpeg -fs добьёт output
        до того же лимита — бюджет не пробивается."""
        est = src_size + max(32 * 1024 * 1024, src_size // 2)
        return min(est, MAX_PREPARED_FILE_BYTES)

    def _fs_limit(self, est: int) -> int:
        """ffmpeg -fs: output не должен превысить upload limit +
        запас на последний retry (всё больше — гарантированный reject,
        писать его на volume бессмысленно и опасно)."""
        return min(est, self.upload_limit + 32 * 1024 * 1024,
                   MAX_PREPARED_FILE_BYTES)

    # -- per-kind preparation ---------------------------------------------
    def _prepare_image_entry(
        self, entry: C.AssetManifestEntry, src: Path, tmp_dir: Path,
        cancel,
    ) -> tuple[Path, str, str, dict[str, Any]]:
        out, info = _prepare_image(
            src, tmp_dir, upload_limit=self.upload_limit, cancel=cancel)
        return out, info["out_ext"], info["mime"], {
            k: v for k, v in info.items()
            if k in ("width", "height", "frames", "downscaled",
                     "quality", "duration_ms")
        }

    def _audio_codec_ok(self, ext: str, info: MediaInfo | None
                        ) -> bool | None:
        """True — codec совместим с контейнером; False — нужен
        транскод; None — нет данных (fail-closed -> транскод)."""
        allowed = AUDIO_EXT_CODECS.get(ext)
        if allowed is None or info is None or not info.audio_codec:
            return None
        return info.audio_codec in allowed

    def _prepare_audio_entry(
        self, entry: C.AssetManifestEntry, src: Path, tmp_dir: Path,
        cancel, fs_limit: int,
    ) -> tuple[Path, str, str, dict[str, Any]]:
        _require_av_tools(self.tools, entry.key)
        ext = _ext_of(src.name)
        extra: dict[str, Any] = {}
        info = self.tools.probe(src)
        if info is None:
            raise AssetPrepareError("probe_failed", entry.key)
        if info.duration_ms:
            extra["duration_ms"] = info.duration_ms
        native = ext in AUDIO_NATIVE_EXT
        codec_ok = self._audio_codec_ok(ext, info)
        out_ext = "ogg" if ext in {".oga", ".opus"} else ext.lstrip(".")
        if native and codec_ok:
            out = tmp_dir / f"audio.{out_ext}"
            self.tools.remux_strip(src, out, "audio", fs_limit=fs_limit)
            _assert_clean_av(out, self.tools)
            dur = _verify_duration(out, self.tools,
                                   extra.get("duration_ms"), kind="audio")
            if dur:
                extra["duration_ms"] = dur
            return out, out_ext, _mime_for("." + out_ext, "audio"), extra
        # Транскод в mp3 с adaptive quality под upload limit.
        for quality in (4, 6, 8):
            out = tmp_dir / f"audio.q{quality}.mp3"
            self.tools.transcode_audio_mp3(
                src, out, quality=quality, fs_limit=fs_limit)
            if out.stat().st_size <= self.upload_limit:
                break
        else:
            raise AssetPrepareError("attachment_too_large", entry.key)
        _assert_clean_av(out, self.tools)
        dur = _verify_duration(out, self.tools,
                               extra.get("duration_ms"), kind="audio")
        if dur:
            extra["duration_ms"] = dur
        return out, "mp3", "audio/mpeg", extra

    def _video_compatible(self, src: Path, info: MediaInfo | None
                          ) -> bool:
        if _ext_of(src.name) not in VIDEO_NATIVE_EXT:
            return False
        if info is None:
            return False
        return (
            info.has_video and info.video_codec in VIDEO_NATIVE_CODECS
            and (not info.has_audio
                 or info.audio_codec in MP4_AUDIO_OK))

    def _prepare_video_entry(
        self, entry: C.AssetManifestEntry, src: Path, tmp_dir: Path,
        cancel, fs_limit: int,
    ) -> tuple[Path, str, str, dict[str, Any]]:
        _require_av_tools(self.tools, entry.key)
        extra: dict[str, Any] = {}
        info = self.tools.probe(src)
        if info is None:
            raise AssetPrepareError("probe_failed", entry.key)
        if info.duration_ms:
            extra["duration_ms"] = info.duration_ms
        if self._video_compatible(src, info):
            out = tmp_dir / "video.mp4"
            self.tools.remux_strip(src, out, "video", fs_limit=fs_limit)
            _assert_clean_av(out, self.tools)
            dur = _verify_duration(out, self.tools,
                                   extra.get("duration_ms"), kind="video")
            if dur:
                extra["duration_ms"] = dur
            if info.width or info.height:
                extra["width"] = info.width
                extra["height"] = info.height
            return out, "mp4", "video/mp4", extra
        # Транскод: crf 23 -> 28 -> 32(+downscale) пока не влезет в
        # upload limit. Контент не обрезается (только scale).
        attempts = [(23, None), (28, None), (32, 1920), (34, 1280)]
        out = None
        used = None
        for crf, maxw in attempts:
            cand = tmp_dir / f"video.c{crf}.mp4"
            self.tools.transcode_video_mp4(
                src, cand, crf=crf, max_width=maxw, fs_limit=fs_limit)
            if cand.stat().st_size <= self.upload_limit:
                out, used = cand, (crf, maxw)
                break
        if out is None:
            raise AssetPrepareError("attachment_too_large", entry.key)
        extra["crf"] = used[0]
        if used[1]:
            extra["max_width"] = used[1]
        _assert_clean_av(out, self.tools)
        dur = _verify_duration(out, self.tools,
                               extra.get("duration_ms"), kind="video")
        if dur:
            extra["duration_ms"] = dur
        return out, "mp4", "video/mp4", extra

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

        # §12.1/§12.3: HTML и интерактивный контент НЕ playable —
        # канонический reason code unsupported_media_kind. Файл не
        # готовится и не загружается.
        if kind == "html":
            return replace(
                entry,
                status=C.AssetStatus.REJECTED,
                extra={
                    **entry.extra,
                    "reject_reason": "unsupported_media_kind",
                    "reject_detail": f"{entry.key}: html not playable",
                },
            )

        src_size = src.stat().st_size
        est = self._estimate_reservation(src_size)
        mroot = Path(media_root).resolve()
        try:
            orig_rel = _safe_relpath(
                src.resolve().relative_to(mroot).as_posix())
        except (ValueError, OSError):
            orig_rel = _safe_relpath(entry.archive_path
                                     or entry.source_ref) or ""
        # Резерв ДО конвертации: параллельные workers не переполнят
        # volume; ffmpeg -fs ограничен той же оценкой. Резерв покрывает
        # и одновременный temp output, и staging copy в put_prepared.
        with self.store.reservation(est) as res, \
                tempfile.TemporaryDirectory(
                    prefix="qt2-asset-", dir=self.store.work_dir) as td:
            tmp_dir = Path(td)
            try:
                if cancel is not None and cancel():
                    raise AssetPrepareCancelled("cancelled")
                with self._prepare_sem:
                    fs_limit = self._fs_limit(est)
                    if kind == "image":
                        out, out_ext, mime, extra = \
                            self._prepare_image_entry(
                                entry, src, tmp_dir, cancel)
                    elif kind == "audio":
                        out, out_ext, mime, extra = \
                            self._prepare_audio_entry(
                                entry, src, tmp_dir, cancel, fs_limit)
                    elif kind == "video":
                        out, out_ext, mime, extra = \
                            self._prepare_video_entry(
                                entry, src, tmp_dir, cancel, fs_limit)
                    else:
                        raise AssetPrepareError(
                            "unsupported_media_kind",
                            f"{entry.key}:{kind}")
                    self._check_upload_limit(
                        out.stat().st_size, entry.key)
                    if out.stat().st_size > MAX_PREPARED_FILE_BYTES:
                        raise AssetPrepareError(
                            "prepared_too_large", entry.key)
                    stored = self.store.put_prepared(
                        entry.key, out, ext=out_ext, mime=mime,
                        reservation=res)
            except AssetPrepareCancelled:
                raise
            except AssetPrepareError as e:
                logger.info(
                    "quiz_v2 asset rejected key=%s reason=%s",
                    entry.key, e.reason)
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
                logger.warning("quiz_v2 asset error key=%s: %s",
                               entry.key, e)
                return replace(
                    entry,
                    status=C.AssetStatus.REJECTED,
                    extra={
                        **entry.extra,
                        "reject_reason": "prepare_error",
                        "reject_detail": str(e)[:300],
                    },
                )
        # Path contract (Agents 01/02/06): storage_path — распакованный
        # ОРИГИНАЛ внутри media_dir (никогда не удаляется, не в LRU);
        # prepared_path — подготовленный производный в store.prepared
        # (LRU). size/sha256/mime описывают prepared-файл.
        return replace(
            entry,
            status=C.AssetStatus.STORED,
            storage_path=orig_rel or stored["storage_path"],
            prepared_path=stored["storage_path"],
            mime=stored["mime"],
            size=stored["size"],
            sha256=stored["sha256"],
            extra={
                **entry.extra, **extra,
                "original_size": src_size,
                "original_path": orig_rel,
            },
        )

    @contextmanager
    def manifest_leases(self, asset_keys: Iterable[str]):
        """Lease на все asset_keys от начала prepare до commit
        manifest в БД: engine (Agent 07) оборачивает
        ``prepare_*`` + запись manifest в этот контекст — LRU не
        сможет эвиктнуть свежеподготовленные файлы в окне между
        publish файлов и commit manifest."""
        with self.store.leases(asset_keys):
            yield

    def ensure_entry(
        self,
        entry: C.AssetManifestEntry,
        media_root: str | Path,
        *,
        cancel: Callable[[], bool] | None = None,
    ) -> C.AssetManifestEntry:
        """Regeneration (P0.5): вернуть entry как есть, если prepared
        файл реально существует и размер совпадает; иначе — повторный
        prepare (content-addressed: перезаписи чужих ревизий нет)."""
        if entry.status is C.AssetStatus.STORED:
            rel = entry.prepared_path or entry.storage_path
            p = self.store.prepared_path(rel)
            if p is not None and (
                    not entry.size or p.stat().st_size == entry.size):
                return entry
        return self.prepare_entry(entry, media_root, cancel=cancel)

    # -- package-level -----------------------------------------------------
    def prepare_manifest(
        self,
        entries: Sequence[C.AssetManifestEntry],
        media_root: str | Path,
        *,
        cancel: Callable[[], bool] | None = None,
    ) -> list[C.AssetManifestEntry]:
        return [self.prepare_entry(e, media_root, cancel=cancel)
                for e in entries]

    def prepare_package(
        self,
        ir: C.PackageIR,
        entries: Sequence[C.AssetManifestEntry],
        media_root: str | Path,
        *,
        cancel: Callable[[], bool] | None = None,
    ) -> PreparedPackage:
        """Полный prepare: manifest + строгие композиции image+audio->MP4.

        Подготовка выполняется заранее, до начала игры. Композиция —
        только для группы с РОВНО 1 image + 1 audio (неанимированная
        картинка); все остальные элементы группы/фазы сохраняются как
        native attachments (no silent media loss).
        """
        prepared = self.prepare_manifest(entries, media_root, cancel=cancel)
        compositions: dict[str, PreparedAttachment] = {}
        comp_groups: dict[tuple[str, str, str], str] = {}
        issues: list[str] = []
        if self.compose_av and self.tools.av_available:
            compositions, comp_groups = self._prepare_compositions(
                ir, prepared, cancel=cancel, issues=issues)
        elif not self.tools.av_available:
            issues.append("compose_unavailable:ffmpeg/ffprobe missing")
        return PreparedPackage(
            entries=tuple(prepared),
            compositions=compositions,
            composition_groups=comp_groups,
            issues=tuple(issues),
        )

    def _prepare_compositions(
        self,
        ir: C.PackageIR,
        entries: Sequence[C.AssetManifestEntry],
        *,
        cancel,
        issues: list[str] | None = None,
    ) -> tuple[dict[str, PreparedAttachment],
               dict[tuple[str, str, str], str]]:
        by_key = {e.key: e for e in entries}
        out: dict[str, PreparedAttachment] = {}
        groups_map: dict[tuple[str, str, str], str] = {}

        def _rej(ck: str, e: AssetPrepareError) -> None:
            detail = f"{ck}: {e.reason} {str(e)[:160]}".strip()
            logger.info("quiz_v2 compose rejected %s", detail)
            if issues is not None:
                issues.append(detail)
        for q in ir.iter_questions():
            for phase in q.phases:
                # Media-элементы фазы по parallel_group.
                groups: dict[str, list[C.ContentItem]] = {}
                order: list[str] = []
                for item in phase.items:
                    if (item.parallel_group and item.asset_key
                            and item.kind in (
                                C.ItemKind.IMAGE, C.ItemKind.AUDIO,
                                C.ItemKind.VIDEO)):
                        g = item.parallel_group
                        if g not in groups:
                            groups[g] = []
                            order.append(g)
                        groups[g].append(item)
                for g in order:
                    items = groups[g]
                    media_items = [
                        i for i in items
                        if i.kind in (C.ItemKind.IMAGE, C.ItemKind.AUDIO,
                                      C.ItemKind.VIDEO)]
                    if g.startswith("__au"):
                        # Одиночное аудио -> MP4 с нейтральной обложкой
                        # (CV2 mandate: audio-only playable в MediaGallery,
                        # без внешних audio-attachments над карточкой).
                        auds = [i for i in media_items
                                if i.kind == C.ItemKind.AUDIO]
                        ck = composition_key(q.question_key,
                                             phase.kind, g)
                        try:
                            att = (self._compose_audio_cover(
                                ck, auds[0], by_key, cancel=cancel)
                                if len(media_items) == 1 and len(auds) == 1
                                else None)
                        except AssetPrepareCancelled:
                            raise
                        except AssetPrepareError as e:
                            _rej(ck, e)
                            att = None
                        if att is not None:
                            out[ck] = att
                            groups_map[(q.question_key, phase.kind.value,
                                        g)] = ck
                        continue
                    if g.startswith("__seq"):
                        # Последовательные media (single-message):
                        # компонуем в один файл с сохранением порядка
                        # и тайминга; только однородный kind —
                        # смешанные последовательности не конвертируем
                        # (native fallback, preflight исключает).
                        ck = composition_key(q.question_key,
                                             phase.kind, g)
                        try:
                            att = self._compose_sequence(
                                ck, media_items, by_key, cancel=cancel)
                        except AssetPrepareCancelled:
                            raise
                        except AssetPrepareError as e:
                            _rej(ck, e)
                            continue
                        if att is not None:
                            out[ck] = att
                            groups_map[(q.question_key, phase.kind.value,
                                        g)] = ck
                        continue
                    images = [i for i in media_items
                              if i.kind == C.ItemKind.IMAGE]
                    audios = [i for i in media_items
                              if i.kind == C.ItemKind.AUDIO]
                    # Строгая совместимость: РОВНО 1 image + 1 audio,
                    # без video и без лишних media — иначе fallback
                    # на native attachments (ничего не теряется).
                    if not (len(media_items) == 2
                            and len(images) == 1 and len(audios) == 1):
                        continue
                    img_item, aud_item = images[0], audios[0]
                    ck = composition_key(q.question_key, phase.kind, g)
                    try:
                        att = self._compose_group(
                            ck, img_item, aud_item, by_key, cancel=cancel)
                    except AssetPrepareCancelled:
                        raise
                    except AssetPrepareError as e:
                        _rej(ck, e)
                        continue
                    if att is not None:
                        out[ck] = att
                        groups_map[(q.question_key, phase.kind.value, g)] = ck
        return out, groups_map

    def _compose_group(
        self, comp_key: str,
        img_item: C.ContentItem,
        aud_item: C.ContentItem,
        by_key: Mapping[str, C.AssetManifestEntry],
        *,
        cancel,
    ) -> PreparedAttachment | None:
        """image+audio -> MP4 для строго совместимой группы.

        Анимированное изображение НЕ запекается статичным кадром —
        возвращает None (native fallback)."""
        img_entry = by_key.get(img_item.asset_key or "")
        aud_entry = by_key.get(aud_item.asset_key or "")
        if (img_entry is None or aud_entry is None
                or img_entry.status is not C.AssetStatus.STORED
                or aud_entry.status is not C.AssetStatus.STORED):
            return None
        # Анимация -> не.compose (кадры потерялись бы).
        if int(img_entry.extra.get("frames") or 1) > 1:
            return None
        img_path = self.store.prepared_path(
            img_entry.prepared_path or img_entry.storage_path)
        aud_path = self.store.prepared_path(
            aud_entry.prepared_path or aud_entry.storage_path)
        if img_path is None or aud_path is None:
            return None
        aud_info = self.tools.probe(aud_path)
        duration_ms = aud_info.duration_ms if aud_info else None
        self._check_cancel(cancel)
        # Резерв ДО ffmpeg-композиции: оценка = image + audio +
        # headroom (MP4 ≈ аудио-дорожка + 1 кадр); QuotaExceeded ->
        # native fallback, не роняем пакет.
        est = min(
            MAX_PREPARED_FILE_BYTES,
            img_path.stat().st_size + aud_path.stat().st_size
            + 16 * 1024 * 1024)
        with self.store.reservation(est) as res, \
                tempfile.TemporaryDirectory(
                    prefix="qt2-av-", dir=self.store.work_dir) as td:
            out = Path(td) / "av.mp4"
            fs_limit = self._fs_limit(est)
            self.tools.compose_image_audio_mp4(
                img_path, aud_path, out, fs_limit=fs_limit)
            self._check_upload_limit(out.stat().st_size, comp_key)
            stored = self.store.put_prepared(
                comp_key, out, ext="mp4", mime="video/mp4",
                size_hint=out.stat().st_size, reservation=res)
        # Чистота метаданных + реальная длительность результата +
        # обе дорожки (video+audio) обязаны сохраниться — иначе
        # композиция теряет существенную информацию.
        comp_info = _assert_clean_av(stored["path"], self.tools)
        if not (comp_info.has_video and comp_info.has_audio):
            raise AssetPrepareError(
                "compose_streams_missing", comp_key)
        dur = _verify_duration(
            stored["path"], self.tools, duration_ms, kind="video")
        return PreparedAttachment(
            asset_key=comp_key, path=stored["path"],
            filename=_safe_filename(comp_key, "av.mp4"),
            mime="video/mp4", size=stored["size"],
            sha256=stored["sha256"], kind="video",
            duration_ms=dur or duration_ms,
            member_keys=(img_item.asset_key or "", aud_item.asset_key or ""),
            storage_path=stored["storage_path"],
        )

    def _compose_audio_cover(
        self, comp_key: str,
        aud_item: C.ContentItem,
        by_key: Mapping[str, C.AssetManifestEntry],
        *,
        cancel,
    ) -> PreparedAttachment | None:
        """Одиночное аудио -> компактный MP4 с нейтральной обложкой
        Soft Dark (owner CV2 mandate: audio-only = MP4 w/ neutral
        cover, без баннеров/текста/утечки ответа). Длительность =
        длине аудио, звук не трогаем (аудиодорожка копируется в AAC)."""
        aud_entry = by_key.get(aud_item.asset_key or "")
        if (aud_entry is None
                or aud_entry.status is not C.AssetStatus.STORED):
            return None
        aud_path = self.store.prepared_path(
            aud_entry.prepared_path or aud_entry.storage_path)
        if aud_path is None:
            return None
        aud_info = self.tools.probe(aud_path)
        if aud_info is None or not aud_info.has_audio:
            return None
        duration_ms = aud_info.duration_ms
        self._check_cancel(cancel)
        est = min(
            MAX_PREPARED_FILE_BYTES,
            aud_path.stat().st_size + 8 * 1024 * 1024)
        with self.store.reservation(est) as res, \
                tempfile.TemporaryDirectory(
                    prefix="qt2-au-", dir=self.store.work_dir) as td:
            td_path = Path(td)
            cover = td_path / "cover.png"
            _draw_neutral_cover(cover)
            out = td_path / "au.mp4"
            fs_limit = self._fs_limit(est)
            self.tools.compose_image_audio_mp4(
                cover, aud_path, out, fs_limit=fs_limit)
            self._check_upload_limit(out.stat().st_size, comp_key)
            stored = self.store.put_prepared(
                comp_key, out, ext="mp4", mime="video/mp4",
                size_hint=out.stat().st_size, reservation=res)
        comp_info = _assert_clean_av(stored["path"], self.tools)
        if not (comp_info.has_video and comp_info.has_audio):
            raise AssetPrepareError(
                "compose_streams_missing", comp_key)
        dur = _verify_duration(
            stored["path"], self.tools, duration_ms, kind="video")
        return PreparedAttachment(
            asset_key=comp_key, path=stored["path"],
            filename=_safe_filename(comp_key, "au.mp4"),
            mime="video/mp4", size=stored["size"],
            sha256=stored["sha256"], kind="video",
            duration_ms=dur or duration_ms,
            member_keys=(aud_item.asset_key or "",),
            storage_path=stored["storage_path"],
        )

    def _compose_sequence(
        self, comp_key: str,
        items: Sequence[C.ContentItem],
        by_key: Mapping[str, C.AssetManifestEntry],
        *,
        cancel,
    ) -> PreparedAttachment | None:
        """Последовательные media одного kind -> единый файл.

        image -> MP4-слайдшоу (порядок+длительности сохраняются),
        audio -> MP3 concat, video -> MP4 concat. Смешанные kind или
        неготовые member'ы -> None (native attachments, без потери
        контента — preflight помечает вопрос unsupported_playback).
        """
        kinds = {i.kind for i in items}
        # Смешанная последовательность image+audio (ровно 1+1) —
        # семантика «картинка под звук»: компонуем в один MP4,
        # исходные assets сохраняются (owner CV2 mandate).
        if kinds == {C.ItemKind.IMAGE, C.ItemKind.AUDIO} \
                and len(items) == 2:
            img_item = next(i for i in items
                            if i.kind == C.ItemKind.IMAGE)
            aud_item = next(i for i in items
                            if i.kind == C.ItemKind.AUDIO)
            return self._compose_group(
                comp_key, img_item, aud_item, by_key, cancel=cancel)
        if len(kinds) != 1 or len(items) < 2:
            return None
        kind = items[0].kind
        if kind not in (C.ItemKind.IMAGE, C.ItemKind.AUDIO,
                        C.ItemKind.VIDEO):
            return None
        entries: list[C.AssetManifestEntry] = []
        paths: list[Path] = []
        for it in items:
            e = by_key.get(it.asset_key or "")
            if (e is None or e.status is not C.AssetStatus.STORED):
                return None
            p = self.store.prepared_path(
                e.prepared_path or e.storage_path)
            if p is None or not p.is_file():
                return None
            entries.append(e)
            paths.append(p)
        member_keys = tuple(it.asset_key or "" for it in items)
        est = min(
            MAX_PREPARED_FILE_BYTES,
            sum(p.stat().st_size for p in paths) + 32 * 1024 * 1024)
        self._check_cancel(cancel)
        with self.store.reservation(est) as res, \
                tempfile.TemporaryDirectory(
                    prefix="qt2-seq-", dir=self.store.work_dir) as td:
            out = Path(td) / "seq.out"
            fs_limit = self._fs_limit(est)
            if kind is C.ItemKind.IMAGE:
                self.tools.compose_slideshow_mp4(
                    [(p, int(it.duration_ms or 0))
                     for p, it in zip(paths, items)],
                    out.with_suffix(".mp4"), fs_limit=fs_limit)
                final = out.with_suffix(".mp4")
                out_kind, mime, ext = "video", "video/mp4", "mp4"
            elif kind is C.ItemKind.AUDIO:
                infos = [self.tools.probe(p) for p in paths]
                if any(i is None or not i.has_audio for i in infos):
                    return None
                self.tools.compose_audio_concat_mp3(
                    paths, out.with_suffix(".mp3"), fs_limit=fs_limit)
                final = out.with_suffix(".mp3")
                out_kind, mime, ext = "audio", "audio/mpeg", "mp3"
            else:
                infos = [self.tools.probe(p) for p in paths]
                if any(i is None or not i.has_video for i in infos):
                    return None
                audio_flags = [bool(i.has_audio) for i in infos]
                if any(audio_flags) and not all(audio_flags):
                    # Смешанное наличие аудио — композиция потеряла
                    # бы дорожку: не конвертируем.
                    return None
                self.tools.compose_video_concat_mp4(
                    paths, out.with_suffix(".mp4"),
                    with_audio=all(audio_flags), fs_limit=fs_limit)
                final = out.with_suffix(".mp4")
                out_kind, mime, ext = "video", "video/mp4", "mp4"
            self._check_upload_limit(final.stat().st_size, comp_key)
            stored = self.store.put_prepared(
                comp_key, final, ext=ext, mime=mime,
                size_hint=final.stat().st_size, reservation=res)
        _assert_clean_av(stored["path"], self.tools)
        dur = _verify_duration(
            stored["path"], self.tools, None, kind=out_kind)
        return PreparedAttachment(
            asset_key=comp_key, path=stored["path"],
            filename=_safe_filename(comp_key, f"seq.{ext}"),
            mime=mime, size=stored["size"],
            sha256=stored["sha256"], kind=out_kind,
            duration_ms=dur,
            member_keys=member_keys,
            storage_path=stored["storage_path"])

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
    prepared = pipeline.prepare_manifest(entries, media_root,
                                         cancel=cancel)
    resolver = AssetResolver(store, prepared,
                             upload_limit=upload_limit,
                             tools=pipeline.tools,
                             media_root=media_root)
    return prepared, resolver
