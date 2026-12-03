# ruff: noqa: BLE001, S110
"""FFmpeg/FFprobe tooling tests — обязательный multimedia-контур.

НЕ пропускаются молча: отсутствие ffmpeg/ffprobe/Pillow — FAIL,
а не skip. Реальная конвертация выполняется scripts/ffmpeg_smoke.py
(тот же скрипт используется в Docker smoke и CI).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SMOKE = REPO_ROOT / "scripts" / "ffmpeg_smoke.py"


def _binaries() -> tuple[str | None, str | None]:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if ffmpeg and ffprobe:
        return ffmpeg, ffprobe
    try:
        import static_ffmpeg  # type: ignore
        static_ffmpeg.add_paths()
    except Exception:
        pass
    return shutil.which("ffmpeg"), shutil.which("ffprobe")


def test_ffmpeg_ffprobe_available():
    """Бинари обязательны: нет инструментов = fail, не skip."""
    ffmpeg, ffprobe = _binaries()
    assert ffmpeg, (
        "ffmpeg not found — install ffmpeg or static-ffmpeg "
        "(requirements-dev.txt). Audio/video is mandatory for "
        "Quiz Time 2.0.")
    assert ffprobe, "ffprobe not found — required for media probing."


def test_pillow_available():
    from PIL import Image
    assert Image is not None


def test_ffmpeg_smoke_real_conversions():
    """Полный smoke: WAV->OGG/MP3, lavfi->MP4, PNG+audio->MP4 compose.

    Тот же скрипт, что в Docker smoke — единственный источник истины.
    """
    res = subprocess.run(
        [sys.executable, str(SMOKE)],
        check=False, capture_output=True, text=True, timeout=600,
        cwd=str(REPO_ROOT))
    assert res.returncode == 0, (
        f"ffmpeg_smoke failed rc={res.returncode}\n"
        f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
    assert "FFMPEG SMOKE OK" in res.stdout
