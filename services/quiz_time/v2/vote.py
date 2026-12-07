"""Quiz Time V3 — Community Vote Mode.

Block-level selection над V2-движком: вместо замороженного плана
вся сессия разбита на блоки (default 5 вопросов). Перед каждым
блоком community голосует за один из ≤5 тематических топиков
(``services.quiz_taxonomy.Taxonomy``), победивший топик выбирает
блок через тот же ``selection.core.select`` + durable reservations,
что и frozen-plan режим — только инкрементально.

Компоненты:

- ``VotePoolEntry``/``VotePool`` — кандидаты (QuestionIR +
  SC.Candidate fingerprint + taxonomy topics + playable verdict).
- ``VoteSelectionRuntime`` — facade над per-block
  ``SelectionRuntime``: engine видит единый seq->reservation
  интерфейс, каждый блок хранит собственный fencing token и
  plan_id ``qt2sel-{session}-b{n}``.
- ``VoteBlockSource`` — ``next_groups()`` для engine run-loop:
  eligibility → poll (Discord message + buttons) → atomic
  finalize → block select+reserve. История/резервации никогда не
  потребляются для проигравших опций — ``core.select`` вызывается
  только для победившего топика.
- ``render_poll_text``/``poll_view`` — компактный r!z3 UI.

Инварианты:

- Winner committed ровно один раз (``finalize_poll`` CAS в store);
  restart после finalize никогда не перерисовывает победителя.
- Открытый poll при crash остаётся 'open' до deadline — повторный
  ``next_groups`` после restart НЕ пересоздаёт poll для того же
  block_seq (``open_poll`` идемпотентен по (session,block_seq)),
  а дожидается/финализирует существующий.
- «Reserved, но не опубликованные» вопросы блока освобождаются
  ``SelectionRuntime.finalize`` при конце сессии; «publishing/
  uncertain» разрешаются только evidence-based reconcile —
  как в frozen-plan режиме.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Callable

from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.selection import core as SC
from services.quiz_time.v2.selection import fingerprint as FP
from services.quiz_time.v2.selection_flow import SelectionRuntime
from services.quiz_taxonomy import TOPICS, topic_label
from storage.quiz_time_v2_selection_store import (
    QuizTimeV2SelectionStore,
    ReservationItem,
    fp_key,
)
from storage.quiz_time_v2_vote_store import QuizTimeV2VoteStore

logger = logging.getLogger(__name__)

VOTE_PREFIX = "qt3vote:"

DEFAULT_BLOCK_SIZE = 5
DEFAULT_VOTE_SECONDS = 15
DEFAULT_MAX_OPTIONS = 5
DEFAULT_HISTORY_DAYS = SC.DEFAULT_HISTORY_DAYS
# Сколько прошлых побед исключаем из предложения (anti-repeat).
RECENT_WINNER_EXCLUSION = 2
# Минимальный score taxonomy-топика для vote-eligibility.
VOTE_TOPIC_MIN_SCORE = 4


# ------------------------------------------------------------------ pool

@dataclass
class VotePoolEntry:
    """Один playable кандидат пула: IR + fingerprint + топики."""

    question: C.QuestionIR
    pack_id: int
    revision_id: int
    candidate: SC.Candidate
    fp_key: str
    topics: tuple[str, ...] = ()
    playable: bool = True
    # quiz_categories slugs (anime/memes/games/mobile/music/kz/kpop/
    # doramas/movies) — та же question-level классификация, что у
    # custom-режима /quiz start categories=..., чтобы /quiztest
    # category-фильтр видел ровно тот же набор вопросов.
    cats: tuple[str, ...] = ()


@dataclass
class VotePool:
    entries: list[VotePoolEntry] = field(default_factory=list)
    assets: dict[str, C.AssetManifestEntry] = field(default_factory=dict)
    question_pins: dict[str, tuple[int, int]] = field(default_factory=dict)
    revision_pins: dict[int, int] = field(default_factory=dict)
    pack_reports: list[dict[str, Any]] = field(default_factory=list)

    def by_key(self, pack_id: int, revision_id: int,
               question_key: str) -> VotePoolEntry | None:
        for e in self.entries:
            if (e.pack_id == int(pack_id)
                    and e.revision_id == int(revision_id)
                    and e.question.question_key == question_key):
                return e
        return None


# ------------------------------------------------------- selection facade

class VoteSelectionRuntime:
    """Facade над per-block ``SelectionRuntime`` для engine.

    Engine взаимодействует только через seq (глобальный, сквозной
    по блокам): ``reservation_for_seq``/``intent_tx``/``confirm_tx``/
    ``uncertain_tx``/``intent``/``confirm``/``mark_uncertain``
    делегируются runtime'у блока-владельца seq. ``finalize``/
    ``recover`` проходят по всем блокам. ``store`` — общий
    ``QuizTimeV2SelectionStore`` (reservation_for_update_check
    работает по (session_id, seq) — seq глобально уникален).
    """

    def __init__(self, *, session_id: str, guild_id: int,
                 store: QuizTimeV2SelectionStore | None = None,
                 history_days: int = DEFAULT_HISTORY_DAYS,
                 allow_history_override: bool = False,
                 on_confirmed: Callable[[ReservationItem], Any]
                 | None = None) -> None:
        self.session_id = str(session_id)
        self.guild_id = int(guild_id)
        self.store = store or QuizTimeV2SelectionStore()
        self.history_days = int(history_days)
        self.allow_history_override = bool(allow_history_override)
        self._on_confirmed = on_confirmed
        self._blocks: dict[int, SelectionRuntime] = {}
        self.items_by_seq: dict[int, ReservationItem] = {}
        self._seq_owner: dict[int, SelectionRuntime] = {}

    # ----------------------------------------------------- registration

    def register_block(self, *, block_seq: int,
                       runtime: SelectionRuntime) -> None:
        self._blocks[int(block_seq)] = runtime
        for seq, item in runtime.items_by_seq.items():
            self.items_by_seq[int(seq)] = item
            self._seq_owner[int(seq)] = runtime

    def _runtime_for(self, item: ReservationItem) -> SelectionRuntime:
        rt = self._seq_owner.get(int(item.seq))
        if rt is None:
            raise C.V2Error(
                f"selection_block_missing:seq={item.seq}")
        return rt

    # ------------------------------------------------ engine interface

    def reservation_for_seq(self, seq: int) -> ReservationItem | None:
        return self.items_by_seq.get(int(seq))

    async def intent(self, item: ReservationItem, *,
                     publish_ref: str) -> None:
        await self._runtime_for(item).intent(
            item, publish_ref=publish_ref)

    async def confirm(self, item: ReservationItem, *,
                      publish_ref: str,
                      publication_seq: int = 0) -> None:
        await self._runtime_for(item).confirm(
            item, publish_ref=publish_ref,
            publication_seq=publication_seq)
        if self._on_confirmed is not None:
            try:
                res = self._on_confirmed(item)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                logger.exception("qt3 vote on_confirmed failed")

    async def mark_uncertain(self, item: ReservationItem, *,
                             reason: str) -> None:
        await self._runtime_for(item).mark_uncertain(
            item, reason=reason)

    async def intent_tx(self, conn: Any, item: ReservationItem, *,
                        publish_ref: str) -> None:
        await self._runtime_for(item).intent_tx(
            conn, item, publish_ref=publish_ref)

    async def confirm_tx(self, conn: Any, item: ReservationItem, *,
                         publish_ref: str,
                         publication_seq: int = 0) -> None:
        await self._runtime_for(item).confirm_tx(
            conn, item, publish_ref=publish_ref,
            publication_seq=publication_seq)
        if self._on_confirmed is not None:
            try:
                res = self._on_confirmed(item)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                logger.exception("qt3 vote on_confirmed(tx) failed")

    async def uncertain_tx(self, conn: Any, item: ReservationItem, *,
                           reason: str) -> None:
        await self._runtime_for(item).uncertain_tx(
            conn, item, reason=reason)

    # ------------------------------------------------ session lifecycle

    async def recover(self) -> dict[str, int]:
        out = {"published": 0, "released": 0, "skipped": 0,
               "errors": 0}
        for rt in self._blocks.values():
            try:
                r = await rt.recover()
                for k in out:
                    out[k] += int((r or {}).get(k) or 0)
            except Exception:
                out["errors"] += 1
                logger.exception("qt3 vote block recover failed")
        return out

    async def finalize(self, *, reason: str = "session_end"
                       ) -> dict[str, Any]:
        out: dict[str, Any] = {"blocks": {}}
        for bseq, rt in sorted(self._blocks.items()):
            try:
                out["blocks"][str(bseq)] = await rt.finalize(
                    reason=reason)
            except Exception:
                logger.exception(
                    "qt3 vote block finalize failed block=%s", bseq)
                out["blocks"][str(bseq)] = {"error": True}
        return out


# ------------------------------------------------------------- block src

class VoteBlockSource:
    """Incremental block selection для ``V2SessionEngine``.

    ``engine`` — живой движок (pause/stop events, rounds_done,
    question_total = target). ``resolve_channel`` —
    ``host._resolve_channel``. ``send_notice`` — опциональный
    callback для служебных сообщений (pool exhausted и т.п.).
    """

    def __init__(
        self, *,
        engine: Any,
        pool: VotePool,
        selection: VoteSelectionRuntime,
        session_id: str,
        guild_id: int,
        channel_id: int,
        owner_id: int,
        config: Any,
        resolve_channel: Callable[[int, int], Any],
        vote_store: QuizTimeV2VoteStore | None = None,
        sel_store: QuizTimeV2SelectionStore | None = None,
        block_size: int = DEFAULT_BLOCK_SIZE,
        vote_seconds: int = DEFAULT_VOTE_SECONDS,
        max_options: int = DEFAULT_MAX_OPTIONS,
        history_days: int = DEFAULT_HISTORY_DAYS,
        allow_history_override: bool = False,
        rng: random.Random | None = None,
        send_notice: Callable[[str], Any] | None = None,
    ) -> None:
        self.engine = engine
        self.pool = pool
        self.selection = selection
        self.session_id = str(session_id)
        self.guild_id = int(guild_id)
        self.channel_id = int(channel_id)
        self.owner_id = int(owner_id)
        self.config = config
        self._resolve_channel = resolve_channel
        self.vote_store = vote_store or QuizTimeV2VoteStore()
        self.sel_store = sel_store or QuizTimeV2SelectionStore()
        self.block_size = max(1, int(block_size))
        self.vote_seconds = max(3, int(vote_seconds))
        self.max_options = max(1, int(max_options))
        self.history_days = int(history_days)
        self.allow_history_override = bool(allow_history_override)
        self._rng = rng or random.Random()
        self._send_notice = send_notice
        self._block_seq = 0
        self._next_seq = 1
        self._used_fp: set[str] = set()
        self._active_poll: dict[str, Any] | None = None
        self._ended = False

    # ------------------------------------------------------- eligibility

    def _entry_fp_keys(self) -> list[str]:
        return [e.fp_key for e in self.pool.entries]

    async def _eligibility_snapshot(self) -> tuple[dict[str, Any],
                                                  set[str]]:
        """(history_status, active_reservation_keys) по всему пулу."""
        keys = self._entry_fp_keys()
        hist_rows = await self.sel_store.history_status(
            guild_id=self.guild_id, fingerprint_keys=keys,
            history_days=self.history_days)
        reservations = await self.sel_store.active_reservation_keys(
            guild_id=self.guild_id)
        return hist_rows or {}, reservations or set()

    @staticmethod
    def _is_eligible(entry: VotePoolEntry, *,
                     history: dict[str, Any],
                     reservations: set[str],
                     used: set[str]) -> bool:
        if not entry.playable or not entry.topics:
            return False
        k = entry.fp_key
        if k in used or k in reservations:
            return False
        hit = (history or {}).get(k)
        if hit:
            # HistoryHit может быть dict или объектом — status по
            # last_published_at/publish_count.
            if isinstance(hit, dict):
                if hit.get("last_published_at") or \
                        int(hit.get("publish_count") or 0) > 0:
                    return False
            elif getattr(hit, "last_published_at", None) or \
                    int(getattr(hit, "publish_count", 0) or 0) > 0:
                return False
        return True

    async def eligible_entries(self) -> list[VotePoolEntry]:
        hist, res = await self._eligibility_snapshot()
        return [e for e in self.pool.entries
                if self._is_eligible(e, history=hist,
                                     reservations=res,
                                     used=self._used_fp)]

    async def _topic_counts(self,
                            entries: list[VotePoolEntry]
                            ) -> dict[str, int]:
        counts: dict[str, int] = {}
        for e in entries:
            for t in e.topics:
                if t in TOPICS:
                    counts[t] = counts.get(t, 0) + 1
        return counts

    async def _eligible_options(self, block: int
                                ) -> list[dict[str, Any]]:
        """Eligible топики для голосования: >=block unpublished/
        unreserved вопросов, anti-repeat последних побед, ≤
        max_options с приоритетом разных primary-категорий."""
        entries = await self.eligible_entries()
        counts = await self._topic_counts(entries)
        eligible = {t: n for t, n in counts.items() if n >= block}
        if not eligible:
            return []
        # Anti-repeat: исключаем primary-категории RECENT_WINNER_
        # EXCLUSION последних побед, если остаётся достаточно
        # альтернатив для полного списка опций.
        try:
            recent = await self.vote_store.recent_winners(
                self.session_id, limit=RECENT_WINNER_EXCLUSION)
        except Exception:
            recent = []
        excl_cats = {TOPICS[t]["category"] for t in recent
                     if t in TOPICS}
        if excl_cats:
            alts = {t: n for t, n in eligible.items()
                    if TOPICS[t]["category"] not in excl_cats}
            if len(alts) >= self.max_options:
                eligible = alts
        # Предпочитаем разные primary-категории: shuffle + greedy.
        topics = list(eligible.keys())
        self._rng.shuffle(topics)
        topics.sort(key=lambda t: (-eligible[t], t))
        picked: list[str] = []
        used_cats: set[str] = set()
        rest: list[str] = []
        for t in topics:
            cat = TOPICS[t]["category"]
            if cat not in used_cats and len(picked) < self.max_options:
                picked.append(t)
                used_cats.add(cat)
            else:
                rest.append(t)
        # Если distinct-category не добрал max_options — добираем.
        for t in rest:
            if len(picked) >= self.max_options:
                break
            if t not in picked:
                picked.append(t)
        return [{"topic": t, "label": topic_label(t),
                 "category": TOPICS[t]["category"],
                 "eligible": eligible[t], "index": i}
                for i, t in enumerate(picked)]

    # ------------------------------------------------------------- vote

    async def _run_poll(self, options: list[dict[str, Any]],
                        block: int) -> dict[str, Any] | None:
        """Открыть poll (идемпотентно по block_seq), опубликовать
        сообщение, ждать deadline (pause-aware). Возвращает open
        poll dict — финализация отдельно через ``_commit_block``
        (atomic finalize+reserve). None при stop."""
        block_seq = self._block_seq  # инкремент — в next_groups
        # Идемпотентность restart: если poll для этого block_seq
        # уже существует — переиспользуем (не пересоздаём окно).
        existing = await self.vote_store.poll_for_block(
            self.session_id, block_seq)
        if existing is not None and str(existing.get("state")) == "open":
            poll = existing
        else:
            deadline = datetime.now(UTC) + timedelta(
                seconds=self.vote_seconds)
            poll = await self.vote_store.open_poll(
                session_id=self.session_id, guild_id=self.guild_id,
                block_seq=block_seq, options=options,
                deadline_at=deadline, channel_id=self.channel_id)
        poll_id = str(poll["id"])
        # Публикация сообщения (если ещё не привязано).
        if not poll.get("message_id"):
            await self._publish_poll_message(poll)
            poll = await self.vote_store.get_poll(poll_id) or poll
        # Engine state «voting» — отдельная фаза, не question window.
        try:
            await self.engine._set_state("voting")
        except Exception:
            pass
        result = await self._await_poll(poll)
        if result is None:
            # stop/cancel во время ожидания — poll уже cancelled
            # в store; гасим кнопки, чтобы не осталось orphan UI.
            await self._edit_poll_failed(poll, options,
                                         reason="cancelled")
            return None
        # Финализация + резервация победившего блока — ОДНА
        # транзакция (``finalize_poll_tx`` + reserve hook): winner
        # committed только если блок зарезервирован. Публикация
        # результата — после commit, в ``next_groups``.
        return poll

    async def _publish_poll_message(self, poll: dict[str, Any]
                                    ) -> None:
        channel = await self._resolve_channel(
            self.guild_id, self.channel_id)
        if channel is None:
            return
        options = poll.get("options") or []
        if isinstance(options, str):
            import json as _json
            options = _json.loads(options)
        played = int(getattr(self.engine, "rounds_done", 0) or 0)
        target = int(getattr(self.engine, "question_total", 0) or 0)
        block = min(self.block_size,
                    max(0, target - played)) or self.block_size
        first = played + 1
        last = min(target, played + block)
        text = render_poll_text(
            options, vote_seconds=self.vote_seconds,
            question_range=(first, last), target=target)
        view = poll_view(str(poll["id"]), options) if _discord() \
            else None
        try:
            msg = await channel.send(content=text, view=view)
        except TypeError:
            # channel mock/старый discord — без view.
            msg = await channel.send(content=text)
        await self.vote_store.bind_message(
            str(poll["id"]), message_id=int(getattr(msg, "id", 0)),
            channel_id=int(getattr(channel, "id", self.channel_id)))

    async def _await_poll(self, poll: dict[str, Any]
                          ) -> dict[str, Any] | None:
        """Ждать до deadline: pause-prolonging, stop-cancelling.
        Возвращает poll (для finalize) или None при stop."""
        deadline_at = poll.get("deadline_at")
        try:
            dl = deadline_at if isinstance(deadline_at, datetime) \
                else datetime.fromisoformat(str(deadline_at))
            if dl.tzinfo is None:
                dl = dl.replace(tzinfo=UTC)
            deadline_wall = dl.timestamp()
        except Exception:
            deadline_wall = time.time() + self.vote_seconds
        start = time.monotonic()
        paused = 0.0
        pause_t0: float | None = None
        vote_seconds = self.vote_seconds
        while True:
            if self.engine.stop_event.is_set():
                try:
                    await self.vote_store.cancel_poll(str(poll["id"]))
                except Exception:
                    pass
                return None
            now = time.monotonic()
            if self.engine.pause_event.is_set():
                # Running: закрываем paused-сегмент (остаток
                # pause-интервала), дальше paused заморожен.
                if pause_t0 is not None:
                    paused += now - pause_t0
                    pause_t0 = None
            else:
                # Paused:credited непрерывно — иначе elapsed
                # продолжает расти и poll финализируется посреди
                # паузы.
                if pause_t0 is None:
                    pause_t0 = now
                else:
                    paused += now - pause_t0
                    pause_t0 = now
            elapsed = now - start - paused
            if elapsed >= vote_seconds:
                break
            # Если deadline уже в прошлом по wall-clock (долгий
            # restart) — не ждём дополнительно.
            if time.time() >= deadline_wall + paused:
                break
            await asyncio.sleep(0.2)
        return poll

    async def _edit_poll_result(self, poll: dict[str, Any],
                                offered: list[dict[str, Any]]
                                ) -> None:
        channel = await self._resolve_channel(
            self.guild_id, self.channel_id)
        msg_id = poll.get("message_id")
        if channel is None or not msg_id:
            return
        try:
            msg = await channel.fetch_message(int(msg_id))
        except Exception:
            return
        winner_topic = str(poll.get("winner_topic") or "")
        winner_label = str(poll.get("winner_label") or "")
        votes = int(poll.get("vote_count") or 0)
        tally = poll.get("tally") or {}
        text = render_poll_result(
            winner_label or topic_label(winner_topic),
            votes=votes, tally=tally, offered=offered)
        try:
            # Кнопки гасим в том же edit — committed winner виден,
            # повторное голосование невозможно визуально и в store.
            await msg.edit(
                content=text,
                view=disabled_poll_view(str(poll["id"]), offered))
            await self.vote_store.mark_result_posted(str(poll["id"]))
        except Exception:
            logger.exception("qt3 poll result edit failed")

    async def _edit_poll_failed(self, poll: dict[str, Any],
                                options: list[dict[str, Any]], *,
                                reason: str = "unavailable"
                                ) -> None:
        """Терминальный UI для неуспешного poll: cancelled /
        unavailable (pool drained) / error. Кнопки disabled,
        result_posted выставляется — startup sweep не трогает."""
        channel = await self._resolve_channel(
            self.guild_id, self.channel_id)
        msg_id = poll.get("message_id")
        if channel is None or not msg_id:
            try:
                await self.vote_store.mark_result_posted(
                    str(poll["id"]))
            except Exception:
                pass
            return
        try:
            msg = await channel.fetch_message(int(msg_id))
        except Exception:
            try:
                await self.vote_store.mark_result_posted(
                    str(poll["id"]))
            except Exception:
                pass
            return
        if reason == "cancelled":
            text = ("r!z3 ・ Quiz Time\n\nГолосование отменено — "
                    "сессия завершается.")
        elif reason == "error":
            text = ("r!z3 ・ Quiz Time\n\nГолосование не удалось "
                    "завершить — сессия завершается.")
        else:
            text = ("r!z3 ・ Quiz Time\n\nПодходящих вопросов для "
                    "выбранной темы не нашлось — сессия "
                    "завершается.")
        try:
            await msg.edit(
                content=text,
                view=disabled_poll_view(str(poll["id"]), options))
            await self.vote_store.mark_result_posted(str(poll["id"]))
        except Exception:
            logger.exception("qt3 poll failed-edit failed")

    # ------------------------------------------------------- block pick

    async def next_groups(self) -> list[Any] | None:
        """Следующий блок групп для engine run-loop.

        None/[] — сессия завершается (target достигнут, пул
        исчерпан или stop). Возвращает list[QuestionGroup] —
        каждая группа ровно один QuestionPlan (§6.11)."""
        if self._ended:
            return None
        engine = self.engine
        if engine.stop_event.is_set():
            self._ended = True
            return None
        if not await self._pause_gate():
            self._ended = True
            return None
        played = int(getattr(engine, "rounds_done", 0) or 0)
        target = int(getattr(engine, "question_total", 0) or 0)
        remaining = target - played
        if remaining <= 0:
            self._ended = True
            return None
        block = min(self.block_size, remaining)
        # Block ordinal — строго один инкремент на блок, включая
        # single-option/no-poll блоки: plan_id и poll block_seq
        # обязаны совпадать для restart-идемпотентности.
        self._block_seq += 1
        options = await self._eligible_options(block)
        if not options:
            await self._notify("Пул вопросов для голосования "
                               "исчерпан — сессия завершается.")
            self._ended = True
            return None
        if len(options) == 1:
            winner_topic = str(options[0]["topic"])
            groups = await self._select_block(winner_topic, block)
        else:
            poll = await self._run_poll(options, block)
            if poll is None:
                self._ended = True
                return None
            committed = await self._commit_block(poll, options,
                                                 int(block))
            if committed is None:
                # Poll не найден — инфраструктурный сбой.
                await self._edit_poll_failed(poll, options,
                                             reason="error")
                self._ended = True
                return None
            closed, groups, status = committed
            if status in ("unavailable", "error"):
                # Tx откачена — poll остался open: отменяем явно,
                # winner не committed, резерваций нет.
                try:
                    await self.vote_store.cancel_poll(str(poll["id"]))
                except Exception:
                    pass
                await self._edit_poll_failed(
                    poll, options,
                    reason="error" if status == "error"
                    else "unavailable")
                if status == "unavailable":
                    # Winning pool drained между offer и finalize —
                    # честный конец сессии, без silent substitute.
                    await self._notify(
                        "Выбранная тема не смогла набрать вопросы — "
                        "сессия завершается.")
                else:
                    await self._notify("Голосование не удалось "
                                       "завершить — сессия "
                                       "завершается.")
                self._ended = True
                return None
            if status == "replayed":
                # Poll уже closed раньше (duplicate finalize) —
                # committed winner не перерисовываем логикой ниже,
                # но доставляем записанный результат в UI.
                await self._edit_poll_result(closed, options)
                self._ended = True
                return None
            if status != "ok" or not groups:
                await self._edit_poll_failed(
                    poll, options,
                    reason="cancelled" if status == "cancelled"
                    else "unavailable")
                self._ended = True
                return None
            # Publish winner ТОЛЬКО после успешной резервации —
            # commit уже гарантировал winner+reservations атомарно.
            await self._edit_poll_result(closed, options)
        if not groups:
            await self._notify("Выбранная тема не смогла набрать "
                               "вопросы — сессия завершается.")
            self._ended = True
            return None
        return groups

    async def _pause_gate(self) -> bool:
        while not self.engine.pause_event.is_set():
            if self.engine.stop_event.is_set():
                return False
            await asyncio.sleep(0.1)
        return not self.engine.stop_event.is_set()

    async def _notify(self, text: str) -> None:
        if self._send_notice is None:
            return
        try:
            res = self._send_notice(text)
            if asyncio.iscoroutine(res):
                await res
        except Exception:
            logger.exception("qt3 vote notice failed")

    async def _select_items(self, topic: str, block: int
                            ) -> dict[str, Any] | None:
        """Выбрать items для winning topic БЕЗ reserve.

        Возвращает payload {ordered, res_items, base, plan_id} или
        None если eligible-вопросов не хватает. seq — глобальный
        сквозной (``self._next_seq`` на момент выбора); ``_next_seq``
        продвигается только после успешного commit
        (``_groups_from_payload``)."""
        entries = await self.eligible_entries()
        topic_entries = [e for e in entries if topic in e.topics]
        if not topic_entries:
            return None
        hist_rows, reservations = await self._eligibility_snapshot()
        history = {
            k: SC.HistoryHit(
                fingerprint_version=str(k).split(":", 1)[0],
                fingerprint=str(k).split(":", 1)[1],
                last_published_at=(v or {}).get("last_published_at"),
                publish_count=int(
                    (v or {}).get("publish_count") or 1))
            for k, v in (hist_rows or {}).items()}
        candidates = [e.candidate for e in topic_entries]
        plan_id = f"qt2sel-{self.session_id}-b{self._block_seq}"
        policy = SC.SelectionPolicy(
            mode="random", count=int(block),
            history_days=self.history_days,
            allow_history_override=self.allow_history_override)
        result = SC.select(
            candidates, policy=policy, guild_id=self.guild_id,
            plan_id=plan_id, history=history,
            reservations=reservations,
            balance_groups=False)
        if not result.plan.items:
            return None
        base = self._next_seq
        ordered: list[C.QuestionIR] = []
        res_items: list[ReservationItem] = []
        qmap = {(e.pack_id, e.revision_id,
                 e.question.question_key): e
                for e in topic_entries}
        for i, it in enumerate(result.plan.items):
            gseq = base + i
            e = qmap.get((int(it.pack_id), int(it.revision_id),
                          it.question_key))
            if e is None:
                raise C.PreflightFailed(
                    f"vote_item_unmapped:{it.question_key}")
            ordered.append(e.question)
            res_items.append(ReservationItem(
                seq=gseq, question_key=it.question_key,
                pack_id=int(it.pack_id),
                revision_id=int(it.revision_id),
                fingerprint=it.fingerprint,
                fingerprint_version=it.fingerprint_version,
                source_identity=dict(it.source_identity or {})))
        return {"ordered": ordered, "res_items": res_items,
                "base": base, "plan_id": plan_id}

    def _groups_from_payload(self, payload: dict[str, Any]
                             ) -> list[Any]:
        """Post-commit: plan build + runtime register + seq advance.
        Вызывать ТОЛЬКО после durable reserve (payload['receipt'])."""
        from services.quiz_time.v2 import session as S
        from services.quiz_time.v2 import selection_flow as SF

        ordered = payload["ordered"]
        res_items = payload["res_items"]
        base = int(payload["base"])
        plan_id = str(payload["plan_id"])
        receipt = payload["receipt"]
        pins = {it.question_key: (int(it.pack_id),
                                  int(it.revision_id))
                for it in res_items}
        sub_plan = S.build_session_plan(
            ordered, config=self.config, assets=self.pool.assets,
            question_pins=pins)
        # Remap seq → global (build_session_plan нумерует 1..N).
        for i, qp in enumerate(sub_plan.questions):
            qp.seq = base + i
        block_rt = SF.SelectionRuntime(
            session_id=self.session_id, guild_id=self.guild_id,
            plan_id=plan_id, fencing_token=int(receipt.fencing_token),
            receipt=receipt,
            items_by_seq={int(i.seq): i for i in res_items},
            store=self.sel_store,
            history_days=self.history_days,
            allow_history_override=self.allow_history_override)
        self.selection.register_block(
            block_seq=self._block_seq, runtime=block_rt)
        self._next_seq = base + len(res_items)
        return [g for g in sub_plan.groups]

    async def _select_block(self, topic: str,
                            block: int
                            ) -> list[Any]:
        """Single-option path (без poll): select+reserve в своей
        транзакции → QuestionGroups. Eligibility пересчитывается
        свежей; ``core.select`` — тот же, что и frozen-plan."""
        from storage.db import get_pool
        from storage.quiz_time_v2_selection_store import (
            SelectionReservationError)

        payload = await self._select_items(topic, block)
        if payload is None:
            return []
        pool_db = await get_pool()
        try:
            async with pool_db.acquire() as conn, conn.transaction():
                receipt = await self.sel_store.reserve_plan_tx(
                    conn, guild_id=self.guild_id,
                    session_id=self.session_id,
                    plan_id=payload["plan_id"],
                    items=payload["res_items"],
                    lease_owner=f"qt3vote:{self.session_id}",
                    lease_ttl_seconds=300,
                    history_days=self.history_days,
                    allow_history_override=self.allow_history_override,
                    multi_plan=True)
        except SelectionReservationError as exc:
            logger.warning("qt3 block reserve conflict %s: %s",
                           payload["plan_id"], exc)
            return []
        payload["receipt"] = receipt
        return self._groups_from_payload(payload)

    async def _commit_block(self, poll: dict[str, Any],
                            options: list[dict[str, Any]],
                            block: int
                            ) -> tuple[dict[str, Any] | None,
                                       list[Any], str] | None:
        """Atomic finalize + winning-block reserve.

        ``finalize_poll_tx`` держит poll row FOR UPDATE; winner
        вычисляется из persisted votes; ``_reserve`` выбирает и
        резервирует блок в ТОЙ ЖЕ транзакции через
        ``reserve_plan_tx(multi_plan=True)``. Commit ⇒ winner И
        reservations атомарны вместе. Любой сбой reserve → rollback
        → poll остаётся open, winner не committed, вопросов не
        потреблено.

        Возвращает ``(closed_poll, groups, status)``:
        ``ok`` — committed+reserved, groups готовы;
        ``cancelled`` — poll был cancelled (stop/recovery);
        ``replayed`` — poll уже closed (duplicate finalize), reserve
        не повторялся — groups пуст;
        ``unavailable`` — winning pool не смог набрать блок
        (SelectionReservationError) — poll отменён caller'ом;
        ``error`` — инфраструктурный сбой tx;
        ``None`` — poll не найден."""
        from storage.db import get_pool
        from storage.quiz_time_v2_selection_store import (
            SelectionReservationError)

        box: dict[str, Any] = {}

        async def _reserve(conn: Any, winner_topic: str,
                           winner_label: str) -> Any:
            payload = await self._select_items(winner_topic,
                                               int(block))
            if payload is None:
                raise SelectionReservationError(
                    [{"reason": "topic_pool_empty"}],
                    plan_error="topic_pool_empty")
            receipt = await self.sel_store.reserve_plan_tx(
                conn, guild_id=self.guild_id,
                session_id=self.session_id,
                plan_id=payload["plan_id"],
                items=payload["res_items"],
                lease_owner=f"qt3vote:{self.session_id}",
                lease_ttl_seconds=300,
                history_days=self.history_days,
                allow_history_override=self.allow_history_override,
                multi_plan=True)
            payload["receipt"] = receipt
            box["payload"] = payload
            return receipt

        pool_db = await get_pool()
        try:
            async with pool_db.acquire() as conn, \
                    conn.transaction():
                out = await self.vote_store.finalize_poll_tx(
                    conn, str(poll["id"]), rng=self._rng,
                    reserve=_reserve)
        except SelectionReservationError as exc:
            logger.warning("qt3 block reserve unavailable %s: %s",
                           poll.get("id"), exc)
            return None, [], "unavailable"
        except Exception:
            logger.exception("qt3 atomic commit failed %s",
                             poll.get("id"))
            return None, [], "error"
        if out is None or out[0] is None:
            return None
        closed, _receipt = out
        state = str(closed.get("state") or "")
        if state == "cancelled":
            return closed, [], "cancelled"
        if state != "closed":
            return closed, [], "error"
        payload = box.get("payload")
        if payload is None:
            # committed winner уже существовал (duplicate finalize) —
            # reserve не повторяем, groups нет.
            return closed, [], "replayed"
        groups = self._groups_from_payload(payload)
        return closed, groups, "ok" if groups else "unavailable"

    # ----------------------------------------------------- vote input

    async def handle_vote(self, interaction: Any,
                          *, poll_id: str, choice_index: int
                          ) -> bool:
        """Discord component interaction -> persisted vote.

        Проверки: poll существует и принадлежит активной сессии;
        guild/channel совпадают; user — не bot; deadline не вышел
        (store перепроверяет атомарно). Изменение голоса до deadline
        разрешено (upsert)."""
        user = getattr(interaction, "user", None)
        if user is None or getattr(user, "bot", False):
            await self._respond(interaction, "Голосовать могут "
                                "только участники.")
            return True
        poll = await self.vote_store.get_poll(str(poll_id))
        if poll is None:
            await self._respond(interaction, "Голосование не найдено.")
            return True
        if (int(poll.get("guild_id") or 0) != self.guild_id
                or str(poll.get("session_id") or "")
                != self.session_id):
            await self._respond(interaction, "Это голосование "
                                "другой сессии.")
            return True
        status = await self.vote_store.cast_vote(
            str(poll_id), guild_id=self.guild_id,
            user_id=int(getattr(user, "id", 0)),
            choice_index=int(choice_index))
        if status == "ok":
            await self._respond(interaction, "Голос учтён — "
                                "можно изменить до конца таймера.")
        elif status == "expired":
            await self._respond(interaction, "Время голосования "
                                "вышло.")
        else:
            await self._respond(interaction, "Голосование уже "
                                "завершено.")
        return True

    @staticmethod
    async def _respond(interaction: Any, text: str) -> None:
        try:
            await interaction.response.send_message(
                text, ephemeral=True)
        except Exception:
            try:
                await interaction.followup.send(text, ephemeral=True)
            except Exception:
                pass

    # --------------------------------------------------------- misc

    async def cancel_open_poll(self) -> None:
        """Отмена активного poll (stop/cancel сессии): store +
        терминальный UI, чтобы не осталось активных кнопок."""
        try:
            poll = await self.vote_store.open_poll_for_session(
                self.session_id)
            if poll is not None:
                await self.vote_store.cancel_poll(str(poll["id"]))
                options = poll.get("options") or []
                if isinstance(options, str):
                    import json as _json
                    options = _json.loads(options)
                await self._edit_poll_failed(
                    poll, list(options), reason="cancelled")
        except Exception:
            logger.exception("qt3 cancel_open_poll failed")

    def mark_used(self, item: ReservationItem) -> None:
        """on_confirmed callback: fingerprint опубликованного
        вопроса — исключаем из будущих блоков сессии."""
        fp = str(getattr(item, "fingerprint", "") or "")
        if fp:
            self._used_fp.add(
                fp_key(int(getattr(item, "fingerprint_version", 1)
                           or 1), fp))


def _discord() -> bool:
    try:
        import discord  # noqa: F401
        return True
    except Exception:
        return False


# ------------------------------------------------------------------ UI

def render_poll_text(options: list[dict[str, Any]], *,
                     vote_seconds: int,
                     question_range: tuple[int, int] | None = None,
                     target: int = 0) -> str:
    """Компактный текст голосования (r!z3 стиль, RU)."""
    lines = ["r!z3 ・ Quiz Time", "", "Что играем дальше?", ""]
    for i, opt in enumerate(options):
        lines.append(f"{i + 1:02d} ・ {opt.get('label') or opt.get('topic')}")
    lines.append("")
    lines.append(f"Голосование ・ {int(vote_seconds)} сек.")
    if question_range and target:
        lines.append(f"Вопросы ・ {question_range[0]}–"
                     f"{question_range[1]} / {target}")
    return "\n".join(lines)


def render_poll_result(winner_label: str, *, votes: int,
                       tally: dict[int, int] | None = None,
                       offered: list[dict[str, Any]] | None = None
                       ) -> str:
    """Тот же message после finalize — без новых сообщений."""
    lines = ["r!z3 ・ Quiz Time", "", f"Выбрано ・ {winner_label}",
             f"Голосов ・ {int(votes)}"]
    if tally and offered:
        for idx, n in sorted((tally or {}).items()):
            if 0 <= int(idx) < len(offered):
                label = offered[int(idx)].get("label") or \
                    offered[int(idx)].get("topic")
                mark = " ✓" if str(offered[int(idx)].get("topic")) \
                    and label == winner_label else ""
                lines.append(f"{int(idx) + 1:02d} ・ {label} — {n}{mark}")
    return "\n".join(lines)


def poll_view(poll_id: str, options: list[dict[str, Any]]):
    """discord.ui.View с ≤5 кнопками. custom_id ``qt3vote:{poll}:{i}``
    — обработка в cog.on_interaction (переживает restart: view не
    нужна для dispatch, кнопки — только UI)."""
    import discord

    view = discord.ui.View(timeout=None)
    for i, opt in enumerate(options[:5]):
        btn = discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label=f"{i + 1:02d}",
            custom_id=f"{VOTE_PREFIX}{poll_id}:{i}")
        view.add_item(btn)
    return view


def disabled_poll_view(poll_id: str, options: list[dict[str, Any]]):
    """Тот же layout с disabled-кнопками — терминальный UI после
    finalize/cancel/fail. Custom_id сохраняем: stale click →
    ``cast_vote`` вернёт 'closed' и пользователь получит
    ephemeral-ответ вместо тишины."""
    import discord

    view = discord.ui.View(timeout=None)
    for i, _opt in enumerate(options[:5]):
        btn = discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label=f"{i + 1:02d}",
            custom_id=f"{VOTE_PREFIX}{poll_id}:{i}",
            disabled=True)
        view.add_item(btn)
    return view
