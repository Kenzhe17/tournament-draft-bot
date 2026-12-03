#!/usr/bin/env python3
# ruff: noqa: BLE001, S110, PLW1510
"""FFmpeg/FFprobe smoke: реальная конвертация коротких аудио и видео.

Запускается внутри Docker-образа и в CI:
    python scripts/ffmpeg_smoke.py        # exit 0 = OK, !=0 = FAIL
    docker run --rm --entrypoint python <image> scripts/ffmpeg_smoke.py

Проверяет обязательный multimedia-контур Quiz Time 2.0:
- WAV -> OGG (libvorbis) и WAV -> MP3 (libmp3lame);
- ffprobe JSON: codec_type=audio, длительность ~1с;
- lavfi testsrc+sine -> MP4 (h264+aac);
- компоновка PNG + audio -> MP4 (image+audio -> video для parallel
  groups);
- Pillow доступен для image-валидации.

Бинарники ищутся в PATH; fallback — static_ffmpeg (dev-зависимость).
Отсутствие инструментов = FAIL (exit 2), не skip: аудио/видео —
обязательная часть продукта.
"""

from __future__ import annotations

import json
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path


def _find_binaries() -> tuple[str | None, str | None]:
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


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        raise RuntimeError(
            f"command failed ({res.returncode}): {' '.join(cmd)}\n"
            f"{res.stderr[-2000:]}")
    return res


def _probe(ffprobe: str, path: Path) -> dict:
    res = _run([ffprobe, "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", str(path)])
    return json.loads(res.stdout)


def _make_wav(path: Path, seconds: float = 1.0,
              freq: float = 440.0, rate: int = 22050) -> None:
    n = int(seconds * rate)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(n):
            v = int(12000 * math.sin(2 * math.pi * freq * i / rate))
            frames += struct.pack("<h", v)
        w.writeframes(bytes(frames))


def _make_png(path: Path) -> None:
    from PIL import Image
    img = Image.new("RGB", (64, 64), (30, 90, 200))
    img.save(path, "PNG")


def _expect_stream(info: dict, kind: str, codec: str | None = None,
                   dur: float = 1.0, tol: float = 0.35) -> None:
    streams = info.get("streams") or []
    match = [s for s in streams
             if s.get("codec_type") == kind
             and (codec is None or s.get("codec_name") == codec)]
    assert match, f"no {kind}/{codec} stream in {info}"
    try:
        got = float((info.get("format") or {}).get("duration", "nan"))
    except ValueError:
        got = float("nan")
    assert abs(got - dur) <= tol, f"duration {got} != {dur}±{tol}"


def main() -> int:
    ffmpeg, ffprobe = _find_binaries()
    if not ffmpeg or not ffprobe:
        print("FAIL: ffmpeg/ffprobe not found (PATH and static_ffmpeg)")
        return 2
    print(f"ffmpeg:  {ffmpeg}")
    print(f"ffprobe: {ffprobe}")

    try:
        from PIL import Image  # noqa: F401 — Pillow обязателен
    except Exception as e:
        print(f"FAIL: Pillow unavailable: {e}")
        return 2

    with tempfile.TemporaryDirectory(prefix="qt2_ffmpeg_smoke_") as td:
        tmp = Path(td)
        wav = tmp / "tone.wav"
        _make_wav(wav)

        # 1) WAV -> OGG (Vorbis)
        ogg = tmp / "tone.ogg"
        _run([ffmpeg, "-y", "-v", "error", "-i", str(wav),
              "-c:a", "libvorbis", str(ogg)])
        _expect_stream(_probe(ffprobe, ogg), "audio", "vorbis")
        print("OK  wav->ogg (vorbis)")

        # 2) WAV -> MP3
        mp3 = tmp / "tone.mp3"
        _run([ffmpeg, "-y", "-v", "error", "-i", str(wav),
              "-c:a", "libmp3lame", "-q:a", "4", str(mp3)])
        _expect_stream(_probe(ffprobe, mp3), "audio", "mp3")
        print("OK  wav->mp3 (libmp3lame)")

        # 3) lavfi testsrc+sine -> MP4 (h264+aac)
        mp4 = tmp / "av.mp4"
        _run([ffmpeg, "-y", "-v", "error",
              "-f", "lavfi", "-i",
              "testsrc=duration=1:size=320x240:rate=10",
              "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
              "-c:v", "libx264", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-shortest", str(mp4)])
        info = _probe(ffprobe, mp4)
        _expect_stream(info, "video", "h264")
        _expect_stream(info, "audio", "aac")
        print("OK  lavfi->mp4 (h264+aac)")

        # 4) image + audio -> MP4 (parallel-group compose)
        png = tmp / "card.png"
        _make_png(png)
        comp = tmp / "card_av.mp4"
        _run([ffmpeg, "-y", "-v", "error",
              "-loop", "1", "-i", str(png), "-i", str(mp3),
              "-c:v", "libx264", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-shortest", "-t", "1.2", str(comp)])
        info = _probe(ffprobe, comp)
        _expect_stream(info, "video", "h264")
        _expect_stream(info, "audio", "aac")
        print("OK  png+audio->mp4 compose")

    print("FFMPEG SMOKE OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
