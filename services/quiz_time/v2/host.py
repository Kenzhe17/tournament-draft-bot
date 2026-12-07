"""Quiz Time V2 — Discord integration host (Agent 07).

Единственный seam между ``V2SessionEngine`` (Agent 04) и Discord:
собирает ``SessionPlan`` из pinned V2-ревизий, готовит renderer/gate/
channel-control адаптеры и ведёт реестр активных V2-сессий.

V1-контур (``cogs/quiz_time.py`` Runtime) не трогается: V2-сессии
живут в ``QuizTimeV2Host.runtimes`` параллельно, пока
``config.quiz_time_v2_enabled()`` выключен — host не создаётся.

Owned by Agent 07 (integration). НЕ меняет контракты, engine,
renderer, automod или store — только связывает их.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import discord

from services.quiz_time.v2 import contracts as C

logger = logging.getLogger(__name__)


# ------------------------------------------------------------ media seam


def _item_kind_to_ir(kind: Any) -> C.ItemKind:
    if isinstance(kind, C.ItemKind):
        return kind
    try:
        return C.ItemKind(str(kind))
    except Exception:  # noqa: BLE001
        return C.ItemKind.IMAGE


def _comp_aware_items(
    plan: C.RenderPlan,
    composition_groups: Mapping[tuple[str, str, str], str],
    compositions: Mapping[str, Any],
) -> tuple[C.ContentItem, ...]:
    """RenderPlan.items -> items для renderer'а с MP4-композицией.

    Зеркалит ``AssetResolver._attachments_for_items``: группа
    image+audio->MP4 эмитится ОДИН раз на позиции первого member-
    элемента; остальные member-элементы подавляются, не-member
    элементы группы сохраняются как native attachments (no silent
    media loss). ``composition_groups``/``compositions`` — из
    ``PreparedPackage`` (Agent 02); пустые mappings = чистый native
    fallback (контракт §8.4 допускает).
    """
    if not composition_groups:
        return tuple(plan.items)
    kind_map = {
        "image": C.ItemKind.IMAGE, "audio": C.ItemKind.AUDIO,
        "video": C.ItemKind.VIDEO, "text": C.ItemKind.TEXT,
    }
    out: list[C.ContentItem] = []
    emitted: set[str] = set()
    for item in plan.items:
        g = item.parallel_group
        ck = (composition_groups.get(
            (plan.question_key, plan.phase.value, g))
            if g and item.asset_key
            and item.kind in (C.ItemKind.IMAGE, C.ItemKind.AUDIO,
                              C.ItemKind.VIDEO)
            else None)
        comp = compositions.get(ck) if ck else None
        if (ck is not None and comp is not None
                and item.asset_key in getattr(comp, "member_keys", ())):
            if ck not in emitted:
                emitted.add(ck)
                out.append(C.ContentItem(
                    kind=kind_map.get(
                        str(getattr(comp, "kind", "") or ""),
                        C.ItemKind.VIDEO),
                    value="",
                    asset_key=ck, parallel_group=item.parallel_group))
            continue
        out.append(item)
    return tuple(out)


class _PlanMediaResolver:
    """MediaResolver на один RenderPlan: member asset_keys
    композиции подменяются synthetic comp_key, остальные — как есть.

    Оборачивает ``AssetResolver`` (Agent 02): ``resolve`` отдаёт
    ``PreparedMedia`` из ``PreparedAttachment`` (path -> свежий
    ``discord.File`` на каждую отправку — закрытые File не
    переиспользуются, legacy bug)."""

    def __init__(self, asset_resolver: Any,
                 composition_groups: Mapping[tuple[str, str, str], str]
                 | None = None,
                 compositions: Mapping[str, Any] | None = None) -> None:
        self._resolver = asset_resolver
        self._comp_groups = dict(composition_groups or {})
        self._compositions = dict(compositions or {})
        self._plan_cache: dict[tuple, tuple[C.ContentItem, ...]] = {}

    @staticmethod
    def _plan_cache_key(plan: C.RenderPlan) -> tuple:
        """Стабильный ключ кэша comp-aware items. ``id(plan)``
        НЕЛЬЗЯ: после GC Python переиспользует адреса, и кэш
        возвращал чужой steps-набор → resolver отдавал пустой
        mapping → ``no_media_resolver`` на publish (live E2E
        qt2mediae2e#8/#11)."""
        return (
            plan.question_key, plan.phase.value, plan.phase_index,
            plan.step_index, plan.steps_total,
            tuple((it.kind.value, it.asset_key, it.parallel_group,
                   it.value) for it in plan.items))

    def items_for_plan(self, plan: C.RenderPlan
                       ) -> tuple[C.ContentItem, ...]:
        key = self._plan_cache_key(plan)
        cached = self._plan_cache.get(key)
        if cached is None:
            cached = _comp_aware_items(
                plan, self._comp_groups, self._compositions)
            if len(self._plan_cache) > 256:
                self._plan_cache.clear()
            self._plan_cache[key] = cached
        return cached

    def _effective_asset_key(self, plan: C.RenderPlan,
                             item: C.ContentItem) -> str:
        """asset_key элемента плана -> ключ для resolver'а.

        Member-элементы MP4-композиции резолвятся в synthetic
        comp_key (та же подмена, что ``_comp_aware_items``);
        ``DictMediaResolver`` итерирует ИСХОДНЫЕ plan.items, поэтому
        mapping обязан быть ключован member asset_key'ами."""
        g = item.parallel_group
        ck = (self._comp_groups.get(
            (plan.question_key, plan.phase.value, g))
            if g and item.asset_key
            and item.kind in (C.ItemKind.IMAGE, C.ItemKind.AUDIO,
                              C.ItemKind.VIDEO)
            else None)
        comp = self._compositions.get(ck) if ck else None
        if (ck is not None and comp is not None
                and item.asset_key in getattr(comp, "member_keys", ())):
            return ck
        return item.asset_key

    async def resolve_for_items(
        self, plan: C.RenderPlan
    ) -> dict[str, Any]:
        """asset_key -> PreparedMedia для всех media-items плана.

        Ключи — ИСХОДНЫЕ ``plan.items[].asset_key`` (member-ключи
        композиции указывают на её PreparedMedia с member_keys):
        ``DictMediaResolver.attachments_for_plan`` ищет именно их.
        """
        from services.quiz_time.v2.render import PreparedMedia
        mapping: dict[str, Any] = {}
        resolved: dict[str, Any] = {}
        for item in plan.items:
            if not item.asset_key or item.asset_key in mapping:
                continue
            eff = self._effective_asset_key(plan, item)
            if eff not in resolved:
                resolved[eff] = self._resolver.resolve(eff)
            att = resolved[eff]
            if att is None:
                continue
            kind = _item_kind_to_ir(getattr(att, "kind", item.kind))
            mapping[item.asset_key] = PreparedMedia(
                asset_key=eff,
                filename=getattr(att, "filename", "") or "",
                mime=getattr(att, "mime", "") or "",
                kind=kind if kind != C.ItemKind.HTML else item.kind,
                path=getattr(att, "path", None),
                size=int(getattr(att, "size", 0) or 0),
                member_keys=tuple(
                    getattr(att, "member_keys", ()) or ()),
                extra={"duration_ms": getattr(att, "duration_ms", None)},
            )
        return mapping


# ------------------------------------------------------- Discord renderer


class DiscordPhaseRenderer:
    """PhaseRenderer-seam (Agent 04) поверх ``QuizTimeRenderer``
    (Agent 03) + session-канал.

    - ``kind=phase``/``hint`` -> ``publish_phase`` -> ``PublishReceipt``
      (StepPublication сохраняется для post-publish ``update_timer``);
    - ``announcement``/``notice``/``leaderboard`` -> обычный
      ``channel.send`` (текстовые сообщения сессии);
    - timer: после publish планируется ``update_timer`` по
      ``engine.current`` deadline (publish_wall + window_ms);
    - media — per-plan ``_PlanMediaResolver`` (comp-aware).
    """

    def __init__(self, *, renderer: Any, engine_getter: Callable[[], Any],
                 media_resolver: _PlanMediaResolver,
                 resolve_channel: Callable[[int, int], Any],
                 clock: Callable[[], float] = time.time) -> None:
        self._renderer = renderer
        self._engine_getter = engine_getter
        self._media = media_resolver
        self._resolve_channel = resolve_channel
        self._clock = clock
        self._publications: list[Any] = []
        self._timer_tasks: set[asyncio.Task] = set()

    async def _channel(self, request: Any) -> Any:
        engine = self._engine_getter()
        return await self._resolve_channel(engine.guild_id,
                                           engine.channel_id)

    def _context(self, request: Any) -> Any:
        from services.quiz_time.v2 import render as R
        info = dict(getattr(request, "info", {}) or {})
        # request.context — session.RenderContext (public boundary):
        # generation/idempotency_key/deadline уже выставлены engine'ом.
        # request.generation как атрибут НЕ существует — читать только
        # отсюда, иначе publish падает generation_required.
        src = getattr(request, "context", None)
        plan = request.plan
        idem = (
            getattr(src, "idempotency_key", "")
            or (plan.idempotency_key if plan is not None else "")
            or str(getattr(request, "idempotency_key", "") or ""))
        return R.RenderContext(
            question_number=int(
                getattr(src, "question_number", 0)
                or info.get("question_number", 0) or 0),
            total_questions=int(
                getattr(src, "total_questions", 0)
                or info.get("total_questions", 0) or 0),
            theme_name=str(
                getattr(src, "theme_name", "")
                or info.get("theme_name", "") or ""),
            round_name=str(
                getattr(src, "round_name", "")
                or info.get("round_name", "") or ""),
            generation=int(getattr(src, "generation", 0) or 0),
            idempotency_key=idem,
            deadline_ts=(getattr(src, "deadline_ts", None)
                         or info.get("deadline_ts")),
            extra={k: v for k, v in info.items()
                   if k not in {"question_number", "total_questions",
                                "theme_name", "round_name",
                                "deadline_ts"}},
        )

    def _arm_timer(self, publication: Any, channel: Any) -> None:
        """Post-publish: подтянуть deadline из engine.current и
        обновить отсчёт на всех сообщениях шага."""
        async def _run() -> None:
            deadline_ts: float | None = None
            want_key = publication.receipt.idempotency_key
            for _ in range(40):  # ~4с: engine выставляет deadline
                # сразу после publish receipt
                engine = self._engine_getter()
                for rq in list(getattr(engine, "current", []) or []):
                    rec = getattr(rq, "receipt", None)
                    if rec is not None and \
                            getattr(rec, "idempotency_key", "") == want_key \
                            and rq.deadline_wall:
                        deadline_ts = float(rq.deadline_wall)
                        break
                if deadline_ts is not None:
                    break
                await asyncio.sleep(0.1)
            try:
                handle = publication.handle(self._renderer, channel)
                await handle.update_timer(deadline_ts=deadline_ts)
            except Exception:
                logger.info("qt2 v2 timer update failed",
                            exc_info=True)
        task = asyncio.create_task(_run())
        self._timer_tasks.add(task)
        task.add_done_callback(self._timer_tasks.discard)

    async def render(self, request: Any) -> Any:
        kind = str(getattr(request, "kind", "") or "")
        channel = await self._channel(request)
        if kind in {"announcement", "notice", "leaderboard", "result"}:
            text = str(getattr(request, "text", "") or "")
            if not text.strip():
                return None
            # Soft Dark visual identity: announcement — muted
            # purple, leaderboard — neutral, result — muted gold;
            # notice остаётся компактным plain-текстом.
            _kind_color = {
                "announcement": 0x8E6FF0,
                "leaderboard": 0x95A5A6,
                "result": 0xB8860B,
            }
            color = _kind_color.get(kind)
            if color is not None:
                embed = discord.Embed(
                    description=text[:2000], color=color)
                try:
                    return await channel.send(embed=embed)
                except Exception:
                    logger.exception("qt2 styled send failed kind=%s",
                                     kind)
            return await channel.send(
                text[:2000], allowed_mentions=discord.AllowedMentions.none())
        if kind in {"phase", "hint"}:
            plan = getattr(request, "plan", None)
            if plan is None:
                raise C.PublishFailed("missing_plan", kind)
            media = await self._media.resolve_for_items(plan)
            publication = await self._renderer.publish_phase(
                channel, plan,
                context=self._context(request),
                media=media if media else None)
            self._publications.append(publication)
            if len(self._publications) > 200:
                self._publications = self._publications[-100:]
            if kind == "phase":
                self._arm_timer(publication, channel)
            return publication.receipt
        # Неизвестный kind — не глотаем молча.
        raise C.PublishFailed(f"unknown_render_kind:{kind}")


# ---------------------------------------------------------------- runtime


@dataclass
class V2Runtime:
    """Активная V2-сессия в памяти cog'а."""

    session_id: str
    guild_id: int
    channel_id: int
    owner_id: int
    engine: Any = None
    task: asyncio.Task | None = None
    renderer: DiscordPhaseRenderer | None = None
    pack_ids: list[int] = field(default_factory=list)
    revision_pins: dict[int, int] = field(default_factory=dict)
    selection: Any = None        # Agent 09 SelectionRuntime | None
    block_source: Any = None     # V3 VoteBlockSource | None
    vote_store: Any = None       # V3 QuizTimeV2VoteStore | None
    started_monotonic: float = 0.0
    stopped: bool = False


def _empty_plan_diagnostics(
    *,
    reports: list[dict[str, Any]] | None,
    sel_report: dict[str, Any] | None,
    topics: list[str],
    count: int,
    filters: list[str] | None = None,
) -> str:
    """Compact cause breakdown appended to ``empty_playable_plan``.

    Distinguishes the real failure classes instead of a bare reason:
    ``empty_topic_match``/``empty_filter_match`` (filters removed
    every question), ``pack_unusable`` (no V2 revision / pack-level
    error for all packs — incl. guild-scope/approval gaps upstream),
    ``selection_blocked`` (flagged selection admitted zero eligible
    candidates — history exhaustion, active reservations, unsupported
    or filtered pool, dominant blocker named), ``unsupported_only``
    (no playable/supported admission without selection),
    ``filter_no_playable``/``supported_only`` (filters matched
    questions but none reached playable) and ``plan_empty`` fallback.
    Counts and R_* reason codes only — never answer content.

    ``matched_playable``/``matched_supported`` per report count ONLY
    the post-filter questions — pack-wide admission counts alone
    cannot distinguish "category has playable questions elsewhere"
    from "the filtered subset is empty"."""
    rep_bits: list[str] = []
    pack_errors: list[str] = []
    topic_matched = 0
    playable = supported = 0
    mplayable = msupported = 0
    matched_seen = False
    top_reasons: dict[str, int] = {}
    for rep in reports or []:
        pid = rep.get("pack_id")
        err = rep.get("error")
        if err:
            pack_errors.append(f"{pid}:{err}")
            rep_bits.append(f"p{pid}=err:{err}")
            continue
        tm = int(rep.get("topic_matched") or 0)
        topic_matched += tm
        if "matched_playable" in rep or "matched_supported" in rep:
            matched_seen = True
            mplayable += int(rep.get("matched_playable") or 0)
            msupported += int(rep.get("matched_supported") or 0)
        adm = rep.get("admission") or {}
        counts = adm.get("counts") or {}
        playable += int(counts.get("playable") or 0)
        supported += int(counts.get("supported") or 0)
        for code, n in (adm.get("reason_counts") or {}).items():
            top_reasons[code] = top_reasons.get(code, 0) + int(n)
        rep_bits.append(
            f"p{pid}:tot={adm.get('questions_total', 0)}"
            f",match={tm}"
            f",play={counts.get('playable', 0)}"
            f",sup={counts.get('supported', 0)}"
            f",unsup={counts.get('unsupported', 0)}"
            f",inv={counts.get('invalid', 0)}")
    if not matched_seen:
        # Reports without per-filter counts (legacy callers/tests):
        # fall back to pack-wide admission totals.
        mplayable, msupported = playable, supported

    sel_counts = (sel_report or {}).get("counts") or {}
    sel_bits = ""
    if sel_counts:
        keys = ("eligible", "blocked_history", "blocked_reservation",
                "unsupported", "filtered_out", "duplicate",
                "selected", "shortage")
        sel_bits = "sel=" + ",".join(
            f"{k}={int(sel_counts.get(k) or 0)}" for k in keys)

    filters = [str(f) for f in (filters or []) if str(f).strip()]
    has_filters = bool(topics or filters)
    if topics and topic_matched == 0 and not filters:
        cause = "empty_topic_match"
    elif has_filters and topic_matched == 0:
        cause = "empty_filter_match"
    elif pack_errors and playable == 0 and supported == 0 \
            and topic_matched == 0:
        cause = "pack_unusable"
    elif sel_counts and int(sel_counts.get("selected") or 0) == 0:
        # Dominant blocker among rejection buckets.
        blockers = {
            "history": int(sel_counts.get("blocked_history") or 0),
            "reservation": int(
                sel_counts.get("blocked_reservation") or 0),
            "unsupported": int(sel_counts.get("unsupported") or 0),
            "filtered_out": int(sel_counts.get("filtered_out") or 0),
            "duplicate": int(sel_counts.get("duplicate") or 0),
        }
        dominant = max(blockers.items(), key=lambda kv: kv[1])
        suffix = (f":{dominant[0]}={dominant[1]}"
                  if dominant[1] > 0 else "")
        cause = f"selection_blocked{suffix}"
    elif mplayable == 0 and has_filters and topic_matched > 0:
        # Фильтры оставили вопросы, но ни один не playable —
        # отличается от unsupported_only (там фильтров нет).
        cause = ("filter_supported_only" if msupported > 0
                 else "filter_no_playable")
    elif playable == 0 and supported == 0:
        cause = "unsupported_only"
    else:
        cause = "plan_empty"

    reason_top = sorted(top_reasons.items(),
                        key=lambda kv: (-kv[1], kv[0]))[:4]
    bits = [f"cause={cause}", f"count={int(count)}"]
    if topics:
        bits.append("topics=" + ",".join(str(t) for t in topics))
    if filters:
        bits.append("filters=" + ";".join(filters))
    bits.append("packs=[" + ";".join(rep_bits) + "]")
    if sel_bits:
        bits.append(sel_bits)
    if reason_top:
        bits.append("reasons=" + ",".join(
            f"{k}:{v}" for k, v in reason_top))
    return ";".join(bits)


class QuizTimeV2Host:
    """Реестр V2-сессий + оркестрация start/stop для Cog.

    Зависимости инъецируются: ``resolve_channel(guild_id, channel_id)
    -> channel`` (cog._channel), stores по умолчанию — singleton'ы.
    Все импорты модулей агентов — ленивые: host импортируется и на
    ветке без влитых модулей (feature flag выключен), падение
    происходит только при реальном V2-старте.
    """

    def __init__(
        self, *,
        resolve_channel: Callable[[int, int], Any],
        store: Any = None,
        v2store: Any = None,
        asset_store_root: Any = None,
        media_resolver_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._resolve_channel = resolve_channel
        self._store = store
        self._v2store = v2store
        self._asset_store_root = asset_store_root
        self._media_resolver_factory = media_resolver_factory
        self.runtimes: dict[str, V2Runtime] = {}

    # ---------------------------------------------------------- utils

    def _store_(self) -> Any:
        if self._store is None:
            from storage.quiz_time_store import quiz_time_store
            self._store = quiz_time_store
        return self._store

    def _v2store_(self) -> Any:
        if self._v2store is None:
            from storage.quiz_time_v2_store import QuizTimeV2Store
            self._v2store = QuizTimeV2Store()
        return self._v2store

    def runtime_for_guild(self, guild_id: int) -> V2Runtime | None:
        for rt in self.runtimes.values():
            if rt.guild_id == int(guild_id) and not rt.stopped:
                return rt
        return None

    async def close(self) -> None:
        for rt in list(self.runtimes.values()):
            rt.stopped = True
            try:
                if rt.engine is not None:
                    rt.engine.request_stop("cog_unload")
            except Exception:
                logger.debug("qt2 engine request_stop failed",
                             exc_info=True)
            if rt.task is not None:
                rt.task.cancel()
        self.runtimes.clear()

    # ------------------------------------------------- plan building

    async def load_revision_plan(
        self, *, pack_ids: list[int], count: int,
        topic_filter: list[str], revision_ids: dict[int, int] | None = None,
        config: Any = None,
        selection: dict[str, Any] | None = None,
        categories: list[str] | None = None,
        collection_texts: set[str] | None = None,
    ) -> tuple[Any, dict[int, int], dict[str, Any], list[dict[str, Any]]]:
        """Собрать SessionPlan из canonical V2-ревизий пакетов.

        Возвращает ``(plan, revision_pins, assets_by_key,
        skipped_report)``. ``revision_ids`` — явные pin'ы
        (admin repin); иначе latest_revision каждого pack_id.
        Несколько пакетов — единая последовательная сессия,
        pin на каждый (pack_id -> revision_id) immutable.

        ``selection`` — Agent 00 feature-flagged wiring
        (``selection_flow.SelectionConfig`` + guild_id +
        session_id + ``out`` dict). When provided, candidates are
        fingerprinted per pinned revision, ``core.select`` orders
        the pool by policy (random/seeded/sequential + 30-day
        guild history + active reservations + cross-pack dedup),
        ``reserve_plan`` claims the frozen set all-or-nothing, and
        ``out["selection"]`` receives the SelectionRuntime.
        Absent/None → legacy ``admitted[:count]`` order unchanged.
        """
        from services.quiz_time.v2 import preflight as PF
        from services.quiz_time.v2 import session as S
        v2 = self._v2store_()

        all_questions: list[C.QuestionIR] = []
        assets: dict[str, C.AssetManifestEntry] = {}
        pins: dict[int, int] = {}
        reports: list[dict[str, Any]] = []
        sel_ctx = selection or None
        sel_candidates: list[Any] = []
        sel_qmap: dict[tuple[int, int, str], C.QuestionIR] = {}
        sel_amap: dict[int, dict[str, C.AssetManifestEntry]] = {}
        for pid in pack_ids:
            rid = (revision_ids or {}).get(pid)
            rev = (await v2.get_revision(rid) if rid
                   else await v2.latest_revision(pid))
            if rev is None:
                reports.append({"pack_id": pid,
                                "error": "no_v2_revision"})
                continue
            ir_raw = rev.get("ir") or {}
            pkg = C.ir_package_from_dict(ir_raw)
            manifest = [
                C.AssetManifestEntry.from_dict(a)
                for a in (rev.get("asset_manifest") or [])]
            for e in manifest:
                assets[e.key] = e
            questions = [
                q for q in pkg.iter_questions()
                if self._topic_match(q, topic_filter)]
            # ---- question-level category / collection filter ----
            qcat: dict[str, tuple[set[str], str, str | None]] = {}
            cats_req = set(categories or [])
            col_set = collection_texts or set()
            if cats_req or col_set:
                from services.quiz_categories import _norm as _qcn
                from services.quiz_categories import pack_tags_of as _qpt
                from services.quiz_categories import question_categories as _qcc
                from services.quiz_library import flatten_ir_questions as _qflat
                ptag = _qpt(ir_raw)
                for f in _qflat(ir_raw):
                    c = _qcc(f, ptag)
                    qcat[f["question_key"]] = (
                        set(c["cats"]),
                        _qcn(str(f.get("text") or "")),
                        c.get("primary"))

                def _qok(qk: str, _qcat=qcat, _cats=cats_req,
                         _cols=col_set) -> bool:
                    info = _qcat.get(qk)
                    if info is None:
                        return False
                    cs, nt, _pr = info
                    if _cats and not (cs & _cats):
                        return False
                    return not (_cols and nt not in _cols)
                questions = [q for q in questions if _qok(q.question_key)]
            rep = PF.preflight_package(
                pkg, manifest,
                revision_id=int(rev.get("id") or 0),
                config=config)
            # §12 canonical admission gate — финальный арбитр
            # playable-допуска (PLAYABLE_ANSWER_KINDS, R_* reasons).
            adm = PF.admission_report(
                pkg, manifest,
                revision_id=int(rev.get("id") or 0), config=config,
                prepared_dir=Path(self._asset_root()) / "prepared")
            playable_keys = {
                v.question_key for v in adm.questions if v.playable}
            supported_keys = {
                v.question_key for v in adm.questions
                if v.status == PF.AdmissionStatus.SUPPORTED}
            admitted = [q for q in questions
                        if q.question_key in playable_keys
                        or q.question_key in supported_keys]
            reports.append({"pack_id": pid,
                            "revision_id": int(rev.get("id") or 0),
                            "revision": int(rev.get("revision") or 0),
                            "compat_status": rev.get("compat_status"),
                            "topic_matched": len(questions),
                            "matched_playable": sum(
                                1 for q in questions
                                if q.question_key in playable_keys),
                            "matched_supported": sum(
                                1 for q in questions
                                if q.question_key in supported_keys),
                            "preflight": rep.to_dict(),
                            "admission": adm.to_dict()})
            pins[int(pid)] = int(rev["id"])
            all_questions.extend(admitted[:max(count, 1)])

            # ---- Agent 09 selection candidates (flagged only) ----
            if sel_ctx is not None:
                from services.quiz_time.v2.selection import core as _SC
                from services.quiz_time.v2.selection import fingerprint as _FP
                from services.quiz_time.v2.selection.repository import (
                    _required_asset_keys,
                )
                rev_id = int(rev.get("id") or 0)
                amap = {e.key: e for e in manifest}
                sel_amap[rev_id] = amap
                verdicts = {v.question_key: v for v in adm.questions}
                for q in questions:      # topic-filtered pool
                    verdict = verdicts.get(q.question_key)
                    playable = bool(verdict is not None
                                    and verdict.playable)
                    reason = None if playable else (
                        (verdict.primary_reason or verdict.status)
                         if verdict is not None else "pending")
                    if playable:
                        # Canonical asset gate — same contract as
                        # selection.repository.load_candidates.
                        for akey in _required_asset_keys(q):
                            entry = amap.get(akey)
                            if entry is None or entry.status != \
                                    C.AssetStatus.STORED:
                                playable = False
                                reason = C.R_ASSET_NOT_READY
                                break
                    _ci = qcat.get(q.question_key, (set(), "", None))
                    _grp = (_ci[2] if _ci[2] in cats_req else
                            next(iter(sorted(_ci[0] & cats_req)), "")
                            or (_ci[2] or ""))
                    sel_candidates.append(_SC.Candidate(
                        question_key=q.question_key, pack_id=int(pid),
                        revision_id=rev_id,
                        ordinal=int(q.ordinal or 0),
                        theme_name=q.theme_name or "",
                        round_name=q.round_name or "",
                        fingerprint=_FP.fingerprint_question(q, amap),
                        fingerprint_version=_FP.FINGERPRINT_VERSION,
                        source_index=int(q.ordinal or 0),
                        unsupported_reason=reason,
                        group=_grp))
                    sel_qmap[(int(pid), rev_id, q.question_key)] = q

        # ---- selection ordering + reservation (flagged) ---------
        sel_runtime = None
        sel_pins: dict[str, tuple[int, int]] = {}
        sel_report: dict[str, Any] = {}
        if sel_ctx is not None and sel_candidates:
            from services.quiz_time.v2 import selection_flow as _SF
            sel_cfg: _SF.SelectionConfig = sel_ctx["config"]
            sel_policy = _SF.policy_from_config(sel_cfg, count)
            sel_store = _SF.QuizTimeV2SelectionStore()
            try:
                from storage.quiz_time_v2_selection_store import fp_key as _fp_key_fn
                hist_rows = await sel_store.history_status(
                    guild_id=int(sel_ctx["guild_id"]),
                    fingerprint_keys=[
                        _fp_key_fn(c.fingerprint_version,
                                   c.fingerprint)
                        for c in sel_candidates],
                    history_days=int(sel_cfg.history_days))
                history = {
                    k: _SC.HistoryHit(
                        fingerprint_version=k.split(":", 1)[0],
                        fingerprint=k.split(":", 1)[1],
                        last_published_at=(v or {}).get(
                            "last_published_at"),
                        publish_count=int(
                            (v or {}).get("publish_count") or 1))
                    for k, v in (hist_rows or {}).items()}
                reservations = await sel_store.active_reservation_keys(
                    guild_id=int(sel_ctx["guild_id"]))
            except Exception as exc:
                # Read-side failure → fail closed for flagged mode:
                # never silently fall back to unordered selection.
                raise C.PreflightFailed(
                    f"selection_context_unavailable:"
                    f"{type(exc).__name__}") from exc
            result = _SC.select(
                sel_candidates, policy=sel_policy,
                guild_id=int(sel_ctx["guild_id"]),
                plan_id=f"qt2sel-{sel_ctx['session_id']}",
                history=history, reservations=reservations,
                balance_groups=len(cats_req) > 1)
            sel_report = {
                "mode": result.plan.mode,
                "snapshot_digest": result.plan.snapshot_digest,
                "counts": {k: getattr(result.counts, k)
                           for k in result.counts.__dataclass_fields__},
            }
            ordered: list[C.QuestionIR] = []
            res_items = _SF.reservation_items(result.plan)
            for it in result.plan.items:
                q = sel_qmap.get(
                    (int(it.pack_id), int(it.revision_id),
                     it.question_key))
                if q is None:
                    raise C.PreflightFailed(
                        "selection_item_unmapped:"
                        f"{it.question_key}")
                ordered.append(q)
                sel_pins[it.question_key] = (
                    int(it.pack_id), int(it.revision_id))
            # Deferred reservation: ``start()`` composes
            # create_session + reserve_plan_tx in ONE transaction —
            # no reservation can exist without its session row and
            # vice versa (P0 transactional integrity).
            sel_ctx["out"]["pending_reserve"] = {
                "store": sel_store,
                "plan_id": result.plan.plan_id,
                "items": res_items,
                "lease_owner": f"qt2sel:{sel_ctx['session_id']}",
                "lease_ttl_seconds":
                    int(sel_cfg.lease_ttl_seconds),
                "history_days": int(sel_cfg.history_days),
                "allow_history_override":
                    bool(sel_cfg.allow_history_override),
            }
            sel_runtime = None
            # Frozen SessionPlan: selection order IS plan order;
            # count already applied by policy (shortage honest).
            all_questions = ordered

        if config is None:
            config = S.V2SessionConfig()
        plan = S.build_session_plan(
            all_questions[:max(count, 1)] if sel_runtime is None
            else all_questions,
            config=config, assets=assets,
            question_pins=sel_pins or None)
        if sel_ctx is not None:
            sel_ctx["out"]["selection"] = sel_runtime
            sel_ctx["out"]["selection_report"] = sel_report
        return plan, pins, assets, reports

    @staticmethod
    def _topic_match(q: C.QuestionIR, topics: list[str]) -> bool:
        if not topics:
            return True
        hay = " ".join(
            str(x) for x in (
                getattr(q, "round_name", "") or "",
                getattr(q, "theme_name", "") or "",
                getattr(getattr(q, "round", None), "name", "") or "",
                getattr(getattr(q, "theme", None), "name", "") or "",
            )).lower()
        return any(t.lower() in hay for t in topics)

    # -------------------------------------------------------- prepare

    async def prepare_revision(
        self, *, revision_id: int, media_root: Any,
        asset_store: Any = None,
    ) -> dict[str, Any]:
        """Прогнать AssetPipeline (Agent 02) по ревизии и зафиксировать
        статусы в ``quiz_v2_assets``.

        ВАЖНО (integration finding): ``set_asset_status`` персистит
        только status+storage_path — mime/size/sha256/duration_ms
        prepared-записи живут в asset_manifest JSONB ревизии
        (immutable). До решения Agent 00/06 canonical путь —
        prepare ДО ``create_revision`` (manifest уже prepared);
        этот метод — best-effort для уже созданных ревизий.
        """
        from services.quiz_time.v2 import assets as A
        v2 = self._v2store_()
        rev = await v2.get_revision(revision_id)
        if rev is None:
            raise C.V2Error(f"revision_not_found:{revision_id}")
        entries = [C.AssetManifestEntry.from_dict(a)
                   for a in (rev.get("asset_manifest") or [])]
        store = asset_store or A.AssetStore(self._asset_root())
        pipe = A.AssetPipeline(store)
        pkg = C.ir_package_from_dict(rev.get("ir") or {})
        prepared = await asyncio.to_thread(
            pipe.prepare_package, pkg, entries, Path(media_root))
        stored = rejected = missing = 0
        for e in prepared.entries:
            await v2.set_asset_status(
                revision_id, e.key, e.status.value,
                storage_path=e.storage_path or "")
            if e.status is C.AssetStatus.STORED:
                stored += 1
            elif e.status is C.AssetStatus.REJECTED:
                rejected += 1
            else:
                missing += 1
        return {"revision_id": revision_id, "stored": stored,
                "rejected": rejected, "missing": missing,
                "compositions": len(prepared.compositions or {})}

    def _asset_root(self) -> Any:
        from pathlib import Path

        import config
        base = getattr(config, "DATA_DIR", Path("data"))
        return Path(self._asset_store_root or base / "quiz_time_v2")

    # ------------------------------------------------- vote pool (V3)

    async def load_vote_pool(
        self, *, pack_ids: list[int],
        revision_ids: dict[int, int] | None = None,
        config: Any = None,
    ) -> Any:
        """Построить VotePool: ВСЕ playable вопросы выбранных
        пакетов (без count-усечения и topic-фильтра) + taxonomy
        topics + fingerprint candidates для block selection.

        Отдельно от ``load_revision_plan``: vote mode выбирает
        блоки инкрементально, поэтому пул должен быть полным.
        """
        from services.quiz_time.v2 import preflight as PF
        from services.quiz_time.v2.selection import core as _SC
        from services.quiz_time.v2.selection import fingerprint as _FP
        from services.quiz_time.v2.selection.repository import (
            _required_asset_keys)
        from services.quiz_taxonomy import (
            TOPICS as _TAX_TOPICS,
            question_ir_text as _qir_text,
            taxonomy_for_question_ir as _tax_ir,
        )
        from services.quiz_categories import (
            question_categories as _qcats,
        )
        from services.quiz_time.v2.vote import (
            VOTE_TOPIC_MIN_SCORE, VotePool, VotePoolEntry)
        from storage.quiz_time_v2_selection_store import fp_key as fp_key_fn
        v2 = self._v2store_()
        pool = VotePool()
        seen_fp: set[str] = set()
        for pid in pack_ids:
            rid = (revision_ids or {}).get(pid)
            rev = (await v2.get_revision(rid) if rid
                   else await v2.latest_revision(pid))
            if rev is None:
                pool.pack_reports.append(
                    {"pack_id": pid, "error": "no_v2_revision"})
                continue
            ir_raw = rev.get("ir") or {}
            pkg = C.ir_package_from_dict(ir_raw)
            manifest = [
                C.AssetManifestEntry.from_dict(a)
                for a in (rev.get("asset_manifest") or [])]
            amap = {e.key: e for e in manifest}
            for e in manifest:
                pool.assets[e.key] = e
            try:
                from services.quiz_categories import pack_tags_of as _pt
                tags = list(_pt(ir_raw) or [])
            except Exception:
                tags = []
            adm = PF.admission_report(
                pkg, manifest,
                revision_id=int(rev.get("id") or 0), config=config,
                prepared_dir=Path(self._asset_root()) / "prepared")
            verdicts = {v.question_key: v for v in adm.questions}
            rev_id = int(rev.get("id") or 0)
            pool.revision_pins[int(pid)] = rev_id
            n_play = 0
            for q in pkg.iter_questions():
                qkey = q.question_key
                pool.question_pins[qkey] = (int(pid), rev_id)
                verdict = verdicts.get(qkey)
                playable = bool(verdict is not None
                                and verdict.playable)
                reason = None if playable else (
                    (verdict.primary_reason or verdict.status)
                    if verdict is not None else "pending")
                if playable:
                    # Canonical asset gate — same contract as
                    # selection.repository.load_candidates.
                    for akey in _required_asset_keys(q):
                        entry = amap.get(akey)
                        if entry is None or entry.status != \
                                C.AssetStatus.STORED:
                            playable = False
                            reason = C.R_ASSET_NOT_READY
                            break
                if playable:
                    n_play += 1
                fp = _FP.fingerprint_question(q, amap)
                fk = fp_key_fn(_FP.FINGERPRINT_VERSION, fp)
                # Cross-pack dedup на уровне пула: один global
                # identity — первый encountered wins.
                if fk in seen_fp:
                    continue
                seen_fp.add(fk)
                tax = _tax_ir(q, assets=amap, pack_tags=tags)
                scores = tax.get("scores") or {}
                vote_topics = tuple(
                    t for t in (tax.get("topics") or [])
                    if t in _TAX_TOPICS
                    and int(scores.get(t) or 0) >= VOTE_TOPIC_MIN_SCORE)
                if not vote_topics and tax.get("primary_topic"):
                    vote_topics = (str(tax["primary_topic"]),)
                # Та же question-level классификация, что в
                # load_revision_plan (custom categories=...) —
                # /quiztest category-фильтр обязан видеть тот же
                # набор, что и боевой custom-режим.
                _qc = _qcats(
                    {"question_key": qkey,
                     "text": _qir_text(q),
                     "theme_name": q.theme_name or "",
                     "round_name": q.round_name or ""},
                    tags)
                cand = _SC.Candidate(
                    question_key=qkey, pack_id=int(pid),
                    revision_id=rev_id,
                    ordinal=int(q.ordinal or 0),
                    theme_name=q.theme_name or "",
                    round_name=q.round_name or "",
                    fingerprint=fp,
                    fingerprint_version=_FP.FINGERPRINT_VERSION,
                    source_index=int(q.ordinal or 0),
                    unsupported_reason=reason,
                    group=str(tax.get("primary_category") or ""))
                pool.entries.append(VotePoolEntry(
                    question=q, pack_id=int(pid), revision_id=rev_id,
                    candidate=cand, fp_key=fk,
                    topics=vote_topics, playable=playable,
                    cats=tuple(sorted(_qc.get("cats") or ()))))
            counts = adm.to_dict().get("counts") or {}
            pool.pack_reports.append({
                "pack_id": pid, "revision_id": rev_id,
                "revision": int(rev.get("revision") or 0),
                "compat_status": rev.get("compat_status"),
                "playable": n_play,
                "admission_counts": counts})
        return pool

    # ------------------------------------------------------------ start

    async def start(
        self, *, guild_id: int, channel_id: int, owner_id: int,
        pack_ids: list[int], count: int = 30,
        duration: int = 30, pause: int = 10, prize: int = 0,
        topic_filter: list[str] | None = None,
        revision_ids: dict[int, int] | None = None,
        announcement_seconds: int = 60,
        categories: list[str] | None = None,
        collection_names: list[str] | None = None,
        mode: str | None = None,
        vote_block_size: int = 5,
        vote_seconds: int = 15,
        vote_max_options: int = 5,
    ) -> tuple[V2Runtime, dict[str, Any]]:
        """Запустить V2-сессию. Возвращает (runtime, report).

        Fail closed: любой PreflightFailed/V2Error — до create_session
        и до побочных эффектов в Discord. Сессия в quiz_time_store
        создаётся с config.pack_ids — V1 watchdog/recovery применимы.

        ``mode`` (V3): ``None``/``"auto"`` — legacy поведение
        (backward compatible); ``"random"`` — весь eligible library
        без organizer-фильтров; ``"custom"`` — organizer-selected
        categories/topics/collections (текущий путь); ``"vote"`` —
        community vote mode (инкрементальный block selection).
        """
        mode_norm = (mode or "auto").strip().lower()
        if mode_norm in ("", "auto"):
            mode_norm = "auto"
        if mode_norm not in ("auto", "random", "custom", "vote"):
            raise C.PreflightFailed(f"unknown_mode:{mode_norm}")
        if mode_norm == "vote":
            return await self.start_vote(
                guild_id=guild_id, channel_id=channel_id,
                owner_id=owner_id, pack_ids=pack_ids, count=count,
                duration=duration, pause=pause, prize=prize,
                revision_ids=revision_ids,
                announcement_seconds=announcement_seconds,
                vote_block_size=vote_block_size,
                vote_seconds=vote_seconds,
                vote_max_options=vote_max_options)
        if mode_norm == "random" and (
                categories or collection_names or topic_filter):
            raise C.PreflightFailed(
                "mode_random_no_filters: используйте mode=custom "
                "для категорий/коллекций/topics")
        from services.quiz_time.v2 import assets as A
        from services.quiz_time.v2 import gate as G
        from services.quiz_time.v2 import render as R
        from services.quiz_time.v2 import restrictions as _res
        from services.quiz_time.v2 import session as S

        store = self._store_()
        topics = [t for t in (topic_filter or []) if t]
        cfg = S.V2SessionConfig(
            question_ms=int(duration) * 1000,
            pause_seconds=max(S.PAUSE_MIN_S,
                              min(S.PAUSE_MAX_S, int(pause))),
            announcement_seconds=int(announcement_seconds),
        )
        # Agent 09 selection (feature-flagged): session_id needed
        # before reserve; generated up-front, still random per start.
        from services.quiz_time.v2 import selection_flow as _SF
        sel_cfg = _SF.SelectionConfig.from_env()
        session_id = str(uuid.uuid4())
        sel_ctx: dict[str, Any] | None = None
        if sel_cfg is not None:
            sel_ctx = {"config": sel_cfg, "guild_id": int(guild_id),
                       "session_id": session_id, "out": {}}
        col_texts: set[str] | None = None
        if collection_names:
            from services.quiz_categories import collection_texts as _ct
            col_texts = await _ct(guild_id=int(guild_id),
                                  collection_names=list(collection_names))
            if not col_texts:
                raise C.PreflightFailed(
                    "collection_pool_empty:" + ",".join(
                        str(n) for n in collection_names))
        plan, pins, assets_map, reports = await self.load_revision_plan(
            pack_ids=pack_ids, count=count, topic_filter=topics,
            revision_ids=revision_ids, config=cfg,
            selection=sel_ctx, categories=list(categories or []),
            collection_texts=col_texts)
        sel_runtime = (sel_ctx or {}).get("out", {}).get("selection")
        sel_report = (sel_ctx or {}).get("out", {}).get(
            "selection_report") or {}
        usable = [q for q in plan.questions if q.usable]
        if not usable:
            if sel_runtime is not None:
                # Reservations committed but session aborts — free
                # 'reserved' rows; publishing/uncertain stay for
                # evidence-based reconcile (none exist yet).
                try:
                    await sel_runtime.finalize(reason="start_aborted")
                except Exception:
                    logger.exception("qt2 selection finalize on "
                                     "abort failed")
            diag_filters: list[str] = []
            if categories:
                diag_filters.append(
                    "categories=" + ",".join(str(c) for c in categories))
            if collection_names:
                diag_filters.append(
                    "collections=" + ",".join(
                        str(c) for c in collection_names))
            raise C.PreflightFailed(
                "empty_playable_plan:"
                + _empty_plan_diagnostics(
                    reports=reports, sel_report=sel_report,
                    topics=topics, count=int(count),
                    filters=diag_filters))
        config = {
            "engine": "quiz_time_v2",
            "question_seconds": int(duration),
            "pause_seconds": cfg.pause_seconds,
            "max_score": cfg.max_score,
            "min_score": cfg.min_score,
            "announcement_seconds": cfg.announcement_seconds,
            "reminder_seconds": cfg.reminder_seconds,
            "leaderboard_every": cfg.leaderboard_every,
            "prize_shares": [0.5, 0.3, 0.2],
            "revision_pins": {str(k): v for k, v in pins.items()},
        }
        sel_runtime = None
        sel_pending = ((sel_ctx or {}).get("out", {})
                       .get("pending_reserve"))
        if sel_pending is not None:
            # P0: session row + frozen reservations commit in ONE
            # transaction — a failed reserve rolls back the session
            # and vice versa; no orphan reservations, no session
            # without its plan.
            from storage.db import get_pool
            from storage.quiz_time_v2_selection_store import SelectionReservationError
            sel_store_tx = sel_pending["store"]
            pool = await get_pool()
            try:
                async with pool.acquire() as conn, conn.transaction():
                    await store.create_session_tx(
                        conn, session_id=session_id, guild_id=guild_id,
                        channel_id=channel_id, owner_id=owner_id,
                        config=config, pack_ids=pack_ids,
                        topic_filter=topics,
                        question_count=len(usable),
                        prize_pool=max(0, prize))
                    receipt = await sel_store_tx.reserve_plan_tx(
                        conn, guild_id=int(sel_ctx["guild_id"]),
                        session_id=sel_ctx["session_id"],
                        plan_id=sel_pending["plan_id"],
                        items=sel_pending["items"],
                        lease_owner=sel_pending["lease_owner"],
                        lease_ttl_seconds=
                        sel_pending["lease_ttl_seconds"],
                        history_days=sel_pending["history_days"],
                        allow_history_override=
                        sel_pending["allow_history_override"])
            except SelectionReservationError as e:
                # Concurrent start lost the pool race — tx rolled
                # back atomically (no session row, no reservations).
                # Surface as the standard preflight failure so the
                # caller gets the normal "cannot start" path.
                raise C.PreflightFailed(
                    f"selection_pool_blocked:{e}") from e
            sel_runtime = _SF.SelectionRuntime(
                session_id=str(sel_ctx["session_id"]),
                guild_id=int(sel_ctx["guild_id"]),
                plan_id=sel_pending["plan_id"],
                fencing_token=int(receipt.fencing_token),
                receipt=receipt,
                items_by_seq={int(i.seq): i
                              for i in sel_pending["items"]},
                store=sel_store_tx,
                history_days=sel_pending["history_days"],
                allow_history_override=
                sel_pending["allow_history_override"])
            sel_ctx["out"]["selection"] = sel_runtime
        else:
            await store.create_session(
                session_id=session_id, guild_id=guild_id,
                channel_id=channel_id, owner_id=owner_id,
                config=config, pack_ids=pack_ids,
                topic_filter=topics,
                question_count=len(usable),
                prize_pool=max(0, prize))

        # Media: AssetResolver по stored entries (native attachments;
        # MP4-композиции — best-effort, если PreparedPackage доступен).
        asset_store = A.AssetStore(self._asset_root())
        # Durable compositions из asset_manifest ревизии (persisted
        # prepare-time; policy-versioned — чужая версия игнорируется).
        comp_groups, comps = A.compositions_from_entries(
            asset_store, assets_map.values())
        asset_resolver = A.AssetResolver(
            asset_store, assets_map.values(),
            compositions=comps, composition_groups=comp_groups)
        media = _PlanMediaResolver(
            asset_resolver, comp_groups, comps)

        renderer_inner = R.QuizTimeRenderer()
        engine_box: dict[str, Any] = {}

        def _engine() -> Any:
            return engine_box.get("engine")

        phase_renderer = DiscordPhaseRenderer(
            renderer=renderer_inner, engine_getter=_engine,
            media_resolver=media,
            resolve_channel=self._resolve_channel)

        gate = G.DiscordAnswerGate(
            resolve_channel=self._resolve_channel, store=store)
        channel_control = _res.QuizChannelControl(
            session_id=session_id,
            resolve_channel=self._resolve_channel, store=store)
        channel_control.bind(guild_id, channel_id)

        first_pin = next(iter(pins.values()), None)
        first_pack = next(iter(pins.keys()), None)
        engine = S.V2SessionEngine(
            session_id=session_id, guild_id=guild_id,
            channel_id=channel_id, owner_id=owner_id,
            plan=plan, config=cfg,
            revision_id=first_pin, pack_id=first_pack,
            revision_pins=pins,
            renderer=phase_renderer, gate=gate,
            channel_control=channel_control,
            store=store, v2store=self._v2store_(),
            selection=sel_runtime)
        engine_box["engine"] = engine

        rt = V2Runtime(
            session_id=session_id, guild_id=guild_id,
            channel_id=channel_id, owner_id=owner_id,
            engine=engine, renderer=phase_renderer,
            pack_ids=list(pack_ids), revision_pins=dict(pins))
        rt.selection = sel_runtime
        rt.started_monotonic = time.monotonic()
        rt.task = asyncio.create_task(engine.run())
        self.runtimes[session_id] = rt
        # Stale runtime removal: после завершения engine задача
        # уходит из реестра — иначе остановленные V2Runtime'ы
        # копились бы бесконечно (liveness-проверки V1-контурa
        # опираются на stopped-флаг, память — нет).
        rt.task.add_done_callback(
            lambda _t, sid=session_id: self.runtimes.pop(sid, None))
        report = {
            "session_id": session_id,
            "questions": len(usable),
            "skipped": sum(1 for q in plan.questions if not q.usable),
            "revision_pins": {str(k): v for k, v in pins.items()},
            "packs": reports,
        }
        if sel_report:
            report["selection"] = sel_report
        return rt, report

    # ------------------------------------------------- vote start (V3)

    async def start_vote(
        self, *, guild_id: int, channel_id: int, owner_id: int,
        pack_ids: list[int], count: int = 30,
        duration: int = 30, pause: int = 10, prize: int = 0,
        revision_ids: dict[int, int] | None = None,
        announcement_seconds: int = 60,
        vote_block_size: int = 5,
        vote_seconds: int = 15,
        vote_max_options: int = 5,
    ) -> tuple[V2Runtime, dict[str, Any]]:
        """Community Vote Mode: announcement → [vote → block]* →
        results. Блоки выбираются инкрементально через
        ``VoteBlockSource``; selection/reservations — durable
        per-block (``qt2sel-{session}-b{n}``).

        organizer-фильтры (categories/collections/topics) не
        применяются — решает топики; packs scope сохраняется.
        """
        from services.quiz_time.v2 import assets as A
        from services.quiz_time.v2 import gate as G
        from services.quiz_time.v2 import render as R
        from services.quiz_time.v2 import restrictions as _res
        from services.quiz_time.v2 import session as S
        from services.quiz_time.v2 import vote as V
        from services.quiz_time.v2 import selection_flow as _SF
        from storage.quiz_time_v2_vote_store import (
            QuizTimeV2VoteStore)

        store = self._store_()
        cfg = S.V2SessionConfig(
            question_ms=int(duration) * 1000,
            pause_seconds=max(S.PAUSE_MIN_S,
                              min(S.PAUSE_MAX_S, int(pause))),
            announcement_seconds=int(announcement_seconds))
        session_id = str(uuid.uuid4())
        # Vote mode ВСЕГДА использует durable selection pipeline
        # (reservations/history/fencing) — независимо от
        # QT2_SELECTION_MODE env: block-level selection требует
        # её по определению.
        sel_cfg = _SF.SelectionConfig(
            mode="random", history_days=V.DEFAULT_HISTORY_DAYS)
        sel_store = _SF.QuizTimeV2SelectionStore()
        vote_store = QuizTimeV2VoteStore()
        await vote_store.ensure_schema()

        pool = await self.load_vote_pool(
            pack_ids=pack_ids, revision_ids=revision_ids, config=cfg)
        pins = dict(pool.revision_pins)
        # Минимальная проверка: есть ли вообще playable пул.
        playable_entries = [e for e in pool.entries if e.playable]
        if not playable_entries:
            raise C.PreflightFailed(
                "empty_playable_plan:vote_pool_empty "
                + ";".join(
                    f"p{r.get('pack_id')}:{r.get('error') or r.get('playable', 0)}"
                    for r in pool.pack_reports[:8]))
        # SessionPlan пуст — блоки подгружаются VoteBlockSource.
        plan = S.build_session_plan([], config=cfg, assets=pool.assets)

        config = {
            "engine": "quiz_time_v2",
            "mode": "vote",
            "question_seconds": int(duration),
            "pause_seconds": cfg.pause_seconds,
            "max_score": cfg.max_score,
            "min_score": cfg.min_score,
            "announcement_seconds": cfg.announcement_seconds,
            "reminder_seconds": cfg.reminder_seconds,
            "leaderboard_every": cfg.leaderboard_every,
            "prize_shares": [0.5, 0.3, 0.2],
            "revision_pins": {str(k): v for k, v in pins.items()},
            "vote": {
                "block_size": int(vote_block_size),
                "vote_seconds": int(vote_seconds),
                "max_options": int(vote_max_options),
                "target_count": int(count),
            },
        }
        await store.create_session(
            session_id=session_id, guild_id=guild_id,
            channel_id=channel_id, owner_id=owner_id,
            config=config, pack_ids=pack_ids, topic_filter=[],
            question_count=int(count), prize_pool=max(0, prize))

        # Media/renderer/gate — те же компоненты, что в start().
        asset_store = A.AssetStore(self._asset_root())
        comp_groups, comps = A.compositions_from_entries(
            asset_store, pool.assets.values())
        asset_resolver = A.AssetResolver(
            asset_store, pool.assets.values(),
            compositions=comps, composition_groups=comp_groups)
        media = _PlanMediaResolver(
            asset_resolver, comp_groups, comps)
        renderer_inner = R.QuizTimeRenderer()
        engine_box: dict[str, Any] = {}

        def _engine() -> Any:
            return engine_box.get("engine")

        phase_renderer = DiscordPhaseRenderer(
            renderer=renderer_inner, engine_getter=_engine,
            media_resolver=media,
            resolve_channel=self._resolve_channel)
        gate = G.DiscordAnswerGate(
            resolve_channel=self._resolve_channel, store=store)
        channel_control = _res.QuizChannelControl(
            session_id=session_id,
            resolve_channel=self._resolve_channel, store=store)
        channel_control.bind(guild_id, channel_id)

        sel_runtime = V.VoteSelectionRuntime(
            session_id=session_id, guild_id=guild_id, store=sel_store,
            history_days=int(sel_cfg.history_days))
        # block_source создаётся после engine (нужен engine ref).
        engine = S.V2SessionEngine(
            session_id=session_id, guild_id=guild_id,
            channel_id=channel_id, owner_id=owner_id,
            plan=plan, config=cfg,
            revision_pins=pins,
            renderer=phase_renderer, gate=gate,
            channel_control=channel_control,
            store=store, v2store=self._v2store_(),
            selection=sel_runtime)
        engine.question_total = int(count)
        block_source = V.VoteBlockSource(
            engine=engine, pool=pool, selection=sel_runtime,
            session_id=session_id, guild_id=guild_id,
            channel_id=channel_id, owner_id=owner_id, config=cfg,
            resolve_channel=self._resolve_channel,
            vote_store=vote_store, sel_store=sel_store,
            block_size=int(vote_block_size),
            vote_seconds=int(vote_seconds),
            max_options=int(vote_max_options),
            history_days=int(sel_cfg.history_days),
            send_notice=self._vote_notice_sender(guild_id, channel_id))
        # on_confirmed: published fingerprint → used set (session
        # anti-repeat до подтверждения history row).
        sel_runtime._on_confirmed = block_source.mark_used
        engine.block_source = block_source
        engine_box["engine"] = engine

        rt = V2Runtime(
            session_id=session_id, guild_id=guild_id,
            channel_id=channel_id, owner_id=owner_id,
            engine=engine, renderer=phase_renderer,
            pack_ids=list(pack_ids), revision_pins=dict(pins))
        rt.selection = sel_runtime
        rt.block_source = block_source
        rt.vote_store = vote_store
        rt.started_monotonic = time.monotonic()
        rt.task = asyncio.create_task(engine.run())
        self.runtimes[session_id] = rt
        rt.task.add_done_callback(
            lambda _t, sid=session_id: self.runtimes.pop(sid, None))
        report = {
            "session_id": session_id,
            "mode": "vote",
            "target_questions": int(count),
            "pool_entries": len(pool.entries),
            "pool_playable": len(playable_entries),
            "vote_topics": len({
                t for e in playable_entries for t in e.topics}),
            "revision_pins": {str(k): v for k, v in pins.items()},
            "packs": pool.pack_reports,
        }
        return rt, report

    def _vote_notice_sender(self, guild_id: int, channel_id: int
                            ) -> Callable[[str], Any]:
        """Служебные уведомления vote-режима (pool exhausted и т.п.)
        — через обычный channel send, без отдельного бота."""
        async def _send(text: str) -> None:
            channel = await self._resolve_channel(guild_id, channel_id)
            if channel is not None:
                await channel.send(
                    f"r!z3 ・ Quiz Time\n\n{text}")
        return _send

    async def handle_vote_interaction(self, interaction: Any) -> bool:
        """Discord ``qt3vote:{poll}:{choice}`` component → активная
        vote-сессия guild'а. True — событие обработано."""
        from services.quiz_time.v2 import vote as V
        custom_id = str(getattr(
            getattr(interaction, "data", None), "get", lambda *_: ""
        )("custom_id", "") or "")
        if not custom_id.startswith(V.VOTE_PREFIX):
            return False
        guild_id = int(getattr(interaction, "guild_id", 0) or 0)
        rt = self.runtime_for_guild(guild_id)
        src = getattr(rt, "block_source", None) if rt else None
        if src is None:
            return True  # swallow — сессия уже завершена
        try:
            _, poll_id, idx_s = custom_id.split(":", 2)
            idx = int(idx_s.split(":", 1)[0])
        except Exception:
            return True
        try:
            await src.handle_vote(
                interaction, poll_id=poll_id, choice_index=idx)
        except Exception:
            logger.exception("qt3 handle_vote failed")
        return True

    async def sweep_stale_votes(self) -> int:
        """Startup sweep для polls БЕЗ живого runtime (мёртвая
        сессия — engine in-memory, continuation не поддерживается):

        - ``open`` любого deadline → cancelled + терминальный UI
          (unexpired orphan buttons не должны принимать голоса);
        - ``closed``/``cancelled`` с ``result_posted=false`` →
          публикуем финальный UI (crash между commit и edit).

        Committed winner (closed) никогда не перерисовывается —
        sweep только доставляет уже записанный результат."""
        from storage.db import get_pool
        from services.quiz_time.v2.vote import (
            QuizTimeV2VoteStore, disabled_poll_view,
            render_poll_result, topic_label)
        vs = QuizTimeV2VoteStore()
        try:
            pool = await get_pool()
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT * FROM quiz_v2_polls
                    WHERE state='open' OR result_posted=FALSE
                    """)
        except Exception:
            logger.exception("qt3 stale vote sweep failed")
            return 0
        live_sids = {rt.session_id for rt in self.runtimes.values()}
        handled = 0
        for r in rows:
            sid = str(r["session_id"])
            if sid in live_sids:
                continue  # живой engine сам доводит poll до конца
            pid = str(r["id"])
            state = str(r["state"])
            try:
                options = r["options"]
                if isinstance(options, str):
                    import json as _json
                    options = _json.loads(options)
                options = list(options or [])
                channel_id = int(r["channel_id"] or 0)
                msg_id = r["message_id"]
                channel = None
                if channel_id and msg_id:
                    try:
                        channel = await self._resolve_channel(
                            int(r["guild_id"]), channel_id)
                    except Exception:
                        channel = None
                msg = None
                if channel is not None and msg_id:
                    try:
                        msg = await channel.fetch_message(
                            int(msg_id))
                    except Exception:
                        msg = None
                if state == "open":
                    await vs.cancel_poll(pid)
                    state = "cancelled"
                if msg is not None:
                    if state == "closed":
                        tally = r["tally"]
                        if isinstance(tally, str):
                            import json as _json
                            tally = _json.loads(tally)
                        text = render_poll_result(
                            str(r["winner_label"] or "")
                            or topic_label(str(r["winner_topic"])),
                            votes=int(r["vote_count"] or 0),
                            tally={int(k): int(v) for k, v in
                                   (tally or {}).items()},
                            offered=options)
                    else:
                        text = ("r!z3 ・ Quiz Time\n\nГолосование "
                                "отменено — сессия завершена.")
                    try:
                        await msg.edit(
                            content=text,
                            view=disabled_poll_view(pid, options))
                    except Exception:
                        logger.exception(
                            "qt3 sweep poll edit failed %s", pid)
                # UI доставлен или доставлять нечего — помечаем,
                # чтобы sweep не повторял попытки каждый boot.
                await vs.mark_result_posted(pid)
                handled += 1
            except Exception:
                logger.exception("qt3 sweep poll failed %s", pid)
        return handled

    # --------------------------------------------------------- control

    def _engine_of(self, guild_id: int) -> tuple[V2Runtime, Any] | None:
        rt = self.runtime_for_guild(guild_id)
        if rt is None or rt.engine is None:
            return None
        return rt, rt.engine

    async def handle_automod_action(self, action: Any) -> bool:
        """``on_automod_action`` -> gate + engine. True — событие
        относится к активной V2-сессии (swallowed), False — чужое
        (caller может отдать событие V1-контуре).

        Block-event ОБЯЗАН быть зарегистрирован в gate
        (``record_automod_action``) ДО ``submit_answer``: engine
        ``_settle_answer`` для source="automod" fail-closed требует
        фактический ``BlockedEvent`` через ``confirm_blocked``.
        Без этого шага каждый player-ответ молча отбрасывается
        (P0 live E2E: nn's правильные ответы не дали очков)."""
        guild_id = int(getattr(action, "guild_id", 0) or 0)
        rt = self.runtime_for_guild(guild_id)
        if rt is None or rt.engine is None:
            return False
        if int(getattr(action, "channel_id", 0) or 0) != int(rt.channel_id):
            return False
        act_type = getattr(getattr(action, "action", None), "type", None)
        if act_type != discord.AutoModRuleActionType.block_message:
            return True
        gate = getattr(rt.engine, "gate", None)
        if gate is not None:
            try:
                await gate.record_automod_action(action)
            except Exception:
                logger.exception("qt2 record_automod_action failed")
        self.submit_answer(
            guild_id, int(getattr(action, "user_id", 0) or 0),
            getattr(action, "content", "") or "",
            source="automod",
            received_wall=time.time(),
            received_mono=time.monotonic())
        return True

    def shadow_check_answer(self, guild_id: int, user_id: int,
                            message: Any) -> None:
        """Diagnostic shadow matcher: on_message доставляет только
        НЕзаблокированные AutoMod сообщения. Если engine считает
        контент верным ответом в открытом окне — логируем
        ``automod_coverage_miss``. Не скорит, не меняет политику."""
        found = self._engine_of(guild_id)
        if found is None:
            return
        _, engine = found
        try:
            created = getattr(message, "created_at", None)
            rw = (created.timestamp() if created is not None
                  else time.time())
            engine.diagnose_unblocked_answer(
                int(user_id), getattr(message, "content", "") or "",
                message_id=int(getattr(message, "id", 0) or 0),
                received_wall=rw)
        except Exception:
            logger.exception("qt2 shadow check failed")

    def submit_answer(self, guild_id: int, user_id: int, content: str,
                      *, source: str = "message",
                      received_wall: float | None = None,
                      received_mono: float | None = None) -> bool:
        """Discord listener -> engine.submit_answer. True — сессия
        приняла буфер (окно/ решает engine)."""
        found = self._engine_of(guild_id)
        if found is None:
            return False
        _, engine = found
        try:
            engine.submit_answer(
                int(user_id), content or "", source=source,
                received_wall=received_wall,
                received_mono=received_mono)
            return True
        except Exception:
            logger.exception("qt2 v2 submit_answer failed")
            return False

    def request_pause(self, guild_id: int) -> bool:
        found = self._engine_of(guild_id)
        if found is None:
            return False
        found[1].request_pause()
        return True

    def request_resume(self, guild_id: int) -> bool:
        found = self._engine_of(guild_id)
        if found is None:
            return False
        found[1].request_resume()
        return True

    def request_skip(self, guild_id: int) -> bool:
        found = self._engine_of(guild_id)
        if found is None:
            return False
        found[1].request_skip()
        return True

    def request_stop(self, guild_id: int, reason: str = "owner_finish"
                     ) -> bool:
        found = self._engine_of(guild_id)
        if found is None:
            return False
        rt, engine = found
        rt.stopped = True
        engine.request_stop(reason)
        return True

    def request_cancel(self, guild_id: int) -> bool:
        found = self._engine_of(guild_id)
        if found is None:
            return False
        rt, engine = found
        rt.stopped = True
        engine.request_cancel()
        return True

    def state_for_guild(self, guild_id: int) -> str | None:
        found = self._engine_of(guild_id)
        if found is None:
            return None
        return str(getattr(found[1], "state", "") or "")

    async def exempt_surface(self, guild_id: int, channel: Any) -> str:
        """Новый messaging-канал/thread во время активного V2-вопроса:
        добавить в exempt всех активных AutoMod-правил раунда.

        Зеркалит V1 ``_exempt_new_surface``: "limit"/"error" —
        fail closed (сессия останавливается), "covered"/"missing" —
        безопасные исходы. Возвращает худший результат по правилам.
        """
        found = self._engine_of(guild_id)
        if found is None:
            return "no_session"
        _, engine = found
        gate = getattr(engine, "gate", None)
        if gate is None or not hasattr(gate, "refresh_isolation"):
            return "unsupported"
        channel_id = int(getattr(engine, "channel_id", 0) or 0)
        if not channel_id:
            return "no_guild"
        failed = False
        try:
            stats = await gate.refresh_isolation(
                guild_id=int(guild_id), channel_id=channel_id)
        except Exception:
            logger.exception("qt2 v2 refresh_isolation failed")
            stats = {"errors": 1}
            failed = True
        if stats.get("errors") or failed:
            # Изоляция не подтверждена — fail closed: safety abort,
            # как требует контракт refresh_isolation.
            try:
                engine.request_cancel("surface_isolation_failed")
            except Exception:
                logger.exception("qt2 v2 cancel after refresh failure")
            return "error"
        if stats.get("missing"):
            return "missing"
        if stats.get("updated"):
            return "exempted"
        return "covered"
