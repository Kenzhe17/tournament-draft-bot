"""Quiz Time V2 Universal Renderer tests.

Реальные классы discord.py 2.7.1 (Messageable.send → handle_message_parameters
→ MultipartParameters → Message); mock только HTTP transport
(FakeHTTP.state.http). Проверяем payload_json/multipart, attachments
metadata, CV2 components, empty text, multi-image, audio/video,
update timer, fallback, partial failure и retry/reconcile.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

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
        "timestamp": datetime.now(timezone.utc).isoformat(),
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
        self.messages: list[dict] = []   # message data, newest last
        self._next_id = 1000
        self.send_hook = None            # (call_no, params) -> exc|None
        self.edit_hook = None

    def _payload(self, params) -> dict:
        if params.multipart:
            for part in params.multipart:
                if part.get("name") == "payload_json":
                    return json.loads(part["value"])
        return dict(params.payload or {})

    async def send_message(self, channel_id, *, params):
        call_no = len(self.sends)
        self.sends.append({"params": params, "payload": self._payload(params)})
        if self.send_hook is not None:
            hook = self.send_hook(call_no, params)
            if inspect_isawaitable(hook):
                hook = await hook
            if isinstance(hook, BaseException):
                # ambiguous case: сообщение могло уже уйти — вызывающий
                # код решает, сохранять ли его в history.
                if getattr(hook, "_landed", False):
                    self._store(params)
                raise hook
        self._store(params)
        return self.messages[-1]

    def _store(self, params) -> None:
        self._next_id += 1
        self.messages.append(_msg_data(self._next_id, self._payload(params),
                                       params.files or []))

    async def edit_message(self, channel_id, message_id, *, params):
        self.edits.append({"message_id": int(message_id),
                           "params": params,
                           "payload": self._payload(params)})
        if self.edit_hook is not None:
            hook = self.edit_hook(int(message_id), params)
            if inspect_isawaitable(hook):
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


def inspect_isawaitable(x):
    import inspect
    return inspect.isawaitable(x)


class FakeState:
    def __init__(self, http: FakeHTTP) -> None:
        self.http = http
        self.allowed_mentions = discord.AllowedMentions.none()
        self.self_id = BOT_ID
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


def make_channel(http: FakeHTTP | None = None):
    http = http or FakeHTTP()
    state = FakeState(http)
    return FakeChannel(state), http


# ------------------------------------------------------------- helpers

def _png_bytes() -> bytes:
    import struct, zlib
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", idat) + chunk(b"IEND", b""))


def _media(asset_key: str, *, kind=C.ItemKind.IMAGE, filename="",
           mime="image/png", data: bytes | None = None) -> R.PreparedMedia:
    return R.PreparedMedia(asset_key=asset_key, filename=filename,
                           mime=mime, kind=kind, data=data or _png_bytes())


def _text_plan(text: str = "Что изображено на картинке?",
               *, phase=C.PhaseKind.QUESTION, step=0, steps=1,
               items=None, **kw) -> C.RenderPlan:
    if items is None:
        items = (C.ContentItem(kind=C.ItemKind.TEXT, value=text),)
    return C.RenderPlan(
        question_key="pkg1#3", phase=phase, phase_index=0,
        step_index=step, steps_total=steps, items=tuple(items),
        duration_ms=30000, deadline_ms=1800000000000,
        idempotency_key=f"qt2:s1:r1:pkg1#3:q:{step}:1", **kw)


def _ctx(**kw) -> R.RenderContext:
    base = dict(question_number=3, total_questions=20,
                theme_name="Кино и сериалы", deadline_ts=1800000000.0)
    base.update(kw)
    return R.RenderContext(**base)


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


# =============================================================== tests

class TestCompile:
    @pytest.mark.asyncio
    async def test_text_only_plan(self):
        r = R.QuizTimeRenderer()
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
        r = R.QuizTimeRenderer()
        comp = await r.compile(plan, context=_ctx())
        assert comp.drafts == ()

    @pytest.mark.asyncio
    async def test_rejects_question_ir(self):
        r = R.QuizTimeRenderer()
        with pytest.raises(TypeError):
            await r.compile(object())  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_rejects_private_keys(self):
        plan = _text_plan()
        object.__setattr__(plan, "extra",
                           {"answer": "secret"})
        r = R.QuizTimeRenderer()
        with pytest.raises(C.V2Error):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_answer_phase_requires_reveal(self):
        plan = _text_plan(phase=C.PhaseKind.ANSWER)
        r = R.QuizTimeRenderer()
        with pytest.raises(C.UnsupportedScenario):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_reveal_rejected_outside_answer(self):
        plan = _text_plan(reveal=C.AnswerReveal(display_text="42"))
        r = R.QuizTimeRenderer()
        with pytest.raises(C.V2Error):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_media_without_resolver_fails(self):
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.png",
                          asset_key="k1"),))
        r = R.QuizTimeRenderer()
        with pytest.raises(C.AssetNotReady):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_missing_asset_fails(self):
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="a.png",
                          asset_key="k1"),))
        r = R.QuizTimeRenderer(media_resolver={})
        with pytest.raises(C.AssetNotReady):
            await r.compile(plan, context=_ctx())

    @pytest.mark.asyncio
    async def test_url_media_needs_no_resolver(self):
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE,
                          value="https://x.test/a.png"),))
        r = R.QuizTimeRenderer()
        comp = await r.compile(plan, context=_ctx())
        assert comp.drafts[0].atoms[0][0] == "image"
        assert comp.drafts[0].atoms[0][1].url.endswith("a.png")


class TestPublishTextOnly:
    @pytest.mark.asyncio
    async def test_text_only_message(self):
        channel, http = make_channel()
        r = R.QuizTimeRenderer()
        pub = await r.publish_phase(channel, _text_plan(), context=_ctx())
        assert len(pub.receipt.messages) == 1
        assert pub.receipt.step_index == 0
        assert pub.message_ids == (1001,)
        payload = http.sends[0]["payload"]
        texts = _all_texts(payload)
        assert "Вопрос 3/20" in texts
        assert "Кино и сериалы" in texts
        assert "Что изображено" in texts
        assert "Макс. очков `1000`" in texts
        # таймер из deadline_ts контекста
        assert "<t:1800000000:R>" in texts
        # без повторяющихся длинных инструкций — одна подсказка
        assert texts.count("Отвечайте обычным сообщением") == 1
        # nonce присутствует и <=25 chars
        nonce = payload.get("nonce")
        assert nonce and len(str(nonce)) <= 25
        # component v2 flag
        assert payload.get("flags", 0) & 32768 or \
            any(c.get("type") == 17 for c in _walk_components(payload))

    @pytest.mark.asyncio
    async def test_allowed_mentions_none(self):
        channel, http = make_channel()
        r = R.QuizTimeRenderer()
        await r.publish_phase(channel, _text_plan(), context=_ctx())
        payload = http.sends[0]["payload"]
        am = payload.get("allowed_mentions") or {}
        assert am.get("parse") in ([], None) or not am.get("parse")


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
        r = R.QuizTimeRenderer(media_resolver=media)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        params = http.sends[0]["params"]
        # multipart: payload_json + files[n]
        names = [p.get("name") for p in params.multipart]
        assert "payload_json" in names
        assert any(n.startswith("files[") for n in names)
        # filename нормализован, attachment:// совпадает с File.filename
        payload = http.sends[0]["payload"]
        file_names = [f.filename for f in params.files]
        assert file_names == ["Photo_One.PNG"]
        blob = json.dumps(payload, ensure_ascii=False)
        assert f"attachment://{file_names[0]}" in blob
        # MediaGallery присутствует
        assert any(c.get("type") == 12 for c in _walk_components(payload))
        assert pub.receipt.messages[0].content_kind == "mixed"

    @pytest.mark.asyncio
    async def test_multiple_images_one_gallery(self):
        channel, http = make_channel()
        media = {f"k{i}": _media(f"k{i}", filename=f"img{i}.png")
                 for i in range(4)}
        items = [C.ContentItem(kind=C.ItemKind.TEXT, value="Выберите все")]
        items += [C.ContentItem(kind=C.ItemKind.IMAGE, value=f"{i}.png",
                                asset_key=f"k{i}",
                                parallel_group="g1")
                  for i in range(4)]
        plan = _text_plan(items=tuple(items), steps=1)
        r = R.QuizTimeRenderer(media_resolver=media)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        assert len(pub.messages) == 1
        payload = http.sends[0]["payload"]
        comps = _walk_components(payload)
        galleries = [c for c in comps if c.get("type") == 12]
        assert len(galleries) == 1
        items_in_gallery = galleries[0].get("items") or galleries[0].get(
            "media_gallery", {}).get("items") or []
        assert len(items_in_gallery) == 4

    @pytest.mark.asyncio
    async def test_audio_video_file_components(self):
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
        r = R.QuizTimeRenderer(media_resolver=media)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        # один шаг = один план; audio+video упакованы в одно сообщение
        payloads = [s["payload"] for s in http.sends]
        assert len(payloads) == 1
        blob = json.dumps(payloads, ensure_ascii=False)
        assert "attachment://clip.mp3" in blob
        assert "attachment://mov.MP4" in blob
        file_comps = [c for c in _walk_components(payloads[0])
                      if c.get("type") == 13]
        assert len(file_comps) == 2
        assert len(pub.receipt.messages) == 1

    @pytest.mark.asyncio
    async def test_sequential_steps_are_separate_messages(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="hint1.png")}
        r = R.QuizTimeRenderer(media_resolver=media)
        # phase_steps: каждый item без группы — свой шаг/план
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
        r = R.QuizTimeRenderer(media_resolver=media)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        assert len(pub.messages) == 1
        comps = _walk_components(http.sends[0]["payload"])
        # нет пустых text_display (кроме header/footer — они непустые)
        for c in comps:
            if c.get("type") == 10:
                assert (c.get("content") or "").strip()

    @pytest.mark.asyncio
    async def test_replic_compact(self):
        channel, http = make_channel()
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="Ведущий говорит",
                          placement=C.Placement.REPLIC),), steps=1)
        r = R.QuizTimeRenderer()
        await r.publish_phase(channel, plan, context=_ctx())
        texts = _all_texts(http.sends[0]["payload"])
        assert "Ведущий говорит" in texts
        # нет инструкции для replic
        assert "Отвечайте обычным сообщением" not in texts


class TestAnswerPhase:
    @pytest.mark.asyncio
    async def test_answer_reveal_rendered(self):
        channel, http = make_channel()
        plan = _text_plan(
            phase=C.PhaseKind.ANSWER, step=0, steps=1,
            reveal=C.AnswerReveal(display_text="Москва"),
            items=(C.ContentItem(kind=C.ItemKind.TEXT,
                                 value="Город на Неве?"),))
        r = R.QuizTimeRenderer()
        await r.publish_phase(channel, plan, context=_ctx())
        texts = _all_texts(http.sends[0]["payload"])
        assert "**Ответ:** Москва" in texts
        assert "Ответ" in texts  # header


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
        r = R.QuizTimeRenderer(media_resolver=media)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        handle = pub.handle(r, channel)
        new_ts = 1800000060.0
        edited = await handle.update_timer(deadline_ts=new_ts)
        assert edited
        assert http.edits, "edit не вызван"
        edit = http.edits[0]
        payload = edit["payload"]
        # attachments сохранены
        assert payload.get("attachments"), "attachments потеряны при edit"
        assert payload["attachments"][0]["filename"] == "pic.png"
        # view пересобран с новым дедлайном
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
        r = R.QuizTimeRenderer(media_resolver=media, prefer_components=False)
        pub = await r.publish_phase(channel, plan, context=_ctx())
        assert pub.messages
        await pub.handle(r, channel).update_timer(deadline_ts=1800000060.0)
        edit = http.edits[0]
        assert edit["payload"].get("embeds"), "classic edit без embed"
        assert edit["payload"].get("attachments")


class TestFallback:
    @pytest.mark.asyncio
    async def test_components_rejected_falls_back_to_embed(self):
        http = FakeHTTP()
        calls = {"n": 0}

        def hook(call_no, params):
            calls["n"] += 1
            if call_no == 0:
                return _http_exc(400)
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        r = R.QuizTimeRenderer()
        pub = await r.publish_phase(channel, _text_plan(), context=_ctx())
        assert len(pub.messages) == 1
        # первый send — components, второй — classic embed
        assert "components" in http.sends[0]["payload"] or \
            http.sends[0]["payload"].get("components")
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
        long_text = "Абзац. " * 900  # несколько drafts
        r = R.QuizTimeRenderer()
        pub = await r.publish_phase(
            channel, _text_plan(long_text), context=_ctx())
        assert len(pub.messages) >= 2
        # draft0 упал в classic, остальные — components
        assert http.sends[1]["payload"].get("embeds")
        assert http.sends[2]["payload"].get("components")
        await pub.handle(r, channel).update_timer(deadline_ts=1800000060.0)
        # edit каждого сообщения использует его фактический режим
        first_edit = http.edits[0]["payload"]
        second_edit = http.edits[1]["payload"]
        assert first_edit.get("embeds"), "edit draft0 должен быть embed"
        assert second_edit.get("components"), "edit draft1 должен быть view"

    @pytest.mark.asyncio
    async def test_definite_error_no_fallback_when_disabled(self):
        http = FakeHTTP()
        http.send_hook = lambda n, p: _http_exc(403)
        channel, _ = make_channel(http)
        r = R.QuizTimeRenderer(auto_fallback=False)
        with pytest.raises(R.PartialPublishError):
            await r.publish_phase(channel, _text_plan(), context=_ctx())


class TestPartialFailure:
    @pytest.mark.asyncio
    async def test_partial_publish_reports_sent(self):
        http = FakeHTTP()
        # план с длинным текстом -> несколько drafts; второй send -> 400
        long_text = "Абзац. " * 900  # > TEXT_DRAFT_BUDGET -> 2 drafts
        def hook(call_no, params):
            if call_no == 1:
                return _http_exc(400)
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        r = R.QuizTimeRenderer(prefer_components=False,
                               auto_fallback=False)
        with pytest.raises(R.PartialPublishError) as ei:
            await r.publish_phase(
                channel, _text_plan(long_text), context=_ctx())
        err = ei.value
        assert err.failed_index == 1
        assert len(err.sent) == 1
        assert err.sent[0].message_id == 1001

    @pytest.mark.asyncio
    async def test_retry_after_timeout_no_duplicate(self):
        http = FakeHTTP()
        state = {"failed": False}

        def hook(call_no, params):
            if not state["failed"]:
                state["failed"] = True
                exc = asyncio.TimeoutError("ambiguous")
                exc._landed = True   # сообщение реально дошло
                return exc
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        r = R.QuizTimeRenderer()
        pub = await r.publish_phase(channel, _text_plan(), context=_ctx())
        # send вызван 1 раз — reconcile нашёл сообщение по nonce
        assert len(http.sends) == 1
        assert len(pub.messages) == 1

    @pytest.mark.asyncio
    async def test_retry_after_timeout_resends_when_not_landed(self):
        http = FakeHTTP()
        state = {"failed": False}

        def hook(call_no, params):
            if not state["failed"]:
                state["failed"] = True
                return asyncio.TimeoutError("ambiguous")
            return None

        http.send_hook = hook
        channel, _ = make_channel(http)
        r = R.QuizTimeRenderer()
        pub = await r.publish_phase(channel, _text_plan(), context=_ctx())
        assert len(http.sends) == 2
        assert len(pub.messages) == 1
        # nonce одинаковый у обеих попыток
        assert http.sends[0]["payload"].get("nonce") == \
            http.sends[1]["payload"].get("nonce")

    @pytest.mark.asyncio
    async def test_prededup_same_idempotency_key(self):
        channel, http = make_channel()
        r = R.QuizTimeRenderer()
        plan = _text_plan()
        pub1 = await r.publish_phase(channel, plan, context=_ctx())
        # повторная публикация с тем же планом/ключом — dedupe по
        # nonce в history, новых send нет
        pub2 = await r.publish_phase(channel, plan, context=_ctx())
        assert len(http.sends) == 1
        assert pub2.message_ids == pub1.message_ids

    @pytest.mark.asyncio
    async def test_closed_file_not_reused(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="p.png")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="p.png",
                          asset_key="k1"),))
        r = R.QuizTimeRenderer(media_resolver=media)
        await r.publish_phase(channel, plan, context=_ctx())
        await r.publish_phase(channel, plan, context=_ctx())
        # вторая публикация — dedupe по nonce (send не вызывался),
        # но File создавался заново без ошибок закрытого fp
        assert len(http.sends) == 1


class TestStepHeaders:
    @pytest.mark.asyncio
    async def test_step_indicator(self):
        channel, http = make_channel()
        plan = _text_plan(step=1, steps=3)
        r = R.QuizTimeRenderer()
        await r.publish_phase(channel, plan, context=_ctx())
        texts = _all_texts(http.sends[0]["payload"])
        assert "шаг 2/3" in texts

    @pytest.mark.asyncio
    async def test_theme_and_points(self):
        channel, http = make_channel()
        r = R.QuizTimeRenderer()
        await r.publish_phase(
            channel, _text_plan(),
            context=_ctx(theme_name="Мультфильмы", max_points=9999))
        texts = _all_texts(http.sends[0]["payload"])
        assert "Мультфильмы" in texts
        # max_points клампится к 1000 — SIQ cost не влияет
        assert "Макс. очков `1000`" in texts
        assert "9999" not in texts


class TestLimits:
    @pytest.mark.asyncio
    async def test_long_text_split_no_loss(self):
        _channel, _http = make_channel()
        long_text = ("Строка с содержимым. " * 200)  # ~4600 chars
        plan = _text_plan(long_text)
        r = R.QuizTimeRenderer()
        comp = await r.compile(plan, context=_ctx())
        assert len(comp.drafts) >= 2
        joined = "".join(
            a[1] for d in comp.drafts for a in d.atoms if a[0] == "text")
        # весь контент сохранён (без silent truncation)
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
        r = R.QuizTimeRenderer(media_resolver=media)
        comp = await r.compile(plan, context=_ctx())
        assert len(comp.drafts) == 2
        for d in comp.drafts:
            assert d.attachment_count <= 10

    @pytest.mark.asyncio
    async def test_uppercase_filename_consistency(self):
        channel, http = make_channel()
        media = {"k1": _media("k1", filename="UPPER.PNG",
                              mime="image/png")}
        plan = _text_plan(items=(
            C.ContentItem(kind=C.ItemKind.IMAGE, value="u.png",
                          asset_key="k1"),))
        r = R.QuizTimeRenderer(media_resolver=media)
        await r.publish_phase(channel, plan, context=_ctx())
        params = http.sends[0]["params"]
        fname = params.files[0].filename
        blob = json.dumps(http.sends[0]["payload"], ensure_ascii=False)
        # attachment:// ссылается на фактический upload filename
        assert f"attachment://{fname}" in blob


class TestReceiptShape:
    @pytest.mark.asyncio
    async def test_receipt_multimessage(self):
        channel, _http = make_channel()
        long_text = "й" * 5000
        plan = _text_plan(long_text)
        r = R.QuizTimeRenderer()
        pub = await r.publish_phase(channel, plan, context=_ctx())
        assert len(pub.receipt.messages) >= 2
        assert len(pub.receipt.message_ids) == len(pub.messages)
        assert pub.receipt.published_at_ms > 0
        assert pub.receipt.idempotency_key == plan.idempotency_key
