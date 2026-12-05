"""Quiz Time 2.0 — Universal Discord Renderer (Agent 03).

Публичный контракт: ``RenderPlan`` -> Discord-сообщения. ``RenderPlan``
описывает ОДИН разрешённый шаг одной фазы (``step_index`` из
``steps_total``); renderer никогда не получает ``QuestionIR`` /
``AnswerSpec`` и работает только с публично разрешённым контентом
(контракт §3, §5.1, §7).

Rendering:
- Components V2 (``discord.ui.LayoutView``) как основной путь с
  компилируемым отдельно classic embed+attachments fallback на
  доказуемо отклонённых (4xx) отправках.
- Text-only / image-only / multiple images / audio / video /
  text+media / parallel groups / sequential steps / reveal media —
  через ``ContentItem`` в ``RenderPlan.items``; ANSWER-фаза получает
  ``AnswerReveal.display_text`` как канонический ответ.
- Медиа — только prepared файлы Agent 02 через seam
  ``attachments_for_plan(RenderPlan) -> [PreparedAttachment]``
  (sync или async; принимается и ``resolve(asset_key)`` адаптер).
  Внешние URL и не подготовленные обязательные медиа — explicit
  ``AssetNotReady``/``UnsupportedScenario``, не silent drop и не
  прямая публикация непроверенных ссылок. HTML — только через
  подготовленный Agent 02 текстовый файл (неисполняемый контекст).

Durability (контракт §5.1, Agents 04/06):
- ``PublishJournal`` protocol повторяет API ``QuizTimeV2Store``
  (``record_publish_intent`` / ``mark_publish_sending`` /
  ``claim_publish_message`` / ``record_message_receipt`` /
  ``record_message_failure`` / ``publish_event*`` /
  ``reconcile_publish_event``). ``StorePublishJournal`` — адаптер над
  store Agent 06; ``InMemoryPublishJournal`` — для тестов/smoke.
- Без journal renderer работает в volatile-режиме: детерминированный
  nonce (<=25 chars, sha256) + pre-send dedupe по ``channel.history``
  с проверкой автора/канала; history недоступна -> fail closed.
- Exactly-once НЕ гарантируется: claim предотвращает конкурентную
  повторную отправку, но не доставку после crash/timeout. Неоднозначный
  исход (timeout/5xx/сеть) -> ровно одна reconcile-попытка по nonce;
  подтверждение не найдено -> шаг abort'ится (``unknown`` в journal),
  БЕЗ blind resend. Отсутствие nonce в последних N сообщениях НЕ
  считается доказательством отсутствия публикации.
- ``PublishReceipt`` (multi-message) выдаётся только после
  подтверждения ВСЕХ сообщений шага; per-message receipts пишутся в
  journal сразу после каждого подтверждённого send — partial
  publication сохраняет реальные message_ids.
- Известные ошибки legacy CV2 исправлены: пустые TextDisplay не
  отправляются, ``attachment://`` всегда ссылается на фактический
  ``discord.File.filename``, ``Message.edit`` сохраняет attachments,
  ``discord.File`` пересоздаётся и закрывается на каждую попытку.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import io
import json
import logging
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import discord

from .contracts import (
    AssetNotReady,
    ContentItem,
    ItemKind,
    PhaseKind,
    Placement,
    PreflightFailed,
    PublishFailed,
    PublishMessage,
    PublishReceipt,
    RenderPlan,
    RevisionConflict,
    UnsupportedScenario,
    V2Error,
    plan_is_public,
)

logger = logging.getLogger(__name__)

# ------------------------------------------------------------ limits
MAX_POINTS = 1000                     # SIQ cost никогда не влияет на очки
MAX_ATTACHMENTS_PER_MESSAGE = 10      # Discord non-boosted лимит
MAX_GALLERY_ITEMS = 10
MAX_COMPONENTS_PER_MESSAGE = 40       # IS_COMPONENTS_V2: всего, вложенные
MAX_TEXT_DISPLAY_CHARS = 3900         # TextDisplay <= 4000 (запас)
TEXT_CHUNK_LIMIT = 1800               # один текстовый блок
TEXT_RUN_LIMIT = 3600                 # склейка подряд идущих текстов
CLASSIC_DESC_LIMIT = 4096             # embed description
CLASSIC_TEXT_BUDGET = 3400            # текст на draft (оставляет место
                                      # header/footer/instructions <4096)
MAX_FILE_BYTES = 25 * 1024 * 1024     # Discord bot per-file upload limit
MAX_TOTAL_UPLOAD_BYTES = 200 * 1024 * 1024  # sanity total request size
HTML_MAX_BYTES = 512 * 1024           # потолок prepared HTML->text
MAX_HISTORY_SCAN = 50
MAX_RATE_RETRIES = 2
_RETRY_AFTER_CAP = 5.0

# Soft Dark Social Gaming (utils/design/colors.py): мягкий
# приглушённый фиолетовый акцент вместо малинового.
_ACCENT = 0x8E6FF0
_PHASE_TITLES = {
    PhaseKind.QUESTION: "Вопрос",
    PhaseKind.ANSWER: "Ответ",
    PhaseKind.EXPLANATION: "Пояснение",
}
# Soft Dark Social Gaming: компактные иконки из emoji registry
# (utils/design/emojis.py) с Unicode fallback. ``em()`` возвращает
# "" для декоративных ключей без настроенного custom emoji —
# поэтому fallback берётся из FALLBACKS напрямую.
_PHASE_ICON_KEYS = {
    PhaseKind.QUESTION: "question",
    PhaseKind.ANSWER: "check",
    PhaseKind.EXPLANATION: "sparkle",
}


def _soft_icon(phase: PhaseKind) -> str:
    """Иконка фазы ТОЛЬКО из emoji registry — Unicode fallback
    (❓/✅) не используем: owner visual mandate."""
    from utils.design import emojis as _emojis  # lazy: config bridge
    key = _PHASE_ICON_KEYS.get(phase, "question")
    return _emojis.em(key)


# Semantic accents (owner visual mandate): question — muted purple,
# reveal — muted green, прочее — neutral. ctx.accent_color может
# нести явный оверрайд из плана; фаза — базовый semantic слой.
_PHASE_ACCENT = {
    PhaseKind.QUESTION: 0x8E6FF0,
    PhaseKind.ANSWER: 0x3BA55D,
    PhaseKind.EXPLANATION: 0x8E6FF0,
}
_NEUTRAL_ACCENT = 0x95A5A6
_MUTED_GOLD = 0xB8860B


def _phase_accent(phase: PhaseKind, ctx: "RenderContext") -> int:
    explicit = int(getattr(ctx, "accent_color", 0) or 0)
    # ctx default 0x3498DB — legacy blue, не semantic: заменяем
    # фазовым цветом; явные не-дефолтные значения уважаем.
    if explicit and explicit != 0x3498DB:
        return explicit
    return _PHASE_ACCENT.get(phase, _ACCENT)
_KIND_EXT = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg",
    "image/gif": ".gif", "image/webp": ".webp", "image/bmp": ".bmp",
    "image/avif": ".avif",
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/ogg": ".ogg",
    "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/mp4": ".m4a",
    "audio/webm": ".webm", "audio/flac": ".flac",
    "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
}
_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif")
_VIDEO_EXTS = (".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v")
_AUDIO_EXTS = (".mp3", ".ogg", ".wav", ".m4a", ".flac", ".webm", ".opus")
_SAFE_EXT = re.compile(r"[^a-z0-9]")
_KIND_ALIASES = {
    "image": "image", "img": "image", "picture": "image",
    "audio": "audio", "sound": "audio", "voice": "audio",
    "video": "video", "movie": "video",
    "text": "text", "html": "text", "txt": "text",
}


# ---------------------------------------------------------------- errors

class PartialPublishError(PublishFailed):
    """Шаг опубликован частично либо исход не подтверждён.

    ``sent`` — PublishMessage уже подтверждённых Discord сообщений
    (реальные message_ids); ``ambiguous=True`` — хотя бы один send
    завершился неоднозначно (timeout/5xx), шаг требует reconcile,
    а не blind retry. Receipt НЕ выдаётся."""

    def __init__(self, reason: str, detail: str, *,
                 sent: Sequence[PublishMessage],
                 failed_index: int, total: int,
                 ambiguous: bool = False) -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail
        self.sent = tuple(sent)
        self.failed_index = failed_index
        self.total = total
        self.ambiguous = ambiguous


class _DefiniteSend(PublishFailed):
    """Отправка доказуемо отклонена Discord (4xx кроме 429) —
    сообщение НЕ создано, повтор безопасен."""


class _AmbiguousSend(PublishFailed):
    """Исход send неизвестен (timeout/5xx/сеть) — сообщение могло
    уйти. Только reconcile, никогда blind resend."""


# ------------------------------------------------- prepared media (02)

@dataclass(frozen=True)
class PreparedMedia:
    """Нормализованный prepared-файл для native Discord attachment.

    Принимает форму Agent 02 ``PreparedAttachment``
    (``asset_key/path/filename/mime/size/sha256/kind/duration_ms/
    member_keys/open_binary``) через ``_coerce_prepared`` — renderer
    не импортирует assets.py (шов по duck-type).

    ``kind``: ``image|audio|video|text`` (ItemKind и строки
    нормализуются). ``member_keys`` — asset_key элементов, запечённых
    в этот файл композиции image+audio->MP4: resolver уже подавил
    member-элементы из списка, renderer лишь размещает файл.
    """

    asset_key: str = ""
    filename: str = ""                # сырое имя; sanitize при сборке
    mime: str = ""
    kind: Any = ItemKind.IMAGE        # ItemKind | "image"|"audio"|"video"|"text"
    path: str | Path | None = None
    data: bytes | None = None
    size: int = 0
    sha256: str = ""
    duration_ms: int | None = None
    member_keys: tuple[str, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def kind_str(self) -> str:
        return _norm_kind(self.kind, self.mime, self.filename)

    @property
    def is_text(self) -> bool:
        return self.kind_str == "text"

    def open_file(self, filename: str) -> discord.File:
        """Свежий ``discord.File`` на каждую попытку — закрытые File
        нельзя переиспользовать (legacy bug)."""
        if self.path is not None:
            return discord.File(str(self.path), filename=filename)
        if self.data is not None:
            return discord.File(io.BytesIO(self.data), filename=filename)
        raise AssetNotReady(
            "empty_prepared_media",
            f"asset_key={self.asset_key!r}: ни path, ни data")

    def open_binary(self):
        if self.path is not None:
            return open(self.path, "rb")
        if self.data is not None:
            return io.BytesIO(self.data)
        raise AssetNotReady(
            "empty_prepared_media",
            f"asset_key={self.asset_key!r}: ни path, ни data")

    def actual_size(self) -> int:
        if self.size:
            return int(self.size)
        if self.path is not None:
            try:
                return Path(self.path).stat().st_size
            except OSError:
                return 0
        return len(self.data or b"")


def _norm_kind(kind: Any, mime: str = "", filename: str = "") -> str:
    """Нормализовать kind к image|audio|video|text. ItemKind.HTML и
    подготовленные текстовые файлы -> 'text'; неизвестное — по
    mime/ext, никогда не 'image' по умолчанию для A/V."""
    if isinstance(kind, ItemKind):
        k = kind.value
    else:
        k = str(kind or "").strip().lower()
    k = _KIND_ALIASES.get(k, k)
    if k in ("image", "audio", "video", "text"):
        return k
    m = (mime or "").lower()
    if m.startswith("image/"):
        return "image"
    if m.startswith("audio/"):
        return "audio"
    if m.startswith("video/"):
        return "video"
    ext = Path(filename or "").suffix.lower()
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _AUDIO_EXTS:
        return "audio"
    if ext in _VIDEO_EXTS:
        return "video"
    return "image"


def _coerce_prepared(att: Any, hint_key: str = "") -> PreparedMedia:
    """Привести объект Agent 02 / dict / path / bytes к PreparedMedia."""
    if isinstance(att, PreparedMedia):
        if not att.asset_key and hint_key:
            return replace(att, asset_key=hint_key)
        return att
    if isinstance(att, Mapping):
        known = {"asset_key", "filename", "mime", "kind", "path", "data",
                 "size", "sha256", "duration_ms", "member_keys", "extra"}
        kw = {k: v for k, v in att.items() if k in known}
        kw.setdefault("asset_key", hint_key)
        return PreparedMedia(**kw)
    # duck-type PreparedAttachment (Agent 02) или подобный
    if hasattr(att, "open_binary") or hasattr(att, "path"):
        return PreparedMedia(
            asset_key=str(getattr(att, "asset_key", "") or hint_key),
            filename=str(getattr(att, "filename", "") or ""),
            mime=str(getattr(att, "mime", "") or ""),
            kind=getattr(att, "kind", ItemKind.IMAGE),
            path=getattr(att, "path", None),
            data=getattr(att, "data", None),
            size=int(getattr(att, "size", 0) or 0),
            sha256=str(getattr(att, "sha256", "") or ""),
            duration_ms=getattr(att, "duration_ms", None),
            member_keys=tuple(getattr(att, "member_keys", ()) or ()),
        )
    if isinstance(att, (str, Path)):
        p = Path(att)
        return PreparedMedia(asset_key=hint_key, path=p,
                             filename=p.name)
    if isinstance(att, (bytes, bytearray)):
        return PreparedMedia(asset_key=hint_key, data=bytes(att))
    raise TypeError(f"unsupported prepared media: {type(att)!r}")


# ------------------------------------------------------------- resolvers

@runtime_checkable
class StepAssetResolver(Protocol):
    """Canonical seam Agent 02: один RenderPlan-шаг -> prepared files.

    ``attachments_for_plan`` может быть sync или async; порядок
    соответствует порядку медиа-items плана (композиции image+audio
    подменяют member-элементы на позиции первого member'а).
    """

    def attachments_for_plan(self, plan: RenderPlan) -> Any: ...


@runtime_checkable
class ItemAssetResolver(Protocol):
    """Legacy per-key seam: ``resolve(asset_key)`` sync или async.
    Принимается адаптером, но теряет composition/member_keys —
    предпочтителен StepAssetResolver."""

    def resolve(self, asset_key: str) -> Any: ...


class ResolveOnlyAdapter:
    """Адаптер per-key resolver -> StepAssetResolver: обход plan.items
    в порядке документа, compositions недоступны (member_keys пусты)."""

    def __init__(self, resolver: Any) -> None:
        self._resolver = resolver

    def attachments_for_plan(self, plan: RenderPlan) -> Any:
        return self._collect(plan)

    async def _collect(self, plan: RenderPlan) -> list[PreparedMedia]:
        out: list[PreparedMedia] = []
        for it in plan.items:
            if it.kind is ItemKind.TEXT or not it.asset_key:
                continue
            value = self._resolver.resolve(it.asset_key)
            if inspect.isawaitable(value):
                value = await value
            if value is not None:
                out.append(_coerce_prepared(value, it.asset_key))
        return out


class DictMediaResolver:
    """Plan-aware resolver из отображения asset_key -> PreparedMedia|
    path | bytes | dict (тесты, smoke harness, ручная передача)."""

    def __init__(self, mapping: Mapping[str, Any]) -> None:
        self._mapping = dict(mapping)

    def attachments_for_plan(self, plan: RenderPlan) -> list[PreparedMedia]:
        out: list[PreparedMedia] = []
        for it in plan.items:
            if it.kind is ItemKind.TEXT or not it.asset_key:
                continue
            if it.asset_key not in self._mapping:
                continue
            out.append(_coerce_prepared(
                self._mapping[it.asset_key], it.asset_key))
        return out

    async def resolve(self, asset_key: str) -> PreparedMedia | None:
        value = self._mapping.get(asset_key)
        if value is None:
            return None
        return _coerce_prepared(value, asset_key)


def _as_resolver(media: Any) -> Any:
    if media is None:
        return None
    if isinstance(media, Mapping):
        return DictMediaResolver(media)
    if isinstance(media, (list, tuple)):
        return DictMediaResolver(
            {getattr(m, "asset_key", "") or f"#{i}": m
             for i, m in enumerate(media)})
    if hasattr(media, "attachments_for_plan"):
        return media
    if hasattr(media, "resolve"):
        return ResolveOnlyAdapter(media)
    raise TypeError(
        f"assets must be StepAssetResolver | ItemAssetResolver | "
        f"Mapping | None, got {type(media)!r}")


# --------------------------------------------------------- publish journal

@runtime_checkable
class PublishJournal(Protocol):
    """Seam durable publication intents Agent 06.

    Сигнатуры повторяют ``storage.quiz_time_v2_store.QuizTimeV2Store``
    (state machine intent -> sending -> published|failed|unknown|
    cancelled|partial + per-message rows ``quiz_v2_publish_event_msgs``).
    """

    async def record_publish_intent(self, **kw: Any) -> dict[str, Any]: ...

    async def mark_publish_sending(self, idempotency_key: str, *,
                                   generation: int | None = None
                                   ) -> dict[str, Any] | None: ...

    async def claim_publish_message(self, idempotency_key: str,
                                    ordinal: int, *,
                                    generation: int | None = None
                                    ) -> dict[str, Any] | None: ...

    async def record_message_receipt(self, idempotency_key: str,
                                     ordinal: int, *,
                                     message_id: int,
                                     channel_id: int | None = None,
                                     generation: int | None = None
                                     ) -> dict[str, Any] | None: ...

    async def record_message_failure(self, idempotency_key: str,
                                     ordinal: int, error: str, *,
                                     ambiguous: bool = True,
                                     generation: int | None = None
                                     ) -> dict[str, Any] | None: ...

    async def record_publish_failure(self, idempotency_key: str,
                                     error: str, *,
                                     ambiguous: bool = True,
                                     generation: int | None = None
                                     ) -> dict[str, Any] | None: ...

    async def publish_event(self, idempotency_key: str
                            ) -> dict[str, Any] | None: ...

    async def publish_event_messages(self, idempotency_key: str
                                     ) -> list[dict[str, Any]]: ...

    async def reconcile_publish_event(self, idempotency_key: str, *,
                                      state: str,
                                      message_id: int | None = None,
                                      channel_id: int | None = None,
                                      error: str = "",
                                      evidence: dict[str, Any] | None = None,
                                      generation: int | None = None
                                      ) -> dict[str, Any] | None: ...

    async def cancel_publish_event(self, idempotency_key: str,
                                   reason: str = ""
                                   ) -> dict[str, Any] | None: ...


class StorePublishJournal:
    """Адаптер ``QuizTimeV2Store`` (Agent 06) -> ``PublishJournal``.

    Store-методы уже совпадают с протоколом; адаптер лишь подставляет
    bound ``session_id`` (session-bound для engine seam, где
    ``RenderRequest`` не несёт session_id)."""

    def __init__(self, store: Any, *, session_id: Any = None) -> None:
        self.store = store
        self.session_id = session_id

    async def record_publish_intent(self, **kw: Any) -> dict[str, Any]:
        if not kw.get("session_id") and self.session_id is not None:
            kw["session_id"] = self.session_id
        return await self.store.record_publish_intent(**kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.store, name)


_EVENT_TERMINAL = ("published", "cancelled", "partial")
_EVENT_DERIVABLE = ("intent", "sending", "failed", "unknown")
_INTENT_FIELDS = ("session_id", "round_id", "step_seq", "question_key",
                  "phase_kind", "phase_index", "generation",
                  "payload_digest", "revision_id")


def _payload_digest(payload: dict[str, Any] | None) -> str:
    if not payload:
        return ""
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True,
                   default=str).encode("utf-8")).hexdigest()


class InMemoryPublishJournal:
    """In-memory реализация ``PublishJournal`` с той же семантикой
    state machine, что у ``QuizTimeV2Store`` — для unit-тестов и
    smoke harness. НЕ durable: рестарт теряет состояние."""

    def __init__(self) -> None:
        self._events: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._next_id = 0

    # -- helpers ------------------------------------------------------

    @staticmethod
    def _with_msgs(ev: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in ev.items() if k != "messages"}
        out["messages"] = [
            dict(m) for _, m in sorted(
                (ev.get("messages") or {}).items(),
                key=lambda kv: int(kv[0]))]
        return out

    @staticmethod
    def _derive(ev: dict[str, Any]) -> str:
        msgs = list((ev.get("messages") or {}).values())
        total = len(msgs)
        if total == 0:
            return str(ev["state"])
        pub = sum(1 for m in msgs if m["state"] == "published")
        unk = sum(1 for m in msgs if m["state"] == "unknown")
        fail = sum(1 for m in msgs if m["state"] == "failed")
        canc = sum(1 for m in msgs if m["state"] == "cancelled")
        open_ = sum(1 for m in msgs
                    if m["state"] in ("intent", "sending"))
        if open_ > 0:
            return str(ev["state"])
        if pub == total:
            return "published"
        if unk > 0:
            return "unknown"
        if pub == 0 and fail == 0 and canc == total:
            return "cancelled"
        if pub == 0 and fail == total:
            return "failed"
        return "partial"

    async def _get(self, idem: str) -> dict[str, Any] | None:
        return self._events.get(idem)

    # -- intent / claim ----------------------------------------------

    async def record_publish_intent(self, **kw: Any) -> dict[str, Any]:
        idem = str(kw["idempotency_key"])
        ordinals = sorted({int(o) for o in (kw.get("message_ordinals")
                                             or [0])})
        digest = _payload_digest(kw.get("payload"))
        async with self._lock:
            ev = self._events.get(idem)
            if ev is None:
                self._next_id += 1
                ev = {
                    "id": self._next_id,
                    "session_id": str(kw.get("session_id") or ""),
                    "round_id": str(kw.get("round_id") or ""),
                    "step_seq": int(kw.get("step_seq") or 0),
                    "question_key": str(kw.get("question_key") or ""),
                    "phase_kind": str(kw.get("phase_kind") or "question"),
                    "phase_index": int(kw.get("phase_index") or 0),
                    "generation": int(kw.get("generation") or 0),
                    "revision_id": kw.get("revision_id"),
                    "idempotency_key": idem,
                    "state": "intent",
                    "channel_id": kw.get("channel_id"),
                    "payload_digest": digest,
                    "detail": dict(kw.get("payload") or {}),
                    "attempts": 0,
                    "messages": {},
                }
                self._events[idem] = ev
                for o in ordinals:
                    ev["messages"][o] = {
                        "event_id": ev["id"], "ordinal": o,
                        "state": "intent", "message_id": None,
                        "channel_id": None, "attempts": 0,
                        "last_error": "", "late": False,
                    }
                return {"event": self._with_msgs(ev), "created": True,
                        "should_send": True, "state": "intent"}
            # identity validation on key reuse
            mism = []
            for f in _INTENT_FIELDS:
                new_v = kw.get(f if f != "payload_digest" else "payload")
                if f == "payload_digest":
                    continue
                old_v = ev.get(f)
                if f in ("session_id", "round_id", "question_key",
                         "phase_kind"):
                    old_v = str(old_v or "")
                    new_v = str(new_v or "")
                elif f in ("step_seq", "phase_index", "generation"):
                    old_v = int(old_v or 0)
                    new_v = int(new_v or 0)
                if old_v != new_v:
                    mism.append(f)
            if str(ev.get("payload_digest") or "") != digest:
                mism.append("payload_digest")
            ex_rev = ev.get("revision_id")
            new_rev = kw.get("revision_id")
            if (ex_rev is None) != (new_rev is None) or (
                    ex_rev is not None and int(ex_rev) != int(new_rev)):
                mism.append("revision_id")
            if mism:
                raise V2Error("publish_intent_conflict",
                              f"{idem}:{','.join(mism)}")
            have = {int(m["ordinal"]) for m in ev["messages"].values()}
            for o in ordinals:
                if o not in have:
                    ev["messages"][o] = {
                        "event_id": ev["id"], "ordinal": o,
                        "state": "intent", "message_id": None,
                        "channel_id": None, "attempts": 0,
                        "last_error": "", "late": False,
                    }
            state = str(ev["state"])
            return {"event": self._with_msgs(ev), "created": False,
                    "should_send": state in ("intent", "failed"),
                    "state": state}

    async def mark_publish_sending(self, idempotency_key: str, *,
                                   generation: int | None = None
                                   ) -> dict[str, Any] | None:
        async with self._lock:
            ev = self._events.get(idempotency_key)
            if ev is None or str(ev["state"]) not in ("intent", "failed"):
                return None
            if (generation is not None
                    and int(ev["generation"]) != int(generation)):
                return None
            ev["state"] = "sending"
            ev["attempts"] = int(ev.get("attempts") or 0) + 1
            return self._with_msgs(ev)

    async def claim_publish_message(self, idempotency_key: str,
                                    ordinal: int, *,
                                    generation: int | None = None
                                    ) -> dict[str, Any] | None:
        async with self._lock:
            ev = self._events.get(idempotency_key)
            if ev is None or str(ev["state"]) != "sending":
                return None
            if (generation is not None
                    and int(ev["generation"]) != int(generation)):
                return None
            msg = (ev.get("messages") or {}).get(int(ordinal))
            if msg is None or str(msg["state"]) not in ("intent", "failed"):
                return None
            msg["state"] = "sending"
            msg["attempts"] = int(msg.get("attempts") or 0) + 1
            return dict(msg)

    # -- receipts / failures ------------------------------------------

    async def record_message_receipt(self, idempotency_key: str,
                                     ordinal: int, *,
                                     message_id: int,
                                     channel_id: int | None = None,
                                     generation: int | None = None
                                     ) -> dict[str, Any] | None:
        async with self._lock:
            ev = self._events.get(idempotency_key)
            if ev is None:
                return None
            if (generation is not None
                    and int(ev["generation"]) != int(generation)):
                raise RevisionConflict("stale_generation")
            msg = (ev.get("messages") or {}).get(int(ordinal))
            if msg is None:
                raise V2Error("unknown_msg_ordinal",
                              f"{idempotency_key}:{ordinal}")
            if str(msg["state"]) == "published":
                if (msg.get("message_id") is not None
                        and int(msg["message_id"]) != int(message_id)):
                    raise V2Error("receipt_conflict",
                                  f"{idempotency_key}:{ordinal}")
                return {"event": self._with_msgs(ev), "message": msg,
                        "late": False, "finalized": False,
                        "duplicate": True}
            prev = str(msg["state"])
            late = prev in ("intent", "failed", "cancelled") or \
                str(ev["state"]) in _EVENT_TERMINAL
            msg["state"] = "published"
            msg["message_id"] = int(message_id)
            if channel_id is not None:
                msg["channel_id"] = int(channel_id)
            msg["late"] = bool(msg.get("late")) or late
            new_state = self._derive(ev)
            if new_state != str(ev["state"]):
                ev["state"] = new_state
            return {"event": self._with_msgs(ev), "message": dict(msg),
                    "late": late, "finalized": new_state == "published",
                    "duplicate": False}

    async def record_message_failure(self, idempotency_key: str,
                                     ordinal: int, error: str, *,
                                     ambiguous: bool = True,
                                     generation: int | None = None
                                     ) -> dict[str, Any] | None:
        async with self._lock:
            ev = self._events.get(idempotency_key)
            if ev is None:
                return None
            if (generation is not None
                    and int(ev["generation"]) != int(generation)):
                raise RevisionConflict("stale_generation")
            msg = (ev.get("messages") or {}).get(int(ordinal))
            if msg is None:
                return {"event": self._with_msgs(ev), "message": None}
            prev = str(msg["state"])
            if prev in ("published", "cancelled"):
                return {"event": self._with_msgs(ev),
                        "message": dict(msg), "changed": False}
            if prev in ("intent", "failed"):
                new_state = "failed"
            elif ambiguous:
                new_state = "unknown"
            else:
                new_state = "failed"
            msg["state"] = new_state
            msg["last_error"] = (error or "")[:500]
            new_state_ev = self._derive(ev)
            if new_state_ev != str(ev["state"]):
                ev["state"] = new_state_ev
            return {"event": self._with_msgs(ev), "message": dict(msg),
                    "changed": True}

    async def record_publish_failure(self, idempotency_key: str,
                                     error: str, *,
                                     ambiguous: bool = True,
                                     generation: int | None = None
                                     ) -> dict[str, Any] | None:
        async with self._lock:
            ev = self._events.get(idempotency_key)
            if ev is None:
                return None
            if (generation is not None
                    and int(ev["generation"]) != int(generation)):
                raise RevisionConflict("stale_generation")
            if str(ev["state"]) in _EVENT_DERIVABLE:
                for msg in (ev.get("messages") or {}).values():
                    if str(msg["state"]) in ("published", "cancelled"):
                        continue
                    prev = str(msg["state"])
                    if prev in ("intent", "failed"):
                        msg["state"] = "failed"
                    else:
                        msg["state"] = "unknown" if ambiguous else "failed"
                    msg["last_error"] = (error or "")[:500]
                new_state = self._derive(ev)
                if new_state != str(ev["state"]):
                    ev["state"] = new_state
            return self._with_msgs(ev)

    async def record_publish_receipt(self, idempotency_key: str, *,
                                     channel_id: int | None = None,
                                     message_id: int | None = None,
                                     ordinal: int = 0,
                                     generation: int | None = None
                                     ) -> dict[str, Any] | None:
        if message_id is None:
            raise V2Error("receipt_requires_message_id", idempotency_key)
        return await self.record_message_receipt(
            idempotency_key, ordinal, message_id=message_id,
            channel_id=channel_id, generation=generation)

    # -- reads / reconcile --------------------------------------------

    async def publish_event(self, idempotency_key: str
                            ) -> dict[str, Any] | None:
        async with self._lock:
            ev = self._events.get(idempotency_key)
            return self._with_msgs(ev) if ev is not None else None

    async def publish_event_messages(self, idempotency_key: str
                                     ) -> list[dict[str, Any]]:
        async with self._lock:
            ev = self._events.get(idempotency_key)
            if ev is None:
                return []
            return [dict(m) for _, m in sorted(
                (ev.get("messages") or {}).items(),
                key=lambda kv: int(kv[0]))]

    async def reconcile_publish_event(self, idempotency_key: str, *,
                                      state: str,
                                      message_id: int | None = None,
                                      channel_id: int | None = None,
                                      error: str = "",
                                      evidence: dict[str, Any] | None = None,
                                      generation: int | None = None
                                      ) -> dict[str, Any] | None:
        if state not in ("published", "failed", "cancelled", "partial"):
            raise ValueError(f"bad_reconcile_state:{state}")
        async with self._lock:
            ev = self._events.get(idempotency_key)
            if ev is None or str(ev["state"]) in _EVENT_TERMINAL:
                return self._with_msgs(ev) if ev is not None else None
            if (generation is not None
                    and int(ev["generation"]) != int(generation)):
                raise RevisionConflict("stale_generation")
            msgs = ev.get("messages") or {}
            if state == "published":
                ev_msgs = list((evidence or {}).get("messages") or [])
                flat = list((evidence or {}).get("message_ids") or [])
                if message_id is not None:
                    ev_msgs = ev_msgs + [{"ordinal": 0,
                                          "message_id": message_id}]
                if not ev_msgs and not flat:
                    raise V2Error("reconcile_requires_evidence",
                                  idempotency_key)
                open_msgs = [m for m in msgs.values()
                             if str(m["state"]) != "published"]
                if flat and not ev_msgs:
                    ev_msgs = [
                        {"ordinal": int(m["ordinal"]),
                         "message_id": int(mid)}
                        for m, mid in zip(open_msgs, flat)]
                for em in ev_msgs:
                    o = int(em.get("ordinal", 0))
                    mid = em.get("message_id")
                    if mid is None or o not in msgs:
                        continue
                    m = msgs[o]
                    if str(m["state"]) != "published":
                        m["state"] = "published"
                        m["message_id"] = int(mid)
                        if em.get("channel_id") or channel_id:
                            m["channel_id"] = int(
                                em.get("channel_id") or channel_id)
                new_state = self._derive(ev)
                if new_state != str(ev["state"]):
                    ev["state"] = new_state
            else:
                # real store: published/failed/cancelled — зафиксированный
                # исход, не перезаписываем; 'partial'/'cancelled' →
                # open msgs 'cancelled', 'failed' → 'failed'.
                target = ("failed" if state == "failed"
                          else "cancelled")
                for m in msgs.values():
                    if str(m["state"]) in ("published", "cancelled",
                                           "failed"):
                        continue
                    m["state"] = target
                    m["last_error"] = (error or "")[:500]
                has_pub = any(str(m["state"]) == "published"
                              for m in msgs.values())
                if state == "partial":
                    ev["state"] = "partial"
                else:
                    ev["state"] = ("partial" if (state == "cancelled"
                                                 and has_pub)
                                   else state)
            return self._with_msgs(ev)

    async def cancel_publish_event(self, idempotency_key: str,
                                   reason: str = ""
                                   ) -> dict[str, Any] | None:
        return await self.reconcile_publish_event(
            idempotency_key, state="cancelled", error=reason)

    async def unresolved_publishes(self, session_id: Any = None,
                                   round_id: Any = None
                                   ) -> list[dict[str, Any]]:
        async with self._lock:
            out = []
            for ev in self._events.values():
                if str(ev["state"]) not in ("intent", "sending", "unknown"):
                    continue
                if (session_id is not None
                        and str(ev["session_id"]) != str(session_id)):
                    continue
                if (round_id is not None
                        and str(ev["round_id"]) != str(round_id)):
                    continue
                out.append(self._with_msgs(ev))
            return out


# ------------------------------------------------------------ context

@dataclass(frozen=True)
class RenderContext:
    """Публичный контекст отображения + publication identity.

    Агент 04/00/07 передаёт номер вопроса, тему, generation fence и
    idempotency/session/round идентичность для durable journal.
    ``max_points`` жёстко ограничен 1000 — SIQ ``cost`` не влияет
    на скоринг (контракт §1) и в renderer вообще не попадает.
    """

    question_number: int = 0          # порядковый номер в раунде
    total_questions: int = 0
    theme_name: str = ""              # оригинальное имя темы
    round_name: str = ""
    max_points: int = MAX_POINTS
    generation: int = 0               # automod/playback fence; >=1 для publish
    idempotency_key: str = ""         # qt2:{session}:{round}:{q}:{phase}:{step}:{gen}
    session_id: str = ""              # durable journal identity
    round_id: str = ""
    revision_id: int | None = None
    deadline_ts: float | None = None  # unix seconds для <t:..:R>
    show_instructions: bool = True    # короткая подсказка (1 раз)
    accent_color: int = _ACCENT
    extra: dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------- plan

@dataclass(frozen=True)
class MediaSlot:
    """Медиа-атом draft'а: prepared файл + фактическое upload-имя."""

    prepared: PreparedMedia
    filename: str                     # sanitized, unique в draft
    kind: str                         # image|audio|video
    is_image: bool = False


@dataclass(frozen=True)
class MessageDraft:
    """Одно Discord-сообщение шага: упорядоченные атомы контента.

    ``atoms`` — ``("text", str)`` | ``("media", MediaSlot)`` в порядке
    воспроизведения. Границы атомов значимы для CV2; classic embed
    сохраняет весь текст и порядок attachments (интерливинг
    текст/медиа внутри одного classic-сообщения платформенно
    невозможен — порядок сообщений шагов сохраняется).
    """

    index: int                        # 0..n-1 сообщений шага
    part_count: int                   # сообщений в шаге
    is_first: bool
    is_last: bool
    replic: bool = False              # placement=replic → компактный вид
    atoms: tuple[Any, ...] = ()
    text_length: int = 0
    attachment_count: int = 0
    upload_bytes: int = 0


@dataclass(frozen=True)
class Compilation:
    """Результат ``renderer.compile(plan)`` — проверяемая структура
    до отправки (preflight/test introspection)."""

    plan_key: str
    phase: PhaseKind
    step_index: int
    steps_total: int
    drafts: tuple[MessageDraft, ...]
    context: RenderContext
    assets_resolver: Any = field(default=None, repr=False,
                                 compare=False)
    warnings: tuple[str, ...] = ()
    # Hybrid Renderer: тип Discord payload, выбранный ДО публикации
    # и зафиксированный в publication plan ("cv2" | "classic").
    # CV2 File components — download-only, поэтому audio и любые
    # media без native CV2 player переводят payload в classic
    # embed+attachments (native inline players).
    payload_kind: str = "classic"


# ------------------------------------------------------- publications

@dataclass
class _PublicationState:
    plan_phase: PhaseKind
    step_index: int
    steps_total: int
    duration_ms: int | None
    drafts: tuple[MessageDraft, ...]
    context: RenderContext
    use_components: bool
    modes: tuple[Any, ...] = ()       # фактический режим на каждый draft
    messages: tuple[Any, ...] = ()    # discord.Message | None (replay)


@dataclass
class StepPublication:
    """Подтверждённая публикация ОДНОГО шага фазы (1..N сообщений).

    ``receipt`` — contracts.PublishReceipt с ``messages[]``; выдаётся
    только после успешной публикации ВСЕХ сообщений шага.
    """

    receipt: PublishReceipt
    published_at_ms: int
    internal: Any = field(default=None, repr=False, compare=False)

    @property
    def question_key(self) -> str:
        return self.receipt.question_key

    @property
    def phase(self) -> PhaseKind:
        return self.receipt.phase

    @property
    def step_index(self) -> int:
        return self.receipt.step_index

    @property
    def message_ids(self) -> tuple[int, ...]:
        return self.receipt.message_ids

    @property
    def messages(self) -> tuple[Any, ...]:
        state = self.internal
        if state is None:
            return ()
        return tuple(m for m in state.messages if m is not None)

    @property
    def primary_message(self):
        msgs = self.messages
        return msgs[0] if msgs else None

    @property
    def primary_receipt(self) -> PublishReceipt:
        return self.receipt

    def handle(self, renderer: QuizTimeRenderer,
               channel: Any) -> PublicationHandle:
        return PublicationHandle(renderer=renderer, channel=channel,
                                 publication=self)


class PublicationHandle:
    """Живой handle для update_timer/edit/cleanup после публикации."""

    def __init__(self, *, renderer: QuizTimeRenderer, channel: Any,
                 publication: StepPublication) -> None:
        self.renderer = renderer
        self.channel = channel
        self.publication = publication

    @property
    def messages(self):
        return self.publication.messages

    async def update_timer(self, *, deadline_ts: float | None = None
                           ) -> list[Any]:
        """Обновить отсчёт времени на всех сообщениях шага.

        Режим каждого сообщения (CV2/classic) берётся из фактической
        публикации, не из текущей настройки renderer. Attachments
        сохраняются через ``attachments=msg.attachments``."""
        return await self.renderer.refresh_step(
            self.publication, deadline_ts=deadline_ts)

    async def delete_all(self) -> int:
        """Удалить все сообщения шага (cleanup/cancel)."""
        return await self.renderer.delete_step(self.publication)


# ------------------------------------------------------------- renderer

class QuizTimeRenderer:
    """RenderPlan -> Discord. С journal — durable per-step publication
    (intents/claims/per-message receipts Agent 06); без journal —
    volatile nonce-dedupe режим. Безопасен для повторных вызовов с тем
    же idempotency_key: повтор не дублирует сообщения."""

    def __init__(self, *,
                 assets: Any = None,
                 media_resolver: Any = None,   # deprecated alias
                 publish_journal: PublishJournal | None = None,
                 channel: Any = None,
                 bot_user_id: int | None = None,
                 prefer_components: bool = True,
                 auto_fallback: bool = True,
                 max_attempts: int = MAX_RATE_RETRIES,
                 reconcile_history_limit: int = MAX_HISTORY_SCAN,
                 max_file_bytes: int = MAX_FILE_BYTES) -> None:
        self._default_resolver = _as_resolver(
            assets if assets is not None else media_resolver)
        self._journal = publish_journal
        self._channel = channel
        self._bot_user_id_hint = (int(bot_user_id)
                                  if bot_user_id else None)
        self.prefer_components = prefer_components
        self.auto_fallback = auto_fallback
        self.max_rate_retries = max(0, int(max_attempts))
        self.reconcile_history_limit = int(reconcile_history_limit)
        self.max_file_bytes = int(max_file_bytes)
        self._locks: dict[str, asyncio.Lock] = {}
        self._locks_guard = asyncio.Lock()

    # ------------------------------------------------------- public API

    def bind_channel(self, channel: Any) -> QuizTimeRenderer:
        """Копия renderer с channel по умолчанию (для PhaseRenderer
        seam, где RenderRequest не несёт channel). Locks/journal/
        resolver разделяются — dedupe сохраняется."""
        clone = object.__new__(type(self))
        clone.__dict__.update(self.__dict__)
        clone._channel = channel
        return clone

    async def compile(self, plan: RenderPlan, *,
                      context: RenderContext | None = None,
                      assets: Any = None,
                      media: Any = None,
                      media_resolver: Any = None
                      ) -> Compilation:
        """RenderPlan -> проверенные MessageDraft'ы. Без отправки —
        можно вызывать в preflight."""
        self._validate_plan(plan)
        ctx = self._resolve_context(plan, context)
        resolver = (_as_resolver(assets if assets is not None else media)
                    or _as_resolver(media_resolver)
                    or self._default_resolver)
        warnings: list[str] = []

        prepared = await self._attachments_for_plan(resolver, plan)
        by_key: dict[str, PreparedMedia] = {}
        member_of: dict[str, PreparedMedia] = {}
        for raw in prepared:
            p = _coerce_prepared(raw)
            if p.asset_key:
                by_key[p.asset_key] = p
            for mk in p.member_keys:
                member_of[mk] = p

        atoms = self._plan_atoms(plan, by_key, member_of, resolver,
                                 warnings)
        single = bool((plan.extra or {}).get("single_message"))
        packed = self._pack_drafts(atoms, single=single)
        total = len(packed)
        drafts = tuple(
            MessageDraft(
                index=i, part_count=total,
                is_first=(i == 0), is_last=(i == total - 1),
                replic=_plan_is_replic(plan),
                atoms=part,
                text_length=sum(len(a[1]) for a in part
                                if a[0] == "text"),
                attachment_count=sum(
                    1 for a in part if a[0] == "media"),
                upload_bytes=sum(
                    a[1].prepared.actual_size() for a in part
                    if a[0] == "media"))
            for i, part in enumerate(packed))
        self._validate_drafts(drafts)
        payload_kind = self._decide_payload(drafts)
        return Compilation(plan_key=plan.question_key, phase=plan.phase,
                           step_index=plan.step_index,
                           steps_total=plan.steps_total,
                           drafts=drafts, context=ctx,
                           assets_resolver=resolver,
                           warnings=tuple(warnings),
                           payload_kind=payload_kind)

    async def publish_phase(self, channel: Any, plan: RenderPlan, *,
                            context: RenderContext | None = None,
                            assets: Any = None,
                            media: Any = None,
                            media_resolver: Any = None,
                            journal: PublishJournal | None = None,
                            prefer_components: bool | None = None,
                            phase_kind: str | None = None
                            ) -> StepPublication:
        """Опубликовать ОДИН шаг фазы как 1..N сообщений.

        С journal (default ``self._journal``) — durable flow Agent 06:
        intent -> claim -> per-message send+receipt; ambiguous outcome
        -> reconcile-only, без blind resend. Без journal — volatile
        nonce-dedupe режим с fail-closed history проверкой.
        """
        journal = self._journal if journal is None else journal
        try:
            compilation = await self.compile(
                plan, context=context,
                assets=assets if assets is not None else media,
                media_resolver=media_resolver)
        except V2Error:
            # Идемпотентный replay: шаг уже published — вернуть receipt
            # даже если prepared assets уже недоступны.
            if journal is not None:
                replay = await self._maybe_replay(
                    journal, plan, channel, context)
                if replay is not None:
                    return replay
            raise
        if not compilation.drafts:
            raise UnsupportedScenario(
                "empty_phase",
                f"{plan.question_key}: нет отображаемого контента")
        ctx = compilation.context
        if ctx.generation < 1:
            raise PreflightFailed(
                "generation_required",
                "RenderContext.generation >= 1 обязателен для "
                "publish (receipt generation=0 запрещён)")
        channel_id = self._channel_id(channel)
        idem = self._idempotency_key(plan, ctx)
        # Hybrid Renderer: тип payload определён при compile и
        # сохранён в publication plan (Compilation.payload_kind ->
        # journal payload identity). CV2 — только когда весь media
        # контент имеет native CV2 player (image/video gallery);
        # audio и прочее без player'а -> classic embed+attachments.
        use_cv2 = ((self.prefer_components
                    if prefer_components is None
                    else prefer_components)
                   and compilation.payload_kind == "cv2")
        lease_cm = self._lease_context(compilation.assets_resolver, plan)
        with lease_cm:
            lock = await self._key_lock(idem)
            async with lock:
                if journal is not None:
                    return await self._publish_durable(
                        channel, plan, compilation, ctx, idem, journal,
                        use_cv2, channel_id, phase_kind)
                return await self._publish_volatile(
                    channel, plan, compilation, ctx, idem, use_cv2,
                    channel_id)

    # ------------------------------------------- PhaseRenderer seam (04)

    async def render(self, request: Any) -> Any:
        """Agent 04 ``PhaseRenderer`` protocol: RenderRequest ->
        ``PublishReceipt`` для kind in {phase,hint}; message(s) для
        announcement/notice/leaderboard. Никогда не принимает
        AnswerSpec/QuestionIR — ``request.question`` игнорируется
        (публичный контент только из RenderPlan)."""
        return await self._dispatch(request, want_publication=False)

    async def publish(self, request: Any) -> StepPublication:
        """То же, что ``render``, но возвращает StepPublication с
        handle для update_timer/delete_all."""
        out = await self._dispatch(request, want_publication=True)
        assert isinstance(out, StepPublication)
        return out

    async def _dispatch(self, request: Any,
                        want_publication: bool) -> Any:
        kind = str(getattr(request, "kind", "") or "")
        channel = self._resolve_request_channel(request)
        if channel is None:
            raise PreflightFailed("channel_required",
                                  "renderer не привязан к каналу")
        if kind in ("phase", "hint"):
            plan = getattr(request, "plan", None)
            if plan is None:
                raise PreflightFailed("render_request_missing_plan",
                                      f"kind={kind} без RenderPlan")
            ctx = self._context_for_request(request)
            phase_kind = "hint" if kind == "hint" else None
            pub = await self.publish_phase(
                channel, plan, context=ctx, journal=self._journal,
                phase_kind=phase_kind,
                assets=self._request_assets(request))
            return pub if want_publication else pub.receipt
        return await self._render_text_request(request, channel)

    def _request_assets(self, request: Any) -> Any:
        """Fallback-резолвер из ``request.assets`` (AssetRef engine
        Agent 04), если renderer не сконфигурирован canonical
        Agent-02 resolver. storage_path -> prepared file; без пути
        элемент считается unresolved и упадёт в AssetNotReady."""
        if self._default_resolver is not None:
            return None
        refs = getattr(request, "assets", None) or ()
        if not refs:
            return None
        out: dict[str, PreparedMedia] = {}
        for ref in refs:
            key = str(getattr(ref, "asset_key", "") or "")
            path = str(getattr(ref, "storage_path", "") or "")
            if not key or not path:
                continue
            out[key] = PreparedMedia(
                asset_key=key, path=Path(path),
                filename=Path(path).name,
                mime=str(getattr(ref, "mime", "") or ""),
                kind=str(getattr(ref, "kind", "") or "image"),
                size=int(getattr(ref, "size", 0) or 0))
        return out or None

    async def _render_text_request(self, request: Any,
                                   channel: Any) -> Any:
        """announcement/notice/leaderboard — простые текстовые
        сообщения (best-effort, без journal)."""
        text = str(getattr(request, "text", "") or "")
        info = getattr(request, "info", None) or {}
        if not text and isinstance(info, Mapping):
            text = str(info.get("text", "") or "")
        text = text.strip()
        if not text:
            return None
        # Soft Dark: announcement/leaderboard — единые embed-карточки
        # продукта; notice остаётся компактным plain-текстом.
        kind = str(getattr(request, "kind", "") or "")
        if kind in ("announcement", "leaderboard"):
            embed = discord.Embed(
                description=text[:CLASSIC_DESC_LIMIT],
                color=_ACCENT)
            try:
                return await channel.send(embed=embed)
            except Exception:
                logger.exception("v2 styled send failed kind=%s",
                                 kind)
        sent: list[Any] = []
        # текстовые уведомления engine — user-mentions разрешены
        # (leaderboard), everyone/roles — нет.
        mentions = discord.AllowedMentions(everyone=False, users=True,
                                           roles=False)
        for chunk in _chunk_text(text, 1900):
            sent.append(await channel.send(content=chunk,
                                           allowed_mentions=mentions))
        return sent if len(sent) > 1 else (sent[0] if sent else None)

    # ---------------------------------------------------- timer/edit

    async def refresh_step(self, publication: StepPublication, *,
                           deadline_ts: float | None = None
                           ) -> list[Any]:
        """Пересобрать и отредактировать все сообщения шага
        (синхронизация дедлайна после фактической публикации).

        Режим каждого сообщения — фактический (CV2/classic), не
        текущая настройка renderer. Attachments сохраняются через
        ``attachments=msg.attachments`` (per-draft)."""
        state = publication.internal
        if state is None:
            raise PublishFailed("no_publication_state",
                                "refresh_step: нет compiled state")
        ctx = state.context
        if deadline_ts is not None:
            ctx = replace(ctx, deadline_ts=deadline_ts)
            state = replace(state, context=ctx)
            publication.internal = state
        edited: list[Any] = []
        new_messages: list[Any] = []
        for idx, (msg, draft) in enumerate(
                zip(state.messages, state.drafts)):
            if msg is None:
                new_messages.append(None)
                continue
            mode = state.modes[idx] if idx < len(state.modes) else None
            if mode is None:
                mode = self._detect_mode(msg)
            use_cv2 = bool(mode)
            if use_cv2:
                payload, _stats = self._cv2_view(
                    draft, phase=state.plan_phase,
                    step_index=state.step_index,
                    steps_total=state.steps_total,
                    duration_ms=state.duration_ms, ctx=ctx)
                kwargs: dict[str, Any] = {"view": payload}
            else:
                payload = self._classic_embed(
                    draft, phase=state.plan_phase,
                    step_index=state.step_index,
                    steps_total=state.steps_total,
                    duration_ms=state.duration_ms, ctx=ctx)
                kwargs = {"embed": payload} if payload is not None else {}
            kwargs["attachments"] = list(msg.attachments)
            kwargs["allowed_mentions"] = discord.AllowedMentions.none()
            edited_msg = await msg.edit(**kwargs)
            edited.append(edited_msg)
            new_messages.append(edited_msg)
        state.messages = tuple(new_messages)
        return edited

    async def delete_step(self, publication: StepPublication) -> int:
        """Удалить все сообщения шага. Возвращает число удалённых."""
        deleted = 0
        for msg in publication.messages:
            try:
                await msg.delete()
                deleted += 1
            except Exception:
                logger.debug("qt2 delete_step: msg delete failed",
                             exc_info=True)
        return deleted

    # ------------------------------------------------------ internals

    # -- locks / identity ----------------------------------------------

    async def _key_lock(self, idem: str) -> Any:
        async with self._locks_guard:
            lock = self._locks.get(idem)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[idem] = lock
            return lock

    @staticmethod
    def _channel_id(channel: Any) -> int:
        cid = int(getattr(channel, "id", 0) or 0)
        if cid <= 0:
            raise PreflightFailed("no_channel_id",
                                  "у канала нет валидного id")
        return cid

    def _bot_user_id(self, channel: Any) -> int | None:
        state = getattr(channel, "_state", None)
        su = getattr(state, "self_user", None)
        if su is not None and getattr(su, "id", None):
            return int(su.id)
        sid = getattr(state, "self_id", None)
        if sid:
            return int(sid)
        me = getattr(channel, "me", None)
        if me is None:
            me = getattr(getattr(channel, "guild", None), "me", None)
        if me is not None and getattr(me, "id", None):
            return int(me.id)
        return self._bot_user_id_hint

    @staticmethod
    def _detect_mode(msg: Any) -> bool:
        """Фактический режим опубликованного сообщения: CV2 или
        classic — по флагу/компонентам, НЕ по текущей настройке
        renderer (требование recovery)."""
        flags = getattr(msg, "flags", None)
        if flags is not None and getattr(flags, "components_v2", False):
            return True
        comps = getattr(msg, "components", None) or ()
        for c in comps:
            t = getattr(c, "type", None)
            t = getattr(t, "value", t)
            try:
                t = int(t)
            except (TypeError, ValueError):
                continue
            if t in (9, 10, 12, 13, 14, 15, 16, 17):  # CV2 component types
                return True
        return False

    async def _fetch_message(self, channel: Any, message_id: int
                             ) -> Any | None:
        fetch = getattr(channel, "fetch_message", None)
        if fetch is None:
            return None
        try:
            return await fetch(int(message_id))
        except Exception:
            logger.debug("qt2 fetch_message %s failed", message_id,
                         exc_info=True)
            return None

    # -- validation -------------------------------------------------

    @staticmethod
    def _validate_plan(plan: RenderPlan) -> None:
        if not isinstance(plan, RenderPlan):
            raise TypeError(
                "renderer принимает только RenderPlan; QuestionIR/"
                "AnswerSpec сюда не передаются")
        if not plan_is_public(plan):
            raise V2Error("render_plan_not_public",
                          f"{getattr(plan, 'question_key', '?')}: план "
                          "содержит запрещённые ключи")
        if not plan.question_key:
            raise PreflightFailed("empty_question_key",
                                  "RenderPlan без question_key")
        QuizTimeRenderer._assert_json_safe_plan(plan)
        # фазовая изоляция reveal: только ANSWER-фаза post-close
        if plan.reveal is not None and plan.phase is not PhaseKind.ANSWER:
            raise V2Error("render_plan_reveal_leak",
                          f"{plan.question_key}: reveal вне ANSWER")
        if plan.phase is PhaseKind.ANSWER and plan.reveal is None:
            raise UnsupportedScenario(
                "missing_answer_reveal",
                f"{plan.question_key}: ANSWER-план без reveal")

    @staticmethod
    def _assert_json_safe_plan(plan: RenderPlan) -> None:
        """Public-only boundary (TZ): options/extra структура плана
        обязана быть JSON-совместимой. ``plan_is_public`` проверяет
        ключи сериализованного dict — но asdict() превращает
        контрабандный QuestionIR/AnswerSpec внутри ``extra`` в
        обычный dict и ключевая проверка его не ловит. Живой объект
        здесь отсекает любые не-JSON значения (dataclass-инстансы,
        bytes, callables) до того, как они попадут в payload/journal.
        """
        def walk(node: Any, path: str) -> None:
            if node is None or isinstance(node, (str, int, float,
                                                 bool)):
                return
            if isinstance(node, (list, tuple)):
                for i, v in enumerate(node):
                    walk(v, f"{path}[{i}]")
                return
            if isinstance(node, dict):
                for k, v in node.items():
                    if not isinstance(k, str):
                        raise V2Error(
                            "render_plan_not_public",
                            f"{plan.question_key}: не-строковый ключ "
                            f"{path}.{k!r}")
                    walk(v, f"{path}.{k}")
                return
            raise V2Error(
                "render_plan_not_public",
                f"{plan.question_key}: {path} содержит "
                f"не-JSON значение {type(node).__name__}")

        for label, mapping in (
                ("options", plan.options), ("extra", plan.extra)):
            walk(mapping or {}, label)
        for i, item in enumerate(plan.items):
            walk(item.options or {}, f"items[{i}].options")
            walk(item.extra or {}, f"items[{i}].extra")
        if plan.reveal is not None:
            walk(plan.reveal.extra or {}, "reveal.extra")

    @staticmethod
    def _resolve_context(plan: RenderPlan,
                         context: RenderContext | None) -> RenderContext:
        base = context or RenderContext()
        opts = dict(plan.options or {})
        extra = dict(plan.extra or {})
        phase_extra = dict(extra.get("phase_extra") or {})

        def pick(key: str, default: Any) -> Any:
            for src in (opts, extra, phase_extra):
                if key in src and src[key] is not None:
                    return src[key]
            return default

        deadline_ts = base.deadline_ts
        if deadline_ts is None:
            if plan.deadline_ms:
                deadline_ts = plan.deadline_ms / 1000.0
            else:
                v = pick("deadline_ts", None)
                if v is not None:
                    deadline_ts = float(v)
        rev = pick("revision_id", base.revision_id)
        return RenderContext(
            question_number=int(pick("question_number",
                                     base.question_number) or 0),
            total_questions=int(pick("total_questions",
                                     base.total_questions) or 0),
            theme_name=str(pick("theme_name", base.theme_name) or ""),
            round_name=str(pick("round_name", base.round_name) or ""),
            max_points=min(int(pick("max_points", base.max_points)
                               or MAX_POINTS), MAX_POINTS),
            generation=int(pick("generation", base.generation) or 0),
            idempotency_key=str(pick("idempotency_key",
                                     base.idempotency_key) or ""),
            session_id=str(pick("session_id", base.session_id) or ""),
            round_id=str(pick("round_id", base.round_id) or ""),
            revision_id=(int(rev) if rev is not None else None),
            deadline_ts=deadline_ts,
            show_instructions=bool(pick("show_instructions",
                                        base.show_instructions)),
            accent_color=int(pick("accent_color", base.accent_color)
                             or _ACCENT),
            extra=dict(base.extra))

    def _context_for_request(self, request: Any) -> RenderContext:
        info = dict(getattr(request, "info", None) or {})

        def gi(key: str, default: int = 0) -> int:
            try:
                return int(getattr(request, key, None)
                           or info.get(key) or default)
            except (TypeError, ValueError):
                return default

        return RenderContext(
            question_number=gi("question_number"),
            total_questions=gi("total_questions"),
            theme_name=str(info.get("theme_name", "") or ""),
            round_name=str(info.get("round_name", "") or ""),
            generation=gi("generation"),
            idempotency_key=str(
                getattr(request, "idempotency_key", "") or ""),
            session_id=str(info.get("session_id", "") or ""),
            round_id=str(getattr(request, "round_id", "") or ""),
            revision_id=(int(info["revision_id"])
                         if info.get("revision_id") is not None else None),
            extra=info)

    def _resolve_request_channel(self, request: Any) -> Any:
        if self._channel is not None:
            return self._channel
        ch = getattr(request, "channel", None)
        if ch is not None:
            return ch
        info = getattr(request, "info", None) or {}
        if isinstance(info, Mapping):
            return info.get("channel")
        return None

    # -- assets ---------------------------------------------------------

    async def _attachments_for_plan(self, resolver: Any,
                                    plan: RenderPlan) -> list[Any]:
        """SEAM Agent 02: ``attachments_for_plan(plan)`` (sync|async)
        или per-key ``resolve`` адаптер. Пустой список — только если
        медиа-items нет; отсутствие обязательного актива — ошибка
        ниже по плану, не здесь."""
        if resolver is None:
            return []
        fn = getattr(resolver, "attachments_for_plan", None)
        if fn is not None:
            result = fn(plan)
            if inspect.isawaitable(result):
                result = await result
            return list(result or [])
        rslv = getattr(resolver, "resolve", None)
        if rslv is not None:
            out: list[Any] = []
            for it in plan.items:
                if it.kind is ItemKind.TEXT or not it.asset_key:
                    continue
                value = rslv(it.asset_key)
                if inspect.isawaitable(value):
                    value = await value
                if value is not None:
                    out.append(value)
            return out
        return []

    def _lease_context(self, resolver: Any, plan: RenderPlan
                       ) -> Any:
        """Asset leases Agent 02 до завершения отправки: prepared
        файлы не эвиктятся LRU, пока шаг публикуется. Поддерживается
        ``resolver.leases(keys)`` или ``resolver.store.leases(keys)``
        (sync context manager)."""
        keys = tuple({it.asset_key for it in plan.items
                      if it.asset_key})
        if not keys or resolver is None:
            return contextlib.nullcontext()
        store = getattr(resolver, "store", resolver)
        leases = getattr(store, "leases", None)
        if not callable(leases):
            return contextlib.nullcontext()
        try:
            return leases(keys)
        except TypeError:
            try:
                return leases(list(keys))
            except Exception:
                logger.debug("qt2 asset leases unsupported",
                             exc_info=True)
                return contextlib.nullcontext()
        except Exception:
            logger.debug("qt2 asset leases failed", exc_info=True)
            return contextlib.nullcontext()

    # -- atoms ----------------------------------------------------------

    def _plan_atoms(self, plan: RenderPlan,
                    by_key: Mapping[str, PreparedMedia],
                    member_of: Mapping[str, PreparedMedia],
                    resolver: Any,
                    warnings: list[str]) -> list[tuple[str, Any]]:
        """RenderPlan.items -> упорядоченные атомы одного шага.

        ANSWER-фаза: ``reveal.display_text`` — первый текстовый блок.
        Медиа без prepared-файла — explicit failure (no silent drop,
        внешние URL не публикуются напрямую)."""
        atoms: list[tuple[str, Any]] = []
        display = ""
        if plan.phase is PhaseKind.ANSWER and plan.reveal is not None:
            display = (plan.reveal.display_text or "").strip()
            if display:
                atoms.append(("text", f"**Ответ:** {display}"))
        emitted: set[str] = set()
        for it in plan.items:
            kind = it.kind
            if kind is ItemKind.TEXT:
                text = (it.value or "").strip()
                # ANSWER-фаза: текстовый item, дублирующий canonical
                # reveal.display_text, не повторяем — ответ
                # показывается ровно один раз.
                if (plan.phase is PhaseKind.ANSWER and display
                        and text == display):
                    continue
                if text:
                    atoms.append(("text", text))
                continue
            if kind is ItemKind.HTML:
                slot_text = self._html_text(it, by_key)
                if slot_text.strip():
                    atoms.append(("text", _fence_html(slot_text)))
                continue
            slot = self._media_slot(it, by_key, member_of, emitted,
                                    resolver is not None)
            if slot is not None:
                atoms.append(("media", slot))
        return atoms

    def _html_text(self, item: ContentItem,
                   by_key: Mapping[str, PreparedMedia]) -> str:
        """HTML только после безопасной подготовки Agent 02: читаем
        подготовленный текстовый файл и показываем как неисполняемый
        fenced-контекст. Сырой HTML без prepared asset — failure."""
        if not item.asset_key:
            raise AssetNotReady(
                "html_not_prepared",
                "HTML item без asset_key: безопасная подготовка "
                "Agent 02 обязательна")
        prepared = by_key.get(item.asset_key)
        if prepared is None:
            raise AssetNotReady(
                "html_not_prepared",
                f"asset_key={item.asset_key!r}: prepared HTML "
                "asset отсутствует")
        try:
            with prepared.open_binary() as f:
                raw = f.read(HTML_MAX_BYTES + 1)
        except OSError as exc:
            raise AssetNotReady(
                "html_read_failed",
                f"asset_key={item.asset_key!r}: {exc}") from exc
        if len(raw) > HTML_MAX_BYTES:
            raise AssetNotReady(
                "html_too_large",
                f"asset_key={item.asset_key!r}: >{HTML_MAX_BYTES}b")
        return raw.decode("utf-8", errors="replace")

    def _media_slot(self, item: ContentItem,
                    by_key: Mapping[str, PreparedMedia],
                    member_of: Mapping[str, PreparedMedia],
                    emitted: set[str],
                    have_resolver: bool) -> MediaSlot | None:
        """ContentItem -> MediaSlot. None — элемент подавлен
        композицией (member уже показан)."""
        value = (item.value or "").strip()
        if not item.asset_key:
            if value.startswith(("http://", "https://")):
                raise AssetNotReady(
                    "external_media_unprepared",
                    f"{item.kind.value}: внешний URL не прошёл "
                    "подготовку Agent 02 — прямая публикация "
                    "непроверенных медиа запрещена")
            raise AssetNotReady(
                "unresolved_media",
                f"{item.kind.value} item без asset_key "
                "(значение источника не раскрывается)")
        # Композиция image+audio->MP4: member-элементы подавлены,
        # файл эмитится на позиции первого member'а.
        comp = member_of.get(item.asset_key)
        if comp is not None:
            if comp.asset_key in emitted:
                return None
            emitted.add(comp.asset_key)
            prepared = comp
        else:
            if item.asset_key in emitted:
                return None      # повторный показ того же актива
            prepared = by_key.get(item.asset_key)
            if prepared is None:
                if not have_resolver:
                    raise AssetNotReady(
                        "no_media_resolver",
                        f"asset_key={item.asset_key!r}: renderer не "
                        "имеет assets-resolver для prepared files")
                raise AssetNotReady(
                    "asset_not_resolved",
                    f"asset_key={item.asset_key!r}: resolver не "
                    "вернул prepared файл для обязательного актива")
            emitted.add(item.asset_key)
        kind_str = prepared.kind_str
        if kind_str == "text":
            # prepared текстовый файл для медиа-item — misclassification
            kind_str = _kind_for_item(item)
        _check_media_consistency(kind_str, prepared.mime,
                                 prepared.filename or value)
        size = prepared.actual_size()
        if size <= 0:
            raise AssetNotReady(
                "asset_empty", f"asset_key={item.asset_key!r}")
        if size > self.max_file_bytes:
            raise AssetNotReady(
                "file_too_large",
                f"asset_key={item.asset_key!r}: {size} > "
                f"{self.max_file_bytes}")
        filename = _gen_filename(prepared, item, kind_str)
        return MediaSlot(prepared=prepared, filename=filename,
                         kind=kind_str, is_image=(kind_str == "image"))

    # -- packing ---------------------------------------------------------

    @staticmethod
    def _pack_drafts(atoms: list[tuple[str, Any]], *,
                     single: bool = False
                     ) -> list[tuple[tuple[str, Any], ...]]:
        """Упаковать атомы шага в сообщения с соблюдением лимитов
        Discord (attachments<=10, components<=40, classic text<=budget).
        ``single=True`` (single-message модель): все атомы — ОДИН
        draft; переполнение ловится _validate_drafts/preflight, а не
        молчаливым разделением на сообщения."""
        if single:
            drafts: list[list[tuple[str, Any]]] = [list(atoms)]
            seen: dict[str, int] = {}
            fixed: list[tuple[str, Any]] = []
            for kind, payload in drafts[0]:
                if kind == "media":
                    payload = _dedupe_slot(payload, seen)
                fixed.append((kind, payload))
            return [tuple(fixed)]
        drafts = []
        cur: list[tuple[str, Any]] = []
        cur_text = 0
        cur_attach = 0
        cur_bytes = 0

        def est_comps() -> int:
            texts = sum(1 for a in cur if a[0] == "text")
            media = sum(1 for a in cur if a[0] == "media")
            # header+sub+separator+footer+instructions + media comps
            # (worst case: каждый файл — компонент; gallery сливает
            # только подряд идущие image)
            return 6 + texts + media

        def flush() -> None:
            nonlocal cur, cur_text, cur_attach, cur_bytes
            if cur:
                drafts.append(cur)
            cur, cur_text, cur_attach, cur_bytes = [], 0, 0, 0

        for atom in atoms:
            kind, payload = atom
            if kind == "text":
                for chunk in _chunk_text(payload, TEXT_CHUNK_LIMIT):
                    if cur and (cur_text + len(chunk)
                                > CLASSIC_TEXT_BUDGET
                                or est_comps() + 1
                                > MAX_COMPONENTS_PER_MESSAGE - 4
                                or cur_bytes
                                > MAX_TOTAL_UPLOAD_BYTES):
                        flush()
                    cur.append(("text", chunk))
                    cur_text += len(chunk)
                continue
            # media atom
            size = int(payload.prepared.actual_size() or 0)
            if (cur_attach >= MAX_ATTACHMENTS_PER_MESSAGE
                    or est_comps() + 1
                    > MAX_COMPONENTS_PER_MESSAGE - 4
                    or cur_bytes + size > MAX_TOTAL_UPLOAD_BYTES):
                flush()
            cur.append(atom)
            cur_attach += 1
            cur_bytes += size
        flush()

        out: list[tuple[tuple[str, Any], ...]] = []
        for d in drafts:
            seen: dict[str, int] = {}
            fixed: list[tuple[str, Any]] = []
            for kind, payload in d:
                if kind == "media":
                    payload = _dedupe_slot(payload, seen)
                fixed.append((kind, payload))
            out.append(tuple(fixed))
        return out

    def _decide_payload(self, drafts: Sequence[MessageDraft]
                        ) -> str:
        """Hybrid Renderer: выбрать Discord payload для compilation.

        CV2 LayoutView поддерживает native players только для
        image/video (MediaGallery); audio и любые media без
        CV2-представления обязаны идти classic embed+attachments —
        CV2 File component даёт download-only (probe P3 FAIL).
        """
        if not self.prefer_components:
            return "classic"
        for d in drafts:
            for kind, slot in d.atoms:
                if kind != "media":
                    continue
                k = slot.kind
                if k not in ("image", "video"):
                    return "classic"
        return "cv2"

    # -- draft validation -----------------------------------------------

    @staticmethod
    def _validate_drafts(drafts: Sequence[MessageDraft]) -> None:
        problems: list[str] = []
        for d in drafts:
            has_text = any(a[0] == "text" for a in d.atoms)
            has_media = any(a[0] == "media" for a in d.atoms)
            if not has_text and not has_media:
                problems.append(f"draft#{d.index}: пустой контент")
            if d.attachment_count > MAX_ATTACHMENTS_PER_MESSAGE:
                problems.append(
                    f"draft#{d.index}: attachments {d.attachment_count} "
                    f"> {MAX_ATTACHMENTS_PER_MESSAGE}")
            if d.upload_bytes > MAX_TOTAL_UPLOAD_BYTES:
                problems.append(
                    f"draft#{d.index}: upload {d.upload_bytes} > "
                    f"{MAX_TOTAL_UPLOAD_BYTES}")
            names = [a[1].filename for a in d.atoms if a[0] == "media"]
            if len({n.lower() for n in names}) != len(names):
                problems.append(
                    f"draft#{d.index}: filename collision в сообщении")
        if problems:
            raise PreflightFailed("draft_limits", "; ".join(problems))

    # -- publish: durable -----------------------------------------------

    async def _publish_durable(self, channel: Any, plan: RenderPlan,
                               compilation: Compilation,
                               ctx: RenderContext, idem: str,
                               journal: PublishJournal,
                               use_cv2: bool, channel_id: int,
                               phase_kind: str | None
                               ) -> StepPublication:
        """Durable flow §5.1: intent -> claim -> per-message
        claim/send/receipt. Ambiguous -> reconcile-only."""
        session_id = (ctx.session_id
                      or str(getattr(journal, "session_id", "") or ""))
        if not session_id:
            raise PreflightFailed(
                "session_id_required",
                "durable publish требует session_id: "
                "RenderContext.session_id или session-bound journal")
        if not ctx.round_id:
            raise PreflightFailed(
                "round_id_required",
                "durable publish требует RenderContext.round_id")
        drafts = compilation.drafts
        payload = self._payload_identity(plan, compilation)
        intent = await journal.record_publish_intent(
            session_id=session_id, round_id=ctx.round_id,
            idempotency_key=idem, question_key=plan.question_key,
            phase_kind=phase_kind or plan.phase.value,
            phase_index=plan.phase_index, generation=ctx.generation,
            step_seq=plan.step_index, channel_id=channel_id,
            revision_id=ctx.revision_id,
            message_ordinals=list(range(len(drafts))),
            payload=payload)
        ev_state = str(intent.get("state") or "")
        if ev_state == "published":
            replay = await self._publication_from_event(
                journal, idem, channel, ctx, plan, compilation,
                channel_id)
            if replay is not None:
                return replay
            raise PublishFailed("receipt_incomplete",
                                f"{idem}: event published, но msgs "
                                "неполные")
        if ev_state == "unknown":
            # ambiguous outcome зафиксирован — только reconcile,
            # никогда blind resend.
            rec = await self._reconcile_step(
                journal, idem, channel, ctx, plan, compilation,
                channel_id)
            if rec is not None:
                return rec
            raise PublishFailed(
                "publish_unresolved",
                f"{idem}: state=unknown, reconcile не подтвердил")
        if ev_state in ("intent", "failed"):
            if not intent.get("should_send"):
                raise PublishFailed(
                    "publish_not_sendable",
                    f"{idem}: state={ev_state}")
            claim = await journal.mark_publish_sending(
                idem, generation=ctx.generation)
            if claim is None:
                ev = await journal.publish_event(idem)
                st = str((ev or {}).get("state") or "missing")
                if st == "published":
                    replay = await self._publication_from_event(
                        journal, idem, channel, ctx, plan,
                        compilation, channel_id)
                    if replay is not None:
                        return replay
                raise PublishFailed("claim_lost",
                                    f"{idem}: state={st}")
        elif ev_state != "sending":
            # cancelled/partial/прочие terminal — resend запрещён
            raise PublishFailed(
                "publish_not_sendable",
                f"{idem}: state={ev_state}")
        # ev_state == "sending" — resume после crash: per-message
        # claims атомарно разведут конкурентных worker'ов.

        sent: list[PublishMessage] = []
        handles: list[Any] = []
        modes: list[Any] = []
        state = _PublicationState(
            plan_phase=plan.phase, step_index=plan.step_index,
            steps_total=plan.steps_total,
            duration_ms=plan.duration_ms, drafts=drafts, context=ctx,
            use_components=use_cv2)

        for i, draft in enumerate(drafts):
            nonce = _nonce(idem, i)
            row = await journal.claim_publish_message(
                idem, i, generation=ctx.generation)
            if row is None:
                # msg уже claimed/published/unknown — inspect, не send
                resolved = await self._resolve_claimed_msg(
                    journal, idem, i, nonce, channel, ctx, draft,
                    channel_id, compilation)
                if resolved is None:
                    raise PartialPublishError(
                        "msg_unresolved",
                        f"{idem}: ordinal={i} claim потерян",
                        sent=sent, failed_index=i,
                        total=len(drafts))
                msg, mode, pm = resolved
                sent.append(pm)
                handles.append(msg)
                modes.append(mode)
                continue
            # claim выигран — отправляем
            try:
                msg, used_cv2 = await self._send_draft(
                    channel, draft, state=state, ctx=ctx, nonce=nonce,
                    prefer_cv2=use_cv2)
            except _AmbiguousSend as exc:
                await journal.record_message_failure(
                    idem, i, str(exc), ambiguous=True,
                    generation=ctx.generation)
                rec = await self._reconcile_one(
                    journal, idem, i, nonce, channel, ctx, channel_id)
                if rec is not None:
                    rmsg, rmode = rec
                    await self._safe_receipt(
                        journal, idem, i, rmsg, channel_id, ctx)
                    sent.append(self._make_publish_message(
                        i, draft, rmsg, rmode))
                    handles.append(rmsg)
                    modes.append(rmode)
                    continue
                raise PartialPublishError(
                    "send_unknown",
                    f"draft#{i}: {exc} — reconcile не подтвердил",
                    sent=sent, failed_index=i, total=len(drafts),
                    ambiguous=True) from exc
            except (_DefiniteSend, AssetNotReady, PreflightFailed,
                    UnsupportedScenario) as exc:
                # доказуемо локальный/pre-send отказ — сообщение
                # не создано, ambiguous=False
                await journal.record_message_failure(
                    idem, i, str(exc), ambiguous=False,
                    generation=ctx.generation)
                raise PartialPublishError(
                    getattr(exc, "reason", "send_failed"),
                    f"draft#{i}/{len(drafts)}: {exc}",
                    sent=sent, failed_index=i, total=len(drafts),
                    ambiguous=False) from exc
            # send подтверждён — durable receipt НЕМЕДЛЕННО
            await self._safe_receipt(journal, idem, i, msg,
                                     channel_id, ctx)
            sent.append(self._make_publish_message(i, draft, msg,
                                                   used_cv2))
            handles.append(msg)
            modes.append(used_cv2)

        # финальная проверка: event обязан быть published
        ev = await journal.publish_event(idem)
        ev_state = str((ev or {}).get("state") or "")
        if ev_state != "published":
            raise PartialPublishError(
                "incomplete_finalize",
                f"{idem}: event state={ev_state} после всех sends",
                sent=sent, failed_index=len(drafts) - 1,
                total=len(drafts))
        receipt = self._build_receipt(plan, ctx, idem, channel_id, sent)
        state.messages = tuple(handles)
        state.modes = tuple(modes)
        state.use_components = use_cv2
        return StepPublication(receipt=receipt,
                               published_at_ms=receipt.published_at_ms,
                               internal=state)

    async def _safe_receipt(self, journal: PublishJournal,
                            idem: str, ordinal: int, msg: Any,
                            channel_id: int,
                            ctx: RenderContext) -> None:
        mid = int(getattr(msg, "id", 0) or 0)
        if mid <= 0:
            raise PublishFailed("bad_message_id",
                                f"{idem}: ordinal={ordinal} id={mid}")
        await journal.record_message_receipt(
            idem, ordinal, message_id=mid, channel_id=channel_id,
            generation=ctx.generation)

    async def _resolve_claimed_msg(self, journal: PublishJournal,
                                   idem: str, ordinal: int,
                                   nonce: str, channel: Any,
                                   ctx: RenderContext,
                                   draft: MessageDraft,
                                   channel_id: int,
                                   compilation: Compilation
                                   ) -> tuple[Any, Any, PublishMessage] | None:
        """msg уже claimed/published/unknown: published -> переиспользовать
        message_id; sending/unknown -> reconcile по nonce; иначе None."""
        msgs = await journal.publish_event_messages(idem)
        row = next((m for m in msgs
                    if int(m.get("ordinal", -1)) == ordinal), None)
        rstate = str(row.get("state")) if row else "missing"
        if rstate == "published" and row.get("message_id"):
            mid = int(row["message_id"])
            msg = await self._fetch_message(channel, mid)
            mode = self._detect_mode(msg) if msg is not None else None
            return (msg, mode,
                    self._make_publish_message(ordinal, draft, msg,
                                               mode, mid=mid))
        if rstate in ("sending", "unknown", "intent"):
            rec = await self._reconcile_one(
                journal, idem, ordinal, nonce, channel, ctx,
                channel_id)
            if rec is not None:
                rmsg, rmode = rec
                return (rmsg, rmode,
                        self._make_publish_message(ordinal, draft,
                                                   rmsg, rmode))
        return None

    async def _reconcile_one(self, journal: PublishJournal,
                             idem: str, ordinal: int, nonce: str,
                             channel: Any, ctx: RenderContext,
                             channel_id: int
                             ) -> tuple[Any, bool] | None:
        """Найти подтверждение send по nonce (автор+канал проверяются)
        и записать receipt. None — исход остаётся unknown."""
        found = await self._reconcile_once(channel, nonce)
        if found is None:
            return None
        msg, is_cv2 = found
        mid = int(getattr(msg, "id", 0) or 0)
        if mid <= 0:
            return None
        await self._safe_receipt(journal, idem, ordinal, msg,
                                 channel_id, ctx)
        return msg, is_cv2

    async def _reconcile_step(self, journal: PublishJournal,
                              idem: str, channel: Any,
                              ctx: RenderContext, plan: RenderPlan,
                              compilation: Compilation,
                              channel_id: int
                              ) -> StepPublication | None:
        """Reconcile события в sending/unknown: по каждому незакрытому
        msg ищем nonce в истории; полный набор -> published,
        частичный -> partial (terminal, безопасный abort upstream)."""
        rows = await journal.publish_event_messages(idem)
        evidence: list[dict[str, Any]] = []
        unresolved = 0
        for row in rows:
            state = str(row.get("state"))
            if state == "published" and row.get("message_id"):
                evidence.append({
                    "ordinal": int(row["ordinal"]),
                    "message_id": int(row["message_id"]),
                    "channel_id": int(row.get("channel_id")
                                      or channel_id)})
                continue
            nonce = _nonce(idem, int(row.get("ordinal", 0)))
            found = await self._reconcile_once(channel, nonce)
            if found is None:
                unresolved += 1
                continue
            msg, _mode = found
            mid = int(getattr(msg, "id", 0) or 0)
            if mid <= 0:
                unresolved += 1
                continue
            await self._safe_receipt(journal, idem,
                                     int(row["ordinal"]), msg,
                                     channel_id, ctx)
            evidence.append({"ordinal": int(row["ordinal"]),
                             "message_id": mid,
                             "channel_id": channel_id})
        if unresolved == 0 and evidence:
            await journal.reconcile_publish_event(
                idem, state="published",
                evidence={"messages": evidence},
                generation=ctx.generation)
            return await self._publication_from_event(
                journal, idem, channel, ctx, plan, compilation,
                channel_id)
        if evidence:
            # частичная публикация — terminal partial, не resend
            await journal.reconcile_publish_event(
                idem, state="partial",
                error="reconcile_incomplete",
                generation=ctx.generation)
        return None

    async def _publication_from_event(self, journal: PublishJournal,
                                      idem: str, channel: Any,
                                      ctx: RenderContext,
                                      plan: RenderPlan,
                                      compilation: Compilation,
                                      channel_id: int
                                      ) -> StepPublication | None:
        """Построить StepPublication из durable event (replay после
        restart/дублирующего вызова). Режим каждого сообщения —
        фактический, определённый по fetched message, не по
        настройке renderer."""
        ev = await journal.publish_event(idem)
        if ev is None or str(ev.get("state")) != "published":
            return None
        rows = ev.get("messages")
        if rows is None:
            rows = await journal.publish_event_messages(idem)
        rows = [m for m in (rows or [])
                if str(m.get("state")) == "published"
                and m.get("message_id")]
        rows.sort(key=lambda m: int(m.get("ordinal", 0)))
        if len(rows) != len(compilation.drafts):
            return None
        sent: list[PublishMessage] = []
        handles: list[Any] = []
        modes: list[Any] = []
        for row in rows:
            i = int(row.get("ordinal", 0))
            draft = (compilation.drafts[i]
                     if 0 <= i < len(compilation.drafts)
                     else compilation.drafts[len(sent)])
            mid = int(row["message_id"])
            msg = await self._fetch_message(channel, mid)
            mode = self._detect_mode(msg) if msg is not None else None
            modes.append(mode)
            handles.append(msg)
            sent.append(self._make_publish_message(i, draft, msg,
                                                   mode, mid=mid))
        receipt = self._build_receipt(plan, ctx, idem, channel_id, sent)
        state = _PublicationState(
            plan_phase=plan.phase, step_index=plan.step_index,
            steps_total=plan.steps_total,
            duration_ms=plan.duration_ms, drafts=compilation.drafts,
            context=ctx, use_components=any(bool(m) for m in modes),
            modes=tuple(modes), messages=tuple(handles))
        return StepPublication(receipt=receipt,
                               published_at_ms=receipt.published_at_ms,
                               internal=state)

    async def _maybe_replay(self, journal: PublishJournal,
                            plan: RenderPlan, channel: Any,
                            context: RenderContext | None
                            ) -> StepPublication | None:
        """Publish_plan упал на asset resolution: если шаг уже
        published — вернуть receipt из journal."""
        try:
            ctx = self._resolve_context(plan, context)
        except Exception:  # noqa: BLE001 — best-effort recovery probe
            return None
        idem = self._idempotency_key(plan, ctx)
        ev = await journal.publish_event(idem)
        if ev is None or str(ev.get("state")) != "published":
            return None
        channel_id = self._channel_id(channel)
        # drafts неизвестны (compile упал) — receipt только по rows
        rows = ev.get("messages")
        if rows is None:
            rows = await journal.publish_event_messages(idem)
        rows = [m for m in (rows or [])
                if str(m.get("state")) == "published"
                and m.get("message_id")]
        rows.sort(key=lambda m: int(m.get("ordinal", 0)))
        sent = [PublishMessage(message_id=int(r["message_id"]),
                               content_kind="mixed",
                               detail=f"ord={r.get('ordinal', 0)}")
                for r in rows]
        receipt = self._build_receipt(plan, ctx, idem, channel_id,
                                      sent)
        return StepPublication(receipt=receipt,
                               published_at_ms=receipt.published_at_ms,
                               internal=None)

    # -- publish: volatile ----------------------------------------------

    async def _publish_volatile(self, channel: Any, plan: RenderPlan,
                                compilation: Compilation,
                                ctx: RenderContext, idem: str,
                                use_cv2: bool, channel_id: int
                                ) -> StepPublication:
        """Режим без durable journal: nonce-dedupe по истории.
        History недоступна -> fail closed (нельзя доказать отсутствие
        прошлой публикации -> resend запрещён)."""
        bot_id = self._bot_user_id(channel)
        if bot_id is None:
            raise PublishFailed(
                "bot_identity_unknown",
                "не удалось определить bot user id — nonce-dedupe "
                "по истории невозможен, publish fail closed")
        drafts = compilation.drafts
        try:
            index = await self._scan_nonce_index(channel, bot_id)
        except PublishFailed:
            raise
        except Exception as exc:
            raise PublishFailed(
                "history_unavailable",
                f"{idem}: channel.history недоступна ({exc}) — "
                "нельзя доказать отсутствие дубля, send запрещён"
            ) from exc
        sent: list[PublishMessage] = []
        handles: list[Any] = []
        modes: list[Any] = []
        state = _PublicationState(
            plan_phase=plan.phase, step_index=plan.step_index,
            steps_total=plan.steps_total,
            duration_ms=plan.duration_ms, drafts=drafts, context=ctx,
            use_components=use_cv2)
        for i, draft in enumerate(drafts):
            nonce = _nonce(idem, i)
            found = index.get(nonce)
            if found is not None:
                msg, is_cv2 = found
                sent.append(self._make_publish_message(i, draft, msg,
                                                       is_cv2))
                handles.append(msg)
                modes.append(is_cv2)
                continue
            try:
                msg, used_cv2 = await self._send_draft(
                    channel, draft, state=state, ctx=ctx, nonce=nonce,
                    prefer_cv2=use_cv2)
            except _AmbiguousSend as exc:
                raise PartialPublishError(
                    "send_unknown",
                    f"draft#{i}: {exc} — reconcile не подтвердил",
                    sent=sent, failed_index=i, total=len(drafts),
                    ambiguous=True) from exc
            except (_DefiniteSend, AssetNotReady, PreflightFailed,
                    UnsupportedScenario) as exc:
                raise PartialPublishError(
                    getattr(exc, "reason", "send_failed"),
                    f"draft#{i}/{len(drafts)}: {exc}",
                    sent=sent, failed_index=i, total=len(drafts),
                    ambiguous=False) from exc
            sent.append(self._make_publish_message(i, draft, msg,
                                                   used_cv2))
            handles.append(msg)
            modes.append(used_cv2)
        receipt = self._build_receipt(plan, ctx, idem, channel_id, sent)
        state.messages = tuple(handles)
        state.modes = tuple(modes)
        state.use_components = use_cv2
        return StepPublication(receipt=receipt,
                               published_at_ms=receipt.published_at_ms,
                               internal=state)

    # -- sending --------------------------------------------------------

    async def _send_draft(self, channel: Any, draft: MessageDraft, *,
                          state: _PublicationState,
                          ctx: RenderContext, nonce: str,
                          prefer_cv2: bool) -> tuple[Any, bool]:
        """Одна попытка send с fallback CV2->classic на доказуемый
        отказ (4xx) и reconcile на неоднозначный исход.

        Возвращает (message, used_cv2). ``discord.File`` пересоздаются
        и закрываются на каждую попытку."""
        mode = bool(prefer_cv2)
        rate_retries = 0
        while True:
            files = self._fresh_files(draft)
            kwargs, stats = self._payload_for(
                draft, state=state, ctx=ctx, mode=mode,
                files=files, nonce=nonce)
            self._validate_send(mode, draft, stats)
            try:
                msg = await channel.send(**kwargs)
                return msg, mode
            except Exception as exc:
                if self._is_rate_limit(exc) \
                        and rate_retries < self.max_rate_retries:
                    rate_retries += 1
                    await asyncio.sleep(
                        min(self._retry_after(exc), _RETRY_AFTER_CAP))
                    continue
                if self._is_definite_client_error(exc):
                    if mode and self.auto_fallback:
                        logger.info(
                            "qt2 components rejected draft=%s -> "
                            "classic fallback: %s", draft.index, exc)
                        mode = False
                        continue
                    raise _DefiniteSend(
                        f"draft#{draft.index}: {exc}") from exc
                # неоднозначная ошибка — ровно одна reconcile-попытка,
                # затем abort. Никакого blind resend.
                found = await self._reconcile_once(channel, nonce)
                if found is not None:
                    msg, detected = found
                    return msg, detected
                raise _AmbiguousSend(
                    f"draft#{draft.index}: {exc}") from exc
            finally:
                self._close_files(files)

    @staticmethod
    def _fresh_files(draft: MessageDraft) -> list[discord.File]:
        files: list[discord.File] = []
        for kind, payload in draft.atoms:
            if kind == "media":
                files.append(payload.prepared.open_file(
                    payload.filename))
        return files

    @staticmethod
    def _close_files(files: Sequence[discord.File]) -> None:
        for f in files:
            try:
                f.close()
            except Exception:  # noqa: BLE001, S110 — file cleanup is best-effort
                pass

    def _payload_for(self, draft: MessageDraft,
                     *, state: _PublicationState, ctx: RenderContext,
                     mode: bool, files: list[discord.File],
                     nonce: str) -> tuple[dict[str, Any], dict[str, Any]]:
        kwargs: dict[str, Any] = {
            "files": files or None,
            "allowed_mentions": discord.AllowedMentions.none(),
            "nonce": nonce,
        }
        if mode:
            view, ncomp = self._cv2_view(
                draft, phase=state.plan_phase,
                step_index=state.step_index,
                steps_total=state.steps_total,
                duration_ms=state.duration_ms, ctx=ctx)
            kwargs["view"] = view
            stats = {"mode": "cv2", "components": ncomp}
        else:
            embed = self._classic_embed(
                draft, phase=state.plan_phase,
                step_index=state.step_index,
                steps_total=state.steps_total,
                duration_ms=state.duration_ms, ctx=ctx)
            if embed is not None:
                kwargs["embed"] = embed
            stats = {"mode": "classic"}
        return kwargs, stats

    def _validate_send(self, mode: bool, draft: MessageDraft,
                       stats: dict[str, Any]) -> None:
        """Валидация ИТОГОВОГО payload перед отправкой — не
        приблизительного размера исходных элементов."""
        if draft.attachment_count > MAX_ATTACHMENTS_PER_MESSAGE:
            raise PreflightFailed(
                "too_many_attachments",
                f"draft#{draft.index}: {draft.attachment_count} > "
                f"{MAX_ATTACHMENTS_PER_MESSAGE}")
        if draft.upload_bytes > MAX_TOTAL_UPLOAD_BYTES:
            raise PreflightFailed(
                "upload_too_large",
                f"draft#{draft.index}: {draft.upload_bytes} > "
                f"{MAX_TOTAL_UPLOAD_BYTES}")
        if stats.get("mode") == "cv2" \
                and int(stats.get("components") or 0) \
                > MAX_COMPONENTS_PER_MESSAGE:
            raise PreflightFailed(
                "too_many_components",
                f"draft#{draft.index}: components "
                f"{stats.get('components')} > "
                f"{MAX_COMPONENTS_PER_MESSAGE}")

    @staticmethod
    def _is_rate_limit(exc: BaseException) -> bool:
        return isinstance(exc, discord.HTTPException) \
            and getattr(exc, "status", None) == 429

    @staticmethod
    def _retry_after(exc: BaseException) -> float:
        ra = getattr(exc, "retry_after", None)
        try:
            return float(ra) if ra else 1.0
        except (TypeError, ValueError):
            return 1.0

    @staticmethod
    def _is_definite_client_error(exc: BaseException) -> bool:
        """4xx (кроме 429 — обрабатывается отдельно) — Discord
        доказуемо отклонил запрос, сообщение НЕ создано."""
        if isinstance(exc, discord.HTTPException):
            status = getattr(exc, "status", None)
            return (status is not None and 400 <= status < 500
                    and status != 429)
        return False

    # -- history / reconcile --------------------------------------------

    async def _scan_nonce_index(self, channel: Any,
                                bot_id: int
                                ) -> dict[str, tuple[Any, bool]]:
        """nonce -> (Message, is_cv2) по последним сообщениям канала.
        Принимаются только сообщения от самого бота в этом канале —
        чужой nonce не считается подтверждением публикации."""
        index: dict[str, tuple[Any, bool]] = {}
        history = getattr(channel, "history", None)
        if history is None:
            return index
        try:
            async for msg in history(limit=self.reconcile_history_limit):
                self._index_message(index, msg, channel, bot_id)
        except TypeError:
            async for msg in history():
                self._index_message(index, msg, channel, bot_id)
        return index

    def _index_message(self, index: dict[str, tuple[Any, bool]],
                       msg: Any, channel: Any, bot_id: int) -> None:
        nonce = getattr(msg, "nonce", None)
        if nonce is None:
            return
        author = getattr(msg, "author", None)
        if getattr(author, "id", None) != bot_id:
            return
        ch = getattr(msg, "channel", None)
        ch_id = getattr(ch, "id", None)
        if ch_id is not None and int(ch_id) != int(channel.id):
            return
        index[str(nonce)] = (msg, self._detect_mode(msg))

    async def _reconcile_once(self, channel: Any,
                              nonce: str) -> tuple[Any, bool] | None:
        """Одна reconcile-попытка после неоднозначного send.

        Ищет nonce в истории с проверкой автора (bot) и канала.
        Отсутствие nonce в последних N сообщениях НЕ считается
        доказательством отсутствия — None = исход unknown."""
        bot_id = self._bot_user_id(channel)
        if bot_id is None:
            logger.warning("qt2 reconcile: bot_user_id unknown")
            return None
        try:
            index = await self._scan_nonce_index(channel, bot_id)
        except Exception:
            logger.debug("qt2 reconcile scan failed", exc_info=True)
            return None
        return index.get(nonce)

    # -- payloads -------------------------------------------------------

    @staticmethod
    def _idempotency_key(plan: RenderPlan,
                         ctx: RenderContext) -> str:
        if ctx.idempotency_key:
            return ctx.idempotency_key
        if plan.idempotency_key:
            return plan.idempotency_key
        digest = hashlib.sha256(
            repr(plan.to_public_dict()).encode("utf-8")).hexdigest()[:24]
        return (f"qt2:{plan.question_key}:{plan.phase.value}:"
                f"{plan.step_index}:{digest}")

    def _payload_identity(self, plan: RenderPlan,
                          compilation: Compilation) -> dict[str, Any]:
        """Стабильный payload digest для publish_events: защита от
        подмены payload между intent и confirm (контракт §5.1.6)."""
        return {
            "plan": plan.to_public_dict(),
            "payload_kind": compilation.payload_kind,
            "drafts": [
                {
                    "ordinal": d.index,
                    "text_sha": hashlib.sha256(
                        "".join(a[1] for a in d.atoms if a[0] == "text")
                        .encode("utf-8")).hexdigest(),
                    "files": [
                        {
                            "asset_key": a[1].prepared.asset_key,
                            "filename": a[1].filename,
                            "mime": a[1].prepared.mime,
                            "kind": a[1].kind,
                            "size": a[1].prepared.actual_size(),
                            "sha256": a[1].prepared.sha256,
                        }
                        for a in d.atoms if a[0] == "media"
                    ],
                }
                for d in compilation.drafts
            ],
        }

    @staticmethod
    def _header_lines(phase: PhaseKind, ctx: RenderContext,
                      step_index: int, steps_total: int,
                      draft: MessageDraft) -> tuple[str, str]:
        """(main_header, sub_header). Soft Dark: одна компактная
        строка «Quiz Time · фаза N/M · тема», без баннеров и
        технических меток шагов/частей."""
        title = _PHASE_TITLES.get(phase, phase.value)
        icon = _soft_icon(phase)
        qnum = ""
        if ctx.question_number:
            qnum = f" {ctx.question_number}"
            if ctx.total_questions:
                qnum += f"/{ctx.total_questions}"
        theme = ctx.theme_name.strip()
        step_seg = ""
        if steps_total > 1:
            step_seg = f" · шаг {step_index + 1}/{steps_total}"
        part_seg = ""
        if draft.part_count > 1:
            part_seg = (f" · часть {draft.index + 1}/"
                        f"{draft.part_count}")
        if draft.index == 0:
            segs = ["**Quiz Time**", f"{icon} {title}{qnum}".strip()]
            if theme:
                segs.append(theme[:80])
            head = " · ".join(segs) + step_seg
            sub = part_seg.lstrip(" ·") if part_seg else ""
            sub = f"-# {sub}" if sub else ""
        else:
            head = ""
            seg = f"{title}{qnum}{step_seg}{part_seg}"
            sub = f"-# {seg}"
        return head, sub

    @staticmethod
    def _footer_text(phase: PhaseKind, ctx: RenderContext,
                     duration_ms: int | None = None) -> str:
        parts: list[str] = []
        if phase is PhaseKind.QUESTION:
            ts = ctx.deadline_ts
            if ts:
                parts.append(f"⏱ <t:{int(ts)}:R>")
            elif duration_ms:
                parts.append(f"⏱ ~{int(-(-duration_ms // 1000))}с")
            parts.append(f"Макс. очков `{min(ctx.max_points, MAX_POINTS)}`")
        else:
            # ANSWER/EXPLANATION: «вопрос N · тема» уже в шапке —
            # footer дублировал её. Оставляем только компактный
            # контекст без повтора (owner: duplicate footers).
            ref = []
            if ctx.question_number:
                ref.append(f"#{ctx.question_number}")
            if ctx.theme_name and phase is PhaseKind.EXPLANATION:
                ref.append(ctx.theme_name[:60])
            if ref:
                parts.append(" · ".join(ref))
        return "-# " + " · ".join(parts) if parts else ""

    # -- CV2 payload -----------------------------------------------------

    def _cv2_view(self, draft: MessageDraft, *, phase: PhaseKind,
                  step_index: int, steps_total: int,
                  duration_ms: int | None,
                  ctx: RenderContext
                  ) -> tuple[discord.ui.LayoutView, int]:
        """Components V2 LayoutView. Возвращает (view, n_components)
        для валидации лимита 40 (вложенные считаются)."""
        head, sub = self._header_lines(phase, ctx, step_index,
                                       steps_total, draft)
        footer = self._footer_text(phase, ctx, duration_ms)
        children: list[discord.ui.Item] = []
        if head.strip():
            children.append(discord.ui.TextDisplay(content=head))
        if sub.strip():
            children.append(discord.ui.TextDisplay(content=sub))
        text_run: list[str] = []

        def flush_text() -> None:
            if not text_run:
                return
            blob = "\n\n".join(text_run)
            text_run.clear()
            for chunk in _chunk_text(blob, TEXT_RUN_LIMIT):
                if chunk.strip():
                    children.append(discord.ui.TextDisplay(
                        content=chunk))

        atoms = list(draft.atoms)
        i = 0
        while i < len(atoms):
            kind, payload = atoms[i]
            if kind == "text":
                text_run.append(payload)
                i += 1
                continue
            flush_text()
            if payload.kind in ("image", "video"):
                # MediaGallery: image+video native players (probe
                # P4: gallery MP4 — inline PASS). Аудио в gallery
                # невозможно — такие планы уходят в classic
                # (_decide_payload).
                gallery: list[MediaSlot] = []
                while (i < len(atoms) and atoms[i][0] == "media"
                       and atoms[i][1].kind in ("image", "video")):
                    gallery.append(atoms[i][1])
                    i += 1
                for chunk in _chunks(gallery, MAX_GALLERY_ITEMS):
                    children.append(discord.ui.MediaGallery(
                        *[_gallery_item(s) for s in chunk]))
                continue
            children.append(_file_component(payload))
            i += 1
        flush_text()
        children.append(discord.ui.Separator())
        if footer:
            children.append(discord.ui.TextDisplay(content=footer))
        # финальная защита от empty TextDisplay
        children = [c for c in children
                    if not (isinstance(c, discord.ui.TextDisplay)
                            and not (c.content or "").strip())]
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(discord.ui.Container(
            *children,
            accent_color=_phase_accent(phase, ctx)))
        # 1 контейнер + children (MediaGallery items не считаются
        # отдельными компонентами — items внутри gallery)
        return view, 1 + len(children)

    # -- classic payload ---------------------------------------------------

    def _classic_embed(self, draft: MessageDraft, *, phase: PhaseKind,
                       step_index: int, steps_total: int,
                       duration_ms: int | None,
                       ctx: RenderContext) -> discord.Embed | None:
        """Classic embed+attachments payload — компилируется
        ОТДЕЛЬНО от CV2 и сохраняет весь контент: текст (без silent
        slicing), порядок attachments, первый image как embed image.
        Возвращает None для media-only replic без текста."""
        head, sub = self._header_lines(phase, ctx, step_index,
                                       steps_total, draft)
        # Embed title не рендерит markdown — снимаем ** и ##
        title = (head.replace("**", "").lstrip("#").strip()
                 if head.strip() else "")
        texts = [a[1] for a in draft.atoms if a[0] == "text"]
        desc_parts: list[str] = []
        if sub.strip():
            desc_parts.append(f"*{sub.lstrip('-# ').strip()}*")
        desc_parts.extend(texts)
        footer = self._footer_text(phase, ctx, duration_ms)
        if footer:
            desc_parts.append(f"*{footer.lstrip('-# ').strip()}*")
        # Инструкцию «Отвечайте в чат» НЕ показываем: окно ответов
        # открывается после publish+AutoMod settle — статичная
        # подсказка до открытия окна запрещена требованиями.
        desc = "\n\n".join(p for p in desc_parts if p.strip())
        # финальная проверка ИТОГОВОГО payload, не оценки на входе
        if len(desc) > CLASSIC_DESC_LIMIT:
            raise PreflightFailed(
                "classic_desc_overflow",
                f"draft#{draft.index}: embed description "
                f"{len(desc)} > {CLASSIC_DESC_LIMIT}")
        if len(title) > 256:
            raise PreflightFailed(
                "classic_title_overflow",
                f"draft#{draft.index}: embed title {len(title)} > 256")
        if not title and not desc:
            return None
        embed = discord.Embed(
            title=title or None, description=desc or None,
            color=_phase_accent(phase, ctx))
        for kind, payload in draft.atoms:
            if kind == "media" and payload.is_image:
                embed.set_image(
                    url=f"attachment://{payload.filename}")
                break
        return embed

    # -- receipts ---------------------------------------------------------

    @staticmethod
    def _make_publish_message(index: int, draft: MessageDraft,
                              msg: Any, mode: Any,
                              *, mid: int | None = None) -> PublishMessage:
        message_id = int(mid if mid is not None
                         else getattr(msg, "id", 0) or 0)
        created = getattr(msg, "created_at", None)
        ts = 0
        if created is not None:
            try:
                ts = int(created.timestamp() * 1000)
            except Exception:  # noqa: BLE001 — created_at may be non-datetime
                ts = 0
        mode_str = ("cv2" if mode is True else
                    "classic" if mode is False else "unknown")
        detail = f"ord={index};mode={mode_str}"
        if ts:
            detail += f";created_at_ms={ts}"
        return PublishMessage(
            message_id=message_id,
            content_kind=_content_kind(draft),
            detail=detail)

    def _build_receipt(self, plan: RenderPlan, ctx: RenderContext,
                       idem: str, channel_id: int,
                       sent: Sequence[PublishMessage]) -> PublishReceipt:
        """Receipt только после подтверждённой публикации всех
        сообщений шага; published_at_ms — момент финального
        подтверждения, не начало upload."""
        mids = [int(m.message_id) for m in sent]
        if not mids:
            raise PublishFailed("empty_receipt",
                                f"{idem}: нет подтверждённых messages")
        if any(m <= 0 for m in mids):
            raise PublishFailed("bad_message_id",
                                f"{idem}: message_id<=0 в receipt")
        if ctx.generation < 1:
            raise PublishFailed("bad_generation",
                                f"{idem}: generation={ctx.generation}")
        return PublishReceipt(
            question_key=plan.question_key, phase=plan.phase,
            step_index=plan.step_index, channel_id=channel_id,
            messages=tuple(sent),
            published_at_ms=int(time.time() * 1000),
            idempotency_key=idem,
            generation=ctx.generation)


# ---------------------------------------------------------------- utils

def _plan_is_replic(plan: RenderPlan) -> bool:
    return bool(plan.items) and all(
        it.placement == Placement.REPLIC for it in plan.items)


def _content_kind(draft: MessageDraft) -> str:
    kinds = {a[0] for a in draft.atoms}
    if kinds == {"text"}:
        return "html" if _has_html_fence(draft) else "text"
    if kinds == {"media"}:
        media_kinds = {a[1].kind for a in draft.atoms}
        if media_kinds == {"image"}:
            return "image"
        if media_kinds == {"audio"}:
            return "audio"
        if media_kinds == {"video"}:
            return "video"
        return "mixed"
    media_kinds = {a[1].kind for a in draft.atoms if a[0] == "media"}
    if "text" in kinds and not media_kinds:
        return "html" if _has_html_fence(draft) else "text"
    return "mixed"


def _has_html_fence(draft: MessageDraft) -> bool:
    return any(a[0] == "text" and "```html" in a[1] for a in draft.atoms)


def _nonce(idempotency_key: str, index: int) -> str:
    """Discord nonce <= 25 chars, детерминированный per-step-msg.

    Discord API возвращает nonce в message object для сообщений,
    отправленных с nonce (проверено на discord.py 2.7.1:
    ``Messageable.send(nonce=...)`` -> ``Message.nonce``)."""
    digest = hashlib.sha256(
        f"{idempotency_key}#{index}".encode()).hexdigest()[:20]
    return f"qt2-{digest}"


def _kind_for_item(item: ContentItem) -> str:
    return {ItemKind.IMAGE: "image", ItemKind.AUDIO: "audio",
            ItemKind.VIDEO: "video"}.get(item.kind, "image")


def _check_media_consistency(kind: str, mime: str,
                             filename: str) -> None:
    """kind/mime/ext согласованность: MP4-композиция не должна
    классифицироваться как image и т.п. (P0.5 regression)."""
    m = (mime or "").lower()
    ext = Path(filename or "").suffix.lower()
    # filename здесь — потенциально сырое имя актива: в ошибки
    # попадают только производные ext/mime, само имя не раскрываем.
    if kind == "image":
        if m.startswith(("audio/", "video/")):
            raise PreflightFailed(
                "media_kind_mismatch",
                f"kind=image но mime={mime!r}")
        if ext and ext not in _IMAGE_EXTS and m and not m.startswith(
                "image/"):
            raise PreflightFailed(
                "media_kind_mismatch",
                f"kind=image но ext={ext} mime={mime!r}")
    elif kind in ("audio", "video"):
        if m.startswith("image/"):
            raise PreflightFailed(
                "media_kind_mismatch",
                f"kind={kind} но mime={mime!r}")
        if ext and ext in _IMAGE_EXTS:
            raise PreflightFailed(
                "media_kind_mismatch",
                f"kind={kind} но image-ext={ext}")


def _gen_filename(prepared: PreparedMedia, item: ContentItem,
                  kind: str) -> str:
    """Обезличенное имя attachment: оригинальные имена SIQ-файлов
    НЕ используются (могут содержать ответ/метаданные пакета).

    ``media-<sha256(asset_key|filename|mime|kind)[:10]>.<ext>``,
    ASCII, lowercase ext, <= ~30 chars. Единый префикс ``SPOILER_``
    сохраняется, если источник был спойлером. Уникальность внутри
    сообщения гарантирует ``_dedupe_slot``."""
    raw_name = (prepared.filename or item.value or "").lower()
    ext = ""
    if "." in raw_name:
        cand = raw_name.rsplit(".", 1)[1]
        if cand.isalnum() and 1 <= len(cand) <= 5:
            ext = cand
    if not ext or not _SAFE_EXT.sub("", ext):
        ext = _ext_for(prepared.mime or "", kind).lstrip(".")
    ext = _SAFE_EXT.sub("", ext.lower()) or "bin"
    digest = hashlib.sha256(
        f"{prepared.asset_key}|{prepared.filename}|"
        f"{prepared.mime}|{kind}".encode()
    ).hexdigest()[:10]
    spoiler = (prepared.filename or item.value or "").upper().startswith(
        "SPOILER_")
    return ("SPOILER_" if spoiler else "") + f"media-{digest}.{ext}"


def _ext_for(mime: str, kind: str) -> str:
    mime = (mime or "").lower()
    if mime in _KIND_EXT:
        return _KIND_EXT[mime]
    if kind == "audio":
        return ".mp3"
    if kind == "video":
        return ".mp4"
    return ".png" if kind == "image" else ".txt"


def _fence_html(raw: str) -> str:
    fence = "```"
    while fence in raw:
        fence += "`"
    return f"{fence}html\n{raw}\n{fence}"


def _chunk_text(text: str, limit: int) -> list[str]:
    """Разбить длинный текст на блоки <= limit без потери контента."""
    text = str(text or "")
    if len(text) <= limit:
        return [text] if text else []
    chunks: list[str] = []
    rest = text
    while rest:
        if len(rest) <= limit:
            chunks.append(rest)
            break
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return [c for c in chunks if c]


def _chunks(seq: Sequence[Any], size: int) -> list[list[Any]]:
    return [list(seq[i:i + size]) for i in range(0, len(seq), size)]


def _dedupe_slot(slot: MediaSlot, seen: dict[str, int]) -> MediaSlot:
    """Уникальные filenames внутри одного сообщения (case-insensitive).
    Имена уже обезличены/санитизированы — добавляем числовой суффикс."""
    name = slot.filename or "media.bin"
    key = name.lower()
    if key not in seen:
        seen[key] = 1
        return slot
    seen[key] += 1
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    new_name = f"{stem}-{seen[key]}{'.' + ext if ext else ''}"
    return replace(slot, filename=new_name[:120])


def _gallery_item(slot: MediaSlot) -> discord.MediaGalleryItem:
    return discord.MediaGalleryItem(
        media=f"attachment://{slot.filename}")


def _file_component(slot: MediaSlot) -> discord.ui.Item:
    return discord.ui.File(media=f"attachment://{slot.filename}")
