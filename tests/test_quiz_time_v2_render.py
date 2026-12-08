"""Quiz Time V2 Universal Renderer tests (hardening pass).

Реальные классы discord.py 2.7.1 (Messageable.send → handle_message_parameters
→ MultipartParameters → Message); mock только HTTP transport
(FakeHTTP.state.http). Проверяем payload_json/multipart, attachments
metadata, CV2 components, empty text, multi-image, audio/video,
update timer, fallback, partial failure, durable publish journal
(Agent 06 seam), reconcile-only ambiguous path, lossless classic
fallback, filename integrity и PhaseRenderer adapter (Agent 04).
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
from datetime import UTC, datetime
from types import SimpleNamespace

import discord
import pytest

from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import render as R

CHANNEL_ID = 555000111222333444
BOT_ID = 999888777666555444


# ------------------------------------------------------- fake transport

class _FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status
        self.reason = None


def _http_exc(status: int) -> discord.HTTPException:
    return discord.HTTPException(
        _FakeResponse(status), {"message": "fake", "code": 0})


def _msg_data(mid: int, payload: dict, files: list) -> dict:
    attachments = []
    for i, f in enumerate(files or []):
        attachments.append({
            "id": str(7000 + i),
            "filename": f.filename,
            "size": 1,
            "url": f"https://cdn.example/{f.filename}",
            "proxy_url": f"https://cdn.example/{f.filename}",
        })
    for a in payload.get("attachments") or []:
        if isinstance(a, dict) and a.get("id") is not None:
            attachments.append({
                "id": str(a.get("id")),
                "filename": a.get("filename", "file.bin"),
                "size": 1,
                "url": f"https://cdn.example/{a.get('filename')}",
                "proxy_url": f"https://cdn.example/{a.get('filename')}",
            })
    return {
        "id": str(mid),
        "channel_id": str(CHANNEL_ID),
        "author": {"id": str(BOT_ID), "username": "qt2bot",
                   "discriminator": "0000", "avatar": None, "bot": True},
        "content": payload.get("content") or "",
        "timestamp": datetime.now(UTC).isoformat(),
        "edited_timestamp": None,
        "tts": False,
        "mention_everyone": False,
        "mentions": [],
        "mention_roles": [],
        "attachments": attachments,
        "embeds": payload.get("embeds") or [],
        "components": payload.get("components") or [],
        "nonce": payload.get("nonce"),
        "pinned": False,
        "type": 0,
        "flags": payload.get("flags") or 0,
    }


class FakeHTTP:
    """Минимальный транспорт: записывает send/edit, отдаёт history."""

    def __init__(self) -> None:
        self.sends: list[dict] = []
        self.edits: list[dict] = []
        self.deleted: list[int] = []
        self.messages: list[dict] = []   # message data, oldest first
        self._next_id = 1000
        self.send_hook = None            # (call_no, params) -> exc|None
        self.edit_hook = None
        self.fail_history = False

    def _payload(self, params) -> dict:
        if params.multipart:
            for part in params.multipart:
                if part.get("name") == "payload_json":
                    return json.loads(part["value"])
        return dict(params.payload or {})

    async def send_message(self, channel_id, *, params):
        call_no = len(self.sends)
        self.sends.append({"params": params,
                           "payload": self._payload(params)})
        if self.send_hook is not None:
            hook = self.send_hook(call_no, params)
            if inspect.isawaitable(hook):
                hook = await hook
            if isinstance(hook, BaseException):
                # ambiguous case: сообщение могло уже уйти — `_landed`
                # помечает, что Discord его реально сохранил.
                if getattr(hook, "_landed", False):
                    self._store(params)
                raise hook
        self._store(params)
        return self.messages[-1]

    def _store(self, params) -> None:
        self._next_id += 1
        self.messages.append(_msg_data(self._next_id,
                                       self._payload(params),
                                       params.files or []))

    async def edit_message(self, channel_id, message_id, *, params):
        self.edits.append({"message_id": int(message_id),
                           "params": params,
                           "payload": self._payload(params)})
        if self.edit_hook is not None:
            hook = self.edit_hook(int(message_id), params)
            if inspect.isawaitable(hook):
                hook = await hook
            if isinstance(hook, BaseException):
                raise hook
        for m in reversed(self.messages):
            if int(m["id"]) == int(message_id):
                return _msg_data(int(message_id), self._payload(params),
                                 params.files or [])
        return _msg_data(int(message_id), self._payload(params),
                         params.files or [])

    async def logs_from(self, channel_id, limit, before=None, after=None,
                        around=None):
        if self.fail_history:
            raise RuntimeError("history unavailable")
        # Discord возвращает newest-first
        return list(reversed(self.messages))[: int(limit)]

    async def delete_message(self, channel_id, message_id, *, reason=None):
        self.deleted.append(int(message_id))
        self.messages = [m for m in self.messages
                         if int(m["id"]) != int(message_id)]

    async def get_message(self, channel_id, message_id):
        for m in self.messages:
            if int(m["id"]) == int(message_id):
                return m
        raise _http_exc(404)


class FakeState:
    def __init__(self, http: FakeHTTP, *, self_id: int | None = BOT_ID
                 ) -> None:
        self.http = http
        self.allowed_mentions = discord.AllowedMentions.none()
        self.self_id = self_id
        self._users: dict[int, discord.User] = {}
        self._messages: dict[int, discord.Message] = {}
        self._views = {}

    def create_user(self, data):
        return self.store_user(data)

    def store_user(self, data, *, cache: bool = True):
        uid = int(data["id"])
        if cache and uid in self._users:
            return self._users[uid]
        user = discord.User(state=self, data=data)
        if cache:
            self._users[uid] = user
        return user

    def get_user(self, uid):
        return self._users.get(int(uid))

    def _get_guild(self, guild_id):
        return None

    def _get_message(self, msg_id):
        return self._messages.get(int(msg_id)) if msg_id else None

    def create_message(self, *, channel, data):
        msg = discord.Message(state=self, channel=channel, data=data)
        self._messages[msg.id] = msg
        return msg

    def store_view(self, view, message_id=None):
        pass

    def prevent_view_updates_for(self, message_id):
        return None


class FakeChannel(discord.abc.Messageable):
    def __init__(self, state: FakeState, channel_id: int = CHANNEL_ID):
        self._state = state
        self.id = channel_id
        self.guild = None

    async def _get_channel(self):
        return self


def make_channel(http: FakeHTTP | None = None, *,
                 self_id: int | None = BOT_ID):
    http = http or FakeHTTP()
    state = FakeState(http, self_id=self_id)
    return FakeChannel(state), http


# ------------------------------------------------------------- helpers

def _png_bytes() -> bytes:
    import struct
    import zlib

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", idat) + chunk(b"IEND", b""))


def _media(asset_key: str, *, kind=C.ItemKind.IMAGE, filename="",
           mime="image/png", data: bytes | None = None
           ) -> R.PreparedMedia:
    return R.PreparedMedia(asset_key=asset_key, filename=filename,
                           mime=mime, kind=kind,
                           data=data if data is not None else _png_bytes())


def _text_plan(text: str = "Что изображено на картинке?",
               *, phase=C.PhaseKind.QUESTION, step=0, steps=1,
               items=None, idem=None, **kw) -> C.RenderPlan:
    if items is None:
        items = (C.ContentItem(kind=C.ItemKind.TEXT, value=text),)
    phase_tag = "a" if phase is C.PhaseKind.ANSWER else "q"
    return C.RenderPlan(
        question_key="pkg1#3", phase=phase, phase_index=0,
        step_index=step, steps_total=steps, items=tuple(items),
        duration_ms=30000, deadline_ms=1800000000000,
        idempotency_key=idem or f"qt2:s1:r1:pkg1#3:{phase_tag}:{step}:1",
        **kw)


def _ctx(**kw) -> R.RenderContext:
    base = {"question_number": 3, "total_questions": 20,
            "theme_name": "Кино и сериалы",
            "deadline_ts": 1800000000.0,
            "generation": 1, "session_id": "s1", "round_id": "r1"}
    base.update(kw)
    return R.RenderContext(**base)


def _journal() -> R.InMemoryPublishJournal:
    return R.InMemoryPublishJournal()


def _renderer(**kw) -> R.QuizTimeRenderer:
    kw.setdefault("prefer_components", True)
    return R.QuizTimeRenderer(**kw)


def _components(payload: dict) -> list:
    return payload.get("components") or []


def _walk_components(node, out=None):
    out = out if out is not None else []
    if isinstance(node, dict):
        out.append(node)
        for v in node.values():
            _walk_components(v, out)
    elif isinstance(node, list):
        for v in node:
            _walk_components(v, out)
    return out


def _all_texts(payload: dict) -> str:
    return "\n".join(
        str(c.get("content", "")) for c in _walk_components(payload)
        if c.get("type") == 10)  # ComponentType.text_display


def _answer_plan(text="Город на Неве?", display="Москва", **kw):
    return _text_plan(
        text, phase=C.PhaseKind.ANSWER,
        reveal=C.AnswerReveal(display_text=display), **kw)


# =============================================================== tests

class TestCompile:
    @pytest.mark.asyncio
    async def test_text_only_plan(self):
        r = _renderer()
        comp = await r.compile(_text_plan(), context=_ctx())
        assert len(comp.drafts) == 1
        d = comp.drafts[0]
        assert d.is_first and d.is_last
        assert d.atoms[0][0] == "text"
        assert "Что изображено" in d.atoms[0][1]

    @pytest.mark.asyncio
    async def test_empty_text_items_produce_no_draft(self):
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="   \n  "),))
        r = _renderer()
        comp = await r.compile(plan, context=_ctx())
        assert comp.drafts == ()

    @pytest.mark.asyncio
    async def test_rejects_question_ir(self):
        r = _renderer()
        with pytest.raises(TypeError):
            await r.compile(object())  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_rejects_private_keys(self):
        plan = _text_plan()
        object.__setattr__(plan, "extra", {"answer": "secret"})
        r = _renderer()
        with pytest.raises(C.V2Error):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_answer_phase_requires_reveal(self):
        plan = _text_plan(phase=C.PhaseKind.ANSWER)
        r = _renderer()
        with pytest.raises(C.UnsupportedScenario):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_reveal_rejected_outside_answer(self):
        plan = _text_plan(reveal=C.AnswerReveal(display_text="42"))
        r = _renderer()
        with pytest.raises(C.V2Error):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_media_without_resolver_fails(self):
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.png",
                          asset_key="k1"),))
        r = _renderer()
        with pytest.raises(C.AssetNotReady):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_missing_asset_fails(self):
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.png",
                          asset_key="k1"),))
        r = _renderer(assets={})
        with pytest.raises(C.AssetNotReady):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_external_url_media_rejected(self):
        """P0.2: внешние непроверенные медиа не публикуются
        напрямую — explicit failure, не silent pass."""
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE,
                          value="https://x.test/a.png"),))
        r = _renderer()
        with pytest.raises(C.AssetNotReady):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_html_unprepared_fails(self):
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.HTML, value="<b>x</b>"),))
        r = _renderer()
        with pytest.raises(C.AssetNotReady):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_html_prepared_fenced(self):
        media = {"h1": R.PreparedMedia(
            asset_key="h1", filename="task.html", mime="text/html",
            kind="text", data=b"<p>task</p>")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.HTML, value="task.html",
                          asset_key="h1"),))
        r = _renderer(assets=media)
        comp = await r.compile(plan, context=_ctx())
        text = comp.drafts[0].atoms[0][1]
        assert "```html" in text and "<p>task</p>" in text


class TestPlanAwareAssets:
    """P0.3: canonical attachments_for_plan(RenderPlan) seam."""

    @pytest.mark.asyncio
    async def test_sync_attachments_for_plan(self):
        class Resolver:
            def attachments_for_plan(self, plan):
                return [_media("k1", filename="a.png")]

        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.png",
                          asset_key="k1"),))
        r = _renderer(assets=Resolver())
        pub_plan = await r.compile(plan, context=_ctx())
        assert pub_plan.drafts[0].attachment_count == 1

    @pytest.mark.asyncio
    async def test_async_attachments_for_plan(self):
        class Resolver:
            async def attachments_for_plan(self, plan):
                return [_media("k1", filename="a.png")]

        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.png",
                          asset_key="k1"),))
        r = _renderer(assets=Resolver())
        comp = await r.compile(plan, context=_ctx())
        assert comp.drafts[0].attachment_count == 1

    @pytest.mark.asyncio
    async def test_member_keys_composition_suppresses_members(self):
        """image+audio -> MP4 композиция: member-элементы не
        отображаются повторно, файл ставится один раз как video."""
        comp_media = R.PreparedMedia(
            asset_key="av:pkg1#3:q:0", filename="mix.mp4",
            mime="video/mp4", kind="video", data=b"ftypfake",
            member_keys=("k1", "k2"))

        class Resolver:
            def attachments_for_plan(self, plan):
                return [comp_media]

        items = (
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.png",
                          asset_key="k1"),
            C.ContentItem(kind=C.ItemKind.AUDIO, value="b.mp3",
                          asset_key="k2"),
        )
        plan = _text_plan(items=items)
        r = _renderer(assets=Resolver())
        comp = await r.compile(plan, context=_ctx())
        d = comp.drafts[0]
        assert d.attachment_count == 1
        slot = d.atoms[-1][1]
        assert slot.kind == "video"
        assert slot.prepared.asset_key == "av:pkg1#3:q:0"

    @pytest.mark.asyncio
    async def test_leases_held_during_publish(self):
        leased = []

        class Resolver:
            def __init__(self):
                self.active = 0

            def attachments_for_plan(self, plan):
                return [_media("k1", filename="a.png")]

            def leases(self, keys):
                leased.append(tuple(keys))
                return _NullCM()

        class _NullCM:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.png",
                          asset_key="k1"),))
        channel, _http = make_channel()
        r = _renderer(assets=Resolver())
        await r.publish_phase(channel, plan, context=_ctx())
        assert leased == [("k1",)]


class TestPublishTextOnly:
    @pytest.mark.asyncio
    async def test_text_only_message(self):
        channel, http = make_channel()
        r = _renderer()
        pub = await r.publish_phase(channel, _text_plan(),
                                    context=_ctx())
        assert len(pub.receipt.messages) == 1
        assert pub.receipt.step_index == 0
        assert pub.message_ids == (1001,)
        payload = http.sends[0]["payload"]
        texts = _all_texts(payload)
        assert "Вопрос 3/20" in texts
        assert "Кино и сериалы" in texts
        assert "Что изображено" in texts
        assert "Макс. очков `1000`" in texts
        assert "<t:1800000000:R>" in texts
        # Single-message модель: инструкция «Отвечайте…» не
        # публикуется в карточке вопроса (окно открывается после
        # publish; лишний текст не нужен).
        assert "Отвечайте обычным сообщением" not in texts
        nonce = payload.get("nonce")
        assert nonce and len(str(nonce)) <= 25
        assert payload.get("flags", 0) & 32768 or \
            any(c.get("type") == 17 for c in _walk_components(payload))

    @pytest.mark.asyncio
    async def test_allowed_mentions_none(self):
        channel, http = make_channel()
        r = _renderer()
        await r.publish_phase(channel, _text_plan(), context=_ctx())
        payload = http.sends[0]["payload"]
        am = payload.get("allowed_mentions") or {}
        assert am.get("parse") in ([], None) or not am.get("parse")

    @pytest.mark.asyncio
    async def test_generation_zero_rejected(self):
        channel, http = make_channel()
        r = _renderer()
        with pytest.raises(C.PreflightFailed):
            await r.publish_phase(channel, _text_plan(),
                                  context=_ctx(generation=0))
        assert not http.sends


class TestMedia:
    @pytest.mark.asyncio
    async def test_single_image_multipart(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="Photo One.PNG")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="Что на фото?"),
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.png",
                          asset_key="k1"),
        ))
        r = _renderer(assets=media)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        params = http.sends[0]["params"]
        names = [p.get("name") for p in params.multipart]
        assert "payload_json" in names
        assert any(n.startswith("files[") for n in names)
        payload = http.sends[0]["payload"]
        file_names = [f.filename for f in params.files]
        assert len(file_names) == 1
        # обезличенное имя: ASCII, lowercase ext, без оригинала
        assert re.fullmatch(r"media-[0-9a-f]{10}\.png",
                            file_names[0])
        assert "Photo" not in file_names[0]
        blob = json.dumps(payload, ensure_ascii=False)
        assert f"attachment://{file_names[0]}" in blob
        assert any(c.get("type") == 12
                   for c in _walk_components(payload))
        assert pub.receipt.messages[0].content_kind == "mixed"

    @pytest.mark.asyncio
    async def test_multiple_images_one_gallery(self):
        channel, http = make_channel()
        media = {f"k{i}": _media(f"k{i}", filename=f"img{i}.png")
                 for i in range(4)}
        items = [C.ContentItem(kind=C.ItemKind.TEXT,
                               value="Выберите все")]
        items += [C.ContentItem(kind=C.ItemKind.IMAGE, value=f"{i}.png",
                                asset_key=f"k{i}",
                                parallel_group="g1")
                  for i in range(4)]
        plan = _text_plan(items=tuple(items), steps=1)
        r = _renderer(assets=media)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        assert len(pub.messages) == 1
        payload = http.sends[0]["payload"]
        comps = _walk_components(payload)
        galleries = [c for c in comps if c.get("type") == 12]
        assert len(galleries) == 1
        items_in_gallery = galleries[0].get("items") or \
            galleries[0].get("media_gallery", {}).get("items") or []
        assert len(items_in_gallery) == 4

    @pytest.mark.asyncio
    async def test_audio_forces_classic_attachments(self):
        """Hybrid Renderer: audio не имеет native CV2 player —
        payload уходит в classic embed+attachments (native inline
        players), CV2 File components (download-only) не
        используются."""
        channel, http = make_channel()
        media = {
            "ka": _media("ka", kind=C.ItemKind.AUDIO, filename="clip.mp3",
                         mime="audio/mpeg", data=b"ID3fake"),
            "kv": _media("kv", kind=C.ItemKind.VIDEO, filename="mov.MP4",
                         mime="video/mp4", data=b"ftypfake"),
        }
        items = (
            C.ContentItem(kind=C.ItemKind.AUDIO, value="a.mp3",
                          asset_key="ka"),
            C.ContentItem(kind=C.ItemKind.VIDEO, value="v.mp4",
                          asset_key="kv"),
        )
        plan = _text_plan(items=items)
        r = _renderer(assets=media)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        payloads = [s["payload"] for s in http.sends]
        assert len(payloads) == 1
        file_names = [f.filename for f in http.sends[0]["params"].files]
        assert len(file_names) == 2
        assert all(re.fullmatch(r"media-[0-9a-f]{10}\.[a-z0-9]+",
                                n) for n in file_names)
        # classic: embed + native attachments (inline players)
        assert payloads[0].get("embeds")
        assert payloads[0].get("attachments")
        # Никаких CV2 File components (type=13) — download-only
        # запрещён для playback media.
        file_comps = [c for c in _walk_components(payloads[0])
                      if c.get("type") == 13]
        assert not file_comps
        assert len(pub.receipt.messages) == 1
        # payload_kind зафиксирован в compilation/publication plan
        comp = await r.compile(plan, context=_ctx(), assets=media)
        assert comp.payload_kind == "classic"

    @pytest.mark.asyncio
    async def test_sequential_steps_are_separate_messages(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="hint1.png")}
        r = _renderer(assets=media)
        step0 = _text_plan(
            step=0, steps=2,
            items=(C.ContentItem(kind=C.ItemKind.TEXT, value="Шаг 1"),))
        step1 = _text_plan(
            step=1, steps=2,
            items=(C.ContentItem(kind=C.ItemKind.IMAGE, value="h.png",
                                 asset_key="k1"),))
        p0 = await r.publish_phase(channel, step0, context=_ctx())
        p1 = await r.publish_phase(channel, step1, context=_ctx())
        assert len(http.sends) == 2
        texts0 = _all_texts(http.sends[0]["payload"])
        texts1 = _all_texts(http.sends[1]["payload"])
        assert "шаг 1/2" in texts0 and "шаг 2/2" in texts1
        assert p0.receipt.step_index == 0
        assert p1.receipt.step_index == 1

    @pytest.mark.asyncio
    async def test_media_only_question(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="only.png")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="x.png",
                          asset_key="k1"),), text="")
        r = _renderer(assets=media)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        assert len(pub.messages) == 1
        comps = _walk_components(http.sends[0]["payload"])
        for c in comps:
            if c.get("type") == 10:
                assert (c.get("content") or "").strip()

    @pytest.mark.asyncio
    async def test_replic_compact(self):
        channel, http = make_channel()
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="Ведущий говорит",
                          placement=C.Placement.REPLIC),), steps=1)
        r = _renderer()
        await r.publish_phase(channel, plan, context=_ctx())
        texts = _all_texts(http.sends[0]["payload"])
        assert "Ведущий говорит" in texts
        assert "Отвечайте обычным сообщением" not in texts


class TestAnswerPhase:
    @pytest.mark.asyncio
    async def test_answer_reveal_rendered(self):
        channel, http = make_channel()
        plan = _answer_plan()
        r = _renderer()
        await r.publish_phase(channel, plan, context=_ctx())
        texts = _all_texts(http.sends[0]["payload"])
        assert "**Ответ:** Москва" in texts
        assert "Ответ" in texts  # header


class TestDurablePublish:
    """P0.1: publication intents + atomic claims + per-message
    receipts (Agent 06 seam)."""

    @pytest.mark.asyncio
    async def test_full_flow_journal_published(self):
        channel, http = make_channel()
        journal = _journal()
        r = _renderer(publish_journal=journal)
        pub = await r.publish_phase(channel, _text_plan(),
                                    context=_ctx())
        assert len(http.sends) == 1
        ev = await journal.publish_event(plan_idem(pub))
        assert ev["state"] == "published"
        rows = await journal.publish_event_messages(plan_idem(pub))
        assert len(rows) == 1
        assert rows[0]["state"] == "published"
        assert int(rows[0]["message_id"]) == pub.message_ids[0]
        assert int(rows[0]["channel_id"]) == CHANNEL_ID
        assert ev["generation"] == 1

    @pytest.mark.asyncio
    async def test_replay_returns_receipt_no_resend(self):
        channel, http = make_channel()
        journal = _journal()
        r = _renderer(publish_journal=journal)
        plan = _text_plan()
        p1 = await r.publish_phase(channel, plan, context=_ctx())
        p2 = await r.publish_phase(channel, plan, context=_ctx())
        assert len(http.sends) == 1
        assert p2.message_ids == p1.message_ids
        assert p2.receipt.idempotency_key == p1.receipt.idempotency_key

    @pytest.mark.asyncio
    async def test_concurrent_duplicate_single_send(self):
        channel, http = make_channel()
        journal = _journal()
        r = _renderer(publish_journal=journal)
        plan = _text_plan()
        p1, p2 = await asyncio.gather(
            r.publish_phase(channel, plan, context=_ctx()),
            r.publish_phase(channel, plan, context=_ctx()))
        assert len(http.sends) == 1
        assert p1.message_ids == p2.message_ids

    @pytest.mark.asyncio
    async def test_ambiguous_landed_reconciles(self):
        http = FakeHTTP()
        state = {"done": False}

        def hook(call_no, params):
            if not state["done"]:
                state["done"] = True
                exc = TimeoutError("ambiguous")
                exc._landed = True
                return exc
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        journal = _journal()
        r = _renderer(publish_journal=journal)
        pub = await r.publish_phase(channel, _text_plan(),
                                    context=_ctx())
        assert len(http.sends) == 1
        ev = await journal.publish_event(plan_idem(pub))
        assert ev["state"] == "published"

    @pytest.mark.asyncio
    async def test_ambiguous_not_landed_aborts_no_resend(self):
        http = FakeHTTP()
        state = {"done": False}

        def hook(call_no, params):
            if not state["done"]:
                state["done"] = True
                return TimeoutError("ambiguous")
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        journal = _journal()
        r = _renderer(publish_journal=journal)
        with pytest.raises(R.PartialPublishError) as ei:
            await r.publish_phase(channel, _text_plan(),
                                  context=_ctx())
        assert ei.value.ambiguous is True
        assert len(http.sends) == 1     # НИКАКОГО blind resend
        ev = await journal.publish_event(_text_plan().idempotency_key)
        assert ev["state"] == "unknown"
        rows = await journal.publish_event_messages(
            _text_plan().idempotency_key)
        assert rows[0]["state"] == "unknown"
        # повторный publish — reconcile-only, send не повторяется
        with pytest.raises(C.PublishFailed):
            await r.publish_phase(channel, _text_plan(),
                                  context=_ctx())
        assert len(http.sends) == 1

    @pytest.mark.asyncio
    async def test_partial_keeps_real_ids_and_blocks_resend(self):
        http = FakeHTTP()

        def hook(call_no, params):
            if call_no == 1:
                return _http_exc(400)
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        journal = _journal()
        r = _renderer(publish_journal=journal,
                      prefer_components=False, auto_fallback=False)
        long_text = "Абзац. " * 900
        plan = _text_plan(long_text)
        with pytest.raises(R.PartialPublishError) as ei:
            await r.publish_phase(channel, plan, context=_ctx())
        err = ei.value
        assert err.failed_index == 1
        assert len(err.sent) == 1
        assert err.sent[0].message_id == 1001
        # per-message receipts: msg0 published с реальным id
        rows = await journal.publish_event_messages(
            plan.idempotency_key)
        states = {int(r["ordinal"]): r["state"] for r in rows}
        assert states[0] == "published"
        assert states[1] == "failed"
        pub_rows = [r for r in rows if r["state"] == "published"]
        assert int(pub_rows[0]["message_id"]) == 1001
        # retry: event остаётся resumable — msgs 'intent'/'failed'
        # никогда не были ambiguous, resume безопасен. msg0 НЕ
        # переотправляется (receipt сохранён), остальные догоняются.
        pub2 = await r.publish_phase(channel, plan, context=_ctx())
        assert pub2.message_ids[0] == 1001
        assert len(pub2.message_ids) == len(pub2.messages)
        # sends: 2 первоначальных + 2 догона (draft0 не переотправлен)
        assert len(http.sends) == 4
        ev = await journal.publish_event(plan.idempotency_key)
        assert ev["state"] == "published"

    @pytest.mark.asyncio
    async def test_crash_resume_via_sending_state(self):
        """Crash после send, до receipt: event 'sending', msg 'sending'.
        Resume находит сообщение по nonce — реального дубля нет."""
        http = FakeHTTP()
        channel, _ = make_channel(http)
        journal = _journal()

        class FlakyReceipt:
            def __init__(self, inner):
                self.inner = inner
                self.failed = False

            def __getattr__(self, name):
                return getattr(self.inner, name)

            async def record_message_receipt(self, *a, **kw):
                if not self.failed:
                    self.failed = True
                    raise RuntimeError("crash before receipt")
                return await self.inner.record_message_receipt(
                    *a, **kw)

        flaky = FlakyReceipt(journal)
        r = _renderer(publish_journal=flaky)
        plan = _text_plan()
        with pytest.raises(RuntimeError):
            await r.publish_phase(channel, plan, context=_ctx())
        assert len(http.sends) == 1
        ev = await journal.publish_event(plan.idempotency_key)
        assert ev["state"] == "sending"
        # resume: тот же renderer с чистым journal
        r2 = _renderer(publish_journal=journal)
        pub = await r2.publish_phase(channel, plan, context=_ctx())
        # send НЕ повторялся — reconcile нашёл msg по nonce
        assert len(http.sends) == 1
        assert pub.message_ids == (1001,)
        ev = await journal.publish_event(plan.idempotency_key)
        assert ev["state"] == "published"

    @pytest.mark.asyncio
    async def test_payload_identity_conflict(self):
        channel, http = make_channel()
        journal = _journal()
        r = _renderer(publish_journal=journal)
        await r.publish_phase(channel, _text_plan("первый"),
                              context=_ctx(idempotency_key="K1"))
        # тот же idem, другой payload -> conflict, не resend
        with pytest.raises(C.V2Error):
            await r.publish_phase(channel, _text_plan("другой"),
                                  context=_ctx(idempotency_key="K1"))
        assert len(http.sends) == 1

    @pytest.mark.asyncio
    async def test_requires_session_and_round(self):
        channel, http = make_channel()
        r = _renderer(publish_journal=_journal())
        with pytest.raises(C.PreflightFailed):
            await r.publish_phase(
                channel, _text_plan(),
                context=_ctx(session_id=""))
        assert not http.sends

    @pytest.mark.asyncio
    async def test_foreign_nonce_not_accepted(self):
        """Nonce от чужого автора не считается подтверждением."""
        http = FakeHTTP()
        channel, _ = make_channel(http)
        journal = _journal()
        r = _renderer(publish_journal=journal)
        plan = _text_plan()
        # подсовываем чужое сообщение с нашим будущим nonce
        nonce = R._nonce(plan.idempotency_key, 0)
        http.messages.append(_msg_data(
            4242, {"nonce": nonce, "content": "fake"}, []))
        http.messages[-1]["author"]["id"] = "111"
        # ambiguous send не приземлился -> reconcile видит чужой
        # nonce, но отвергает по автору -> abort без resend
        state = {"done": False}

        def hook(call_no, params):
            if not state["done"]:
                state["done"] = True
                return TimeoutError("ambiguous")
            return None

        http.send_hook = hook
        with pytest.raises(R.PartialPublishError):
            await r.publish_phase(channel, plan, context=_ctx())
        assert len(http.sends) == 1


def plan_idem(pub: R.StepPublication) -> str:
    return pub.receipt.idempotency_key


class TestVolatileDedupe:
    """Режим без journal: nonce-dedupe по истории, fail-closed."""

    @pytest.mark.asyncio
    async def test_dedupe_same_key(self):
        channel, http = make_channel()
        r = _renderer()
        plan = _text_plan()
        p1 = await r.publish_phase(channel, plan, context=_ctx())
        p2 = await r.publish_phase(channel, plan, context=_ctx())
        assert len(http.sends) == 1
        assert p2.message_ids == p1.message_ids

    @pytest.mark.asyncio
    async def test_history_failure_blocks_send(self):
        http = FakeHTTP()
        http.fail_history = True
        channel, _ = make_channel(http)
        r = _renderer()
        with pytest.raises(C.PublishFailed):
            await r.publish_phase(channel, _text_plan(),
                                  context=_ctx())
        assert not http.sends

    @pytest.mark.asyncio
    async def test_unknown_bot_identity_blocks_send(self):
        http = FakeHTTP()
        channel, _ = make_channel(http, self_id=None)
        r = _renderer()
        with pytest.raises(C.PublishFailed):
            await r.publish_phase(channel, _text_plan(),
                                  context=_ctx())
        assert not http.sends

    @pytest.mark.asyncio
    async def test_ambiguous_timeout_no_blind_resend(self):
        http = FakeHTTP()
        state = {"done": False}

        def hook(call_no, params):
            if not state["done"]:
                state["done"] = True
                return TimeoutError("ambiguous")
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        r = _renderer()
        with pytest.raises(R.PartialPublishError) as ei:
            await r.publish_phase(channel, _text_plan(),
                                  context=_ctx())
        assert ei.value.ambiguous is True
        assert len(http.sends) == 1

    @pytest.mark.asyncio
    async def test_ambiguous_timeout_landed_reconciles(self):
        http = FakeHTTP()
        state = {"done": False}

        def hook(call_no, params):
            if not state["done"]:
                state["done"] = True
                exc = TimeoutError("ambiguous")
                exc._landed = True
                return exc
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        r = _renderer()
        pub = await r.publish_phase(channel, _text_plan(),
                                    context=_ctx())
        assert len(http.sends) == 1
        assert len(pub.messages) == 1


class TestFallback:
    @pytest.mark.asyncio
    async def test_components_rejected_falls_back_to_embed(self):
        http = FakeHTTP()

        def hook(call_no, params):
            if call_no == 0:
                return _http_exc(400)
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        r = _renderer()
        pub = await r.publish_phase(channel, _text_plan(),
                                    context=_ctx())
        assert len(pub.messages) == 1
        assert http.sends[0]["payload"].get("components")
        second = http.sends[1]["payload"]
        assert second.get("embeds"), "fallback не classic embed"
        assert not second.get("components")

    @pytest.mark.asyncio
    async def test_refresh_uses_actual_mode_after_fallback(self):
        http = FakeHTTP()

        def hook(call_no, params):
            if call_no == 0:
                return _http_exc(400)
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        long_text = "Абзац. " * 900
        r = _renderer()
        pub = await r.publish_phase(
            channel, _text_plan(long_text), context=_ctx())
        assert len(pub.messages) >= 2
        assert http.sends[1]["payload"].get("embeds")
        assert http.sends[2]["payload"].get("components")
        await pub.handle(r, channel).update_timer(
            deadline_ts=1800000060.0)
        first_edit = http.edits[0]["payload"]
        second_edit = http.edits[1]["payload"]
        assert first_edit.get("embeds")
        assert second_edit.get("components")

    @pytest.mark.asyncio
    async def test_definite_error_no_fallback_when_disabled(self):
        http = FakeHTTP()
        http.send_hook = lambda n, p: _http_exc(403)
        channel, _ = make_channel(http)
        r = _renderer(auto_fallback=False)
        with pytest.raises(R.PartialPublishError):
            await r.publish_phase(channel, _text_plan(),
                                  context=_ctx())


class TestClassicLossless:
    """P0.2: classic fallback компилируется отдельно и сохраняет
    весь обязательный контент."""

    @pytest.mark.asyncio
    async def test_classic_preserves_text_and_all_media(self):
        channel, http = make_channel()
        media = {
            "ki": _media("ki", filename="a.png", mime="image/png"),
            "ka": _media("ka", kind=C.ItemKind.AUDIO,
                         filename="b.mp3", mime="audio/mpeg",
                         data=b"ID3"),
            "kv": _media("kv", kind=C.ItemKind.VIDEO,
                         filename="c.mp4", mime="video/mp4",
                         data=b"ftyp"),
        }
        items = (
            C.ContentItem(kind=C.ItemKind.TEXT, value="Первая часть"),
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.png",
                          asset_key="ki"),
            C.ContentItem(kind=C.ItemKind.TEXT, value="Вторая часть"),
            C.ContentItem(kind=C.ItemKind.AUDIO, value="b.mp3",
                          asset_key="ka"),
            C.ContentItem(kind=C.ItemKind.VIDEO, value="c.mp4",
                          asset_key="kv"),
        )
        plan = _text_plan(items=items)
        r = _renderer(assets=media, prefer_components=False)
        await r.publish_phase(channel, plan, context=_ctx())
        payload = http.sends[0]["payload"]
        assert not payload.get("components")
        embed = payload["embeds"][0]
        desc = embed.get("description") or ""
        assert "Первая часть" in desc
        assert "Вторая часть" in desc
        # все 3 файла загружены, порядок = порядок atoms
        file_names = [f.filename for f in http.sends[0]["params"].files]
        assert len(file_names) == 3
        # первый image — embed image по attachment://
        assert (embed.get("image") or {}).get("url", "").startswith(
            "attachment://")

    @pytest.mark.asyncio
    async def test_classic_multi_image_all_uploaded(self):
        channel, http = make_channel()
        media = {f"k{i}": _media(f"k{i}", filename=f"{i}.png")
                 for i in range(3)}
        items = tuple(
            C.ContentItem(kind=C.ItemKind.IMAGE, value=f"{i}.png",
                          asset_key=f"k{i}") for i in range(3))
        plan = _text_plan(items=items)
        r = _renderer(assets=media, prefer_components=False)
        await r.publish_phase(channel, plan, context=_ctx())
        files = http.sends[0]["params"].files
        assert len(files) == 3
        embed = http.sends[0]["payload"]["embeds"][0]
        assert (embed.get("image") or {}).get("url", "").startswith(
            "attachment://")

    @pytest.mark.asyncio
    async def test_fallback_payload_equivalent(self):
        """CV2->classic fallback: итоговый classic payload содержит
        тот же текст, что и CV2-вариант."""
        http = FakeHTTP()

        def hook(call_no, params):
            if call_no == 0:
                return _http_exc(400)
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        r = _renderer()
        await r.publish_phase(
            channel, _text_plan("Уникальный маркерный текст"),
            context=_ctx())
        cv2_texts = _all_texts(http.sends[0]["payload"])
        classic_embed = http.sends[1]["payload"]["embeds"][0]
        assert "Уникальный маркерный текст" in cv2_texts
        assert "Уникальный маркерный текст" in (
            classic_embed.get("description") or "")


class TestTimerEdit:
    @pytest.mark.asyncio
    async def test_update_timer_preserves_attachments(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="pic.png")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="Вопрос?"),
            C.ContentItem(kind=C.ItemKind.IMAGE, value="p.png",
                          asset_key="k1"),
        ))
        r = _renderer(assets=media)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        handle = pub.handle(r, channel)
        await handle.update_timer(deadline_ts=1800000060.0)
        assert http.edits
        edit = http.edits[0]
        payload = edit["payload"]
        assert payload.get("attachments"), "attachments потеряны"
        assert payload["attachments"][0]["filename"].startswith(
            "media-")
        texts = _all_texts(payload)
        assert "<t:1800000060:R>" in texts
        assert "<t:1800000000:R>" not in texts

    @pytest.mark.asyncio
    async def test_classic_edit_preserves_attachments(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="pic.png")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="Вопрос?"),
            C.ContentItem(kind=C.ItemKind.IMAGE, value="p.png",
                          asset_key="k1"),
        ))
        r = _renderer(assets=media, prefer_components=False)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        assert pub.messages
        await pub.handle(r, channel).update_timer(
            deadline_ts=1800000060.0)
        edit = http.edits[0]
        assert edit["payload"].get("embeds")
        assert edit["payload"].get("attachments")


class TestPartialFailure:
    @pytest.mark.asyncio
    async def test_partial_publish_reports_sent(self):
        http = FakeHTTP()
        long_text = "Абзац. " * 900

        def hook(call_no, params):
            if call_no == 1:
                return _http_exc(400)
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        r = _renderer(prefer_components=False, auto_fallback=False)
        with pytest.raises(R.PartialPublishError) as ei:
            await r.publish_phase(
                channel, _text_plan(long_text), context=_ctx())
        err = ei.value
        assert err.failed_index == 1
        assert len(err.sent) == 1
        assert err.sent[0].message_id == 1001

    @pytest.mark.asyncio
    async def test_closed_file_not_reused(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="p.png")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="p.png",
                          asset_key="k1"),))
        r = _renderer(assets=media)
        await r.publish_phase(channel, plan, context=_ctx())
        await r.publish_phase(channel, plan, context=_ctx())
        assert len(http.sends) == 1


class TestFilenames:
    """P0.5 regression: collision, uppercase ext, spoiler, long name,
    original SIQ filename containing answer."""

    @pytest.mark.asyncio
    async def test_neutral_name_hides_original(self):
        channel, http = make_channel()
        media = {"k1": _media("k1",
                              filename="answer_is_paris_42.png")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="x.png",
                          asset_key="k1"),))
        r = _renderer(assets=media)
        await r.publish_phase(channel, plan, context=_ctx())
        fname = http.sends[0]["params"].files[0].filename
        assert fname != "answer_is_paris_42.png"
        assert "paris" not in fname.lower()
        assert "answer" not in fname.lower()
        assert re.fullmatch(r"media-[0-9a-f]{10}\.[a-z0-9]+", fname)

    @pytest.mark.asyncio
    async def test_filename_collision_unique(self):
        channel, http = make_channel()
        # два разных asset_key, resolver отдаёт PreparedMedia с
        # одинаковым filename — hash по asset_key разводит имена
        media = {
            "k1": _media("k1", filename="same.png"),
            "k2": _media("k2", filename="same.png"),
        }
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="1.png",
                          asset_key="k1"),
            C.ContentItem(kind=C.ItemKind.IMAGE, value="2.png",
                          asset_key="k2"),
        ))
        r = _renderer(assets=media)
        await r.publish_phase(channel, plan, context=_ctx())
        names = [f.filename for f in http.sends[0]["params"].files]
        assert len(names) == 2
        assert len({n.lower() for n in names}) == 2
        blob = json.dumps(http.sends[0]["payload"],
                          ensure_ascii=False)
        for n in names:
            assert f"attachment://{n}" in blob

    @pytest.mark.asyncio
    async def test_uppercase_extension_lowercased(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="PIC.JPEG",
                              mime="image/jpeg")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="p.jpg",
                          asset_key="k1"),))
        r = _renderer(assets=media)
        await r.publish_phase(channel, plan, context=_ctx())
        fname = http.sends[0]["params"].files[0].filename
        assert fname.endswith((".jpeg", ".jpg"))
        assert not fname.endswith(".JPEG")

    @pytest.mark.asyncio
    async def test_spoiler_prefix_preserved_once(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="SPOILER_secret.PNG")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="s.png",
                          asset_key="k1"),))
        r = _renderer(assets=media)
        await r.publish_phase(channel, plan, context=_ctx())
        fname = http.sends[0]["params"].files[0].filename
        assert fname.startswith("SPOILER_")
        assert fname.count("SPOILER_") == 1
        assert fname.endswith(".png")

    @pytest.mark.asyncio
    async def test_long_filename_bounded(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="x" * 300 + ".png")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="l.png",
                          asset_key="k1"),))
        r = _renderer(assets=media)
        await r.publish_phase(channel, plan, context=_ctx())
        fname = http.sends[0]["params"].files[0].filename
        assert len(fname) <= 120

    @pytest.mark.asyncio
    async def test_mp4_composition_not_image(self):
        """P0.5: композиция image+audio->MP4 не классифицируется
        как image после composition."""
        comp_media = R.PreparedMedia(
            asset_key="av:1", filename="mix.MP4", mime="video/mp4",
            kind="video", data=b"ftypfake",
            member_keys=("k1", "k2"))

        class Resolver:
            def attachments_for_plan(self, plan):
                return [comp_media]

        items = (
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.png",
                          asset_key="k1"),
            C.ContentItem(kind=C.ItemKind.AUDIO, value="b.mp3",
                          asset_key="k2"),
        )
        channel, http = make_channel()
        r = _renderer(assets=Resolver())
        await r.publish_phase(channel, _text_plan(items=items),
                              context=_ctx())
        payload = http.sends[0]["payload"]
        blob = json.dumps(payload)
        fname = http.sends[0]["params"].files[0].filename
        assert fname.endswith(".mp4")
        # Hybrid Renderer: composed video -> MediaGallery (type 12)
        # native player (probe P4/P6: inline PASS); File components
        # (type 13, download-only) для video не используются.
        assert any(c.get("type") == 12
                   for c in _walk_components(payload))
        assert not any(c.get("type") == 13
                       for c in _walk_components(payload))
        assert f"attachment://{fname}" in blob


class TestStepHeaders:
    @pytest.mark.asyncio
    async def test_step_indicator(self):
        channel, http = make_channel()
        plan = _text_plan(step=1, steps=3)
        r = _renderer()
        await r.publish_phase(channel, plan, context=_ctx())
        texts = _all_texts(http.sends[0]["payload"])
        assert "шаг 2/3" in texts

    @pytest.mark.asyncio
    async def test_theme_and_points(self):
        channel, http = make_channel()
        r = _renderer()
        await r.publish_phase(
            channel, _text_plan(),
            context=_ctx(theme_name="Мультфильмы", max_points=9999))
        texts = _all_texts(http.sends[0]["payload"])
        assert "Мультфильмы" in texts
        assert "Макс. очков `1000`" in texts
        assert "9999" not in texts


class TestLimits:
    @pytest.mark.asyncio
    async def test_long_text_split_no_loss(self):
        _channel, _http = make_channel()
        long_text = "Строка с содержимым. " * 200
        plan = _text_plan(long_text)
        r = _renderer()
        comp = await r.compile(plan, context=_ctx())
        assert len(comp.drafts) >= 2
        joined = "".join(
            a[1] for d in comp.drafts for a in d.atoms if a[0] == "text")
        assert "Строка с содержимым." in joined
        norm = lambda s: "".join(s.split())
        assert len(norm(joined)) >= len(norm(long_text)) * 0.95

    @pytest.mark.asyncio
    async def test_many_images_split_attachments(self):
        _channel, _http = make_channel()
        media = {f"k{i}": _media(f"k{i}", filename=f"i{i}.png")
                 for i in range(12)}
        items = [C.ContentItem(kind=C.ItemKind.IMAGE, value=f"{i}.png",
                                asset_key=f"k{i}", parallel_group="g")
                 for i in range(12)]
        plan = _text_plan(items=tuple(items))
        r = _renderer(assets=media)
        comp = await r.compile(plan, context=_ctx())
        assert len(comp.drafts) == 2
        for d in comp.drafts:
            assert d.attachment_count <= 10


class TestRenderAdapter:
    """Agent 04 PhaseRenderer seam: render(RenderRequest)->receipt."""

    @pytest.mark.asyncio
    async def test_phase_request_returns_receipt(self):
        channel, http = make_channel()
        journal = _journal()
        r = _renderer(publish_journal=journal).bind_channel(channel)
        plan = _text_plan()
        request = SimpleNamespace(
            kind="phase", plan=plan, question=None, round_id="r1",
            generation=1, assets=None, text="",
            info={"session_id": "s1"}, is_reveal=False,
            publish_after_ms=None,
            idempotency_key=plan.idempotency_key)
        receipt = await r.render(request)
        assert isinstance(receipt, C.PublishReceipt)
        assert receipt.generation == 1
        assert receipt.channel_id == CHANNEL_ID
        assert len(http.sends) == 1

    @pytest.mark.asyncio
    async def test_hint_request_phase_kind(self):
        channel, _http = make_channel()
        journal = _journal()
        r = _renderer(publish_journal=journal).bind_channel(channel)
        plan = _text_plan(step=0, steps=2)
        request = SimpleNamespace(
            kind="hint", plan=plan, question=None, round_id="r1",
            generation=1, assets=None, text="",
            info={"session_id": "s1"}, is_reveal=False,
            publish_after_ms=None,
            idempotency_key="qt2:s1:r1:q3:h:0:1")
        receipt = await r.render(request)
        ev = await journal.publish_event(
            "qt2:s1:r1:q3:h:0:1")
        assert ev["phase_kind"] == "hint"
        assert receipt.step_index == 0

    @pytest.mark.asyncio
    async def test_announcement_sends_text(self):
        channel, http = make_channel()
        r = _renderer().bind_channel(channel)
        request = SimpleNamespace(
            kind="announcement", plan=None, question=None,
            round_id="r1", generation=0, assets=None,
            text="Игра начинается!", info={}, is_reveal=False,
            publish_after_ms=None, idempotency_key="")
        msg = await r.render(request)
        assert msg is not None
        # Soft Dark: announcement — embed-карточка продукта
        payload = http.sends[0]["payload"]
        embed = (payload.get("embeds") or [{}])[0]
        assert embed.get("description") == "Игра начинается!"

    @pytest.mark.asyncio
    async def test_publish_returns_step_publication(self):
        channel, _http = make_channel()
        journal = _journal()
        r = _renderer(publish_journal=journal).bind_channel(channel)
        plan = _text_plan()
        request = SimpleNamespace(
            kind="phase", plan=plan, question=None, round_id="r1",
            generation=1, assets=None, text="",
            info={"session_id": "s1"}, is_reveal=False,
            publish_after_ms=None,
            idempotency_key=plan.idempotency_key)
        pub = await r.publish(request)
        assert isinstance(pub, R.StepPublication)
        assert pub.messages
        edited = await pub.handle(r, channel).update_timer(
            deadline_ts=1800000100.0)
        assert edited


class TestReceiptShape:
    @pytest.mark.asyncio
    async def test_receipt_multimessage(self):
        channel, _http = make_channel()
        long_text = "й" * 5000
        plan = _text_plan(long_text)
        r = _renderer()
        pub = await r.publish_phase(channel, plan, context=_ctx())
        assert len(pub.receipt.messages) >= 2
        assert len(pub.receipt.message_ids) == len(pub.messages)
        assert pub.receipt.published_at_ms > 0
        assert pub.receipt.idempotency_key == plan.idempotency_key
        assert pub.receipt.generation == 1
        assert pub.receipt.channel_id == CHANNEL_ID
        for m in pub.receipt.messages:
            assert m.message_id > 0


class TestPublicBoundary:
    """Strict public renderer: только RenderPlan + RenderContext +
    prepared файлы текущего шага. QuestionIR/AnswerSpec/future
    hints/answer assets до close boundary запрещены."""

    @pytest.mark.asyncio
    async def test_smuggled_answer_spec_in_plan_extra_rejected(self):
        """asdict() превращает AnswerSpec в dict — plan_is_public
        его не ловит; live-object check обязателен."""
        spec = C.AnswerSpec(kind=C.AnswerKind.ALIASES,
                            aliases=("секрет",))
        plan = _text_plan(extra={"payload": spec})
        r = _renderer()
        with pytest.raises(C.V2Error, match="render_plan_not_public"):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_smuggled_question_ir_in_item_extra_rejected(self):
        qir = C.QuestionIR(
            question_key="leak", ordinal=1, source_format="siq5",
            question_type="t", round_name="r", theme_name="t",
            phases=(), answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES))
        item = C.ContentItem(kind=C.ItemKind.TEXT, value="текст",
                             extra={"leak": qir})
        plan = _text_plan(items=(item,))
        r = _renderer()
        with pytest.raises(C.V2Error, match="render_plan_not_public"):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_non_str_option_key_rejected(self):
        plan = _text_plan(options={1: "x"})
        r = _renderer()
        with pytest.raises(C.V2Error, match="render_plan_not_public"):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_json_safe_nested_options_allowed(self):
        plan = _text_plan(options={
            "meta": {"tags": ["a", 1, None, True],
                     "nested": {"x": 2.5}}})
        r = _renderer()
        comp = await r.compile(plan, context=_ctx())
        assert comp.drafts

    @pytest.mark.asyncio
    async def test_request_question_object_never_used(self):
        """PhaseRenderer seam: request.question (QuestionIR/AnswerSpec
        у engine) игнорируется — публичный контент только из plan."""
        qir = C.QuestionIR(
            question_key="req", ordinal=1, source_format="siq5",
            question_type="t", round_name="r", theme_name="t",
            phases=(), answer=C.AnswerSpec(
                kind=C.AnswerKind.ALIASES, aliases=("hidden",)))
        plan = _text_plan("Вопрос без утечек")
        req = SimpleNamespace(
            kind="phase", plan=plan, question=qir,
            idempotency_key=plan.idempotency_key,
            round_id="r1", generation=1,
            info={"session_id": "s1"},
            channel=None)
        channel, http = make_channel()
        r = _renderer(publish_journal=_journal()).bind_channel(channel)
        receipt = await r.render(req)
        blob = json.dumps(http.sends[0]["payload"],
                          ensure_ascii=False)
        assert "hidden" not in blob
        assert receipt.question_key == plan.question_key


class TestLeakSafety:
    """Никаких утечек через filenames/descriptions/URLs/components/
    embeds/error messages/preview: raw source filenames, asset
    references и item.value в публичных payloads и ошибках."""

    @pytest.mark.asyncio
    async def test_unresolved_media_error_redacts_source(self):
        secret = "https://internal.example/answers/map_secret.png"
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value=secret),))
        r = _renderer()
        with pytest.raises(C.AssetNotReady) as ei:
            await r.compile(plan, context=_ctx())
        assert secret not in str(ei.value)
        assert "map_secret" not in str(ei.value)

    @pytest.mark.asyncio
    async def test_kind_mismatch_error_redacts_filename(self):
        media = {"k1": R.PreparedMedia(
            asset_key="k1", filename="answer_is_42.mp4",
            mime="image/png", kind="video", data=b"x")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.VIDEO, value="v.mp4",
                          asset_key="k1"),))
        r = _renderer(assets=media)
        with pytest.raises(C.PreflightFailed) as ei:
            await r.compile(plan, context=_ctx())
        assert "answer_is_42" not in str(ei.value)

    @pytest.mark.asyncio
    async def test_payload_has_no_raw_names_or_refs(self):
        """Полный payload не содержит raw filename, asset_key,
        source_ref, storage_path из prepared/request assets."""
        channel, http = make_channel()
        media = {"k-secret": _media(
            "k-secret", filename="q7_answer_map_FINAL.png",
            mime="image/png")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE,
                          value="archive/images/q7_answer_map_FINAL.png",
                          asset_key="k-secret"),))
        r = _renderer(assets=media)
        await r.publish_phase(channel, plan, context=_ctx())
        blob = json.dumps(http.sends[0]["payload"],
                          ensure_ascii=False).lower()
        for needle in ("q7_answer_map", "k-secret", "archive/images",
                       "final.png"):
            assert needle not in blob
        # и multipart filenames тоже обезличены
        for f in http.sends[0]["params"].files:
            assert "answer" not in f.filename.lower()
            assert "q7" not in f.filename.lower()


class TestGifAnimated:
    """Разрешённые media types: GIF и animated WebP — image kind,
    gallery в CV2, embed image в classic."""

    @pytest.mark.asyncio
    async def test_gif_cv2_gallery(self):
        channel, http = make_channel()
        media = {"g1": _media("g1", filename="anim.GIF",
                              mime="image/gif")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.gif",
                          asset_key="g1"),))
        r = _renderer(assets=media)
        await r.publish_phase(channel, plan, context=_ctx())
        fname = http.sends[0]["params"].files[0].filename
        assert fname.endswith(".gif")
        payload = http.sends[0]["payload"]
        assert f"attachment://{fname}" in json.dumps(payload)
        assert any(c.get("type") == 12
                   for c in _walk_components(payload))  # MediaGallery

    @pytest.mark.asyncio
    async def test_animated_webp_cv2(self):
        channel, http = make_channel()
        media = {"w1": _media("w1", filename="anim.webp",
                              mime="image/webp")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.webp",
                          asset_key="w1"),))
        r = _renderer(assets=media)
        await r.publish_phase(channel, plan, context=_ctx())
        fname = http.sends[0]["params"].files[0].filename
        assert fname.endswith(".webp")

    @pytest.mark.asyncio
    async def test_gif_classic_embed_image(self):
        channel, http = make_channel()
        media = {"g1": _media("g1", filename="anim.gif",
                              mime="image/gif")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.gif",
                          asset_key="g1"),))
        r = _renderer(assets=media, prefer_components=False)
        await r.publish_phase(channel, plan, context=_ctx())
        payload = http.sends[0]["payload"]
        fname = http.sends[0]["params"].files[0].filename
        embeds = payload.get("embeds") or []
        assert embeds and embeds[0].get("image", {}).get(
            "url") == f"attachment://{fname}"
