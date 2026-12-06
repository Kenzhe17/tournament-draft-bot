# ruff: noqa: BLE001, S110 — smoke cleanup/best-effort paths are intentional
"""Quiz Time 2.0 — real Discord smoke harness для Agent 07 (staging).

Реальный прогон Universal Renderer против живого staging-канала:
- Настоящие медиа: PNG (Pillow), WAV и H.264/AAC MP4 через ffmpeg
  (фиктивные байты не используются — ffprobe проверяет кодеки).
- CV2 и classic режимы; text-only, image-only, multiple images,
  audio-only, video-only, text+media, sequential steps, ANSWER
  reveal, prepared HTML.
- Durable publish journal (InMemoryPublishJournal — та же
  state-machine семантика, что у QuizTimeV2Store Agent 06):
  replay по idempotency_key не дублирует сообщения.
- Проверка фактических сообщений Discord: fetch_message по каждому
  message_id из receipt, attachments, все ссылки attachment://,
  nonce, channel_id; update_timer с сохранением медиа.
- Cleanup учитывает partial publication (sent ids из ошибок).

Запуск (ТОЛЬКО staging, production token/channel запрещены):

    set QT2_SMOKE_TOKEN=<staging bot token>
    set QT2_SMOKE_GUILD_ID=<staging guild id>
    set QT2_SMOKE_CHANNEL_ID=<staging text channel id>
    python tools/quiz_time_v2_smoke.py [--keep] [--only NAME ...]
                                        [--media-dir DIR]

Переменные QT2_SMOKE_GUILD_ID/QT2_SMOKE_CHANNEL_ID обязательны —
неявного fallback на production нет. ffmpeg/ffprobe обязательны
(PATH или static-ffmpeg dev-зависимость).

Код выхода: 0 — все сценарии PASS и cleanup чист; 1 — любой FAIL,
cleanup failure или ноль выполненных сценариев.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import discord

from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import render as R

FFMPEG_TIMEOUT = 60


# ------------------------------------------------------------- ffmpeg

def _find_ffmpeg() -> tuple[str | None, str | None]:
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


def _run_cmd(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, check=False,
                          timeout=FFMPEG_TIMEOUT)
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg failed: {' '.join(cmd)}\n"
            f"{proc.stderr.decode('utf-8', 'replace')[-800:]}")


def _probe_codec(path: Path, kind: str) -> str | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        try:
            import static_ffmpeg  # type: ignore
            static_ffmpeg.add_paths()
            ffprobe = shutil.which("ffprobe")
        except Exception:
            pass
    if not ffprobe:
        return None
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", kind,
         "-show_entries", "stream=codec_name", "-of", "csv=p=0",
         str(path)], capture_output=True, check=False,
        timeout=FFMPEG_TIMEOUT)
    if proc.returncode != 0:
        return None
    return proc.stdout.decode().strip().splitlines()[0] \
        if proc.stdout.strip() else None


def generate_media(media_dir: Path) -> dict[str, Path]:
    """Реальные медиафайлы: PNG через Pillow, WAV/MP4 через ffmpeg.
    MP4 — настоящий H.264 video + AAC audio (не ftyp-заглушка)."""
    ffmpeg, ffprobe = _find_ffmpeg()
    if not ffmpeg or not ffprobe:
        raise RuntimeError(
            "ffmpeg/ffprobe не найдены — smoke требует реальные "
            "медиа (PATH или static-ffmpeg dev-зависимость)")
    media_dir.mkdir(parents=True, exist_ok=True)

    # PNG 320x240 через Pillow (12 шт — multi-message stage)
    from PIL import Image
    for i in range(1, 13):
        img = Image.new("RGB", (320, 240),
                        (200 - i * 15, 80 + i * 12, 120))
        img.save(media_dir / f"qt2_smoke_{i}.png")

    # animated GIF через Pillow (3 кадра)
    frames = [Image.new("RGB", (120, 90), c)
              for c in ((220, 40, 40), (40, 200, 60), (40, 60, 220))]
    frames[0].save(media_dir / "qt2_smoke.gif", save_all=True,
                   append_images=frames[1:], duration=120, loop=0)

    wav = media_dir / "qt2_smoke.wav"
    _run_cmd([ffmpeg, "-y", "-f", "lavfi", "-i",
              "sine=frequency=440:duration=1", "-ac", "1", "-ar", "44100",
              str(wav)])

    mp4 = media_dir / "qt2_smoke.mp4"
    _run_cmd([ffmpeg, "-y",
          "-f", "lavfi", "-i",
          "testsrc=size=320x240:rate=15:duration=2",
          "-f", "lavfi", "-i",
          "sine=frequency=660:duration=2",
          "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
          "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
          "-shortest", str(mp4)])

    vcodec = _probe_codec(mp4, "v")
    acodec = _probe_codec(mp4, "a")
    if vcodec != "h264" or acodec != "aac":
        raise RuntimeError(
            f"smoke mp4 не H.264/AAC: video={vcodec} audio={acodec}")

    return {
        "smoke/img1": media_dir / "qt2_smoke_1.png",
        "smoke/img2": media_dir / "qt2_smoke_2.png",
        "smoke/img3": media_dir / "qt2_smoke_3.png",
        **{f"smoke/img{i}": media_dir / f"qt2_smoke_{i}.png"
           for i in range(4, 13)},
        "smoke/gif1": media_dir / "qt2_smoke.gif",
        "smoke/aud1": wav,
        "smoke/vid1": mp4,
        "smoke/html1": media_dir / "qt2_smoke.html",
    }


def _write_html(path: Path) -> None:
    path.write_text(
        "<h3>Smoke task</h3><p>Подготовленный HTML-контекст.</p>",
        encoding="utf-8")


# ------------------------------------------------------------- fixtures

def _question(qkey: str, items, *, answer=("ответ",),
              phase_kind=C.PhaseKind.QUESTION) -> C.QuestionIR:
    phases = [C.Phase(kind=phase_kind, items=tuple(items))]
    if phase_kind is C.PhaseKind.QUESTION:
        phases.append(C.Phase(kind=C.PhaseKind.ANSWER, items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="см. ответ"),)))
        phases.append(C.Phase(kind=C.PhaseKind.EXPLANATION,
                              items=(C.ContentItem(
                                  kind=C.ItemKind.TEXT,
                                  value="пояснение"),)))
    return C.QuestionIR(
        question_key=qkey, ordinal=1, source_format="siq5",
        question_type="smoke", round_name="Smoke", theme_name="Тест",
        phases=tuple(phases),
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES,
                            aliases=tuple(answer)))


def _plan(q: C.QuestionIR, phase: C.PhaseKind, step: int = 0,
          idem: str = ""):
    return C.build_render_plan(q, phase, step_index=step,
                               idempotency_key=idem)


def _ctx(n: int, mode: str, deadline: float) -> R.RenderContext:
    return R.RenderContext(
        question_number=n, total_questions=8, theme_name="Smoke Theme",
        generation=1, session_id="smoke", round_id="r1",
        idempotency_key=f"qt2:smoke:{mode}:s1:r1:q{n}:0:1",
        deadline_ts=deadline)


# ------------------------------------------------------------- scenarios
# Каждая возвращает list[StepPublication] (1+ сообщений).

SCENARIOS = []


def scenario(name):
    def deco(fn):
        SCENARIOS.append((name, fn))
        return fn
    return deco


@scenario("text-only")
async def sc_text(ctx, media, renderer, channel):
    q = _question("smoke#1", (C.ContentItem(
        kind=C.ItemKind.TEXT, value="Сколько будет 2+2?"),))
    plan = _plan(q, C.PhaseKind.QUESTION)
    pub = await renderer.publish_phase(
        channel, plan, context=_ctx(1, ctx.mode, ctx.deadline))
    return [pub]


@scenario("image-only")
async def sc_image(ctx, media, renderer, channel):
    q = _question("smoke#2", (C.ContentItem(
        kind=C.ItemKind.IMAGE, value="p.png", asset_key="smoke/img1"),))
    plan = _plan(q, C.PhaseKind.QUESTION)
    pub = await renderer.publish_phase(
        channel, plan, context=_ctx(2, ctx.mode, ctx.deadline),
        assets=media)
    return [pub]


@scenario("multiple-images")
async def sc_multi(ctx, media, renderer, channel):
    q = _question("smoke#3", tuple(
        C.ContentItem(kind=C.ItemKind.IMAGE, value=f"{i}.png",
                      asset_key=f"smoke/img{i}", parallel_group="g")
        for i in range(1, 4)))
    plan = _plan(q, C.PhaseKind.QUESTION)
    pub = await renderer.publish_phase(
        channel, plan, context=_ctx(3, ctx.mode, ctx.deadline),
        assets=media)
    return [pub]


@scenario("gif-only")
async def sc_gif(ctx, media, renderer, channel):
    """GIF — разрешённый image type (animated), реальный файл."""
    q = _question("smoke#3g", (C.ContentItem(
        kind=C.ItemKind.IMAGE, value="anim.gif",
        asset_key="smoke/gif1"),))
    plan = _plan(q, C.PhaseKind.QUESTION)
    pub = await renderer.publish_phase(
        channel, plan, context=_ctx(30, ctx.mode, ctx.deadline),
        assets=media)
    return [pub]


@scenario("multi-message-stage")
async def sc_multi_msg(ctx, media, renderer, channel):
    """Шаг из >10 изображений -> несколько Discord-сообщений;
    receipt.messages покрывает все, per-message receipts в journal."""
    q = _question("smoke#3m", tuple(
        C.ContentItem(kind=C.ItemKind.IMAGE, value=f"{i}.png",
                      asset_key=f"smoke/img{i}",
                      parallel_group="g")
        for i in range(1, 13)))
    plan = _plan(q, C.PhaseKind.QUESTION)
    pub = await renderer.publish_phase(
        channel, plan, context=_ctx(31, ctx.mode, ctx.deadline),
        assets=media)
    if len(pub.receipt.messages) < 2:
        raise RuntimeError(
            f"multi-message stage опубликовал "
            f"{len(pub.receipt.messages)} сообщений, ожидалось >=2")
    return [pub]


@scenario("audio-only")
async def sc_audio(ctx, media, renderer, channel):
    q = _question("smoke#4", (C.ContentItem(
        kind=C.ItemKind.AUDIO, value="a.wav", asset_key="smoke/aud1"),))
    plan = _plan(q, C.PhaseKind.QUESTION)
    pub = await renderer.publish_phase(
        channel, plan, context=_ctx(4, ctx.mode, ctx.deadline),
        assets=media)
    return [pub]


@scenario("video-only")
async def sc_video(ctx, media, renderer, channel):
    q = _question("smoke#5", (C.ContentItem(
        kind=C.ItemKind.VIDEO, value="v.mp4", asset_key="smoke/vid1"),))
    plan = _plan(q, C.PhaseKind.QUESTION)
    pub = await renderer.publish_phase(
        channel, plan, context=_ctx(5, ctx.mode, ctx.deadline),
        assets=media)
    return [pub]


@scenario("text+media-parallel")
async def sc_text_media(ctx, media, renderer, channel):
    q = _question("smoke#6", (
        C.ContentItem(kind=C.ItemKind.TEXT, value="Что на картинке?"),
        C.ContentItem(kind=C.ItemKind.IMAGE, value="p.png",
                      asset_key="smoke/img1", parallel_group="g"),
        C.ContentItem(kind=C.ItemKind.AUDIO, value="a.wav",
                      asset_key="smoke/aud1", parallel_group="g"),
    ))
    plan = _plan(q, C.PhaseKind.QUESTION)
    pub = await renderer.publish_phase(
        channel, plan, context=_ctx(6, ctx.mode, ctx.deadline),
        assets=media)
    return [pub]


@scenario("html-prepared")
async def sc_html(ctx, media, renderer, channel):
    q = _question("smoke#6b", (C.ContentItem(
        kind=C.ItemKind.HTML, value="task.html",
        asset_key="smoke/html1"),))
    plan = _plan(q, C.PhaseKind.QUESTION)
    pub = await renderer.publish_phase(
        channel, plan, context=_ctx(6, ctx.mode, ctx.deadline),
        assets=media)
    return [pub]


@scenario("sequential-steps")
async def sc_seq(ctx, media, renderer, channel):
    q = _question("smoke#7", (
        C.ContentItem(kind=C.ItemKind.TEXT, value="Первая подсказка"),
        C.ContentItem(kind=C.ItemKind.IMAGE, value="p.png",
                      asset_key="smoke/img1"),
    ))
    steps = C.phase_steps(q.phase(C.PhaseKind.QUESTION))
    pubs = []
    for step in range(len(steps)):
        plan = C.build_render_plan(q, C.PhaseKind.QUESTION,
                                   step_index=step)
        pubs.append(await renderer.publish_phase(
            channel, plan,
            context=_ctx(7, ctx.mode, ctx.deadline), assets=media))
    return pubs


@scenario("answer-reveal")
async def sc_answer(ctx, media, renderer, channel):
    q = _question("smoke#8", (
        C.ContentItem(kind=C.ItemKind.TEXT, value="Вопрос?"),))
    plan = C.build_render_plan(
        q, C.PhaseKind.ANSWER, step_index=0,
        idempotency_key=f"qt2:smoke:{ctx.mode}:s1:r1:q8:a:0:1")
    pub = await renderer.publish_phase(
        channel, plan,
        context=R.RenderContext(
            question_number=8, total_questions=8,
            theme_name="Smoke Theme", generation=1,
            session_id="smoke", round_id="r1",
            idempotency_key=f"qt2:smoke:{ctx.mode}:s1:r1:q8:a:0:1"),
        assets=media)
    return [pub]


# ------------------------------------------------------------- verify

def _iter_component_media(node):
    """Все media= ссылки из discord components (вложенные)."""
    out = []
    if isinstance(node, dict):
        media = node.get("media")
        if isinstance(media, str):
            out.append(media)
        for v in node.values():
            out.extend(_iter_component_media(v))
    elif isinstance(node, (list, tuple)):
        for v in node:
            out.extend(_iter_component_media(v))
    elif hasattr(node, "media"):
        m = getattr(node, "media", None)
        if isinstance(m, str):
            out.append(m)
    return out


def _component_dicts(msg: discord.Message):
    """Components сообщения -> list[dict] через to_dict если есть."""
    out = []
    for comp in getattr(msg, "components", ()) or ():
        try:
            out.append(comp.to_dict())
        except Exception:
            pass
    return out


async def verify_publication(pub: R.StepPublication, channel,
                             renderer: R.QuizTimeRenderer,
                             expected_attachments: dict[int, int]
                             ) -> list[str]:
    """Проверить фактические сообщения Discord по receipt.

    expected_attachments: {draft_index: число attachments}.
    Возвращает список ошибок (пусто = OK)."""
    errors: list[str] = []
    receipt = pub.receipt
    if receipt.channel_id != int(channel.id):
        errors.append(f"channel_id {receipt.channel_id} != "
                      f"{channel.id}")
    if receipt.generation < 1:
        errors.append("generation < 1")
    for i, pm in enumerate(receipt.messages):
        mid = int(pm.message_id)
        if mid <= 0:
            errors.append(f"msg{i}: message_id<=0")
            continue
        try:
            msg = await channel.fetch_message(mid)
        except Exception as exc:
            errors.append(f"msg{i}: fetch {mid} failed: {exc!r}")
            continue
        if int(getattr(msg.channel, "id", 0)) != int(channel.id):
            errors.append(f"msg{i}: wrong channel")
        # nonce из нашего send path
        nonce = getattr(msg, "nonce", None)
        expected_nonce = R._nonce(receipt.idempotency_key, i)
        if nonce is not None and str(nonce) != expected_nonce:
            errors.append(f"msg{i}: nonce mismatch {nonce!r}")
        # attachments: количество и attachment:// ссылки
        want = expected_attachments.get(i, 0)
        got = len(getattr(msg, "attachments", ()) or ())
        if want and got != want:
            errors.append(
                f"msg{i}: attachments {got} != expected {want}")
        att_names = {a.filename for a in
                     (getattr(msg, "attachments", ()) or ())}
        refs = []
        for d in _component_dicts(msg):
            refs.extend(_iter_component_media(d))
        for emb in getattr(msg, "embeds", ()) or ():
            for attr in ("image", "thumbnail"):
                media = getattr(emb, attr, None)
                url = getattr(media, "url", None) if media else None
                if url:
                    refs.append(url)
        for ref in refs:
            if not str(ref).startswith("attachment://"):
                errors.append(f"msg{i}: non-attachment media ref "
                              f"{ref!r}")
                continue
            fname = str(ref).split("attachment://", 1)[1]
            if att_names and fname not in att_names:
                errors.append(
                    f"msg{i}: attachment://{fname} не среди "
                    f"uploads {sorted(att_names)}")
    return errors


async def verify_timer_edit(pub: R.StepPublication, channel,
                            renderer: R.QuizTimeRenderer) -> list[str]:
    """update_timer: медиа должно сохраниться после edit."""
    errors: list[str] = []
    before = {m.message_id: len(m.attachments)
              for m in pub.messages}
    try:
        await pub.handle(renderer, channel).update_timer(
            deadline_ts=time.time() + 55)
    except Exception as exc:
        return [f"update_timer failed: {exc!r}"]
    for mid, want in before.items():
        try:
            msg = await channel.fetch_message(int(mid))
        except Exception as exc:
            errors.append(f"post-edit fetch {mid}: {exc!r}")
            continue
        got = len(getattr(msg, "attachments", ()) or ())
        if got != want:
            errors.append(
                f"post-edit {mid}: attachments {got} != {want}")
    return errors


# ------------------------------------------------------------- runner

class _Ctx:
    def __init__(self, mode: str, deadline: float) -> None:
        self.mode = mode
        self.deadline = deadline


async def _run_mode(mode: str, only: set[str] | None,
                    media: dict[str, R.PreparedMedia],
                    channel, results: list,
                    cleanup: list) -> int:
    journal = R.InMemoryPublishJournal()
    renderer = R.QuizTimeRenderer(
        assets=media, publish_journal=journal,
        prefer_components=(mode == "cv2"))
    ran = 0
    for name, fn in SCENARIOS:
        if only and name not in only:
            continue
        ran += 1
        try:
            out = await fn(_Ctx(mode, time.time() + 60),
                           media, renderer, channel)
            pubs = out if isinstance(out, list) else [out]
            cleanup.extend((renderer, p) for p in pubs)
            # верификация каждого шага
            all_err: list[str] = []
            for pub in pubs:
                state = pub.internal
                expected = {}
                if state:
                    for i, d in enumerate(state.drafts):
                        expected[i] = d.attachment_count
                all_err += await verify_publication(
                    pub, channel, renderer, expected)
            # timer edit на первом сообщении с медиа (или первом)
            target = next(
                (p for p in pubs
                 if any(d.attachment_count for d in
                        (p.internal.drafts if p.internal else ()))),
                pubs[0] if pubs else None)
            if target is not None:
                all_err += await verify_timer_edit(
                    target, channel, renderer)
            if all_err:
                results.append((f"{mode}/{name}", False,
                                "; ".join(all_err)))
                print(f"FAIL {mode}/{name}: {'; '.join(all_err)}")
            else:
                results.append((f"{mode}/{name}", True, ""))
                print(f"PASS {mode}/{name}")
        except Exception as exc:
            # partial publication cleanup
            if isinstance(exc, R.PartialPublishError):
                for pm in exc.sent:
                    try:
                        msg = await channel.fetch_message(
                            int(pm.message_id))
                        await msg.delete()
                    except Exception:
                        pass
            results.append((f"{mode}/{name}", False, repr(exc)))
            print(f"FAIL {mode}/{name}: {exc!r}")
    # replay-проверка: повторный publish первого сценария не дублирует
    if ran and not only:
        await _verify_no_dupes(mode, media, channel, journal,
                               renderer, results)
    return ran


async def _verify_no_dupes(mode, media, channel, journal, renderer,
                           results) -> None:
    """Idempotent replay: тот же план+ключ -> receipt без новых
    сообщений в канале."""
    q = _question("smoke#dup", (C.ContentItem(
        kind=C.ItemKind.TEXT, value="Дубликат-тест"),))
    plan = C.build_render_plan(q, C.PhaseKind.QUESTION, step_index=0)
    ctx = R.RenderContext(
        question_number=9, total_questions=8, theme_name="Smoke",
        generation=1, session_id="smoke", round_id="r1",
        idempotency_key=f"qt2:smoke:{mode}:s1:r1:q9:d:0:1")
    try:
        p1 = await renderer.publish_phase(channel, plan, context=ctx,
                                          assets=media)
        mid_after_first = await _count_history(channel)
        p2 = await renderer.publish_phase(channel, plan, context=ctx,
                                          assets=media)
        mid_after_second = await _count_history(channel)
        ok = (p1.message_ids == p2.message_ids
              and mid_after_first == mid_after_second)
        # cleanup
        try:
            await p1.handle(renderer, channel).delete_all()
        except Exception:
            pass
        results.append((f"{mode}/no-dupes", ok,
                        "" if ok else
                        f"ids {p1.message_ids} vs {p2.message_ids}, "
                        f"history {mid_after_first}->{mid_after_second}"))
        print(("PASS" if ok else "FAIL") + f" {mode}/no-dupes")
    except Exception as exc:
        results.append((f"{mode}/no-dupes", False, repr(exc)))
        print(f"FAIL {mode}/no-dupes: {exc!r}")


async def _count_history(channel) -> int:
    n = 0
    async for _m in channel.history(limit=50):
        n += 1
    return n


async def _run(args) -> int:
    token = os.environ.get("QT2_SMOKE_TOKEN")
    guild_id = int(os.environ.get("QT2_SMOKE_GUILD_ID", "0") or 0)
    channel_id = int(os.environ.get("QT2_SMOKE_CHANNEL_ID", "0") or 0)
    if not token:
        print("FAIL: QT2_SMOKE_TOKEN не задан (DISCORD_TOKEN fallback "
              "запрещён — только staging token)")
        return 1
    if not guild_id or not channel_id:
        print("FAIL: обязательны QT2_SMOKE_GUILD_ID и "
              "QT2_SMOKE_CHANNEL_ID (staging allowlist)")
        return 1

    media_dir = Path(args.media_dir) if args.media_dir else \
        Path(tempfile.mkdtemp(prefix="qt2smoke_"))
    try:
        files = generate_media(media_dir)
    except Exception as exc:
        print(f"FAIL: media generation: {exc!r}")
        return 1
    _write_html(files["smoke/html1"])

    kind_map = {".png": "image", ".gif": "image", ".wav": "audio",
                ".mp4": "video", ".html": "text"}
    mime_map = {".png": "image/png", ".gif": "image/gif",
                ".wav": "audio/wav", ".mp4": "video/mp4",
                ".html": "text/html"}
    media: dict[str, R.PreparedMedia] = {}
    for key, path in files.items():
        if not path.exists():
            print(f"FAIL: media missing {path}")
            return 1
        ext = path.suffix.lower()
        media[key] = R.PreparedMedia(
            asset_key=key, path=path, filename=path.name,
            mime=mime_map.get(ext, ""), kind=kind_map.get(ext, "image"),
            size=path.stat().st_size)

    intents = discord.Intents.none()
    client = discord.Client(intents=intents)
    results: list[tuple[str, bool, str]] = []
    cleanup: list[R.StepPublication] = []
    cleanup_errors: list[str] = []
    modes = ["cv2"] if args.classic_only else \
        (["classic"] if args.cv2_only else ["cv2", "classic"])
    only = set(args.only) if args.only else None

    @client.event
    async def on_ready():
        try:
            channel = client.get_channel(channel_id)
            if channel is None:
                channel = await client.fetch_channel(channel_id)
            guild = getattr(channel, "guild", None)
            if guild is None or int(guild.id) != guild_id:
                results.append(("allowlist", False,
                                (f"channel {channel_id} not in guild "
                                 f"{guild_id}")))
                print("FAIL allowlist: channel outside staging guild")
                return
            for mode in modes:
                await _run_mode(mode, only, media, channel,
                                results, cleanup)
        finally:
            if not args.keep:
                for rend, pub in cleanup:
                    try:
                        await pub.handle(rend, channel).delete_all()
                    except Exception as exc:
                        cleanup_errors.append(repr(exc))
                        print(f"cleanup warn: {exc!r}")
            await client.close()

    await client.start(token)
    failed = [r for r in results if not r[1]]
    total = len(results)
    print(f"\n{total - len(failed)}/{total} checks PASS")
    for name, ok, err in failed:
        print(f"  FAIL {name}: {err}")
    if cleanup_errors:
        print(f"CLEANUP FAILURES: {cleanup_errors}")
    if total == 0:
        print("FAIL: ноль выполненных сценариев — не PASS")
        return 1
    if failed or cleanup_errors:
        return 1
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true",
                    help="не удалять опубликованные сообщения")
    ap.add_argument("--cv2-only", action="store_true")
    ap.add_argument("--classic-only", action="store_true")
    ap.add_argument("--media-dir", default="")
    ap.add_argument("--only", nargs="*", default=None,
                    help="только перечисленные сценарии")
    args = ap.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
