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
from PIL import Image, ImageSequence, PngImagePlugin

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
    assert out.prepared_path.endswith(".png")
    assert out.storage_path == "Images/old.bmp"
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


def test_storage_path_resolves_disk_imported_media(tmp_path):
    """Disk-backed importer пишет originals в media_root/<digest>/<rel>:
    manifest.storage_path обязан проверяться до archive_path."""
    media = tmp_path / "media_src"
    digest = "d" * 16
    (media / digest / "Images").mkdir(parents=True)
    _png(media / digest / "Images" / "a.png")
    store = _store(tmp_path)
    entry = _entry(
        archive_path="Images/a.png",
        storage_path=f"{digest}/Images/a.png")
    out = _pipeline(store).prepare_entry(entry, media)
    assert out.status is C.AssetStatus.STORED
    assert out.storage_path == f"{digest}/Images/a.png"


def test_upload_filename_has_no_source_leak(tmp_path):
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "RightAnswer_secret.png")
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(key="pkg#9/media/7", archive_path="Images/RightAnswer_secret.png"), media
    )
    att = A.AssetResolver(store, [out]).resolve(out.key)
    assert att.filename == A._safe_filename(out.key, out.prepared_path)
    assert "secret" not in att.filename.lower()
    assert "answer" not in att.filename.lower()
    # Только a + 16 hex + .ext
    import re

    assert re.fullmatch(r"a[0-9a-f]{16}\.[a-z0-9]+", att.filename)


def test_html_rejected_unsupported_media_kind(tmp_path):
    """§12.1/§12.3: HTML не допускается к gameplay — canonical
    unsupported_media_kind, файл не готовится и не загружается."""
    media = tmp_path / "media_src"
    (media / "Html").mkdir(parents=True)
    (media / "Html" / "page.html").write_text(
        "<html><body><h1>Question text</h1></body></html>",
        encoding="utf-8",
    )
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(kind=C.ItemKind.HTML, archive_path="Html/page.html"), media
    )
    assert out.status is C.AssetStatus.REJECTED
    assert out.extra["reject_reason"] == "unsupported_media_kind"
    assert not out.prepared_path
    # .htm по расширению — тоже rejected, даже если kind=image.
    (media / "Html" / "page2.htm").write_text("<p>x</p>", encoding="utf-8")
    out2 = _pipeline(_store(tmp_path / "s2")).prepare_entry(
        _entry(archive_path="Html/page2.htm"), media
    )
    assert out2.status is C.AssetStatus.REJECTED
    assert out2.extra["reject_reason"] == "unsupported_media_kind"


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
    leftovers = [p for p in store.tmp_dir.rglob("*")
                 if p.name.startswith(("qt2-", "stage-", "."))]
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
    # Временные каталоги убраны (work_dir воркера может остаться пустым).
    assert [p for p in store.tmp_dir.rglob("qt2-*")] == []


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
    assert out.prepared_path.endswith(".mp3")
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
    assert out.prepared_path.endswith(".mp4")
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


def test_missing_ffmpeg_fails_closed(tmp_path):
    """P0.3 fail-closed: без ffmpeg/ffprobe ЛЮБОЙ A/V asset rejected —
    native passthrough без гарантированной очистки метаданных
    запрещён."""
    media = tmp_path / "media_src"
    (media / "Audio").mkdir(parents=True)
    (media / "Audio" / "x.mp3").write_bytes(b"ID3 fake mp3 bytes")
    _wav(media / "Audio" / "y.wav", seconds=0.1)
    store = _store(tmp_path)
    tools = A.MediaTools(
        ffmpeg_path="definitely-not-ffmpeg", ffprobe_path="definitely-not-ffprobe"
    )
    assert not tools.av_available
    pipe = _pipeline(store, tools=tools)
    for name in ("x.mp3", "y.wav"):
        out = pipe.prepare_entry(
            _entry(
                key=f"k/{name}", kind=C.ItemKind.AUDIO,
                archive_path=f"Audio/{name}",
            ),
            media,
        )
        assert out.status is C.AssetStatus.REJECTED, name
        assert out.extra["reject_reason"] == "av_tools_unavailable"
    # Изображения при этом готовятся — Pillow не зависит от ffmpeg.
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "ok.png")
    img = pipe.prepare_entry(
        _entry(key="k/img", archive_path="Images/ok.png"), media
    )
    assert img.status is C.AssetStatus.STORED


def test_partial_av_tools_fail_closed(tmp_path):
    """ffmpeg без ffprobe (или наоборот) — тоже fail-closed: чистоту
    метаданных и длительность проверить нечем."""
    media = tmp_path / "media_src"
    (media / "Audio").mkdir(parents=True)
    _wav(media / "Audio" / "y.wav", seconds=0.1)
    tools = A.MediaTools(
        ffmpeg_path=FFMPEG, ffprobe_path="definitely-not-ffprobe"
    ) if FFMPEG else A.MediaTools(
        ffmpeg_path="x", ffprobe_path="y"
    )
    out = _pipeline(_store(tmp_path), tools=tools).prepare_entry(
        _entry(kind=C.ItemKind.AUDIO, archive_path="Audio/y.wav"), media
    )
    assert out.status is C.AssetStatus.REJECTED
    assert out.extra["reject_reason"] == "av_tools_unavailable"


# ------------------------------------------------- P0.1 no silent loss


def _multi_media_question() -> C.QuestionIR:
    """3 image + 2 audio в ОДНОЙ parallel_group + text — строгая
    композиция невозможна, все элементы обязаны сохраниться."""
    items = [C.ContentItem(kind=C.ItemKind.TEXT, value="Q?")]
    for i in range(3):
        items.append(C.ContentItem(
            kind=C.ItemKind.IMAGE, value=f"i{i}.png",
            asset_key=f"m/img{i}", parallel_group="g1"))
    for i in range(2):
        items.append(C.ContentItem(
            kind=C.ItemKind.AUDIO, value=f"a{i}.mp3",
            asset_key=f"m/aud{i}", parallel_group="g1"))
    return C.QuestionIR(
        question_key="mq", ordinal=1,
        phases=(C.Phase(kind=C.PhaseKind.QUESTION, items=tuple(items)),),
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES, aliases=("x",)),
    )


def test_group_3img_2audio_no_silent_loss(tmp_path):
    """P0.1 regression: 3 images + 2 audio в одной группе —
    композиция не создаётся (группа не строго совместима), resolver
    отдаёт ВСЕ 5 media как native attachments, ничего не потеряно."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    (media / "Audio").mkdir(parents=True)
    for i in range(3):
        _png(media / "Images" / f"i{i}.png", size=(8, 8),
             color=(i * 60, 0, 0))
    for i in range(2):
        _wav(media / "Audio" / f"a{i}.wav", seconds=0.2)
    store = _store(tmp_path)
    pipe = _pipeline(store, tools=_tools())
    q = _multi_media_question()
    ir = C.PackageIR(
        package_key="pkg", name="p", siq_version=5,
        rounds=(C.RoundIR(round_key="r", name="r", themes=(
            C.ThemeIR(theme_key="t", name="t", questions=(q,)),),),),
    )
    entries = [
        *[_entry(key=f"m/img{i}", archive_path=f"Images/i{i}.png")
          for i in range(3)],
        *[_entry(key=f"m/aud{i}", kind=C.ItemKind.AUDIO,
                 archive_path=f"Audio/a{i}.wav") for i in range(2)],
    ]
    result = pipe.prepare_package(ir, entries, media)
    # Строгая совместимость не выполнена -> композиции нет.
    assert result.compositions == {}
    assert result.composition_groups == {}
    assert all(e.status is C.AssetStatus.STORED for e in result.entries)
    resolver = A.AssetResolver(
        store, result.entries, compositions=result.compositions,
        composition_groups=result.composition_groups)
    atts = resolver.attachments_for_phase(q, C.PhaseKind.QUESTION)
    keys = [a.asset_key for a in atts]
    assert sorted(keys) == sorted(
        [f"m/img{i}" for i in range(3)] + [f"m/aud{i}" for i in range(2)])
    assert len(atts) == 5
    # Порядок элементов сохранён: images первыми, затем audio.
    assert [a.kind for a in atts] == ["image"] * 3 + ["audio"] * 2


@needs_av
def test_animated_image_not_flattened(tmp_path):
    """P0.1: анимированная картинка + audio НЕ композиция (кадры
    потерялись бы) — оба отдаются native; анимация сохранена."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    (media / "Audio").mkdir(parents=True)
    # Animated GIF: 3 кадра.
    frames = [Image.new("RGB", (16, 16), c)
              for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255)]]
    frames[0].save(media / "Images" / "anim.gif", save_all=True,
                   append_images=frames[1:], duration=80, loop=0)
    _wav(media / "Audio" / "a.wav", seconds=0.3)
    store = _store(tmp_path)
    pipe = _pipeline(store, tools=_tools())
    q = C.QuestionIR(
        question_key="aq", ordinal=1,
        phases=(C.Phase(kind=C.PhaseKind.QUESTION, items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="Q?"),
            C.ContentItem(kind=C.ItemKind.IMAGE, value="anim.gif",
                          asset_key="aq/img", parallel_group="g"),
            C.ContentItem(kind=C.ItemKind.AUDIO, value="a.wav",
                          asset_key="aq/aud", parallel_group="g"),
        )),),
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES, aliases=("x",)),
    )
    ir = C.PackageIR(
        package_key="pkg", name="p", siq_version=5,
        rounds=(C.RoundIR(round_key="r", name="r", themes=(
            C.ThemeIR(theme_key="t", name="t", questions=(q,)),),),),
    )
    entries = [
        _entry(key="aq/img", archive_path="Images/anim.gif"),
        _entry(key="aq/aud", kind=C.ItemKind.AUDIO, archive_path="Audio/a.wav"),
    ]
    result = pipe.prepare_package(ir, entries, media)
    # Анимация -> композиция запрещена.
    assert result.compositions == {}
    by_key = {e.key: e for e in result.entries}
    assert by_key["aq/img"].extra.get("frames") == 3
    resolver = A.AssetResolver(
        store, result.entries, compositions=result.compositions,
        composition_groups=result.composition_groups)
    atts = resolver.attachments_for_phase(q, C.PhaseKind.QUESTION)
    assert [a.asset_key for a in atts] == ["aq/img", "aq/aud"]
    # GIF остался анимированным — 3 кадра.
    with Image.open(atts[0].path) as im:
        assert getattr(im, "n_frames", 1) == 3


@needs_av
def test_extra_media_in_group_still_native(tmp_path):
    """P0.1: 1 image + 1 audio + 1 video в группе — композиция не
    создаётся, все три native."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    (media / "Audio").mkdir(parents=True)
    (media / "Video").mkdir(parents=True)
    _png(media / "Images" / "i.png", size=(16, 16))
    _wav(media / "Audio" / "a.wav", seconds=0.2)
    subprocess.run(
        [FFMPEG, "-nostdin", "-v", "error", "-y",
         "-f", "lavfi", "-i", "testsrc=duration=0.5:size=32x32:rate=5",
         "-pix_fmt", "yuv420p", str(media / "Video" / "v.mp4")],
        check=True, capture_output=True)
    store = _store(tmp_path)
    pipe = _pipeline(store, tools=_tools())
    q = C.QuestionIR(
        question_key="vq", ordinal=1,
        phases=(C.Phase(kind=C.PhaseKind.QUESTION, items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="i",
                          asset_key="vq/i", parallel_group="g"),
            C.ContentItem(kind=C.ItemKind.AUDIO, value="a",
                          asset_key="vq/a", parallel_group="g"),
            C.ContentItem(kind=C.ItemKind.VIDEO, value="v",
                          asset_key="vq/v", parallel_group="g"),
        )),),
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES, aliases=("x",)),
    )
    ir = C.PackageIR(
        package_key="pkg", name="p", siq_version=5,
        rounds=(C.RoundIR(round_key="r", name="r", themes=(
            C.ThemeIR(theme_key="t", name="t", questions=(q,)),),),),
    )
    entries = [
        _entry(key="vq/i", archive_path="Images/i.png"),
        _entry(key="vq/a", kind=C.ItemKind.AUDIO, archive_path="Audio/a.wav"),
        _entry(key="vq/v", kind=C.ItemKind.VIDEO, archive_path="Video/v.mp4"),
    ]
    result = pipe.prepare_package(ir, entries, media)
    assert result.compositions == {}
    assert all(e.status is C.AssetStatus.STORED for e in result.entries)
    resolver = A.AssetResolver(
        store, result.entries, compositions=result.compositions,
        composition_groups=result.composition_groups)
    atts = resolver.attachments_for_phase(q, C.PhaseKind.QUESTION)
    assert [a.asset_key for a in atts] == ["vq/i", "vq/a", "vq/v"]


# ------------------------------------------------- P0.4 volume safety


def test_concurrent_prepare_shared_quota(tmp_path):
    """P0.4: общая квота для concurrent workers — два pipeline на
    ОДНОМ root не могут суммарно превысить budget."""
    root = tmp_path / "media_store"
    store1 = A.AssetStore(root, budget_bytes=300 * 1024)
    store2 = A.AssetStore(root, budget_bytes=300 * 1024)
    # Суммарно prepared+reserved не превышает budget.
    src = tmp_path / "big.bin"
    src.write_bytes(b"x" * (150 * 1024))
    store1.put_prepared("a", src, ext="bin", mime="x/bin")
    # 150K used; store2 пытается зарезервировать 200K -> 350K > 300K.
    with pytest.raises(A.QuotaExceeded), store2.reservation(200 * 1024):
        pass
    # А 100K — влезает (150+100=250 <= 300).
    with store2.reservation(100 * 1024):
        pass


def test_reservation_covers_prepare(tmp_path):
    """P0.4: pipeline резервирует ДО конвертации — во время prepare
    reservation видна в ledger."""
    media = tmp_path / "media_src"
    (media / "Audio").mkdir(parents=True)
    _wav(media / "Audio" / "t.wav", seconds=0.2)
    root = tmp_path / "store_root"
    store = A.AssetStore(root, budget_bytes=50 * 1024 * 1024)
    pipe = _pipeline(store, tools=_tools())
    out = pipe.prepare_entry(
        _entry(kind=C.ItemKind.AUDIO, archive_path="Audio/t.wav"), media)
    assert out.status is C.AssetStatus.STORED
    rep = store.usage_report()
    assert rep["reserved"] == 0 and rep["used"] > 0
    assert rep["used"] <= rep["budget"] + store.external_usage


def test_prepare_tmp_cleaned_on_error(tmp_path):
    """P0.4: при ошибке конвертации временные файлы не остаются."""
    media = tmp_path / "media_src"
    (media / "Audio").mkdir(parents=True)
    (media / "Audio" / "bad.wav").write_bytes(b"RIFF" + b"\x00" * 200)
    store = _store(tmp_path)
    out = _pipeline(store, tools=_tools()).prepare_entry(
        _entry(kind=C.ItemKind.AUDIO, archive_path="Audio/bad.wav"), media)
    assert out.status is C.AssetStatus.REJECTED
    # prepared/ без мусора, tmp/ без остатков конвертации.
    assert [p.name for p in store.prepared_dir.iterdir() if not p.name.startswith(".")] == []
    assert [p for p in store.tmp_dir.rglob("qt2-*")] == []


# ------------------------------------------------- P0.5 LRU/immutable


def test_resolve_deleted_file_not_stored(tmp_path):
    """P0.5: STORED entry, но файл удалён -> AssetNotReady, не
    отдаём мёртвый attachment."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "i.png")
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(archive_path="Images/i.png"), media)
    assert out.status is C.AssetStatus.STORED
    resolver = A.AssetResolver(store, [out])
    att = resolver.resolve(out.key)
    assert att.path.is_file()
    att.path.unlink()  # «внешнее» удаление (eviction/restore loss)
    with pytest.raises(C.AssetNotReady):
        resolver.resolve(out.key)


def test_ensure_entry_regenerates_missing(tmp_path):
    """P0.5: ensure_entry — regeneration missing stored asset."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "i.png")
    store = _store(tmp_path)
    pipe = _pipeline(store)
    out = pipe.prepare_entry(_entry(archive_path="Images/i.png"), media)
    path = store.prepared_path(out.prepared_path)
    assert path is not None
    path.unlink()
    # ensure_entry видит missing файл -> готовит заново.
    out2 = pipe.ensure_entry(out, media)
    assert out2.status is C.AssetStatus.STORED
    assert store.prepared_path(out2.prepared_path) is not None


def test_content_addressed_no_overwrite(tmp_path):
    """P0.5: новый импорт с ДРУГИМ контентом под тем же key не
    перезаписывает файл старой ревизии."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "v1.png", color=(255, 0, 0))
    store = _store(tmp_path)
    pipe = _pipeline(store)
    e = _entry(key="rev/img", archive_path="Images/v1.png")
    out1 = pipe.prepare_entry(e, media)
    p1 = store.prepared_path(out1.prepared_path)
    assert p1 is not None
    content1 = p1.read_bytes()
    # «Новая ревизия»: тот же key, другой файл/контент.
    _png(media / "Images" / "v2.png", color=(0, 255, 0))
    e2 = _entry(key="rev/img", archive_path="Images/v2.png")
    out2 = pipe.prepare_entry(e2, media)
    p2 = store.prepared_path(out2.prepared_path)
    assert p2 is not None and p2 != p1
    # Старый файл цел.
    assert p1.read_bytes() == content1


def test_store_leases_context_manager(tmp_path):
    """P0.5: leases(keys) держит набор ключей до выхода."""
    store = _store(tmp_path)
    src = tmp_path / "f.bin"
    src.write_bytes(b"z" * 10)
    for k in ("a", "b", "c"):
        store.put_prepared(k, src, ext="bin", mime="x/bin")
    with store.leases(["a", "b"]):
        assert {"a", "b"} <= store.leased_keys()
        store.evict_lru(max_bytes=0)
        # a и b выжили; c удалён.
        survivors = set(store._key_by_path.values())
        assert "a" in survivors and "b" in survivors and "c" not in survivors
    assert store.leased_keys() == frozenset()


def test_external_usage_counts_against_budget(tmp_path):
    """P0.4: legacy media вне root (external_usage) вычитается из
    500MB budget."""
    store = A.AssetStore(
        tmp_path / "media", budget_bytes=1000, external_usage_bytes=600)
    src = tmp_path / "f.bin"
    src.write_bytes(b"x" * 500)
    # effective budget = 400; used 0 + reserve 500 > 400 -> reject.
    with pytest.raises(A.QuotaExceeded), store.reservation(500):
        pass
    with store.reservation(400):
        pass


# ------------------------------------------------- P1 compatibility


def test_exif_orientation_applied(tmp_path):
    """P1: EXIF orientation=6 (rotate 90) применяется — портретное
    фото не выходит повёрнутым."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    img = Image.new("RGB", (40, 20), (9, 9, 9))  # wide
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90 CW needed
    img.save(media / "Images" / "rot.jpg", "JPEG", exif=exif.tobytes())
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(archive_path="Images/rot.jpg"), media)
    assert out.status is C.AssetStatus.STORED
    att = A.AssetResolver(store, [out]).resolve(out.key)
    with Image.open(att.path) as im:
        # После transpose 40x20 + rot90 -> 20x40 (высокое).
        assert im.height > im.width
    assert not Image.open(att.path).getexif()


def test_animated_webp_preserved(tmp_path):
    """P1: animated WebP — все кадры сохраняются."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    frames = [Image.new("RGB", (10, 10), c)
              for c in [(255, 0, 0), (0, 255, 0)]]
    frames[0].save(media / "Images" / "a.webp", save_all=True,
                   append_images=frames[1:], duration=100, loop=0)
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(archive_path="Images/a.webp"), media)
    assert out.status is C.AssetStatus.STORED, out.extra
    att = A.AssetResolver(store, [out]).resolve(out.key)
    assert att.path.suffix == ".webp"
    with Image.open(att.path) as im:
        assert getattr(im, "n_frames", 1) == 2


def test_tiff_multi_page_to_gif(tmp_path):
    """P1: multi-frame TIFF -> GIF, кадры не теряются."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    frames = [Image.new("RGB", (12, 12), c)
              for c in [(200, 0, 0), (0, 200, 0), (0, 0, 200)]]
    frames[0].save(media / "Images" / "multi.tiff", save_all=True,
                   append_images=frames[1:])
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(archive_path="Images/multi.tiff"), media)
    assert out.status is C.AssetStatus.STORED, out.extra
    att = A.AssetResolver(store, [out]).resolve(out.key)
    assert att.path.suffix == ".gif"
    with Image.open(att.path) as im:
        assert getattr(im, "n_frames", 1) == 3


def test_image_adaptive_compression(tmp_path):
    """P1: изображение больше upload limit — adaptive compression
    подгоняет БЕЗ отказа (если возможно), контент не обрезан."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    # Шумная картинка — PNG будет большим даже при скромном размере.
    import random
    rnd = random.Random(7)
    img = Image.frombytes(
        "RGB", (300, 300),
        bytes(rnd.randrange(256) for _ in range(300 * 300 * 3)))
    img.save(media / "Images" / "noise.png", "PNG")
    store = _store(tmp_path)
    # Лимит ~40KB: полное PNG (~270KB) не влезет, но downscale/quality
    # JPEG-перекодировки... PNG не конвертируется в JPEG — resize.
    pipe = _pipeline(store, upload_limit=40 * 1024)
    out = pipe.prepare_entry(
        _entry(archive_path="Images/noise.png"), media)
    # Либо STORED с уменьшенным размером, либо честный rejected.
    assert out.status in (C.AssetStatus.STORED, C.AssetStatus.REJECTED)
    if out.status is C.AssetStatus.STORED:
        att = A.AssetResolver(store, [out]).resolve(out.key)
        assert att.path.stat().st_size <= 40 * 1024
        assert out.extra.get("downscaled")


# ------------------------------------------------- decoder isolation


def test_env_secrets_not_inherited(tmp_path):
    """P0.2: subprocess env — allowlist, секреты бота не уходят
    в ffmpeg/ffprobe."""
    env = A._minimal_env()
    for secret in ("DISCORD_TOKEN", "DATABASE_URL", "OPENAI_API_KEY",
                   "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY"):
        assert secret not in env
    assert "PATH" in env  # ffmpeg нужен PATH/PATHEXT


def test_probe_rejects_hls_playlist(tmp_path):
    """P0.2: вредоносный playlist не открывается — format_whitelist
    отсекает hls/concat."""
    tools = _tools()
    if not tools.ffprobe_available:
        pytest.skip("ffprobe not available")
    evil = tmp_path / "evil.m3u8"
    evil.write_text(
        "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n"
        "file:///etc/passwd\n#EXT-X-ENDLIST\n")
    info = tools.probe(evil)
    # hls не в whitelist -> probe None (или без streams).
    assert info is None or not info.has_video


def test_concat_demuxer_not_allowed(tmp_path):
    """P0.2: concat playlist с вложенными ссылками — ffmpeg не
    должен их открыть."""
    tools = _tools()
    if not tools.ffmpeg_available:
        pytest.skip("ffmpeg not available")
    media = tmp_path / "media_src"
    (media / "Audio").mkdir(parents=True)
    _wav(media / "Audio" / "ok.wav", seconds=0.1)
    concat = tmp_path / "list.txt"
    concat.write_text(
        f"file '{media / 'Audio' / 'ok.wav'}'\n"
        f"file '{tmp_path / 'secret.txt'}'\n")
    # ffprobe не должен прочитать concat как media.
    info = tools.probe(concat)
    assert info is None or not (info.has_audio or info.has_video)


def test_remux_argv_has_isolation_flags(tmp_path):
    """P0.2: ffmpeg argv содержит protocol/format whitelist,
    -nostdin, -fs, -timelimit."""
    tools = _tools()
    argv = tools._ffmpeg_base()
    assert "-nostdin" in argv
    assert argv[argv.index("-protocol_whitelist") + 1] == "file,pipe"
    assert "concat" not in argv[argv.index("-format_whitelist") + 1]
    assert "hls" not in argv[argv.index("-format_whitelist") + 1]
    assert "-timelimit" in argv and "-max_alloc" in argv
    assert "-threads" in argv



# ============================================ final hardening (round 2)


def test_put_prepared_returns_verified_existing_file(tmp_path):
    """P0.1: put_prepared не возвращает отсутствующий файл —
    publisher верифицирует dst до возврата."""
    store = _store(tmp_path)
    src = tmp_path / "f.bin"
    src.write_bytes(b"data" * 100)
    out = store.put_prepared("k", src, ext="bin", mime="x/bin")
    p = Path(out["path"])
    assert p.is_file() and p.stat().st_size == out["size"] == 400
    assert store.prepared_path(out["storage_path"]) == p


def test_shared_leases_across_store_instances(tmp_path):
    """P0.1: leases — общий registry; активная игра на store1
    защищает файлы от LRU на store2 (тот же root)."""
    root = tmp_path / "media"
    store1 = A.AssetStore(root)
    store2 = A.AssetStore(root)
    src = tmp_path / "f.bin"
    src.write_bytes(b"z" * 100)
    for k in ("a", "b"):
        store1.put_prepared(k, src, ext="bin", mime="x/bin")
    store1.acquire("a")
    # store2 видит lease store1.
    assert "a" in store2.leased_keys()
    store2.rescan()  # LRU-индекс store2 узнал файлы store1
    store2.evict_lru(max_bytes=0)
    survivors = set(store2._key_by_path.values())
    assert "a" in survivors and "b" not in survivors
    store1.release("a")
    assert store2.leased_keys() == frozenset()


def test_clean_tmp_preserves_fresh_foreign_worker_dirs(tmp_path):
    """P0.1: initialization не удаляет активные temp-файлы других
    workers — только записи старше TMP_STALE_S."""
    root = tmp_path / "media"
    store1 = A.AssetStore(root)
    # «Чужой» worker с свежим tmp-каталогом.
    foreign = store1.tmp_dir / "w99999-deadbeef"
    foreign.mkdir()
    (foreign / "active.bin").write_bytes(b"x")
    # Просроченный мусор — должен быть удалён.
    stale = store1.tmp_dir / "w11111-old"
    stale.mkdir()
    old_file = stale / "old.bin"
    old_file.write_bytes(b"x")
    import os as _os
    old = __import__("time").time() - (A.TMP_STALE_S + 60)
    _os.utime(stale, (old, old))
    _os.utime(old_file, (old, old))
    A.AssetStore(root)  # init -> _clean_tmp
    assert (foreign / "active.bin").is_file()
    assert not stale.exists()


def test_concurrent_import_active_game_lru(tmp_path):
    """P0.1 regression: concurrent import + active game + LRU —
    leased файлы активной игры выживают при параллельном импорте."""
    root = tmp_path / "media"
    store_game = A.AssetStore(root)
    store_import = A.AssetStore(root, cache_bytes=1024)
    src = tmp_path / "f.bin"
    src.write_bytes(b"y" * 300)
    store_game.put_prepared("game_asset", src, ext="bin", mime="x/bin")
    store_game.acquire("game_asset")
    # Параллельный импорт больших файлов на другом инстансе.
    for i in range(6):
        store_import.put_prepared(f"imp{i}", src, ext="bin", mime="x/bin")
    # cache_bytes=1KB -> evict_lru чистит; game_asset защищён lease.
    store_import.rescan()
    store_import.evict_lru(max_bytes=100)
    survivors = set(store_import._key_by_path.values())
    assert "game_asset" in survivors
    store_game.release("game_asset")


def test_ledger_corrupt_fails_closed(tmp_path):
    """P0.2: повреждённый ledger — fail closed, не «пустая квота»."""
    store = _store(tmp_path, budget_bytes=1000)
    (store.root / ".quota_ledger.json").write_bytes(b"{not json")
    with pytest.raises(A.AssetPrepareError) as ei, \
            store.reservation(100):
        pass
    assert ei.value.reason == "quota_ledger_corrupt"
    # usage_report считает квоту исчерпанной.
    assert store.usage_report()["reserved"] >= 10**15


def test_ledger_heartbeat_keeps_active_reservation(tmp_path):
    """P0.2: активная reservation не стареет — heartbeat refresh;
    мёртвая запись (старый ts) prunes."""
    store = _store(tmp_path, budget_bytes=10_000)
    ledger = store._ledger
    # Живая запись с heartbeat.
    t1 = ledger.acquire(100, lambda: 0, 10_000)
    ledger.refresh(t1)
    # Мёртвая запись — ts далеко в прошлом.
    with ledger._locked():
        d = ledger._read()
        d["dead"] = {"bytes": 50, "pid": 999999, "ts": 0}
        ledger._write(d)
    assert ledger.reserved_total() == 100
    ledger.release(t1)
    assert ledger.reserved_total() == 0


def test_comp_not_emitted_when_member_absent_from_plan(tmp_path):
    """P0.3: композиция эмитится только если ВСЕ member_keys в
    текущем RenderPlan — иначе native fallback."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    (media / "Audio").mkdir(parents=True)
    _png(media / "Images" / "i.png", size=(32, 32))
    _wav(media / "Audio" / "a.wav", seconds=0.3)
    store = _store(tmp_path)
    pipe = _pipeline(store, tools=_tools())
    q = _question_with_media()
    ir = C.PackageIR(
        package_key="pkg", name="p", siq_version=5,
        rounds=(C.RoundIR(round_key="r", name="r", themes=(
            C.ThemeIR(theme_key="t", name="t", questions=(q,)),),),),
    )
    entries = [
        _entry(key="pkg#3/media/1", archive_path="Images/i.png"),
        _entry(key="pkg#3/media/2", kind=C.ItemKind.AUDIO,
               archive_path="Audio/a.wav"),
    ]
    result = pipe.prepare_package(ir, entries, media)
    comp_key = A.composition_key("pkg#3", C.PhaseKind.QUESTION, "g1")
    assert comp_key in result.compositions
    resolver = A.AssetResolver(
        store, result.entries, compositions=result.compositions,
        composition_groups=result.composition_groups,
        tools=pipe.tools)
    # План содержит ТОЛЬКО image item (audio member не в этом шаге)
    # -> comp не эмитится, image идёт native.
    img_item = next(
        i for i in q.phase(C.PhaseKind.QUESTION).items
        if i.kind is C.ItemKind.IMAGE)
    plan = C.RenderPlan(
        question_key="pkg#3", phase=C.PhaseKind.QUESTION,
        phase_index=0, step_index=0, steps_total=1,
        items=(img_item,),
    )
    atts = resolver.attachments_for_plan(plan)
    assert [a.asset_key for a in atts] == ["pkg#3/media/1"]
    assert atts[0].kind == "image"


def test_comp_emitted_when_all_members_present(tmp_path):
    """P0.3: все members в плане -> MP4-композиция как раньше."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    (media / "Audio").mkdir(parents=True)
    _png(media / "Images" / "i.png", size=(32, 32))
    _wav(media / "Audio" / "a.wav", seconds=0.3)
    store = _store(tmp_path)
    pipe = _pipeline(store, tools=_tools())
    q = _question_with_media()
    ir = C.PackageIR(
        package_key="pkg", name="p", siq_version=5,
        rounds=(C.RoundIR(round_key="r", name="r", themes=(
            C.ThemeIR(theme_key="t", name="t", questions=(q,)),),),),
    )
    entries = [
        _entry(key="pkg#3/media/1", archive_path="Images/i.png"),
        _entry(key="pkg#3/media/2", kind=C.ItemKind.AUDIO,
               archive_path="Audio/a.wav"),
    ]
    result = pipe.prepare_package(ir, entries, media)
    comp_key = A.composition_key("pkg#3", C.PhaseKind.QUESTION, "g1")
    resolver = A.AssetResolver(
        store, result.entries, compositions=result.compositions,
        composition_groups=result.composition_groups,
        tools=pipe.tools)
    media_items = [
        i for i in q.phase(C.PhaseKind.QUESTION).items
        if i.asset_key]
    plan = C.RenderPlan(
        question_key="pkg#3", phase=C.PhaseKind.QUESTION,
        phase_index=0, step_index=0, steps_total=1,
        items=tuple(media_items),
    )
    atts = resolver.attachments_for_plan(plan)
    assert [a.asset_key for a in atts] == [comp_key]


def test_subprocess_output_overflow_killed(tmp_path):
    """P0.4: реальный лимит роста stdout/stderr во время subprocess —
    потомок, спамящий stderr, убивается."""
    tools = A.MediaTools(
        ffmpeg_path=sys.executable, ffprobe_path=sys.executable,
        ffmpeg_timeout_s=30)
    with pytest.raises(A.AssetPrepareError) as ei:
        tools._popen_run(
            [sys.executable, "-c",
             "import sys; sys.stderr.write('x'*3000000)"],
            timeout_s=30)
    assert ei.value.reason == "subprocess_output_overflow"


def test_image_frame_budget_rejects_bomb(tmp_path, monkeypatch):
    """P0.4: frame budget — GIF exceeding MAX_IMAGE_FRAMES rejected
    before full decode."""
    monkeypatch.setattr(A, "MAX_IMAGE_FRAMES", 2)
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    frames = [Image.new("RGB", (8, 8), (i * 80, 0, 0)) for i in range(5)]
    frames[0].save(media / "Images" / "bomb.gif", save_all=True,
                   append_images=frames[1:], duration=50)
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(archive_path="Images/bomb.gif"), media)
    assert out.status is C.AssetStatus.REJECTED
    assert out.extra["reject_reason"] == "image_too_complex"


def test_verify_all_detects_hash_mismatch(tmp_path):
    """P1: preflight sha256 — prepared-file tampering is caught."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "i.png")
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(archive_path="Images/i.png"), media)
    assert out.status is C.AssetStatus.STORED
    resolver = A.AssetResolver(store, [out], media_root=media)
    assert resolver.verify_all() == {}
    p = store.prepared_path(out.prepared_path)
    data = bytearray(p.read_bytes())
    data[-1] ^= 0xFF
    p.write_bytes(bytes(data))
    problems = resolver.verify_all()
    # resolve() fail-closed: hash mismatch -> AssetNotReady.
    assert "hash_mismatch" in problems.get(out.key, "")


def test_manifest_leases_protect_until_commit(tmp_path):
    """P0.1: manifest_leases holds keys from prepare until commit —
    LRU cannot evict inside this window."""
    store = _store(tmp_path)
    pipe = A.AssetPipeline(store)
    src = tmp_path / "f.bin"
    src.write_bytes(b"q" * 50)
    with pipe.manifest_leases(["m1", "m2"]):
        for k in ("m1", "m2"):
            store.put_prepared(k, src, ext="bin", mime="x/bin")
        store.evict_lru(max_bytes=0)
        survivors = set(store._key_by_path.values())
        assert "m1" in survivors and "m2" in survivors
    assert store.leased_keys() == frozenset()


def test_reveal_only_answer_phase_no_attachments(tmp_path):
    """P1: amended contract — ANSWER phase may be absent
    (reveal-only); attachments_for_phase(ANSWER) -> []."""
    q = C.QuestionIR(
        question_key="rq", ordinal=1,
        phases=(C.Phase(kind=C.PhaseKind.QUESTION, items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="Q?"),
        )),),
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES, aliases=("x",)),
    )
    resolver = A.AssetResolver(_store(tmp_path), [])
    assert resolver.attachments_for_phase(q, C.PhaseKind.ANSWER) == []
    assert resolver.attachments_for_step(q, C.PhaseKind.ANSWER, 0) == []


def test_storage_path_is_original_prepared_path_is_derivative(tmp_path):
    """P1 path contract: storage_path — original in media_dir,
    prepared_path — derivative in store.prepared."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    _png(media / "Images" / "pic.png")
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(archive_path="Images/pic.png"), media)
    assert out.status is C.AssetStatus.STORED
    assert out.storage_path == "Images/pic.png"
    assert "/" not in out.prepared_path
    assert out.prepared_path.startswith("a")
    assert (media / "Images" / "pic.png").is_file()


# ------------------------------------------------- media fidelity (final)


def test_animated_gif_sanitize_preserves_fidelity(tmp_path):
    """P0.2: animated GIF идёт byte-sanitize путём — кадры,
    durations, disposal, loop сохраняются bit-exact; comment
    extension с URL/секретом удалён; duration_ms в manifest."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    frames = []
    for i, c in enumerate([(255, 0, 0), (0, 255, 0), (0, 0, 255)]):
        f = Image.new("P", (24, 24), i + 1)
        f.putpalette([0, 0, 0] + list(c) + [9, 9, 9]
                     + [0, 0, 0] * 252)
        frames.append(f)
    frames[0].save(
        media / "Images" / "f.gif", save_all=True,
        append_images=frames[1:], duration=[100, 200, 150],
        loop=1, disposal=[0, 1, 2], transparency=0,
        comment=b"SECRET_LEAK http://evil.example")
    assert b"SECRET_LEAK" in (media / "Images" / "f.gif").read_bytes()
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(archive_path="Images/f.gif"), media)
    assert out.status is C.AssetStatus.STORED
    assert out.extra["frames"] == 3
    assert out.extra["duration_ms"] == 450
    dst = store.prepared_path(out.prepared_path)
    dst_bytes = dst.read_bytes()
    assert b"SECRET_LEAK" not in dst_bytes
    assert b"evil.example" not in dst_bytes
    with Image.open(dst) as im:
        assert im.n_frames == 3
        assert im.info.get("loop") == 1
        durs = [f.info.get("duration")
                for f in ImageSequence.Iterator(im)]
        assert durs == [100, 200, 150]
        disps = [getattr(f, "disposal_method", None)
                 for f in ImageSequence.Iterator(im)]
        assert disps == [0, 1, 2]


def test_animation_not_preserved_fail_closed(tmp_path):
    """P0.2: post-prepare validator ловит подмену анимации —
    статичные/неполные кадры -> animation_not_preserved."""
    src = tmp_path / "a.gif"
    frames = [Image.new("RGB", (16, 16), c)
              for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255)]]
    frames[0].save(src, save_all=True, append_images=frames[1:],
                   duration=100, loop=0)
    _img, src_frames, _n, _w, _h, anim = A._load_image_frames(src)
    assert anim is not None and len(src_frames) == 3
    # Все кадры одинаковые — визуальная последовательность потеряна.
    bad = tmp_path / "bad.gif"
    same = Image.new("RGB", (16, 16), (1, 2, 3))
    same.save(bad, save_all=True,
              append_images=[same.copy(), same.copy()],
              duration=100, loop=0)
    with pytest.raises(A.AssetPrepareError) as ei:
        A._assert_animation_preserved(bad, src_frames, anim)
    assert ei.value.reason == "animation_not_preserved"
    # Меньше кадров.
    fewer = tmp_path / "fewer.gif"
    frames[0].save(fewer, save_all=True, append_images=[frames[1]],
                   duration=100, loop=0)
    with pytest.raises(A.AssetPrepareError) as ei2:
        A._assert_animation_preserved(fewer, src_frames, anim)
    assert ei2.value.reason == "animation_not_preserved"
    # Корректная копия проходит.
    good = tmp_path / "good.gif"
    frames[0].save(good, save_all=True, append_images=frames[1:],
                   duration=100, loop=0)
    A._assert_animation_preserved(good, src_frames, anim)


def test_png_text_chunks_rejected_by_clean_check(tmp_path):
    """P0.3: PNG tEXt чанки (Title/Author/URL) — metadata_residue."""
    p = tmp_path / "t.png"
    pi = PngImagePlugin.PngInfo()
    pi.add_text("Title", "SECRET http://evil.example")
    pi.add_text("Author", "leak")
    Image.new("RGB", (8, 8)).save(p, "PNG", pnginfo=pi)
    with pytest.raises(A.AssetPrepareError) as ei:
        A._assert_clean_image(p)
    assert ei.value.reason == "metadata_residue"


def test_av_non_av_streams_and_url_tags_rejected(tmp_path):
    """P0.3: subtitle/data/attachment streams и публичные URL в
    tag-значениях — metadata_residue (fail-closed)."""

    class _FakeTools:
        def __init__(self, info):
            self._info = info

        def probe(self, path):
            return self._info

    base = {"duration_ms": 1000, "has_video": True, "has_audio": True,
            "video_codec": "h264", "audio_codec": "aac"}
    p = tmp_path / "x.mp4"
    with pytest.raises(A.AssetPrepareError) as ei:
        A._assert_clean_av(
            p, _FakeTools(A.MediaInfo(**base, non_av_streams=1)))
    assert ei.value.reason == "metadata_residue"
    with pytest.raises(A.AssetPrepareError):
        A._assert_clean_av(
            p, _FakeTools(A.MediaInfo(
                **base, tags={"handler_name": "http://evil.example"})))
    # Чистый файл проходит.
    A._assert_clean_av(
        p, _FakeTools(A.MediaInfo(**base, tags={"encoder": "Lavf"})))


@needs_av
def test_subtitle_stream_stripped_real(tmp_path):
    """P0.3 real media: MKV с subrip-субтитрами -> MP4 без
    non-AV streams; текст субтитров не попадает в output."""
    media = tmp_path / "media_src"
    (media / "Video").mkdir(parents=True)
    (media / "subs.srt").write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nSECRET_SUBTITLE_ANSWER\n",
        encoding="utf-8")
    src = media / "Video" / "v.mkv"
    subprocess.run(
        [FFMPEG, "-nostdin", "-v", "error", "-y",
         "-f", "lavfi", "-i", "color=c=red:s=64x64:d=1:r=5",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-i", str(media / "subs.srt"),
         "-c:v", "mpeg4", "-c:a", "aac", "-c:s", "srt", str(src)],
        check=True, timeout=60)
    store = _store(tmp_path)
    out = _pipeline(store).prepare_entry(
        _entry(kind=C.ItemKind.VIDEO, archive_path="Video/v.mkv"), media)
    assert out.status is C.AssetStatus.STORED, out.extra
    dst = store.prepared_path(out.prepared_path)
    info = _tools().probe(dst)
    assert info is not None and info.non_av_streams == 0
    assert b"SECRET_SUBTITLE" not in dst.read_bytes()


@needs_av
def test_composition_manifest_roundtrip(tmp_path):
    """Durable persistence: prepare-time compositions -> manifest
    entries -> compositions_from_entries восстанавливает maps для
    runtime (live E2E caa66049: comps терялись после prepare)."""
    media = tmp_path / "media_src"
    (media / "Images").mkdir(parents=True)
    (media / "Audio").mkdir(parents=True)
    _png(media / "Images" / "i.png", size=(64, 64))
    _wav(media / "Audio" / "a.wav", seconds=0.6)
    store = _store(tmp_path)
    pipe = _pipeline(store, tools=_tools())
    ir = C.PackageIR(
        package_key="pkg", name="p", siq_version=5,
        rounds=(C.RoundIR(round_key="r", name="r", themes=(
            C.ThemeIR(theme_key="t", name="t",
                      questions=(_question_with_media(),)),),),),
    )
    entries = [
        _entry(key="pkg#3/media/1", archive_path="Images/i.png"),
        _entry(key="pkg#3/media/2", kind=C.ItemKind.AUDIO,
               archive_path="Audio/a.wav"),
    ]
    result = pipe.prepare_package(ir, entries, media, cancel=None)
    comp_key = A.composition_key("pkg#3", C.PhaseKind.QUESTION, "g1")
    assert comp_key in result.compositions

    # Persist: manifest dicts -> from_dict -> rebuild.
    manifest = [_jsonable_local(e) for e in result.entries]
    manifest += A.composition_manifest_entries(
        result.compositions, result.composition_groups)
    rebuilt_entries = [C.AssetManifestEntry.from_dict(d) for d in manifest]
    comp_groups, comps = A.compositions_from_entries(
        store, rebuilt_entries)
    assert comp_groups == {
        ("pkg#3", C.PhaseKind.QUESTION.value, "g1"): comp_key}
    assert comp_key in comps
    att = comps[comp_key]
    assert att.kind == "video" and att.member_keys == (
        "pkg#3/media/1", "pkg#3/media/2")
    assert att.path.is_file()

    # Resolver на восстановленных maps отдаёт тот же MP4.
    resolver = A.AssetResolver(
        store, rebuilt_entries, compositions=comps,
        composition_groups=comp_groups)
    atts = resolver.attachments_for_phase(
        _question_with_media(), C.PhaseKind.QUESTION)
    assert len(atts) == 1 and atts[0].asset_key == comp_key

    # Чужая policy-версия не переиспользуется.
    for d in manifest:
        meta = (d.get("extra") or {}).get("qt2_comp")
        if meta:
            meta["policy"] = A.COMPOSITION_POLICY_VERSION + 1
    _, comps2 = A.compositions_from_entries(
        store, [C.AssetManifestEntry.from_dict(d) for d in manifest])
    assert comps2 == {}


def _jsonable_local(v):
    from dataclasses import asdict, is_dataclass
    if is_dataclass(v) and not isinstance(v, type):
        return _jsonable_local(asdict(v))
    if isinstance(v, dict):
        return {str(k): _jsonable_local(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable_local(x) for x in v]
    return getattr(v, "value", v)
