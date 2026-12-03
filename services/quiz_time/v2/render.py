"""Quiz Time 2.0 — Universal Discord Renderer (Agent 03).

Публичный контракт: ``RenderPlan`` -> Discord-сообщения. ``RenderPlan``
описывает ОДИН разрешённый шаг одной фазы (``step_index`` из
``steps_total``); renderer никогда не получает ``QuestionIR`` /
``AnswerSpec`` и работает только с публично разрешённым контентом
(контракт §3, §7, amendments 12fcf2b8).

Features:
- Components V2 (``discord.ui.LayoutView``) как основной путь с
  автоматическим fallback на classic embed+attachments.
- Text-only / image-only / multiple images / audio / video /
  text+media / parallel groups / sequential steps / reveal media —
  всё через ``ContentItem`` в ``RenderPlan.items``; ANSWER-фаза
  получает ``AnswerReveal.display_text`` как канонический ответ.
- Подготовленные медиа-файлы Agent 02 через ``MediaResolver`` seam —
  renderer не ходит в архив/БД, только в локальные prepared files.
- ``PublishReceipt`` (multi-message) выдаётся только после
  подтверждённой публикации ВСЕХ сообщений шага; nonce-based
  reconcile при неоднозначных HTTP-ошибках (timeout/5xx) вместо blind
  resend; детерминированный pre-send dedupe по ``channel.history``.
- Частичная публикация шага — ``PartialPublishError`` с уже
  отправленными ``PublishMessage`` (никогда не «успех»).
- Известные ошибки legacy CV2 исправлены: пустые TextDisplay не
  отправляются, ``attachment://`` всегда ссылается на фактический
  ``discord.File.filename``, ``Message.edit`` сохраняет attachments,
  ``discord.File`` пересоздаётся на каждую попытку отправки.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol, Sequence, runtime_checkable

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
    UnsupportedScenario,
    V2Error,
    plan_is_public,
)

logger = logging.getLogger(__name__)

# ------------------------------------------------------------ limits
MAX_POINTS = 1000                     # SIQ cost никогда не влияет на очки
MAX_ATTACHMENTS_PER_MESSAGE = 10      # Discord non-boosted лимит
MAX_GALLERY_ITEMS = 10
MAX_COMPONENTS_PER_VIEW = 36          # запас под лимит 40
MAX_FILE_BYTES = 25 * 1024 * 1024     # Discord bot upload limit
TEXT_BLOCK_LIMIT = 1800               # размер одного текстового блока
TEXT_DRAFT_BUDGET = 3400              # суммарный текст на сообщение
CLASSIC_DESC_LIMIT = 3900             # embed description <= 4096
MAX_HISTORY_SCAN = 50

_ACCENT = 0xE91E63
_PHASE_TITLES = {
    PhaseKind.QUESTION: "Вопрос",
    PhaseKind.ANSWER: "Ответ",
    PhaseKind.EXPLANATION: "Пояснение",
}
_PHASE_ICONS = {
    PhaseKind.QUESTION: "⚡",
    PhaseKind.ANSWER: "✅",
    PhaseKind.EXPLANATION: "💡",
}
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
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._\-]+")


# ---------------------------------------------------------------- errors

class PartialPublishError(PublishFailed):
    """Шаг опубликован частично: часть сообщений подтверждена Discord,
    очередное — нет. ``sent`` содержит PublishMessage уже ушедших
    сообщений; receipt НЕ выдаётся, вызывающий код обязан решить
    cleanup, а не считать шаг успешным."""

    def __init__(self, reason: str, detail: str, *,
                 sent: Sequence[PublishMessage],
                 failed_index: int, total: int) -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail
        self.sent = tuple(sent)
        self.failed_index = failed_index
        self.total = total


# ------------------------------------------------------- media seam (02)

@dataclass(frozen=True)
class PreparedMedia:
    """Подготовленный Agent 02 локальный файл для native attachment.

    Ровно один из ``path``/``data`` должен быть задан. ``filename`` —
    желаемое имя (нормализуется renderer'ом); для ``attachment://``
    ссылок используется фактический ``discord.File.filename``.
    """

    asset_key: str = ""
    filename: str = ""
    mime: str = ""
    kind: ItemKind = ItemKind.IMAGE
    path: str | Path | None = None
    data: bytes | None = None
    size: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def open_file(self, filename: str) -> discord.File:
        """Свежий ``discord.File`` на каждую попытку отправки —
        закрытые File нельзя переиспользовать (legacy bug)."""
        if self.path is not None:
            return discord.File(str(self.path), filename=filename)
        if self.data is not None:
            return discord.File(io.BytesIO(self.data), filename=filename)
        raise AssetNotReady(
            "empty_prepared_media",
            f"asset_key={self.asset_key!r}: ни path, ни data")

    def actual_size(self) -> int:
        if self.size:
            return self.size
        if self.path is not None:
            try:
                return Path(self.path).stat().st_size
            except OSError:
                return 0
        return len(self.data or b"")


@runtime_checkable
class MediaResolver(Protocol):
    """Seam для Agent 02: asset_key -> подготовленный файл.

    Возвращает ``None``, если актив недоступен — renderer тогда
    падает с ``AssetNotReady`` (no silent drop контента).
    """

    async def resolve(self, asset_key: str) -> PreparedMedia | None: ...


class DictMediaResolver:
    """Резолвер из готового отображения asset_key -> PreparedMedia
    (тесты, smoke harness, ручная передача prepared files)."""

    def __init__(self, mapping: Mapping[str, Any]) -> None:
        self._mapping = dict(mapping)

    async def resolve(self, asset_key: str) -> PreparedMedia | None:
        value = self._mapping.get(asset_key)
        if value is None:
            return None
        if isinstance(value, PreparedMedia):
            return value
        if isinstance(value, (str, Path)):
            p = Path(value)
            return PreparedMedia(
                asset_key=asset_key, path=p, filename=p.name,
                size=p.stat().st_size if p.exists() else 0)
        if isinstance(value, (bytes, bytearray)):
            return PreparedMedia(asset_key=asset_key, data=bytes(value))
        raise TypeError(
            f"unsupported prepared media value: {type(value)!r}")


def _as_resolver(media: Any) -> Optional[MediaResolver]:
    if media is None:
        return None
    if isinstance(media, MediaResolver):
        return media
    if isinstance(media, Mapping):
        return DictMediaResolver(media)
    if hasattr(media, "resolve"):
        return media  # type: ignore[return-value]
    raise TypeError(
        f"media must be MediaResolver | Mapping | None, got {type(media)!r}")


# ------------------------------------------------------------ context

@dataclass(frozen=True)
class RenderContext:
    """Публичный контекст отображения. Агент 04/00/07 передаёт номер
    вопроса, оригинальную тему и таймер; renderer не знает QuestionIR.

    ``max_points`` жёстко ограничен 1000 — SIQ ``cost`` не влияет
    на скоринг (контракт §1) и в renderer вообще не попадает.
    """

    question_number: int = 0          # порядковый номер в раунде
    total_questions: int = 0
    theme_name: str = ""              # оригинальное имя темы
    round_name: str = ""
    max_points: int = MAX_POINTS
    generation: int = 0               # automod/playback fence
    idempotency_key: str = ""         # qt2:{session}:{round}:{q}:{phase}:{step}:{gen}
    deadline_ts: float | None = None  # unix seconds для <t:..:R>
    show_instructions: bool = True    # короткая подсказка (1 раз)
    accent_color: int = _ACCENT
    extra: dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------- plan

@dataclass(frozen=True)
class MediaRef:
    """Ссылка на медиа внутри одного draft: либо prepared local file
    (upload), либо внешний URL (без скачивания)."""

    kind: ItemKind
    asset_key: str = ""
    filename: str = ""                # фактическое имя upload'а
    url: str = ""
    prepared: PreparedMedia | None = None
    is_image: bool = False


@dataclass(frozen=True)
class MessageDraft:
    """Одно Discord-сообщение шага: упорядоченные атомы контента.

    ``atoms`` — ``("text", str)`` | ``("image", MediaRef)`` |
    ``("file", MediaRef)`` в порядке воспроизведения.
    """

    index: int                        # 0..n-1 сообщений шага
    part_count: int                   # сообщений в шаге
    is_first: bool
    is_last: bool
    replic: bool = False              # placement=replic → компактный вид
    atoms: tuple[Any, ...] = ()
    text_length: int = 0
    attachment_count: int = 0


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
    warnings: tuple[str, ...] = ()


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
    modes: tuple[bool, ...] = ()       # фактический режим на каждый draft
    messages: tuple[Any, ...] = ()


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
        return tuple(self.internal.messages) if self.internal else ()

    @property
    def primary_message(self):
        msgs = self.messages
        return msgs[0] if msgs else None

    @property
    def primary_receipt(self) -> PublishReceipt:
        return self.receipt

    def handle(self, renderer: "QuizTimeRenderer",
               channel: Any) -> "PublicationHandle":
        return PublicationHandle(renderer=renderer, channel=channel,
                                 publication=self)


class PublicationHandle:
    """Живой handle для update_timer/edit/cleanup после публикации."""

    def __init__(self, *, renderer: "QuizTimeRenderer", channel: Any,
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

        Пересобирает view/embed и редактирует сообщения, передавая
        ``attachments=message.attachments`` — attachments сохраняются
        (legacy bug: edit без attachments терял файлы)."""
        return await self.renderer.refresh_step(
            self.publication, deadline_ts=deadline_ts)

    async def delete_all(self) -> int:
        """Удалить все сообщения шага (cleanup/cancel)."""
        return await self.renderer.delete_step(self.publication)


# ------------------------------------------------------------- renderer

class QuizTimeRenderer:
    """RenderPlan -> Discord. Безопасен для повторных вызовов с тем же
    idempotency_key: nonce-based reconcile не дублирует сообщения."""

    def __init__(self, *,
                 media_resolver: MediaResolver | Mapping | None = None,
                 prefer_components: bool = True,
                 auto_fallback: bool = True,
                 max_attempts: int = 2,
                 reconcile_history_limit: int = MAX_HISTORY_SCAN,
                 max_file_bytes: int = MAX_FILE_BYTES) -> None:
        self._default_resolver = _as_resolver(media_resolver)
        self.prefer_components = prefer_components
        self.auto_fallback = auto_fallback
        self.max_attempts = max(1, int(max_attempts))
        self.reconcile_history_limit = int(reconcile_history_limit)
        self.max_file_bytes = int(max_file_bytes)

    # ------------------------------------------------------- compile

    async def compile(self, plan: RenderPlan, *,
                      context: RenderContext | None = None,
                      media: MediaResolver | Mapping | None = None
                      ) -> Compilation:
        """RenderPlan -> проверенные MessageDraft'ы. Без отправки —
        можно вызывать в preflight."""
        self._validate_plan(plan)
        ctx = self._resolve_context(plan, context)
        resolver = _as_resolver(media) or self._default_resolver
        warnings: list[str] = []

        atoms = await self._plan_atoms(plan, resolver, warnings)
        packed = self._pack_drafts(atoms)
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
                    1 for a in part if a[0] in ("image", "file")))
            for i, part in enumerate(packed))
        self._validate_drafts(drafts)
        return Compilation(plan_key=plan.question_key, phase=plan.phase,
                           step_index=plan.step_index,
                           steps_total=plan.steps_total,
                           drafts=drafts, context=ctx,
                           warnings=tuple(warnings))

    # ------------------------------------------------------ publish

    async def publish_phase(self, channel: Any, plan: RenderPlan, *,
                            context: RenderContext | None = None,
                            media: MediaResolver | Mapping | None = None,
                            prefer_components: bool | None = None
                            ) -> StepPublication:
        """Опубликовать ОДИН шаг фазы как 1..N сообщений.

        - До первой отправки каждого draft — pre-send dedupe по nonce
          в истории канала (retry после crash не дублирует контент).
        - Неоднозначный HTTP timeout/5xx → reconcile через history,
          а не blind resend.
        - Частичный отказ → ``PartialPublishError`` с уже отправленными
          ``PublishMessage``; ``PublishReceipt`` не выдаётся.
        """
        compilation = await self.compile(plan, context=context,
                                         media=media)
        if not compilation.drafts:
            raise UnsupportedScenario(
                "empty_phase",
                f"{plan.question_key}: нет отображаемого контента")
        use_components = (self.prefer_components if prefer_components
                          is None else prefer_components)
        ctx = compilation.context
        idem = self._idempotency_key(plan, ctx)
        history = await self._history_index(channel)
        sent: list[PublishMessage] = []
        messages: list[Any] = []
        modes: list[bool] = []
        published_at = int(time.time() * 1000)

        for i, draft in enumerate(compilation.drafts):
            nonce = _nonce(idem, i)
            existing = history.get(nonce)
            if existing is not None:
                msg = existing
                modes.append(use_components)
            else:
                try:
                    msg, used_components = await self._send_draft(
                        channel, draft, plan, ctx, nonce=nonce,
                        use_components=use_components,
                        state_phase=plan.phase,
                        state_steps=(plan.step_index, plan.steps_total),
                        duration_ms=plan.duration_ms)
                except PublishFailed as exc:
                    raise PartialPublishError(
                        getattr(exc, "reason", "send_failed"),
                        f"draft#{i}/{len(compilation.drafts)}: {exc}",
                        sent=sent, failed_index=i,
                        total=len(compilation.drafts)) from exc
                modes.append(used_components)
            sent.append(PublishMessage(
                message_id=int(getattr(msg, "id", 0) or 0),
                content_kind=_content_kind(draft),
                detail=f"draft#{i}"))
            messages.append(msg)
        state = _PublicationState(
            plan_phase=plan.phase, step_index=plan.step_index,
            steps_total=plan.steps_total, duration_ms=plan.duration_ms,
            drafts=compilation.drafts, context=ctx,
            use_components=use_components, modes=tuple(modes),
            messages=tuple(messages))
        receipt = PublishReceipt(
            question_key=plan.question_key, phase=plan.phase,
            step_index=plan.step_index,
            channel_id=int(getattr(channel, "id", 0) or 0),
            messages=tuple(sent),
            published_at_ms=published_at,
            idempotency_key=idem,
            generation=ctx.generation)
        return StepPublication(receipt=receipt, published_at_ms=published_at,
                               internal=state)

    # ---------------------------------------------------- timer/edit

    async def refresh_step(self, publication: StepPublication, *,
                           deadline_ts: float | None = None
                           ) -> list[Any]:
        """Пересобрать и отредактировать все сообщения шага
        (синхронизация дедлайна после фактической публикации).

        Attachments сохраняются через ``attachments=msg.attachments``.
        """
        state = publication.internal
        if state is None or not publication.messages:
            raise PublishFailed("no_publication_state",
                                "refresh_step: нет compiled state")
        ctx = state.context
        if deadline_ts is not None:
            ctx = replace(ctx, deadline_ts=deadline_ts)
            state = replace(state, context=ctx)
            publication.internal = state
        edited: list[Any] = []
        for idx, (msg, draft) in enumerate(
                zip(publication.messages, state.drafts)):
            use_cv2 = (state.modes[idx] if state.modes
                       else state.use_components)
            if use_cv2:
                payload = self._view_for(draft, state, ctx)
                kwargs: dict[str, Any] = {"view": payload}
            else:
                payload = self._embed_for(draft, state, ctx)
                kwargs = {"embed": payload}
            kwargs["attachments"] = list(msg.attachments)
            kwargs["allowed_mentions"] = discord.AllowedMentions.none()
            edited.append(await msg.edit(**kwargs))
        state.messages = tuple(edited)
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
        # фазовая изоляция reveal: только ANSWER-фаза post-close
        if plan.reveal is not None and plan.phase is not PhaseKind.ANSWER:
            raise V2Error("render_plan_reveal_leak",
                          f"{plan.question_key}: reveal вне ANSWER")
        if plan.phase is PhaseKind.ANSWER and plan.reveal is None:
            raise UnsupportedScenario(
                "missing_answer_reveal",
                f"{plan.question_key}: ANSWER-план без reveal")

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
            deadline_ts=deadline_ts,
            show_instructions=bool(pick("show_instructions",
                                        base.show_instructions)),
            accent_color=int(pick("accent_color", base.accent_color)
                             or _ACCENT),
            extra=dict(base.extra))

    # -- atoms --------------------------------------------------------

    async def _plan_atoms(self, plan: RenderPlan,
                           resolver: Optional[MediaResolver],
                           warnings: list[str]
                           ) -> list[tuple[str, Any]]:
        """RenderPlan.items -> упорядоченные атомы одного шага.

        ANSWER-фаза: ``reveal.display_text`` добавляется первым
        текстовым блоком — канонический ответ post-close.
        """
        atoms: list[tuple[str, Any]] = []
        if plan.phase is PhaseKind.ANSWER and plan.reveal is not None:
            display = (plan.reveal.display_text or "").strip()
            if display:
                atoms.append(("text", f"**Ответ:** {display}"))
        for it in plan.items:
            kind = it.kind
            if kind is ItemKind.TEXT:
                text = (it.value or "").strip()
                if text:
                    atoms.append(("text", text))
                continue
            if kind is ItemKind.HTML:
                # HTML из пакета — только неисполняемый контекст.
                raw = (it.value or "").strip()
                if raw:
                    atoms.append(("text", _fence_html(raw)))
                continue
            ref = await self._resolve_media(it, resolver)
            if ref is None:
                warnings.append(
                    f"empty_media_item:{it.asset_key or it.value!r}")
                continue
            atoms.append(("image" if ref.is_image else "file", ref))
        return atoms

    async def _resolve_media(self, item: ContentItem,
                             resolver: Optional[MediaResolver]
                             ) -> Optional[MediaRef]:
        value = (item.value or "").strip()
        # 1) внешний URL — показываем/даём ссылку, ничего не скачиваем
        if value.startswith(("http://", "https://")):
            return MediaRef(kind=item.kind, url=value,
                            is_image=(item.kind is ItemKind.IMAGE
                                      or _url_is_image(value)))
        # 2) asset_key -> prepared file от Agent 02
        if item.asset_key:
            if resolver is None:
                raise AssetNotReady(
                    "no_media_resolver",
                    f"asset_key={item.asset_key!r}: renderer не имеет "
                    "MediaResolver для prepared files")
            prepared = await resolver.resolve(item.asset_key)
            if prepared is None:
                raise AssetNotReady(
                    "asset_not_ready",
                    f"asset_key={item.asset_key!r}: resolver вернул None")
            size = prepared.actual_size()
            if size > self.max_file_bytes:
                raise AssetNotReady(
                    "file_too_large",
                    f"asset_key={item.asset_key!r}: {size} > "
                    f"{self.max_file_bytes}")
            filename = _safe_filename(
                prepared.filename or _filename_for(prepared, item))
            media_kind = prepared.kind or item.kind
            return MediaRef(
                kind=media_kind,
                asset_key=item.asset_key, filename=filename,
                prepared=prepared,
                is_image=(media_kind is ItemKind.IMAGE
                          or item.kind is ItemKind.IMAGE))
        # 3) ничего не резолвится — не теряем контент молча
        raise AssetNotReady(
            "unresolved_media",
            f"item kind={item.kind.value} без asset_key и URL: "
            f"value={value[:80]!r}")

    # -- packing -----------------------------------------------------

    @staticmethod
    def _pack_drafts(atoms: list[tuple[str, Any]]
                     ) -> list[tuple[tuple[str, Any], ...]]:
        """Упаковать атомы шага в сообщения с соблюдением лимитов
        Discord (attachments<=10, components<=36, текст<=budget)."""
        drafts: list[list[tuple[str, Any]]] = []
        cur: list[tuple[str, Any]] = []
        cur_text = 0
        cur_attach = 0

        def est_comps() -> int:
            texts = sum(1 for a in cur if a[0] == "text")
            media = sum(1 for a in cur if a[0] in ("image", "file"))
            return 3 + texts + media  # header + separator + footer

        def flush() -> None:
            nonlocal cur, cur_text, cur_attach
            if cur:
                drafts.append(cur)
            cur, cur_text, cur_attach = [], 0, 0

        for atom in atoms:
            kind, payload = atom
            if kind == "text":
                for chunk in _chunk_text(payload, TEXT_BLOCK_LIMIT):
                    if cur and (cur_text + len(chunk) > TEXT_DRAFT_BUDGET
                                or est_comps() + 1
                                > MAX_COMPONENTS_PER_VIEW):
                        flush()
                    cur.append(("text", chunk))
                    cur_text += len(chunk)
                continue
            if cur_attach >= MAX_ATTACHMENTS_PER_MESSAGE or \
                    est_comps() + 1 > MAX_COMPONENTS_PER_VIEW:
                flush()
            cur.append(atom)
            cur_attach += 1
        flush()

        out: list[tuple[tuple[str, Any], ...]] = []
        for d in drafts:
            seen: dict[str, int] = {}
            fixed: list[tuple[str, Any]] = []
            for kind, payload in d:
                if kind in ("image", "file") and payload.filename:
                    payload = _dedupe_filename(payload, seen)
                fixed.append((kind, payload))
            out.append(tuple(fixed))
        return out

    # -- draft validation ---------------------------------------------

    @staticmethod
    def _validate_drafts(drafts: Sequence[MessageDraft]) -> None:
        problems: list[str] = []
        for d in drafts:
            has_text = any(a[0] == "text" for a in d.atoms)
            has_media = any(a[0] in ("image", "file") for a in d.atoms)
            if not has_text and not has_media:
                problems.append(f"draft#{d.index}: пустой контент")
            if d.attachment_count > MAX_ATTACHMENTS_PER_MESSAGE:
                problems.append(
                    f"draft#{d.index}: attachments {d.attachment_count} "
                    f"> {MAX_ATTACHMENTS_PER_MESSAGE}")
            texts = sum(1 for a in d.atoms if a[0] == "text")
            media = sum(1 for a in d.atoms if a[0] in ("image", "file"))
            if 3 + texts + media > MAX_COMPONENTS_PER_VIEW + 4:
                problems.append(
                    f"draft#{d.index}: components estimate "
                    f"{3 + texts + media}")
            joined_len = sum(len(a[1]) for a in d.atoms
                             if a[0] == "text")
            if joined_len > TEXT_DRAFT_BUDGET + TEXT_BLOCK_LIMIT:
                problems.append(
                    f"draft#{d.index}: text {joined_len} > budget")
        if problems:
            raise PreflightFailed("draft_limits", "; ".join(problems))

    # -- payloads ------------------------------------------------------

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

    @staticmethod
    def _header_lines(phase: PhaseKind, ctx: RenderContext,
                      step_index: int, steps_total: int,
                      draft: MessageDraft) -> tuple[str, str]:
        """(main_header, sub_header)."""
        title = _PHASE_TITLES.get(phase, phase.value)
        icon = _PHASE_ICONS.get(phase, "⚡")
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
            head = f"## {icon} {title}{qnum}{step_seg}"
            if theme:
                head += f" · {theme[:80]}"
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
            ref = []
            if ctx.question_number:
                ref.append(f"вопрос {ctx.question_number}")
            if ctx.theme_name:
                ref.append(ctx.theme_name[:60])
            if ref:
                parts.append(" · ".join(ref))
        return "-# " + " · ".join(parts) if parts else ""

    def _view_for(self, draft: MessageDraft, state: _PublicationState,
                  ctx: RenderContext) -> discord.ui.LayoutView:
        phase = state.plan_phase
        head, sub = self._header_lines(phase, ctx, state.step_index,
                                       state.steps_total, draft)
        footer = self._footer_text(phase, ctx, state.duration_ms)
        children: list[discord.ui.Item] = []
        if head.strip():
            children.append(discord.ui.TextDisplay(content=head))
        if sub.strip():
            children.append(discord.ui.TextDisplay(content=sub))
        text_blocks: list[str] = []

        def flush_text() -> None:
            if text_blocks:
                children.append(discord.ui.TextDisplay(
                    content="\n\n".join(text_blocks)))
                text_blocks.clear()

        atoms = list(draft.atoms)
        i = 0
        while i < len(atoms):
            kind, payload = atoms[i]
            if kind == "text":
                text_blocks.append(payload)
                i += 1
                continue
            flush_text()
            if kind == "image":
                images: list[discord.MediaGalleryItem] = []
                while i < len(atoms) and atoms[i][0] == "image":
                    images.append(_gallery_item(atoms[i][1]))
                    i += 1
                for chunk in _chunks(images, MAX_GALLERY_ITEMS):
                    children.append(discord.ui.MediaGallery(*chunk))
                continue
            if kind == "file":
                children.append(_file_component(atoms[i][1]))
            i += 1
        flush_text()
        children.append(discord.ui.Separator())
        if footer:
            children.append(discord.ui.TextDisplay(content=footer))
        if (phase is PhaseKind.QUESTION and draft.is_first
                and ctx.show_instructions and not draft.replic):
            children.append(discord.ui.TextDisplay(
                content="-# Отвечайте обычным сообщением в чат."))
        # финальная защита от empty TextDisplay
        children = [c for c in children
                    if not (isinstance(c, discord.ui.TextDisplay)
                            and not (c.content or "").strip())]
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(discord.ui.Container(*children,
                                           accent_color=ctx.accent_color))
        return view

    def _embed_for(self, draft: MessageDraft, state: _PublicationState,
                   ctx: RenderContext) -> discord.Embed:
        phase = state.plan_phase
        head, _sub = self._header_lines(phase, ctx, state.step_index,
                                        state.steps_total, draft)
        title = head.lstrip("#").strip() if head.startswith("#") else head
        texts = [a[1] for a in draft.atoms if a[0] == "text"]
        desc_parts = list(texts)
        footer = self._footer_text(phase, ctx, state.duration_ms)
        if footer:
            desc_parts.append(f"*{footer.lstrip('-# ').strip()}*")
        if (phase is PhaseKind.QUESTION and draft.is_first
                and ctx.show_instructions and not draft.replic):
            desc_parts.append("-# Отвечайте обычным сообщением в чат.")
        desc = "\n\n".join(desc_parts)[:CLASSIC_DESC_LIMIT]
        embed = discord.Embed(title=title or None, description=desc or None,
                              color=ctx.accent_color)
        for kind, payload in draft.atoms:
            if kind == "image" and payload.is_image:
                url = payload.url or (
                    f"attachment://{payload.filename}"
                    if payload.filename else "")
                if url:
                    embed.set_image(url=url)
                    break
        return embed

    # -- sending -------------------------------------------------------

    async def _send_draft(self, channel: Any, draft: MessageDraft,
                          plan: RenderPlan, ctx: RenderContext, *,
                          nonce: str, use_components: bool,
                          state_phase: PhaseKind,
                          state_steps: tuple[int, int],
                          duration_ms: int | None
                          ) -> tuple[Any, bool]:
        last_exc: Exception | None = None
        components = use_components
        attempts = 0
        state = _PublicationState(
            plan_phase=state_phase, step_index=state_steps[0],
            steps_total=state_steps[1], duration_ms=duration_ms,
            drafts=(), context=ctx, use_components=components)
        while True:
            files = self._fresh_files(draft)
            kwargs: dict[str, Any] = {
                "files": files or None,
                "allowed_mentions": discord.AllowedMentions.none(),
                "nonce": nonce,
            }
            try:
                if components:
                    kwargs["view"] = self._view_for(draft, state, ctx)
                else:
                    kwargs["embed"] = self._embed_for(draft, state, ctx)
                return (await channel.send(**kwargs)), components
            except Exception as exc:
                if self._is_definite_client_error(exc):
                    if components and self.auto_fallback:
                        logger.info(
                            "qt2 components rejected draft=%s -> "
                            "classic fallback: %s", draft.index, exc)
                        components = False
                        state = replace(state, use_components=False)
                        continue
                    raise PublishFailed(
                        "send_rejected",
                        f"draft#{draft.index}: {exc}") from exc
                # неоднозначная ошибка (timeout/5xx/сеть) — reconcile
                found = await self._reconcile(channel, nonce)
                if found is not None:
                    return found, components
                attempts += 1
                last_exc = exc
                logger.warning("qt2 send ambiguous draft=%s: %r",
                               draft.index, exc)
                if attempts >= self.max_attempts:
                    raise PublishFailed(
                        "send_failed",
                        f"draft#{draft.index}: {last_exc}") from last_exc

    @staticmethod
    def _is_definite_client_error(exc: BaseException) -> bool:
        if isinstance(exc, discord.HTTPException):
            status = getattr(exc, "status", None)
            return status is not None and 400 <= status < 500
        return False

    @staticmethod
    def _fresh_files(draft: MessageDraft) -> list[discord.File]:
        files: list[discord.File] = []
        for kind, payload in draft.atoms:
            if kind in ("image", "file") and payload.prepared is not None:
                files.append(payload.prepared.open_file(payload.filename))
        return files

    # -- history / reconcile -------------------------------------------

    async def _history_index(self, channel: Any) -> dict[str, Any]:
        """nonce -> Message по последним сообщениям канала.
        Best-effort: при ошибке возвращает пустой индекс."""
        try:
            return await self._scan_history(channel)
        except Exception:
            logger.debug("qt2 history scan failed", exc_info=True)
            return {}

    async def _scan_history(self, channel: Any) -> dict[str, Any]:
        index: dict[str, Any] = {}
        history = getattr(channel, "history", None)
        if history is None:
            return index
        try:
            async for msg in history(limit=self.reconcile_history_limit):
                nonce = getattr(msg, "nonce", None)
                if nonce is not None:
                    index[str(nonce)] = msg
        except TypeError:
            async for msg in history():
                nonce = getattr(msg, "nonce", None)
                if nonce is not None:
                    index[str(nonce)] = msg
        return index

    async def _reconcile(self, channel: Any, nonce: str) -> Any | None:
        """После неоднозначного сбоя ищем подтверждение публикации
        по nonce — НЕ повторяем send вслепую."""
        try:
            index = await self._scan_history(channel)
        except Exception:
            logger.debug("qt2 reconcile scan failed", exc_info=True)
            return None
        return index.get(nonce)


# ---------------------------------------------------------------- utils

def _plan_is_replic(plan: RenderPlan) -> bool:
    return bool(plan.items) and all(
        it.placement == Placement.REPLIC for it in plan.items)


def _content_kind(draft: MessageDraft) -> str:
    kinds = {a[0] for a in draft.atoms}
    if kinds == {"text"}:
        return "text"
    if kinds == {"image"}:
        return "image"
    media_kinds = {a[1].kind for a in draft.atoms
                   if a[0] in ("image", "file")}
    if media_kinds and media_kinds <= {ItemKind.AUDIO}:
        return "audio"
    if media_kinds and media_kinds <= {ItemKind.VIDEO}:
        return "video"
    if "text" in kinds and not media_kinds:
        return "html" if _has_html_fence(draft) else "text"
    return "mixed"


def _has_html_fence(draft: MessageDraft) -> bool:
    return any(a[0] == "text" and "```html" in a[1] for a in draft.atoms)


def _nonce(idempotency_key: str, index: int) -> str:
    """Discord nonce <= 25 chars, детерминированный."""
    digest = hashlib.sha256(
        f"{idempotency_key}#{index}".encode("utf-8")).hexdigest()[:20]
    return f"qt2-{digest}"


def _safe_filename(name: str) -> str:
    name = _SAFE_NAME.sub("_", (name or "").strip()).strip("._")
    return (name or "media")[:120]


def _filename_for(prepared: PreparedMedia, item: ContentItem) -> str:
    ext = _ext_for(prepared.mime or "", prepared.kind)
    base = (prepared.filename or item.value or "media")
    base = base.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stem = _SAFE_NAME.sub("_", base).strip("._") or "media"
    if "." not in stem and ext:
        stem += ext
    return stem[:120]


def _ext_for(mime: str, kind: ItemKind) -> str:
    mime = (mime or "").lower()
    if mime in _KIND_EXT:
        return _KIND_EXT[mime]
    if kind is ItemKind.AUDIO:
        return ".mp3"
    if kind is ItemKind.VIDEO:
        return ".mp4"
    return ".png" if kind is ItemKind.IMAGE else ".bin"


def _url_is_image(url: str) -> bool:
    return url.split("?", 1)[0].lower().endswith(_IMAGE_EXTS)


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


def _dedupe_filename(ref: MediaRef, seen: dict[str, int]) -> MediaRef:
    name = ref.filename or "media"
    key = name.lower()
    if key not in seen:
        seen[key] = 1
        return ref
    seen[key] += 1
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    new_name = f"{stem}-{seen[key]}{'.' + ext if ext else ''}"
    return replace(ref, filename=new_name[:120])


def _gallery_item(ref: MediaRef) -> discord.MediaGalleryItem:
    url = ref.url or (f"attachment://{ref.filename}" if ref.filename else "")
    if not url:
        raise PreflightFailed("empty_media_url",
                              f"asset_key={ref.asset_key!r}")
    return discord.MediaGalleryItem(media=url)


def _file_component(ref: MediaRef) -> discord.ui.Item:
    url = ref.url or (f"attachment://{ref.filename}" if ref.filename else "")
    if not url:
        raise PreflightFailed("empty_media_url",
                              f"asset_key={ref.asset_key!r}")
    return discord.ui.File(media=url)
