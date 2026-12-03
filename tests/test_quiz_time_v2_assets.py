"""Quiz Time V2 assets: real media prep, quota/leases/LRU, atomicity,
metadata stripping, cancellation, Discord upload limits."""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import threading
import wave
from pathlib import Path

import pytest
from PIL import Image

from services.quiz_time.v2 import assets as A
from services.quiz_time.v2 import contracts as C

FFMPEG = os.getenv("QUIZ_V2_FFMPEG_PATH") or shutil.which("ffmpeg")
FFPROBE = os.getenv("QUIZ_V2_FFPROBE_PATH") or shutil.which("ffprobe")
needs_av = pytest.mark.skipif(
    not (FFMPEG and FFPROBE), reason="ffmpeg/ffprobe not available"
)


def _tools(**kw) -> A.MediaTools:
    kw.setdefault("ffmpeg_path", FFMPEG)
    kw.setdefault("ffprobe_path", FFPROBE)
    return A.MediaTools(**kw)


def _store(tmp_path: Path, **kw) -> A.AssetStore:
    return A.AssetStore(tmp_path / "media", **kw)


def _entry(
    key="pkg#1/media/1", kind=C.ItemKind.IMAGE, archive_path="Images/pic.png", **kw
) -> C.AssetManifestEntry:
    return C.AssetManifestEntry(
        key=key, kind=kind, source_ref=archive_path, archive_path=archive_path, **kw
    )


def _pipeline(store: A.AssetStore, **kw) -> A.AssetPipeline:
    kw.setdefault("tools", _tools())
    return A.AssetPipeline(store, **kw)


def _png(path: Path, size=(8, 8), color=(200, 30, 30)) -> Path:
    Image.new("RGB", size, color).save(path, "PNG")
    return path


def _jpg_with_exif(path: Path) -> Path:
    img = Image.new("RGB", (16, 16), (10, 120, 200))
    # EXIF с «подозрительным» текстом — не должен пережить prepare.
    exif = Image.Exif()
    exif[0x010E] = "SECRET_ANSWER_42"  # ImageDescription
    img.save(path, "JPEG", exif=exif.tobytes())
    return path


def _wav(path: Path, seconds: float = 0.5, freq: int = 440) -> Path:
    """PCM WAV через stdlib — источник без ffmpeg."""
    n = int(8000 * seconds)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        frames = bytearray()
        for i in range(n):
            v = int(12000 * ((i * freq) % 8000 - 4000) / 4000)
            frames += struct.pack("<h", v)
        w.writeframes(bytes(frames))
    return path


def _question_with_media() -> C.QuestionIR:
    return C.QuestionIR(
        question_key="pkg#3",
        ordinal=3,
        phases=(
            C.Phase(
                kind=C.PhaseKind.QUESTION,
                items=(
                    C.ContentItem(kind=C.ItemKind.TEXT, value="Q?"),
                    C.ContentItem(
                        kind=C.ItemKind.IMAGE,
                        value="i.png",
                        asset_key="pkg#3/media/1",
                        parallel_group="g1",
                    ),
                    C.ContentItem(
                        kind=C.ItemKind.AUDIO,
                        value="a.mp3",
                        asset_key="pkg#3/media/2",
                        parallel_group="g1",
                    ),
                ),
            ),
        ),
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES, aliases=("hiddenanswer",)),
    )


# ------------------------------------------------------------- images


def test_png_stored_and_metadata_safe(tmp_path):
    media = tmp_path / "media_src"
    d = media / "Images"
    d.mkdir(parents=True)
    _png(d / "ok.png")
    store = _store(tmp_path)
    pipe = _pipeline(store)
    out = pipe.prepare_entry(_entry(archive_path="Images/ok.png"), media)
    assert out.status is C.AssetStatus.STORED
    assert out.mime == "image/png"
    assert out.size > 0 and len(out.sha256) == 64
    att = A.AssetResolver(store, [out]).resolve(out.key)
    assert att.filename.startswith("a") and att.filename.endswith(".png")
    assert att.path.is_file()


def test_jpeg_exif_stripped(tmp_path):
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _jpg_with_exif(media / "Images" / "p.jpg")
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(_entry(archive_path="Images/p.jpg"), media)
    assert out.status is C.AssetStatus.STORED
    att = A.AssetResolver(store, [out]).resolve(out.key)
    img = Image.open(att.path)
    img.load()
    assert img.format == "JPEG"
    assert not img.getexif()
    assert "SECRET_ANSWER_42" not in att.path.read_bytes().decode("latin-1", "ignore")


def test_bmp_converts_to_png(tmp_path):
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    Image.new("RGB", (10, 10), (1, 2, 3)).save(media / "Images" / "old.bmp", "BMP")
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(_entry(archive_path="Images/old.bmp"), media)
    assert out.status is C.AssetStatus.STORED
    assert out.storage_path.endswith(".png")
    att = A.AssetResolver(store, [out]).resolve(out.key)
    assert Image.open(att.path).format == "PNG"


def test_corrupt_image_rejected(tmp_path):
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    (media / "Images" / "bad.png").write_bytes(b"not an image at all")
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(_entry(archive_path="Images/bad.png"), media)
    assert out.status is C.AssetStatus.REJECTED
    assert out.extra["reject_reason"] in {"bad_image", "prepare_error"}


def test_missing_and_unsafe_source(tmp_path):
    media = tmp_path / "media_src"
    media.mkdir()
    store = _store(tmp_path)
    pipe = _pipeline(store)
    missing = pipe.prepare_entry(
        _entry(key="k1", archive_path="Images/nope.png"), media
    )
    assert missing.status is C.AssetStatus.MISSING
    unsafe = pipe.prepare_entry(_entry(key="k2", archive_path="../evil.png"), media)
    assert unsafe.status is C.AssetStatus.MISSING
    abs_path = pipe.prepare_entry(
        _entry(key="k3", archive_path=str(tmp_path / "x.png")), media
    )
    assert abs_path.status is C.AssetStatus.MISSING


def test_upload_filename_has_no_source_leak(tmp_path):
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "RightAnswer_secret.png")
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(key="pkg#9/media/7", archive_path="Images/RightAnswer_secret.png"), media
    )
    att = A.AssetResolver(store, [out]).resolve(out.key)
    assert att.filename == A._safe_filename(out.key, out.storage_path)
    assert "secret" not in att.filename.lower()
    assert "answer" not in att.filename.lower()
    # Только a + 16 hex + .ext
    import re

    assert re.fullmatch(r"a[0-9a-f]{16}\.[a-z0-9]+", att.filename)


def test_html_becomes_static_text(tmp_path):
    media = tmp_path / "media_src"
    (media / "Html").mkdir(parents=True)
    (media / "Html" / "page.html").write_text(
        "<html><head><script>alert(1)</script><style>x{}</style></head>"
        "<body><h1>Question text</h1><p>hint &amp; more</p></body></html>",
        encoding="utf-8",
    )
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(kind=C.ItemKind.HTML, archive_path="Html/page.html"), media
    )
    assert out.status is C.AssetStatus.STORED
    att = A.AssetResolver(store, [out]).resolve(out.key)
    assert att.filename.endswith(".txt")
    body = att.path.read_bytes().decode("utf-8")
    assert "Question text" in body and "alert" not in body
    assert "<" not in body


def test_upload_limit_rejects_oversize(tmp_path):
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "big.png", size=(400, 400))
    store = _store(tmp_path)
    pipe = _pipeline(store, upload_limit=100)
    out = pipe.prepare_entry(_entry(archive_path="Images/big.png"), media)
    assert out.status is C.AssetStatus.REJECTED
    assert out.extra["reject_reason"] == "attachment_too_large"


# ------------------------------------------------------- store/quota/leases


def test_quota_exceeded_before_write(tmp_path):
    store = A.AssetStore(tmp_path / "media", budget_bytes=1000)
    src = tmp_path / "f.bin"
    src.write_bytes(b"x" * 5000)
    with pytest.raises(A.QuotaExceeded), store.reservation(5000):
        pass
    # Частичной записи нет.
    assert store.usage_bytes() < 1000


def test_reservation_lifecycle(tmp_path):
    store = _store(tmp_path, budget_bytes=10_000)
    with store.reservation(100) as r:
        r.commit()
    assert store.usage_report()["reserved"] == 0
    with pytest.raises(A.QuotaExceeded), store.reservation(20_000):
        pass


def test_atomic_write_cleans_tmp_on_failure(tmp_path):
    store = _store(tmp_path)

    def boom(tmp: Path) -> None:
        tmp.write_bytes(b"partial")
        raise OSError("disk full")

    dst = store.prepared_dir / "a_test.bin"
    with pytest.raises(OSError):
        store._atomic_write(dst, boom)
    assert not dst.exists()
    leftovers = [p for p in store.tmp_dir.iterdir()]
    assert leftovers == []
    # tmp-файлы атомарной записи живут рядом с dst, не в tmp_dir —
    # проверяем, что рядом с dst мусора нет.
    assert list(store.prepared_dir.glob("*.tmp-*")) == []


def test_lru_eviction_and_lease_protection(tmp_path):
    store = _store(tmp_path)  # большой cache — авто-эвикции при put нет
    for i in range(4):
        s = tmp_path / f"s{i}.bin"
        s.write_bytes(b"y" * 100)
        store.put_prepared(f"key{i}", s, ext="bin", mime="x/bin")
    # Leased asset не эвиктится.
    store.acquire("key0")
    removed = store.evict_lru(max_bytes=250)
    assert removed, "expected evictions"
    # key0 выжил благодаря lease.
    k0_path = None
    for rel, k in store._key_by_path.items():
        if k == "key0":
            k0_path = store.prepared_dir / rel
    assert k0_path is not None and k0_path.exists()
    store.release("key0")
    removed2 = store.evict_lru(max_bytes=0)
    assert removed2


def test_disk_space_guard(tmp_path):
    store = A.AssetStore(tmp_path / "media", disk_free=lambda p: 0)
    src = tmp_path / "f.bin"
    src.write_bytes(b"x" * 100)
    with pytest.raises(A.AssetPrepareError) as ei:
        store.put_prepared("k", src, ext="bin", mime="x/bin")
    assert ei.value.reason == "disk_space"
    # Ничего не записано.
    assert list(store.prepared_dir.iterdir()) == []


def test_originals_never_evicted(tmp_path):
    store = _store(tmp_path)
    orig = tmp_path / "orig.png"
    _png(orig)
    store.put_original("Images/orig.png", orig)
    # prepared-файл при этом эвиктится, оригинал — нет.
    s = tmp_path / "p.bin"
    s.write_bytes(b"z" * 50)
    store.put_prepared("pk", s, ext="bin", mime="x/bin")
    store.evict_lru(max_bytes=0)
    assert list(store.prepared_dir.glob("a*.bin")) == []
    assert (store.originals_dir / "Images" / "orig.png").is_file()


def test_concurrent_leases(tmp_path):
    store = _store(tmp_path)
    errors = []

    def worker():
        try:
            for _ in range(200):
                store.acquire("shared")
                store.release("shared")
        except Exception as e:  # noqa: BLE001 - сбор ошибок потоков
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert store.leased_keys() == frozenset()


def test_prepare_cancellation(tmp_path):
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "ok.png")
    store = _store(tmp_path)
    pipe = _pipeline(store)
    with pytest.raises(A.AssetPrepareCancelled):
        pipe.prepare_entry(
            _entry(archive_path="Images/ok.png"), media, cancel=lambda: True
        )
    # Временные каталоги убраны.
    assert list(store.tmp_dir.iterdir()) == []


def test_subprocess_timeout(tmp_path):
    tools = A.MediaTools(
        ffmpeg_path=sys.executable, ffprobe_path=sys.executable, ffmpeg_timeout_s=1
    )
    with pytest.raises(A.AssetPrepareError) as ei:
        tools._popen_run(
            [sys.executable, "-c", "import time;time.sleep(30)"], timeout_s=0.5
        )
    assert ei.value.reason == "subprocess_timeout"


# ------------------------------------------------------------- resolver


def test_resolver_attachments_for_phase(tmp_path):
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "i.png")
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(key="pkg#3/media/1", archive_path="Images/i.png"), media
    )
    q = _question_with_media()
    resolver = A.AssetResolver(store, [out])
    # media/2 (audio) не подготовлен -> AssetNotReady при resolve.
    with pytest.raises(C.AssetNotReady):
        resolver.attachments_for_phase(q, C.PhaseKind.QUESTION)
    # Убираем audio item — остаётся только image.
    q2 = C.QuestionIR(
        question_key="pkg#3",
        ordinal=3,
        phases=(
            C.Phase(
                kind=C.PhaseKind.QUESTION,
                items=(
                    C.ContentItem(
                        kind=C.ItemKind.IMAGE,
                        value="i.png",
                        asset_key="pkg#3/media/1",
                        parallel_group="g1",
                    ),
                ),
            ),
        ),
    )
    atts = resolver.attachments_for_phase(q2, C.PhaseKind.QUESTION)
    assert len(atts) == 1 and atts[0].kind == "image"


def test_attachments_for_plan_and_step(tmp_path):
    """Step-aware seam (amended contract): parallel_group = один шаг."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "i.png")
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(key="pkg#3/media/1", archive_path="Images/i.png"), media
    )
    # Шаг 0 — text; шаг 1 — image (parallel_group).
    q = C.QuestionIR(
        question_key="pkg#3",
        ordinal=3,
        phases=(
            C.Phase(
                kind=C.PhaseKind.QUESTION,
                items=(
                    C.ContentItem(kind=C.ItemKind.TEXT, value="Step0 text"),
                    C.ContentItem(
                        kind=C.ItemKind.IMAGE,
                        value="i.png",
                        asset_key="pkg#3/media/1",
                        parallel_group="g1",
                    ),
                ),
            ),
        ),
    )
    resolver = A.AssetResolver(store, [out])
    # step 0: только text -> без attachments.
    assert resolver.attachments_for_step(q, C.PhaseKind.QUESTION, 0) == []
    # step 1: image.
    atts = resolver.attachments_for_step(q, C.PhaseKind.QUESTION, 1)
    assert len(atts) == 1 and atts[0].kind == "image"
    # plan API: RenderPlan напрямую (поля step_* есть дефолты в обеих
    # версиях contracts — тест не зависит от версии схемы).
    img_item = q.phase(C.PhaseKind.QUESTION).items[1]
    plan = C.RenderPlan(
        question_key="pkg#3",
        phase=C.PhaseKind.QUESTION,
        phase_index=0,
        items=(img_item,),
    )
    atts2 = resolver.attachments_for_plan(plan)
    assert [a.asset_key for a in atts2] == [a.asset_key for a in atts]
    # step out of range -> typed failure.
    with pytest.raises(C.UnsupportedScenario):
        resolver.attachments_for_step(q, C.PhaseKind.QUESTION, 9)


# ------------------------------------------------- ffmpeg (real media)


@needs_av
def test_wav_to_mp3_real_conversion(tmp_path):
    media = tmp_path / "media_src"
    (media / "Audio").mkdir(parents=True)
    _wav(media / "Audio" / "tone.wav", seconds=0.4)
    store = _store(tmp_path)
    pipe = _pipeline(store, tools=_tools())
    out = pipe.prepare_entry(
        _entry(kind=C.ItemKind.AUDIO, archive_path="Audio/tone.wav"), media
    )
    assert out.status is C.AssetStatus.STORED, out.extra
    assert out.storage_path.endswith(".mp3")
    assert out.mime == "audio/mpeg"
    att = A.AssetResolver(store, [out]).resolve(out.key)
    info = _tools().probe(att.path)
    assert info is not None and info.has_audio
    assert info.duration_ms and 300 <= info.duration_ms <= 700
    # Метададанные WAV (LIST/INFO) не должны пережить транскод.
    assert b"LIST" not in att.path.read_bytes()[:200]


@needs_av
def test_mp3_remux_strips_metadata(tmp_path):
    media = tmp_path / "media_src"
    (media / "Audio").mkdir(parents=True)
    src = media / "Audio" / "tagged.mp3"
    # Генерируем mp3 с metadata title=SECRET через ffmpeg.
    wav = tmp_path / "tone.wav"
    _wav(wav, seconds=0.3)
    subprocess.run(
        [
            FFMPEG,
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-i",
            str(wav),
            "-map_metadata",
            "0",
            "-metadata",
            "title=SECRETANSWER",
            "-c:a",
            "libmp3lame",
            "-q:a",
            "4",
            str(src),
        ],
        check=True,
        capture_output=True,
    )
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(kind=C.ItemKind.AUDIO, archive_path="Audio/tagged.mp3"), media
    )
    assert out.status is C.AssetStatus.STORED, out.extra
    att = A.AssetResolver(store, [out]).resolve(out.key)
    blob = att.path.read_bytes()
    assert b"SECRETANSWER" not in blob
    info = _tools().probe(att.path)
    assert info is not None and info.has_audio


@needs_av
def test_mkv_to_mp4_real(tmp_path):
    media = tmp_path / "media_src"
    (media / "Video").mkdir(parents=True)
    src = media / "Video" / "clip.mkv"
    subprocess.run(
        [
            FFMPEG,
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=1:size=64x64:rate=10",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-shortest",
            str(src),
        ],
        check=True,
        capture_output=True,
    )
    store = _store(tmp_path)
    pipe = _pipeline(store)
    out = pipe.prepare_entry(
        _entry(kind=C.ItemKind.VIDEO, archive_path="Video/clip.mkv"), media
    )
    assert out.status is C.AssetStatus.STORED, out.extra
    assert out.storage_path.endswith(".mp4")
    att = A.AssetResolver(store, [out]).resolve(out.key)
    info = _tools().probe(att.path)
    assert info is not None and info.has_video and info.has_audio
    assert info.duration_ms and 800 <= info.duration_ms <= 2000
    assert "duration_ms" in out.extra


@needs_av
def test_mp4_h264_passthrough_remux(tmp_path):
    media = tmp_path / "media_src"
    (media / "Video").mkdir(parents=True)
    src = media / "Video" / "ok.mp4"
    subprocess.run(
        [
            FFMPEG,
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=1:size=64x64:rate=10",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(src),
        ],
        check=True,
        capture_output=True,
    )
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(kind=C.ItemKind.VIDEO, archive_path="Video/ok.mp4"), media
    )
    assert out.status is C.AssetStatus.STORED, out.extra
    att = A.AssetResolver(store, [out]).resolve(out.key)
    info = _tools().probe(att.path)
    assert info.video_codec == "h264"


@needs_av
def test_image_audio_composition_mp4(tmp_path):
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    (media / "Audio").mkdir(parents=True)
    _png(media / "Images" / "i.png", size=(64, 64))
    _wav(media / "Audio" / "a.wav", seconds=0.6)
    store = _store(tmp_path)
    pipe = _pipeline(store, tools=_tools())
    ir = C.PackageIR(
        package_key="pkg",
        name="p",
        siq_version=5,
        rounds=(
            C.RoundIR(
                round_key="r",
                name="r",
                themes=(
                    C.ThemeIR(
                        theme_key="t", name="t", questions=(_question_with_media(),)
                    ),
                ),
            ),
        ),
    )
    # manifest entries для обоих assets
    entries = [
        _entry(key="pkg#3/media/1", archive_path="Images/i.png"),
        _entry(key="pkg#3/media/2", kind=C.ItemKind.AUDIO, archive_path="Audio/a.wav"),
    ]
    # Приводим question_key к pkg#3 (совпадает с entries)
    result = pipe.prepare_package(ir, entries, media, cancel=None)
    by_key = {e.key: e for e in result.entries}
    assert by_key["pkg#3/media/1"].status is C.AssetStatus.STORED
    assert by_key["pkg#3/media/2"].status is C.AssetStatus.STORED
    comp_key = A.composition_key("pkg#3", C.PhaseKind.QUESTION, "g1")
    assert comp_key in result.compositions
    att = result.compositions[comp_key]
    assert att.kind == "video" and att.filename.endswith(".mp4")
    assert att.duration_ms and 400 <= att.duration_ms <= 1200
    # Resolver: attachments_for_phase отдаёт ОДИН mp4 вместо image+audio.
    resolver = A.AssetResolver(store, result.entries, compositions=result.compositions)
    atts = resolver.attachments_for_phase(_question_with_media(), C.PhaseKind.QUESTION)
    assert len(atts) == 1 and atts[0].asset_key == comp_key


@needs_av
def test_no_cross_phase_composition(tmp_path):
    """image в QUESTION + audio в ANSWER — разные фазы, композиции нет."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    (media / "Audio").mkdir(parents=True)
    _png(media / "Images" / "i.png")
    _wav(media / "Audio" / "a.wav", seconds=0.3)
    store = _store(tmp_path)
    pipe = _pipeline(store, tools=_tools())
    q = C.QuestionIR(
        question_key="pkg#5",
        ordinal=5,
        phases=(
            C.Phase(
                kind=C.PhaseKind.QUESTION,
                items=(
                    C.ContentItem(
                        kind=C.ItemKind.IMAGE,
                        value="i",
                        asset_key="k/img",
                        parallel_group="g",
                    ),
                ),
            ),
            C.Phase(
                kind=C.PhaseKind.ANSWER,
                items=(
                    C.ContentItem(
                        kind=C.ItemKind.AUDIO,
                        value="a",
                        asset_key="k/aud",
                        parallel_group="g",
                    ),
                ),
            ),
        ),
    )
    ir = C.PackageIR(
        package_key="pkg",
        name="p",
        siq_version=5,
        rounds=(
            C.RoundIR(
                round_key="r",
                name="r",
                themes=(C.ThemeIR(theme_key="t", name="t", questions=(q,)),),
            ),
        ),
    )
    entries = [
        C.AssetManifestEntry(
            key="k/img", kind=C.ItemKind.IMAGE, archive_path="Images/i.png"
        ),
        C.AssetManifestEntry(
            key="k/aud", kind=C.ItemKind.AUDIO, archive_path="Audio/a.wav"
        ),
    ]
    result = pipe.prepare_package(ir, entries, media)
    assert result.compositions == {}


@needs_av
def test_corrupt_av_rejected(tmp_path):
    media = tmp_path / "media_src"
    (media / "Audio").mkdir(parents=True)
    (media / "Audio" / "broken.mp3").write_bytes(b"ID3" + b"\x00" * 100)
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(kind=C.ItemKind.AUDIO, archive_path="Audio/broken.mp3"), media
    )
    # mp3 нативный -> remux; битый файл -> ffmpeg_failed -> rejected.
    assert out.status is C.AssetStatus.REJECTED


def test_missing_ffmpeg_native_audio_passthrough(tmp_path):
    media = tmp_path / "media_src"
    (media / "Audio").mkdir(parents=True)
    # mp3-совместимый по расширению, контент неважен (нет ffmpeg -> copy).
    (media / "Audio" / "x.mp3").write_bytes(b"ID3 fake mp3 bytes")
    store = _store(tmp_path)
    tools = A.MediaTools(
        ffmpeg_path="definitely-not-ffmpeg", ffprobe_path="definitely-not-ffprobe"
    )
    out = _pipeline(store, tools=tools).prepare_entry(
        _entry(kind=C.ItemKind.AUDIO, archive_path="Audio/x.mp3"), media
    )
    assert out.status is C.AssetStatus.STORED
    assert out.extra.get("metadata") == "unstripped_ffmpeg_missing"
    # Несовместимый формат без ffmpeg — rejected.
    _wav(media / "Audio" / "y.wav", seconds=0.1)
    out2 = _pipeline(store, tools=tools).prepare_entry(
        _entry(key="k2", kind=C.ItemKind.AUDIO, archive_path="Audio/y.wav"), media
    )
    assert out2.status is C.AssetStatus.REJECTED
    assert out2.extra["reject_reason"] == "ffmpeg_unavailable"
