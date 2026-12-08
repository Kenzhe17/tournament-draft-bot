"""Quiz Test — owner/admin-only ephemeral preview (`/quiztest`).

Read-only просмотр реальных вопросов Quiz Time V2/V3 внутри
эфемерных Discord-сообщений. НЕ создаёт сессию, НЕ резервирует
вопросы, НЕ пишет exposure-history, НЕ трогает AutoMod/slowmode/
награды. Снапшот выбора — временный, в памяти процесса.

Рендер — фактический production-путь: ``QuizTimeRenderer.compile``
+ ``_classic_embed`` + ``_fresh_files`` (тот же embed+attachments,
что classic fallback в бою). CV2 component-gallery в ephemeral не
воспроизводится — задокументированное ограничение.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any

import discord

from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import session as S
from services.quiz_time.v2.vote import (
    DEFAULT_HISTORY_DAYS, VotePool, VotePoolEntry)

logger = logging.getLogger(__name__)

PREVIEW_PREFIX = "qt3test:"
MAX_PREVIEW_QUESTIONS = 50
EPHEMERAL_TTL_S = 14 * 60  # Discord ephemeral живёт ~15 мин


# ------------------------------------------------------------ snapshot

@dataclass
class PreviewQuestion:
    """Один вопрос снапшота: IR + QuestionPlan + taxonomy."""

    entry: VotePoolEntry
    qp: S.QuestionPlan
    taxonomy: dict[str, Any] = field(default_factory=dict)


@dataclass
class PreviewSession:
    """Состояние ephemeral preview одного owner'а."""

    owner_id: int
    guild_id: int
    channel_id: int
    mode: str = "random"
    items: list[PreviewQuestion] = field(default_factory=list)
    idx: int = 0
    revealed: set[int] = field(default_factory=set)
    hints_shown: dict[int, int] = field(default_factory=dict)
    # Последние ephemeral message id: карточка вопроса (чистый
    # контент) и nav-сообщение с кнопками — раздельные, чтобы
    # controls не смешивались с вопросом и флейвор карточки
    # (cv2/classic) не менялся на edit.
    card_message_id: int | None = None
    card_mode: str | None = None      # "cv2" | "classic"
    nav_message_id: int | None = None
    created_at: float = field(default_factory=time.monotonic)
    _renderer: Any = None
    _media: Any = None
    _pool: Any = None


async def build_snapshot(host: Any, *, owner_id: int, guild_id: int,
                         channel_id: int, count: int = 10,
                         category: str = "", topic: str = "",
                         pack_ids: list[int] | None = None,
                         collection: str = "",
                         mode: str = "random",
                         rng: random.Random | None = None
                         ) -> PreviewSession:
    """Временный выборочный снапшот вопросов — БЕЗ session/reserve/
    history. Читает production library через ``load_vote_pool``
    (полный playable pool + taxonomy), применяет фильтры.

    ``mode``: ``random`` — весь eligible pool; ``vote`` — тот же
    pool + рендер-превью poll UI; ``custom`` — фильтры
    category/topic/pack/collection.
    """
    from services.quiz_time.v2.session import V2SessionConfig
    rng = rng or random.Random()
    count = max(1, min(MAX_PREVIEW_QUESTIONS, int(count)))

    pack_ids = [int(p) for p in (pack_ids or [])]
    if not pack_ids:
        return PreviewSession(owner_id=owner_id, guild_id=guild_id,
                              channel_id=channel_id, mode=mode)
    cfg = V2SessionConfig()
    pool = await host.load_vote_pool(pack_ids=pack_ids, config=cfg)

    entries = [e for e in pool.entries if e.playable]
    if category:
        # Та же таксономия, что у боевого custom-режима
        # (/quiz start categories=...): quiz_categories slugs,
        # резолв через resolve_categories, пересечение множеств.
        from services.quiz_categories import resolve_categories
        want = set(resolve_categories([category]))
        if want:
            entries = [e for e in entries
                       if set(getattr(e, "cats", ()) or ()) & want]
    if topic:
        from services.quiz_taxonomy import TOPICS, topic_label
        want = topic.strip().lower()
        keys = {t for t in TOPICS
                if t == want or want in topic_label(t).lower()}
        entries = [e for e in entries
                   if keys and set(e.topics) & keys]
    if collection:
        entries = await _filter_collection(entries, collection,
                                           guild_id)
    if not entries:
        return PreviewSession(owner_id=owner_id, guild_id=guild_id,
                              channel_id=channel_id, mode=mode)

    rng.shuffle(entries)
    items: list[PreviewQuestion] = []
    for idx, e in enumerate(entries[:count]):
        qp = _plan_question_safe(e.question, pool.assets, seq=idx)
        if qp is None or qp.skipped_reason:
            continue
        items.append(PreviewQuestion(
            entry=e, qp=qp,
            taxonomy=_taxonomy_of(e)))
    sess = PreviewSession(owner_id=owner_id, guild_id=guild_id,
                          channel_id=channel_id, mode=mode,
                          items=items)
    # Pool не удерживаем на сессии: QuestionIR-пул — самый
    # тяжёлый объект; renderer/media держат только asset manifest.
    # При cache-hit пул живёт в _POOL_CACHE, при miss — GC после
    # выхода (resolver уже скопировал нужные ссылки).
    sess._renderer, sess._media, _pool = \
        await _pool_stack(host, pack_ids, cfg)
    return sess


# ------------------------------------------------- pool stack cache
#
# load_vote_pool читает ВСЕ ревизии выбранных паков — тяжело.
# Кэшируем (pool, renderer, media) по набору pack_ids. Пул держит
# QuestionIR ВСЕХ playable вопросов scope — для approved-паков
# это вся библиотека, поэтому кэш намеренно мал:
#   - max 2 записей (было 4 — 4×library IR в RAM на малом
#     Railway-инстансе неприемлемо);
#   - TTL 5 минут;
#   - суммарный cap по числу entries (QUESTION IR — основной
#     потребитель памяти, ~десятки KB на вопрос).
# Точный RSS не измерен на живом контуре — bound выбран
# консервативно, см. docs/quiz-time-v3/QUIZ_TEST.md.

_POOL_CACHE: dict[tuple[int, ...], tuple[float, Any, Any, Any]] = {}
_POOL_CACHE_TTL_S = 300.0
_POOL_CACHE_MAX = 2
_POOL_CACHE_MAX_ENTRIES = 40_000


def _pool_cache_entries() -> int:
    return sum(len(hit[3].entries)
               for hit in _POOL_CACHE.values()
               if hasattr(hit[3], "entries"))


def _sweep_pool_cache(now: float) -> int:
    """Release expired cache ownership, without invalidating active previews."""
    expired = [key for key, hit in _POOL_CACHE.items()
               if now - hit[0] >= _POOL_CACHE_TTL_S]
    for key in expired:
        _POOL_CACHE.pop(key, None)
    return len(expired)


async def _pool_stack(host: Any, pack_ids: list[int], cfg: Any
                      ) -> tuple[Any, Any, Any]:
    key = tuple(sorted(int(p) for p in pack_ids))
    now = time.monotonic()
    _sweep_pool_cache(now)
    hit = _POOL_CACHE.get(key)
    if hit is not None and now - hit[0] < _POOL_CACHE_TTL_S:
        return hit[1], hit[2], hit[3]
    pool = await host.load_vote_pool(pack_ids=list(key), config=cfg)
    renderer, media = _build_render_stack(host, pool)
    # TTL starts when loading finishes; the await above may take time.
    now = time.monotonic()
    _sweep_pool_cache(now)
    n_entries = len(getattr(pool, "entries", []) or [])
    while _POOL_CACHE:
        if (len(_POOL_CACHE) < _POOL_CACHE_MAX
                and _pool_cache_entries() + n_entries
                <= _POOL_CACHE_MAX_ENTRIES):
            break
        oldest = min(_POOL_CACHE, key=lambda k: _POOL_CACHE[k][0])
        _POOL_CACHE.pop(oldest, None)
    if len(_POOL_CACHE) < _POOL_CACHE_MAX \
            and _pool_cache_entries() + n_entries \
            <= _POOL_CACHE_MAX_ENTRIES:
        _POOL_CACHE[key] = (now, renderer, media, pool)
    # else: пул не кэшируем — сессия всё равно работает, просто
    # следующее превью того же scope перечитает library.
    return renderer, media, pool


def _build_render_stack(host: Any, pool: VotePool) -> tuple[Any, Any]:
    """Тот же asset/renderer stack, что ``start_vote`` — canonical
    AssetResolver + _PlanMediaResolver + QuizTimeRenderer."""
    from services.quiz_time.v2 import assets as A
    from services.quiz_time.v2 import render as R
    from services.quiz_time.v2.host import _PlanMediaResolver
    asset_store = A.AssetStore(host._asset_root())
    comp_groups, comps = A.compositions_from_entries(
        asset_store, pool.assets.values())
    asset_resolver = A.AssetResolver(
        asset_store, pool.assets.values(),
        compositions=comps, composition_groups=comp_groups)
    media = _PlanMediaResolver(
        asset_resolver, comp_groups, comps)
    return R.QuizTimeRenderer(), media


def _taxonomy_of(e: VotePoolEntry) -> dict[str, Any]:
    return {"topics": list(e.topics),
            "primary_topic": e.topics[0] if e.topics else None}


def _plan_question_safe(q: C.QuestionIR, assets: Any, *,
                        seq: int = 0) -> S.QuestionPlan | None:
    """``session._plan_question`` — playable admission + stages +
    hints + public_question. None/skipped — вопрос не preview'ится
    (как в бою: не-playable не показываем)."""
    try:
        return S._plan_question(
            q, seq=seq, generation=1,
            config=S.V2SessionConfig(), assets=assets or {})
    except Exception:
        logger.exception("qt3test plan_question failed %s",
                         getattr(q, "question_key", "?"))
        return None


async def _filter_collection(entries: list[VotePoolEntry],
                             collection: str,
                             guild_id: int) -> list[VotePoolEntry]:
    """Review-коллекция (по имени) → множество question_keys
    (read-only)."""
    try:
        from storage.quiz_review_store import QuizReviewStore
        store = QuizReviewStore()
        col_id = None
        lister = getattr(store, "list_collections", None)
        if lister is not None:
            cols = await lister(guild_id=guild_id)
            for col in (cols or []):
                name = str(col.get("name") or "")
                if name.lower() == collection.strip().lower():
                    col_id = int(col.get("id") or col.get("collection_id"))
                    break
        if col_id is None:
            return []
        items = await store.collection_items(collection_id=col_id)
        keys = {str(i.get("question_key")) for i in (items or [])}
        if not keys:
            return []
        return [e for e in entries
                if str(e.question.question_key) in keys]
    except Exception:
        logger.exception("qt3test collection filter failed")
        return []


# ------------------------------------------------------------- render

async def render_step(host: Any, session: PreviewSession,
                      qi: PreviewQuestion, *, kind: str
                      ) -> list[dict[str, Any]]:
    """Скомпилировать ОДИН шаг вопроса через production renderer.

    ``kind``: ``question`` | ``answer``.
    Возвращает карточки ``{"mode": "cv2"|"classic", "view"|"embed",
    "files"}`` — mode повторяет ``renderer._decide_payload``:
    CV2 только когда весь media — image/video (MediaGallery);
    audio и прочее — classic embed+attachments (production сам
    не может inline-audio в CV2 — File component download-only).
    """
    from services.quiz_time.v2 import render as R
    from dataclasses import replace
    orig = qi.qp.question
    pub_q = qi.qp.public_question or orig
    renderer = session._renderer
    resolver = session._media
    if renderer is None or resolver is None:
        raise RuntimeError("preview render stack missing")

    if kind == "question":
        # Один QUESTION-план merged=True. Показанные подсказки
        # подмешиваются в items в ИСХОДНОМ порядке документа —
        # public_question уже stripped deferred hints, поэтому
        # берём items полного IR и фильтруем.
        plan = C.build_render_plan(
            orig, C.PhaseKind.QUESTION, step_index=0, merged=True,
            idempotency_key=f"qt3test:{session.owner_id}:"
                            f"{session.idx}:q")
        shown = session.hints_shown.get(session.idx, 0)
        if shown:
            ordered = sorted(qi.qp.hints, key=lambda h: h.index)
            base_phase = pub_q.phase(C.PhaseKind.QUESTION)
            base_items = (set(base_phase.items)
                          if base_phase is not None else set())
            revealed_items = {h.item for h in ordered[:shown]}
            keep = base_items | revealed_items
            items = tuple(it for it in plan.items if it in keep)
            if items != plan.items:
                plan = replace(plan, items=items)
    elif kind == "answer":
        # Как engine._reveal: ANSWER-фаза (reveal-only fallback)
        # + items ANSWER/EXPLANATION + accepted aliases.
        ans = orig.phase(C.PhaseKind.ANSWER)
        expl = orig.phase(C.PhaseKind.EXPLANATION)
        extra = list((ans.items if ans is not None else ())
                     + (expl.items if expl is not None else ()))
        aliases = [str(a) for a in
                   (qi.qp.accepted_answers or ())][:10]
        if aliases:
            extra.append(C.ContentItem(
                kind=C.ItemKind.TEXT,
                value="**Принимаемые ответы:**\n-# "
                      + ", ".join(aliases)))
        plan = C.build_render_plan(
            orig, C.PhaseKind.ANSWER, merged=True,
            idempotency_key=f"qt3test:{session.owner_id}:"
                            f"{session.idx}:a")
        if tuple(extra) != plan.items:
            plan = replace(plan, items=tuple(extra))
    else:
        raise ValueError(f"unknown render kind {kind!r}")
    comp = await renderer.compile(plan, media=resolver)
    use_cv2 = renderer._decide_payload(comp.drafts) == "cv2"
    out: list[dict[str, Any]] = []
    for draft in comp.drafts:
        files = renderer._fresh_files(draft)
        if use_cv2:
            view, _n = renderer._cv2_view(
                draft, phase=plan.phase,
                step_index=draft.index,
                steps_total=len(comp.drafts),
                duration_ms=None, ctx=comp.context)
            out.append({"mode": "cv2", "view": view,
                        "files": files})
        else:
            embed = renderer._classic_embed(
                draft, phase=plan.phase,
                step_index=draft.index,
                steps_total=len(comp.drafts),
                duration_ms=None, ctx=comp.context)
            out.append({"mode": "classic", "embed": embed,
                        "files": files})
    return out


# ------------------------------------------------------------- UI text

def reveal_footer(session: PreviewSession,
                  qi: PreviewQuestion) -> str:
    tax = qi.taxonomy or {}
    topics = ", ".join(tax.get("topics") or []) or "—"
    return (f"-# тема: {topics} ・ pack {qi.entry.pack_id} "
            f"rev {qi.entry.revision_id}")


def nav_view(owner_id: int, session: PreviewSession
             ) -> discord.ui.View:
    """Кнопки навигации. custom_id ``qt3test:{owner}:{action}:{idx}``.
    stateless — состояние в PreviewSession по owner_id."""
    view = discord.ui.View(timeout=None)
    qi = session.items[session.idx] if session.items else None
    n_hints = len(qi.qp.hints) if qi else 0
    shown = session.hints_shown.get(session.idx, 0) if qi else 0
    has_next_hint = qi is not None and shown < n_hints
    revealed = session.idx in session.revealed

    def _btn(emoji: str, label: str, action: str,
             disabled: bool = False) -> discord.ui.Button:
        return discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            emoji=emoji, label=label,
            custom_id=f"{PREVIEW_PREFIX}{owner_id}:{action}:"
                       f"{session.idx}",
            disabled=disabled)

    view.add_item(_btn("⬅️", "Назад", "prev",
                       disabled=session.idx <= 0))
    view.add_item(_btn("👁️", "Скрыть" if revealed else "Ответ",
                       "reveal"))
    view.add_item(_btn("➡️", "Далее", "next",
                       disabled=session.idx >= len(session.items) - 1))
    view.add_item(_btn("🎲", "Рандом", "random"))
    view.add_item(_btn("💡", "Подсказка", "hint",
                       disabled=not has_next_hint))
    view.add_item(discord.ui.Button(
        style=discord.ButtonStyle.danger, label="Закрыть",
        custom_id=f"{PREVIEW_PREFIX}{owner_id}:close:{session.idx}"))
    return view


# -------------------------------------------------------- interactions

MAX_GLOBAL_SESSIONS = 10


def sweep_expired_sessions(cog: Any) -> int:
    """Удалить просроченные preview-сессии и кеши (ephemeral TTL)."""
    now = time.monotonic()
    _sweep_pool_cache(now)
    dead = [k for k, s in cog._quiztest_sessions.items()
            if now - s.created_at > EPHEMERAL_TTL_S]
    for k in dead:
        cog._quiztest_sessions.pop(k, None)
    return len(dead)


async def handle_preview_interaction(cog: Any,
                                     interaction: discord.Interaction,
                                     *, action: str, owner_id: int,
                                     idx: int) -> bool:
    """Роутинг ``qt3test:`` component interactions. Авторизация —
    КАЖДЫЙ раз: user.id == owner_id preview-сессии И owner/admin.
    """
    user = interaction.user
    if user is None or user.bot:
        return True
    state = cog._quiztest_sessions.get(int(owner_id))
    if (state is None or int(user.id) != int(owner_id)
            or int(getattr(interaction, "guild_id", 0) or 0)
            != int(state.guild_id)):
        await _safe_respond(interaction,
                            "Превью не найдено или чужое.")
        return True
    if not _is_owner_or_admin(interaction):
        await _safe_respond(interaction, "Недостаточно прав.")
        return True
    # Ephemeral живёт ~15 мин — просроченный снапшот честно закрываем.
    if time.monotonic() - state.created_at > EPHEMERAL_TTL_S:
        cog._quiztest_sessions.pop(int(owner_id), None)
        await _safe_respond(
            interaction,
            "Превью истекло (эфемерные сообщения живут ~15 мин). "
            "Запустите /quiztest start заново.")
        return True
    # Component interaction: defer = DEFERRED_UPDATE на nav-
    # сообщение (кнопки живут там); карточка правится отдельно.
    try:
        await interaction.response.defer()
    except Exception:
        pass
    try:
        if action == "close":
            await _close_preview(cog, interaction, state)
            return True
        if action == "prev":
            state.idx = max(0, state.idx - 1)
        elif action == "next":
            state.idx = min(len(state.items) - 1, state.idx + 1)
        elif action == "random" and state.items:
            state.idx = random.randrange(len(state.items))
        elif action == "reveal":
            if state.idx in state.revealed:
                state.revealed.discard(state.idx)
            else:
                state.revealed.add(state.idx)
        elif action == "hint":
            shown = state.hints_shown.get(state.idx, 0)
            if state.items:
                n = len(state.items[state.idx].qp.hints)
                if shown < n:
                    state.hints_shown[state.idx] = shown + 1
        _host, _herr = cog._quiztest_host()
        await _send_current(interaction, state, host=_host)
    except Exception:
        logger.exception("qt3test interaction failed")
        try:
            await interaction.followup.send(
                "Ошибка превью — попробуйте ещё раз.",
                ephemeral=True)
        except Exception:
            pass
    return True


async def _close_preview(cog: Any, interaction: discord.Interaction,
                         state: PreviewSession) -> None:
    cog._quiztest_sessions.pop(int(state.owner_id), None)
    if state.card_message_id:
        try:
            await interaction.followup.delete_message(
                int(state.card_message_id))
        except Exception:
            pass
    try:
        await interaction.delete_original_response()
    except Exception:
        pass


async def send_initial(interaction: discord.Interaction,
                       state: PreviewSession, *,
                       host: Any, poll_text: str = "") -> bool:
    """Первый ответ ``/quiztest start`` (после ephemeral defer):
    poll-text → карточка вопроса → nav-панель. Три ephemeral
    сообщения максимум; карточка и nav дальше живут раздельно."""
    if poll_text:
        try:
            await interaction.followup.send(
                poll_text[:1900], ephemeral=True)
        except Exception:
            pass
    await _send_current(interaction, state, host=host, via="initial")
    return True


def nav_panel(state: PreviewSession) -> tuple[str, discord.ui.View]:
    """Nav-сообщение: компактный статус + кнопки. Отделено от
    карточки вопроса — controls не смешиваются с контентом."""
    n = len(state.items)
    mode_ru = {"random": "случайные", "vote": "vote-mode",
               "custom": "фильтр"}.get(state.mode, state.mode)
    qi = state.items[state.idx] if state.items else None
    footer = reveal_footer(state, qi) if qi is not None else ""
    text = (f"**r!z3 ・ Quiz Test** — {mode_ru} "
            f"{state.idx + 1}/{n}\n"
            f"{footer}\n"
            f"-# read-only превью, без эффектов игры")
    return text, nav_view(state.owner_id, state)


def _card_kwargs(card: dict[str, Any]) -> dict[str, Any]:
    """kwargs для send/edit карточки. cv2 — LayoutView+files;
    classic — embed+files. ``attachments``/``files`` всегда
    передаём явно: ``[]`` на edit удаляет старые media
    (stale-media guard при смене вопроса)."""
    files = list(card.get("files") or [])
    if card.get("mode") == "cv2":
        return {"view": card["view"], "files": files or None}
    return {"embed": card.get("embed"), "files": files or None}


async def _upsert_card(interaction: discord.Interaction,
                       state: PreviewSession,
                       card: dict[str, Any]) -> None:
    """Создать или обновить ephemeral карточку вопроса.

    - Тот же флейвор (cv2/classic) → edit на месте
      (``followup.edit_message`` с attachments — замена media,
      ``[]`` чистит stale).
    - Смена флейвора → delete + resend (IS_COMPONENTS_V2 флаг
      на edit не меняется).
    """
    mode = card.get("mode") or "classic"
    files = list(card.get("files") or [])
    cid = state.card_message_id
    if cid and state.card_mode == mode:
        try:
            if mode == "cv2":
                await interaction.followup.edit_message(
                    int(cid), content=None, embeds=[],
                    attachments=files, view=card["view"])
            else:
                await interaction.followup.edit_message(
                    int(cid), content=None,
                    embed=card.get("embed"),
                    attachments=files, view=None)
            return
        except Exception:
            logger.info("qt3test card edit failed -> resend",
                        exc_info=True)
    if cid:
        try:
            await interaction.followup.delete_message(int(cid))
        except Exception:
            pass
    kwargs = _card_kwargs(card)
    kwargs["ephemeral"] = True
    kwargs["wait"] = True
    try:
        msg = await interaction.followup.send(**kwargs)
        state.card_message_id = int(getattr(msg, "id", 0) or 0)
        state.card_mode = mode
    except Exception:
        logger.exception("qt3test card send failed")
        state.card_message_id = None
        state.card_mode = None


async def _send_current(interaction: discord.Interaction,
                        state: PreviewSession, *,
                        host: Any, via: str = "edit") -> None:
    """Обновить карточку + nav-панель текущего шага.

    ``via="initial"`` — первая отправка (followup.send);
    ``via="edit"`` — component interaction: карточка через
    ``followup.edit_message``, nav через
    ``edit_original_response`` (кнопки живут на nav-сообщении).
    """
    if host is None or not state.items:
        await interaction.followup.send(
            "Превью недоступно — V2 library не поднят.",
            ephemeral=True)
        return
    qi = state.items[state.idx]
    revealed = state.idx in state.revealed
    try:
        steps = await render_step(host, state, qi,
                                  kind="answer" if revealed
                                  else "question")
    except Exception:
        logger.exception("qt3test render failed idx=%s", state.idx)
        steps = []
    if not steps:
        steps = [{"mode": "classic", "embed": None, "files": []}]

    await _upsert_card(interaction, state, steps[0])
    nav_text, view = nav_panel(state)

    if via == "initial":
        try:
            await interaction.followup.send(
                nav_text, view=view, ephemeral=True)
        except Exception:
            logger.exception("qt3test nav send failed")
    else:
        try:
            await interaction.edit_original_response(
                content=nav_text, view=view)
        except Exception:
            logger.exception("qt3test nav edit failed")

    # Редкие multi-draft хвосты — отдельными ephemeral сообщениями.
    for extra in steps[1:]:
        try:
            kw = _card_kwargs(extra)
            kw["ephemeral"] = True
            await interaction.followup.send(**kw)
        except Exception:
            pass


async def _safe_respond(interaction: discord.Interaction,
                        text: str) -> None:
    try:
        await interaction.response.send_message(
            text, ephemeral=True)
    except Exception:
        try:
            await interaction.followup.send(text, ephemeral=True)
        except Exception:
            pass


def _is_owner_or_admin(interaction: discord.Interaction) -> bool:
    from config import BOT_OWNER_ID, ADMIN_USER_IDS
    uid = int(getattr(interaction.user, "id", 0) or 0)
    if uid == int(BOT_OWNER_ID or 0) or uid in ADMIN_USER_IDS:
        return True
    try:
        member = interaction.user
        perms = getattr(member, "guild_permissions", None)
        if perms is not None and (
                getattr(perms, "administrator", False)
                or getattr(perms, "manage_guild", False)):
            return True
    except Exception:
        pass
    return False


# ------------------------------------------------------ vote preview

def vote_preview_text(session: PreviewSession) -> str:
    """Текст poll UI как в бою (без создания poll row/голосов)."""
    from services.quiz_time.v2 import vote as V
    if not session.items:
        return "Нет eligible вопросов для превью."
    # Реальные eligible topics из снапшота.
    counts: dict[str, int] = {}
    for it in session.items:
        for t in it.entry.topics:
            if t in V.TOPICS:
                counts[t] = counts.get(t, 0) + 1
    block = 5
    eligible = {t: n for t, n in counts.items() if n >= 1}
    topics = sorted(eligible, key=lambda t: -eligible[t])[:5]
    if not topics:
        return "Нет eligible topics в снапшоте."
    options = [{"topic": t, "label": V.topic_label(t),
                "category": V.TOPICS[t]["category"],
                "eligible": eligible[t], "index": i}
               for i, t in enumerate(topics)]
    return V.render_poll_text(
        options, vote_seconds=15, question_range=(1, 5), target=30)
