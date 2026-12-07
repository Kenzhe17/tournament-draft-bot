"""Unit-тесты Quiz Time 2.0 session engine (Agent 04).

Покрытие: pure plan/matching helpers, полный lifecycle, delayed
upload, media playback window, concurrent answers, pause/cancel,
deadlines, partial publish, restart recovery, duplicate events,
cleanup failure, parallel groups, hints, skipped questions.

Все внешние эффекты — через fake-порты (renderer/gate/channel_control)
и fake stores; Discord/PG не требуются.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from services.quiz_time.v2 import contracts as c
from services.quiz_time.v2 import session as sm

# ---------------------------------------------------------------- fakes


class FakeClock:
    def __init__(self) -> None:
        self.mono = 1000.0
        self.wall = 1_700_000_000.0

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += seconds


class FakeStore:
    """In-memory QuizTimeStore: sessions/rounds/answers/scores/rewards.

    record_answer повторяет guard'ы PG-версии: round state
    'question_open', deadline_at > received_at, automod_generation>0,
    session не в terminal, UNIQUE (session,round,user).
    """

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.sessions: dict[str, dict[str, Any]] = {}
        self.rounds: dict[str, dict[str, Any]] = {}
        self.answers: dict[tuple[str, str, int], dict[str, Any]] = {}
        self.stats_applied: list[tuple[str, int, list]] = []
        self.rewards: list[dict[str, Any]] = []
        self.finalized: list[tuple[str, bool]] = []

    # -- sessions
    def add_session(self, session_id: str, **kw: Any) -> None:
        self.sessions[session_id] = {
            "id": session_id, "guild_id": 1, "channel_id": 10,
            "owner_id": 99, "state": "created", "config": {},
            "pack_ids": [], "prize_pool": 0, "finalized_at": None,
            "slowmode_original": None, "current_round_id": None,
            "question_index": 0, **kw}

    async def get_session(self, session_id: str):
        s = self.sessions.get(session_id)
        return dict(s) if s else None

    async def update_session(self, session_id: str, **fields: Any) -> None:
        s = self.sessions.get(session_id)
        if s is None:
            return
        for k, v in fields.items():
            if k == "config" and not isinstance(v, str):
                import json
                s[k] = json.dumps(v)
            else:
                s[k] = v

    # -- rounds
    async def create_round(self, *, round_id: str, session_id: str,
                           seq: int, question_id: int | None) -> None:
        self.rounds[round_id] = {
            "id": round_id, "session_id": session_id, "seq": seq,
            "question_id": question_id, "state": "prepared",
            "deadline_wall": None, "automod_generation": 0,
            "automod_rule_id": None, "closed_at": None}

    async def get_round(self, round_id: str):
        r = self.rounds.get(round_id)
        return dict(r) if r else None

    async def update_round(self, round_id: str, **fields: Any) -> None:
        r = self.rounds.get(round_id)
        if r is None:
            return
        for k, v in fields.items():
            if k in {"deadline_at", "opened_at", "closed_at"} and \
                    isinstance(v, datetime):
                r[k] = v
                if k == "deadline_at":
                    r["deadline_wall"] = v.timestamp()
            else:
                r[k] = v

    async def session_rounds(self, session_id: str):
        return [dict(r) for r in self.rounds.values()
                if r["session_id"] == session_id]

    async def begin_round_close(self, round_id: str) -> bool:
        r = self.rounds.get(round_id)
        if r and r["state"] == "question_open":
            r["state"] = "closing"
            return True
        return False

    async def annul_round(self, round_id: str) -> int:
        r = self.rounds.get(round_id)
        if r is None:
            return 0
        n = 0
        for k in [k for k in self.answers if k[1] == round_id]:
            del self.answers[k]
            n += 1
        r["state"] = "cancelled"
        return n

    # -- answers
    async def record_answer(self, *, session_id: str, round_id: str,
                            user_id: int, answer_source: str, score: int,
                            elapsed_ms: int, matched_answer: str,
                            received_at: float):
        r = self.rounds.get(round_id)
        sess = self.sessions.get(session_id)
        if r is None or sess is None:
            return None
        if r["state"] != "question_open":
            return None
        if r.get("deadline_wall") is None or \
                not (r["deadline_wall"] > received_at):
            return None
        if not r.get("automod_generation"):
            return None
        if sess["state"] in {"finished", "cancelled", "failed"}:
            return None
        key = (session_id, round_id, user_id)
        if key in self.answers:
            return None
        row = {"session_id": session_id, "round_id": round_id,
               "user_id": user_id, "answer_source": answer_source,
               "score": score, "elapsed_ms": elapsed_ms,
               "matched_answer": matched_answer}
        self.answers[key] = row
        return dict(row)

    async def answers_for_round(self, round_id: str):
        return [dict(a) for a in self.answers.values()
                if a["round_id"] == round_id]

    async def session_scores(self, session_id: str):
        agg: dict[int, dict[str, Any]] = {}
        for a in self.answers.values():
            if a["session_id"] != session_id:
                continue
            u = int(a["user_id"])
            d = agg.setdefault(u, {"user_id": u, "total_score": 0,
                                   "correct_count": 0,
                                   "total_time_ms": 0,
                                   "fastest_ms": None})
            d["total_score"] += int(a["score"])
            d["correct_count"] += 1
            d["total_time_ms"] += int(a["elapsed_ms"])
            f = a["elapsed_ms"]
            d["fastest_ms"] = f if d["fastest_ms"] is None \
                else min(d["fastest_ms"], f)
        return sorted(agg.values(),
                      key=lambda d: (-d["total_score"],
                                     d["total_time_ms"], d["user_id"]))

    async def apply_session_stats(self, session_id: str, guild_id: int,
                                  rows: list[dict[str, Any]]) -> bool:
        self.stats_applied.append((session_id, guild_id, list(rows)))
        return True

    async def record_reward(self, *, grant_key: str, session_id: str,
                            guild_id: int, user_id: int, amount: int,
                            rank: int | None):
        self.rewards.append({"grant_key": grant_key, "user_id": user_id,
                             "amount": amount, "rank": rank})
        return {"grant_key": grant_key}

    async def finalize_session_state(self, session_id: str,
                                     cancelled: bool) -> bool:
        s = self.sessions.get(session_id)
        if s is None or s["state"] in {"cancelled", "failed"} or \
                s.get("finalized_at") is not None:
            return False
        s["state"] = "cancelled" if cancelled else "finished"
        s["finalized_at"] = self.clock.wall
        self.finalized.append((session_id, cancelled))
        return True


class FakeV2Store:
    def __init__(self) -> None:
        self.pins: dict[tuple[str, int], int] = {}
        self.playback: dict[tuple[str, str], dict[str, Any]] = {}
        self.journal: dict[tuple, dict[str, Any]] = {}
        self.revisions: dict[int, dict[str, Any]] = {7: {"pack_id": 1}}

    async def get_revision(self, revision_id: int):
        return self.revisions.get(int(revision_id))

    async def pin_session_revision(self, session_id, pack_id: int,
                                   revision_id: int, *, actor_id=None):
        key = (str(session_id), int(pack_id))
        if key in self.pins and self.pins[key] != int(revision_id):
            raise c.RevisionConflict("session_already_pinned")
        self.pins[key] = int(revision_id)
        return int(revision_id)

    async def session_revisions(self, session_id):
        return {pid: rid for (s, pid), rid in self.pins.items()
                if s == str(session_id)}

    async def record_publish(self, *, session_id, round_id, revision_id,
                             question_key, phase_kind, step_index,
                             idempotency_key, message_ids=None):
        key = (str(session_id), str(round_id), phase_kind,
               int(step_index))
        created = key not in self.journal
        if created:
            self.journal[key] = {
                "session_id": str(session_id), "round_id": str(round_id),
                "revision_id": revision_id, "question_key": question_key,
                "phase_kind": phase_kind, "step_index": int(step_index),
                "idempotency_key": idempotency_key,
                "message_ids": list(message_ids or [])}
        return {"row": dict(self.journal[key]), "created": created}

    async def list_publishes(self, session_id, round_id=None):
        return [dict(v) for k, v in self.journal.items()
                if v["session_id"] == str(session_id)
                and (round_id is None or v["round_id"] == str(round_id))]

    async def save_playback(self, *, session_id, round_id, revision_id,
                            question_key="", phase_index=0,
                            phase_kind="question", phase_state="pending",
                            published_message_id=None, deadline_at=None,
                            idempotency_key="", last_error=""):
        self.playback[(session_id, round_id)] = {
            "session_id": session_id, "round_id": round_id,
            "revision_id": revision_id, "question_key": question_key,
            "phase_index": phase_index, "phase_kind": phase_kind,
            "phase_state": phase_state,
            "published_message_id": published_message_id,
            "deadline_at": deadline_at, "idempotency_key": idempotency_key,
            "last_error": last_error}

    async def playback_for_session(self, session_id):
        return [dict(v) for (s, _), v in self.playback.items()
                if s == session_id]


class FakeRenderer:
    """Agent-03 seam fake: отдаёт PublishReceipt на phase/hint,
    записывает все запросы. ``fail_kinds``/``fail_plan_pred`` —
    инъекция сбоев; ``delay_s`` — имитация медленной публикации."""

    def __init__(self, clock: FakeClock, *, delay_s: float = 0.0,
                 fail_pred=None) -> None:
        self.clock = clock
        self.requests: list[sm.RenderRequest] = []
        self.message_seq = 0
        self.delay_s = delay_s
        self.fail_pred = fail_pred

    async def render(self, request: sm.RenderRequest):
        self.requests.append(request)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self.fail_pred is not None and self.fail_pred(request):
            raise c.PublishFailed("injected")
        if request.kind in {"phase", "hint"}:
            self.message_seq += 1
            plan = request.plan
            ctx = request.context
            ctx_extra = (ctx.extra if ctx is not None else {}) or {}
            return c.PublishReceipt(
                question_key=plan.question_key,
                phase=plan.phase,
                step_index=getattr(plan, "step_index", 0),
                channel_id=int(ctx_extra.get("channel_id") or 0),
                messages=(c.PublishMessage(
                    message_id=5000 + self.message_seq,
                    content_kind="text"),),
                published_at_ms=int(self.clock.wall * 1000),
                idempotency_key=request.idempotency_key or
                (plan.idempotency_key if plan else ""),
                generation=(ctx.generation if ctx is not None else 0))
        return {"ok": True}


class FakeGate:
    """Agent-05 seam fake: всегда успешен, если не настроено иное."""

    def __init__(self, *, close_ok: bool = True,
                 open_exc: Exception | None = None,
                 confirm: bool = True) -> None:
        self.close_ok = close_ok
        self.open_exc = open_exc
        self.confirm = confirm
        self.opened: list[sm.GateContext] = []
        self.closed: list[str] = []
        self.restricted: list[int] = []
        self.preflight_calls = 0
        self._seq = 0

    async def preflight(self, *, guild_id, channel_id, questions):
        self.preflight_calls += 1

    async def open_round(self, ctx: sm.GateContext):
        if self.open_exc is not None:
            raise self.open_exc
        self.opened.append(ctx)
        self._seq += 1
        return sm.GateHandle(key=f"gate-{ctx.round_id}",
                             round_id=ctx.round_id,
                             automod_state_id=self._seq,
                             meta={"rule_id": 8000 + self._seq})

    async def confirm_blocked(self, handle, *, user_id, content, matched):
        return self.confirm

    async def restrict_user(self, handle, *, user_id, release_at):
        self.restricted.append(user_id)
        return True

    async def close_round(self, handle: sm.GateHandle):
        self.closed.append(handle.key)
        return sm.GateCloseReport(ok=self.close_ok,
                                  detail="" if self.close_ok else "boom")


class FakeChannelControl:
    def __init__(self) -> None:
        self.zero_calls = 0
        self.restore_calls = 0
        self.original = 5

    async def slowmode_zero(self):
        self.zero_calls += 1
        return self.original

    async def restore_slowmode(self, original):
        self.restore_calls += 1
        return original is not None


# ------------------------------------------------------------------ helpers


SID = "11111111-2222-3333-4444-555555555555"
GID = 1
CID = 10
OID = 99


def make_question(key: str = "pkg#1", *, ordinal: int = 1,
                  aliases=("paris",), text: str = "Capital of France?",
                  items=(), answer=None, status: str = "active",
                  phases_extra=(), media_keys=(), extra=None
                  ) -> c.QuestionIR:
    qitems = list(items) or [c.ContentItem(kind=c.ItemKind.TEXT,
                                           value=text)]
    phases = [c.Phase(kind=c.PhaseKind.QUESTION, items=tuple(qitems))]
    phases.extend(phases_extra)
    spec = answer if answer is not None else c.AnswerSpec(
        kind=c.AnswerKind.ALIASES, aliases=tuple(aliases))
    return c.QuestionIR(
        question_key=key, ordinal=ordinal, phases=tuple(phases),
        answer=spec, status=status, media_asset_keys=tuple(media_keys),
        source_format="siq5", extra=dict(extra or {}))


def answer_phase(text: str = "Answer: Paris") -> c.Phase:
    return c.Phase(kind=c.PhaseKind.ANSWER,
                   items=(c.ContentItem(kind=c.ItemKind.TEXT, value=text),))


def make_config(**kw) -> sm.V2SessionConfig:
    base = {"question_ms": 30_000, "pause_seconds": 0,
            "announcement_seconds": 0, "max_window_ms": 180_000,
            "media_buffer_ms": 10_000, "leaderboard_every": 0}
    base.update(kw)
    return sm.V2SessionConfig(**base)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(sm, "PAUSE_MIN_S", 0)
    monkeypatch.setattr(sm, "PAUSE_MAX_S", 100)
    clock = FakeClock()
    store = FakeStore(clock)
    store.add_session(SID)
    v2store = FakeV2Store()
    renderer = FakeRenderer(clock)
    gate = FakeGate()
    cc = FakeChannelControl()
    return {"clock": clock, "store": store, "v2store": v2store,
            "renderer": renderer, "gate": gate, "cc": cc}


def make_engine(env, questions, *, config=None,
                assets=None, revision_id=7, **engine_kw):
    cfg = config or make_config()
    plan = sm.build_session_plan(
        questions, config=cfg, assets=assets,
        question_pins=engine_kw.pop("question_pins", None))
    return sm.V2SessionEngine(
        session_id=SID, guild_id=GID, channel_id=CID, owner_id=OID,
        plan=plan, config=cfg, revision_id=revision_id,
        renderer=env["renderer"], gate=env["gate"],
        channel_control=env["cc"], store=env["store"],
        v2store=env["v2store"], mono=env["clock"].monotonic,
        wall=env["clock"].time, **engine_kw)


async def wait_for(pred, timeout: float = 5.0, interval: float = 0.02):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if pred():
            return True
        await asyncio.sleep(interval)
    return False


async def run_engine(env, questions, **kw):
    eng = make_engine(env, questions, **kw)
    task = asyncio.ensure_future(eng.run())
    return eng, task


# ---------------------------------------------------------------- pure tests


def test_plan_stages_single_message():
    """Single-message модель: вся QUESTION-фаза — ОДИН этап.
    Длительность = max обязательных элементов (все media в одном
    сообщении играют одновременно; __seq группы — сумма member)."""
    items = (
        c.ContentItem(kind=c.ItemKind.TEXT, value="t1"),
        c.ContentItem(kind=c.ItemKind.IMAGE, value="i1",
                      parallel_group="g1", duration_ms=4000),
        c.ContentItem(kind=c.ItemKind.AUDIO, value="a1",
                      parallel_group="g1", duration_ms=2000),
        c.ContentItem(kind=c.ItemKind.TEXT, value="t2",
                      duration_ms=500, wait_for_finish=False),
        c.ContentItem(kind=c.ItemKind.VIDEO, value="v1",
                      duration_ms=6000),
    )
    q = make_question(items=items)
    stages = sm.plan_stages(q)
    assert len(stages) == 1
    assert stages[0].items == items
    # max(4000 g1, 6000 v1); t2 wait_for_finish=False не считается
    assert stages[0].duration_ms == 6000
    assert sm.playback_ms_for(q) == 6000


def test_plan_stages_seq_group_sums_members():
    """__seq группы: последовательные media компонуются в один
    файл — длительность группы = СУММА member-длительностей."""
    items = (
        c.ContentItem(kind=c.ItemKind.IMAGE, value="i1",
                      parallel_group="__seq1", duration_ms=2000),
        c.ContentItem(kind=c.ItemKind.IMAGE, value="i2",
                      parallel_group="__seq1", duration_ms=3000),
        c.ContentItem(kind=c.ItemKind.TEXT, value="tail"),
    )
    q = make_question(items=items)
    stages = sm.plan_stages(q)
    assert len(stages) == 1
    assert stages[0].duration_ms == 5000


def test_compute_window_ms_formula_and_cap():
    cfg = make_config(question_ms=30_000, media_buffer_ms=10_000,
                      max_window_ms=180_000)
    # text-only: max(30s, 0+10s) = 30s
    assert sm.compute_window_ms(cfg, 0) == 30_000
    # media 25s: max(30s, 35s) = 35s
    assert sm.compute_window_ms(cfg, 25_000) == 35_000
    # media 200s -> required 210s > cap 180s -> WindowExceeded
    with pytest.raises(sm.WindowExceeded):
        sm.compute_window_ms(cfg, 200_000)
    # owner cap override
    cfg2 = make_config(question_ms=30_000, media_buffer_ms=10_000,
                       max_window_ms=400_000)
    assert sm.compute_window_ms(cfg2, 200_000) == 210_000


def test_answer_span_is_window():
    # §12.4: окно ответов = window_ms целиком от последнего
    # обязательного шага; playback входит в формулу §6.6 один раз.
    assert sm.answer_span_ms(35_000) == 35_000
    assert sm.answer_span_ms(30_000) == 30_000


def test_scheduled_hints_detected_and_excluded_from_stages():
    hint = c.ContentItem(kind=c.ItemKind.TEXT, value="hint!",
                         options={"publish_after_ms": 5000})
    main = c.ContentItem(kind=c.ItemKind.TEXT, value="question")
    q = make_question(items=(main, hint))
    hints = sm.scheduled_hints(q)
    assert len(hints) == 1
    assert hints[0].publish_after_ms == 5000
    # hint не влияет на playback
    assert sm.playback_ms_for(q) == 0


@pytest.mark.parametrize("text,expected", [
    ("paris", "paris"),
    ("Париж", None),           # кириллица транслитерируется в parizh,
                             # а не paris — alias должен быть на языке
                             # ответа пакета
    ("parizh", None),          # транслит-форма тоже не равна paris
    ("Pariss", None),
    ("ответ: paris", "paris"),
    ("paris или london", None),  # enumeration guard
])
def test_match_aliases(text, expected):
    spec = c.AnswerSpec(kind=c.AnswerKind.ALIASES, aliases=("paris",))
    got = sm.match_answer_spec(spec, text)
    assert got == expected


def test_match_composite():
    spec = c.AnswerSpec(kind=c.AnswerKind.COMPOSITE,
                        composite=("new", "york"))
    assert sm.match_answer_spec(spec, "New York") is not None
    assert sm.match_answer_spec(spec, "york new") is None
    assert sm.match_answer_spec(spec, "new") is None


def test_match_numeric_text_as_alias():
    """Plain numeric text — обычный aliases-ответ (§12.1)."""
    spec = c.AnswerSpec(kind=c.AnswerKind.ALIASES,
                        aliases=("42", "сорок два"))
    assert sm.match_answer_spec(spec, "ответ 42") == "42"
    assert sm.match_answer_spec(spec, "сорок два") == "сорок два"
    assert sm.match_answer_spec(spec, "43") is None


def test_match_rejects_non_playable_kinds():
    """NumericRule/choice — не playable: matching ничего не
    принимает (единая семантика с gate coverage)."""
    numeric = c.AnswerSpec(
        kind=c.AnswerKind.NUMERIC,
        numeric=c.NumericRule(minimum=1, maximum=100, step=1))
    assert sm.match_answer_spec(numeric, "42") is None
    choice = c.AnswerSpec(kind=c.AnswerKind.CHOICE, choices=(
        c.Choice(id="a", text="Alpha", correct=True),))
    assert sm.match_answer_spec(choice, "alpha") is None
    assert sm.accepted_answer_strings(numeric) == ()
    assert sm.accepted_answer_strings(choice) == ()


# ------------------------------------------------- wm-2 answer contract


def test_wm2_contract_flag_gates_match_and_coverage(monkeypatch):
    """QT2_ANSWER_CONTRACT=wm-2: engine matching and AutoMod coverage
    derive from ONE compiled artifact — whole-message semantics,
    numeric/identifier punctuation preserved."""
    from services.quiz_time.v2 import automod as am
    monkeypatch.setenv("QT2_ANSWER_CONTRACT", "wm-2")
    spec = c.AnswerSpec(kind=c.AnswerKind.ALIASES,
                        aliases=("42", "C++", "paris"))
    cov = am.build_answer_coverage(spec)
    assert cov.contract_version == "answer-contract/wm-2"
    assert cov.playable
    # Whole-message: surrounding text / extra words rejected.
    assert sm.match_answer_spec(spec, "ответ: 42") is None
    assert sm.match_answer_spec(spec, "42 или paris") is None
    # Numeric + identifier punctuation collisions — both directions.
    assert sm.match_answer_spec(spec, "42") == "42"
    assert sm.match_answer_spec(spec, "-42") is None
    assert sm.match_answer_spec(spec, "+42") is None
    assert sm.match_answer_spec(spec, "4.2") is None
    assert sm.match_answer_spec(spec, "C") is None
    assert sm.match_answer_spec(spec, "C++") is not None
    assert sm.match_answer_spec(spec, "paris") == "paris"
    # Hide == match: identical patterns serve both gates.
    assert am.match_hidden_answer("42", cov) is not None
    assert am.match_hidden_answer("-42", cov) is None
    assert am.match_hidden_answer("ответ: 42", cov) is None
    assert am.match_hidden_answer("C", cov) is None
    # Flag off -> legacy semantics restored (same spec).
    monkeypatch.delenv("QT2_ANSWER_CONTRACT")
    assert sm.match_answer_spec(spec, "ответ: 42") == "42"
    cov_legacy = am.build_answer_coverage(spec)
    assert cov_legacy.contract_version == ""


def test_wm2_contract_case_sensitive_and_uncoverable(monkeypatch):
    from services.quiz_time.v2 import automod as am
    from services.quiz_time.v2.contracts import PreflightFailed
    monkeypatch.setenv("QT2_ANSWER_CONTRACT", "wm-2")
    cs = c.AnswerSpec(kind=c.AnswerKind.ALIASES,
                      aliases=("Paris",), case_sensitive=True)
    assert sm.match_answer_spec(cs, "Paris") == "Paris"
    assert sm.match_answer_spec(cs, "paris") is None
    assert sm.match_answer_spec(cs, "PARIS") is None
    # Punct-only alias has no atoms -> fail closed, never silently
    # dropped: coverage rejects and require_coverage raises.
    punct = c.AnswerSpec(kind=c.AnswerKind.ALIASES, aliases=("?",))
    cov = am.build_answer_coverage(punct)
    assert not cov.playable
    assert cov.rejected
    with pytest.raises(PreflightFailed):
        am.require_coverage(punct, question_key="q1")


def test_build_session_plan_playable_admission():
    """§12.3 canonical reason codes: не-playable AnswerKind →
    answer_kind_not_playable; пустой ответ/фаза — свои коды."""
    good = make_question("pkg#1", ordinal=1)
    numeric = make_question(
        "pkg#2", ordinal=2,
        answer=c.AnswerSpec(
            kind=c.AnswerKind.NUMERIC,
            numeric=c.NumericRule(minimum=1, maximum=9)))
    choice = make_question(
        "pkg#3", ordinal=3,
        answer=c.AnswerSpec(kind=c.AnswerKind.CHOICE, choices=(
            c.Choice(id="x", text="X", correct=True),)))
    empty = make_question(
        "pkg#4", ordinal=4,
        answer=c.AnswerSpec(kind=c.AnswerKind.ALIASES, aliases=()))
    no_phase = c.QuestionIR(question_key="pkg#5", ordinal=5,
                            phases=(), answer=good.answer)
    excluded = make_question("pkg#6", ordinal=6, status="excluded")
    plan = sm.build_session_plan(
        [good, numeric, choice, empty, no_phase, excluded],
        config=make_config())
    usable = [q for q in plan.questions if q.usable]
    assert {q.question.question_key for q in usable} == {"pkg#1"}
    reasons = {q.question.question_key: q.skipped_reason
               for q in plan.questions if not q.usable}
    assert reasons["pkg#2"] == c.R_ANSWER_KIND_NOT_PLAYABLE
    assert reasons["pkg#3"] == c.R_ANSWER_KIND_NOT_PLAYABLE
    assert reasons["pkg#4"] == c.R_EMPTY_ANSWER
    assert reasons["pkg#5"] == c.R_MISSING_PHASE
    assert reasons["pkg#6"] == "question_excluded"
    # один активный вопрос на чат: каждый QuestionIR — своя группа
    assert all(len(g.questions) == 1 for g in plan.groups)
    assert len(plan.groups) == len(plan.questions)


def test_build_session_plan_asset_not_ready():
    entry = c.AssetManifestEntry(
        key="a1", kind=c.ItemKind.IMAGE, status=c.AssetStatus.PENDING)
    q = make_question(media_keys=("a1",))
    plan = sm.build_session_plan([q], config=make_config(),
                                 assets={"a1": entry})
    assert plan.questions[0].skipped_reason == c.R_ASSET_NOT_READY
    entry2 = c.AssetManifestEntry(
        key="a1", kind=c.ItemKind.IMAGE,
        status=c.AssetStatus.STORED, storage_path="m/a1.png")
    plan2 = sm.build_session_plan([q], config=make_config(),
                                  assets={"a1": entry2})
    assert plan2.questions[0].usable
    assert plan2.questions[0].assets[0].storage_path == "m/a1.png"


def test_build_session_plan_window_exceeded():
    vid = c.ContentItem(kind=c.ItemKind.VIDEO, value="v",
                        duration_ms=500_000)
    q = make_question(items=(vid,))
    plan = sm.build_session_plan([q], config=make_config())
    assert plan.questions[0].skipped_reason == c.R_WINDOW_EXCEEDED


# ---------------------------------------------------------------- engine


@pytest.mark.asyncio
async def test_full_lifecycle_single_question(env):
    q = make_question(phases_extra=(answer_phase(),))
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    rq = eng.current[0]
    # publish receipt -> playback published + deadline в БД
    pb = env["v2store"].playback[(SID, rq.plan.round_id)]
    assert pb["phase_state"] == "published"
    assert pb["published_message_id"] == rq.message_id
    assert pb["deadline_at"] is not None
    assert eng.state == "question_open"

    # ответ automod — начисление + notification + restriction
    eng.submit_answer(42, "paris", source="automod")
    await asyncio.sleep(0.3)
    rows = env["store"].answers
    assert len(rows) == 1
    row = next(iter(rows.values()))
    assert row["user_id"] == 42 and row["score"] == 1000
    assert 42 in env["gate"].restricted
    # публичное уведомление без пинга ушло через renderer
    notices = [r.text for r in env["renderer"].requests
               if r.kind == "notice"]
    assert any("<@42>" in t and "угадал" in t for t in notices)

    # дедлайн -> close/reveal/cleanup/finalize
    env["clock"].advance(31.0)
    assert await wait_for(lambda: task.done(), timeout=8)
    assert task.exception() is None
    assert eng.state == "finished"
    sess = env["store"].sessions[SID]
    assert sess["state"] == "finished"
    # reveal: ANSWER фаза опубликована renderer'ом (is_reveal в
    # публичном context.extra — QuestionIR renderer'у не передаётся)
    kinds = [(r.kind, bool(r.context and r.context.extra.get("is_reveal")))
             for r in env["renderer"].requests]
    assert ("phase", True) in kinds
    assert env["gate"].closed  # gate снят подтверждённо
    assert env["store"].stats_applied  # player stats применены
    assert env["store"].finalized == [(SID, False)]


@pytest.mark.asyncio
async def test_delayed_upload_timer_from_receipt(env):
    env["renderer"].delay_s = 0.3
    q = make_question()
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published,
                          timeout=5)
    rq = eng.current[0]
    receipt_wall = rq.receipt.published_at_ms / 1000.0
    # deadline = publish + window (30s), а не request_time + window
    assert abs(rq.deadline_wall - (receipt_wall + 30.0)) < 0.01
    env["clock"].advance(31.0)
    await wait_for(lambda: task.done(), timeout=8)


@pytest.mark.asyncio
async def test_media_window_scoring_and_early_answer_scores(env):
    """Single-message (§12.4): окно открывается сразу после
    подтверждения единственной публикации; playback идёт ВНУТРИ
    window (window = max(question_ms, playback+buffer)). Ответ с
    received-временем <= open скорится elapsed=0 -> max."""
    items = (c.ContentItem(kind=c.ItemKind.VIDEO, value="v",
                           duration_ms=2000),
             c.ContentItem(kind=c.ItemKind.TEXT, value="stage2"))
    q = make_question(items=items)
    cfg = make_config(question_ms=1000, media_buffer_ms=500)
    eng, task = await run_engine(env, [q], config=cfg)
    # Единый publish -> окно открывается сразу (db_open).
    assert await wait_for(
        lambda: eng.current and eng.current[0].db_open, timeout=5)
    rq = eng.current[0]
    assert rq.published
    assert rq.plan.playback_ms == 2000
    assert rq.plan.window_ms == 2500
    assert rq.plan.answer_span_ms == 2500
    pub_mono, pub_wall = rq.publish_mono, rq.publish_wall
    open_mono, open_wall = rq.open_mono, rq.open_wall
    # deadline = open + window (2.5s).
    assert abs(rq.deadline_wall - (open_wall + 2.5)) < 0.05
    # Ответ «во время playback» (received <= open) — max score;
    # обычный ответ после open — скоринг от open.
    eng.submit_answer(7, "paris", source="automod",
                      received_wall=pub_wall + 1.0,
                      received_mono=pub_mono)
    eng.submit_answer(8, "paris", source="automod",
                      received_wall=open_wall + 0.05,
                      received_mono=open_mono + 0.05)
    await asyncio.sleep(0.3)
    rows = {a["user_id"]: a for a in env["store"].answers.values()}
    assert set(rows) == {7, 8}
    assert rows[7]["score"] == 1000      # ранний ответ — max score
    assert rows[8]["elapsed_ms"] == pytest.approx(50, abs=5)
    assert rows[8]["score"] == pytest.approx(982, abs=3)
    env["clock"].advance(3.0)
    await wait_for(lambda: task.done(), timeout=8)


@pytest.mark.asyncio
async def test_full_playback_gate_rejects_early(env):
    """require_full_playback: приём ответов открывается только
    после подтверждения publish (= open при single-message);
    ответы до accept-окна отклоняются."""
    items = (c.ContentItem(kind=c.ItemKind.VIDEO, value="v",
                           duration_ms=2000),
             c.ContentItem(kind=c.ItemKind.TEXT, value="stage2"))
    q = make_question(items=items,
                      extra={"require_full_playback": True})
    cfg = make_config(question_ms=1000, media_buffer_ms=500)
    eng, task = await run_engine(env, [q], config=cfg)
    assert await wait_for(
        lambda: eng.current and eng.current[0].db_open, timeout=5)
    rq = eng.current[0]
    assert rq.plan.require_full_playback
    # accept = open (после publish): ответ, «пришедший» до open,
    # отклоняется по received_mono < accept_mono.
    eng.submit_answer(7, "paris", source="automod",
                      received_wall=rq.open_wall - 1.0,
                      received_mono=rq.open_mono - 1.0)
    # ответ после open — принимается
    eng.submit_answer(8, "paris", source="automod",
                      received_wall=rq.open_wall + 0.05,
                      received_mono=rq.open_mono + 0.05)
    await asyncio.sleep(0.3)
    rows = {a["user_id"]: a for a in env["store"].answers.values()}
    assert set(rows) == {8}
    env["clock"].advance(3.0)
    await wait_for(lambda: task.done(), timeout=8)


@pytest.mark.asyncio
async def test_concurrent_answers_admin_silent_message_ignored(env):
    q = make_question()
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    # два игрока одновременно + дубль + admin + message-source
    eng.submit_answer(1, "paris", source="automod")
    eng.submit_answer(2, "paris", source="automod")
    eng.submit_answer(1, "paris", source="automod")   # duplicate
    eng.submit_answer(3, "paris", source="admin")    # silent scoring
    eng.submit_answer(4, "paris", source="message")  # не ответ
    eng.submit_answer(5, "london", source="automod") # wrong
    await asyncio.sleep(0.3)
    rows = {(a["user_id"], a["answer_source"])
            for a in env["store"].answers.values()}
    assert rows == {(1, "automod"), (2, "automod"), (3, "admin")}
    notices = [r.text for r in env["renderer"].requests
               if r.kind == "notice"]
    notified = " ".join(notices)
    assert "<@1>" in notified and "<@2>" in notified
    assert "<@3>" not in notified          # admin — без уведомлений
    assert "<@4>" not in notified and "<@5>" not in notified
    assert 3 not in env["gate"].restricted    # admin без overwrite
    assert 4 not in env["gate"].restricted    # message-source
    assert 5 not in env["gate"].restricted    # wrong answer
    env["clock"].advance(31.0)
    await wait_for(lambda: task.done(), timeout=8)


@pytest.mark.asyncio
async def test_deadline_no_late_scoring(env):
    q = make_question()
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    # дедлайн наступил, но close ещё не отработал — ответ late
    env["clock"].advance(31.0)
    eng.submit_answer(9, "paris", source="automod",
                      received_wall=env["clock"].wall,
                      received_mono=env["clock"].mono)
    await wait_for(lambda: task.done(), timeout=8)
    assert not env["store"].answers


@pytest.mark.asyncio
async def test_pause_annuls_round_resume_continues(env):
    q1 = make_question("pkg#1", ordinal=1, phases_extra=(answer_phase(),))
    q2 = make_question("pkg#2", ordinal=2, aliases=("london",),
                       text="Capital of UK?", phases_extra=(answer_phase(),))
    eng, task = await run_engine(env, [q1, q2])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    eng.request_pause()
    await asyncio.sleep(0.3)
    # раунд анулирован: ответов нет, playback failed
    assert not env["store"].answers
    # current очищен после annul — проверяем по rounds
    rounds = env["store"].rounds
    assert all(r["state"] == "cancelled" for r in rounds.values())
    # ждём resume -> следующий вопрос
    await asyncio.sleep(0.3)
    eng.request_resume()
    assert await wait_for(
        lambda: len(env["store"].rounds) >= 2
        and any(r["state"] == "question_open"
                for r in env["store"].rounds.values()), timeout=8)
    env["clock"].advance(31.0)
    assert await wait_for(lambda: task.done(), timeout=8)
    assert eng.state == "finished"


@pytest.mark.asyncio
async def test_cancel_no_payout(env):
    q = make_question(phases_extra=(answer_phase(),))
    store = env["store"]
    store.sessions[SID]["prize_pool"] = 1000
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    eng.submit_answer(1, "paris", source="automod")
    await asyncio.sleep(0.2)
    eng.request_cancel()
    assert await wait_for(lambda: task.done(), timeout=8)
    sess = store.sessions[SID]
    assert sess["state"] == "cancelled"
    assert store.rewards == []          # без выплат
    assert store.stats_applied == []    # stats не применяются


@pytest.mark.asyncio
async def test_skip_closes_early_with_answers(env):
    q = make_question()
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    rid = eng.current[0].plan.round_id
    eng.submit_answer(1, "paris", source="automod")
    await asyncio.sleep(0.2)
    eng.request_skip()
    assert await wait_for(lambda: task.done(), timeout=8)
    # ответ до skip засчитан, вопрос завершён досрочно
    assert len(env["store"].answers) == 1
    pb = env["v2store"].playback[(SID, rid)]
    assert pb["phase_state"] == "done"


@pytest.mark.asyncio
async def test_partial_publish_failure_continues_session(env):
    """Publish второго вопроса падает — первый закрывается
    reveal'ом, второй cancelled; сессия продолжается."""
    q1 = make_question("pkg#1", ordinal=1)
    q2 = make_question("pkg#2", ordinal=2, aliases=("london",),
                       text="Capital of UK?")
    def fail_second(req):
        return bool(req.kind == "phase"
                    and req.plan.phase == c.PhaseKind.QUESTION
                    and "pkg#2" in req.plan.question_key)

    env["renderer"].fail_pred = fail_second
    eng, task = await run_engine(env, [q1, q2])
    # q1 играется полностью (30s fake window), затем q2 publish fail.
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    env["clock"].advance(31.0)
    assert await wait_for(lambda: task.done(), timeout=8)
    assert task.exception() is None
    # q1 опубликован -> done; q2 не опубликован -> failed
    states = {v["question_key"]: v["phase_state"]
              for v in env["v2store"].playback.values()}
    assert states.get("pkg#1") == "done"
    assert states.get("pkg#2") == "failed"
    # cleanup подтверждён — gate закрыт для обоих
    assert len(env["gate"].closed) == 2
    assert eng.state == "finished"


@pytest.mark.asyncio
async def test_cleanup_failure_fail_closed(env):
    env["gate"].close_ok = False
    q1 = make_question("pkg#1", ordinal=1)
    q2 = make_question("pkg#2", ordinal=2, aliases=("london",),
                       text="Capital of UK?")
    eng, task = await run_engine(env, [q1, q2])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    env["clock"].advance(31.0)
    assert await wait_for(lambda: task.done(), timeout=8)
    # fail closed: state failed, второй вопрос не начат
    assert eng.state == "failed"
    assert eng.stop_reason == "safety_abort"
    assert len(env["store"].rounds) == 1
    sess = env["store"].sessions[SID]
    assert sess["state"] == "failed"


@pytest.mark.asyncio
async def test_prepare_failure_skips_question_not_consumed(env):
    """gate.open_round падает для вопроса — он не потребляется,
    playback failed, следующий вопрос играется."""
    q1 = make_question("pkg#1", ordinal=1)
    q2 = make_question("pkg#2", ordinal=2, aliases=("london",),
                       text="Capital of UK?")
    env["gate"].open_exc = RuntimeError("automod boom")
    eng, task = await run_engine(env, [q1, q2])
    # q1 prepare failed -> группа из одного пропускается; q2 тоже упадёт
    # (open_exc постоянный) -> сессия завершается без вопросов.
    assert await wait_for(lambda: task.done(), timeout=8)
    assert eng.state == "finished"
    # ни один вопрос не опубликован — 'done' нет
    states = {v["phase_state"] for v in env["v2store"].playback.values()}
    assert "done" not in states
    assert states <= {"failed", "publishing"}


@pytest.mark.asyncio
async def test_parallel_questions_forbidden(env):
    """§6.11/§12.5: один активный вопрос на чат — попытка открыть
    два QuestionIR одновременно = safety abort, а не parallel
    rounds. build_session_plan сам по себе групп никогда не
    создаёт (каждый вопрос — своя последовательная группа)."""
    q1 = make_question("pkg#1", ordinal=1)
    q2 = make_question("pkg#2", ordinal=2, aliases=("london",),
                       text="Capital of UK?")
    # План из двух вопросов — две последовательные группы.
    plan = sm.build_session_plan([q1, q2], config=make_config())
    assert len(plan.groups) == 2
    assert all(len(g.questions) == 1 for g in plan.groups)
    # Ручная multi-question группа — прямое нарушение инварианта.
    cfg = make_config()
    plan2 = sm.SessionPlan(groups=[sm.QuestionGroup(questions=[
        plan.questions[0], plan.questions[1]])])
    eng = sm.V2SessionEngine(
        session_id=SID, guild_id=GID, channel_id=CID, owner_id=OID,
        plan=plan2, config=cfg, revision_id=7,
        renderer=env["renderer"], gate=env["gate"],
        channel_control=env["cc"], store=env["store"],
        v2store=env["v2store"], mono=env["clock"].monotonic,
        wall=env["clock"].time)
    task = asyncio.ensure_future(eng.run())
    assert await wait_for(lambda: task.done(), timeout=8)
    assert eng.stop_reason == "safety_abort"
    assert eng.state == "failed"
    # ни один QUESTION-step не опубликован, gate не открывался
    assert not [r for r in env["renderer"].requests if r.kind == "phase"]
    assert not env["gate"].opened


@pytest.mark.asyncio
async def test_hints_published_by_offset(env):
    hint = c.ContentItem(kind=c.ItemKind.TEXT, value="hint text",
                         options={"publish_after_ms": 2000})
    q = make_question(items=(
        c.ContentItem(kind=c.ItemKind.TEXT, value="question"), hint))
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    # до offset — hint не публиковался; стартовый plan без hint-item
    phase_reqs = [r for r in env["renderer"].requests
                  if r.kind == "phase"
                  and r.plan.phase == c.PhaseKind.QUESTION]
    assert len(phase_reqs) == 1
    assert len(phase_reqs[0].plan.items) == 1  # только question
    assert not [r for r in env["renderer"].requests if r.kind == "hint"]
    # advance за offset -> hint уходит
    env["clock"].advance(2.5)
    assert await wait_for(
        lambda: any(r.kind == "hint"
                    for r in env["renderer"].requests), timeout=5)
    env["clock"].advance(29.0)
    await wait_for(lambda: task.done(), timeout=8)


@pytest.mark.asyncio
async def test_duplicate_submit_single_row(env):
    q = make_question()
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    for _ in range(3):
        eng.submit_answer(1, "paris", source="automod")
    await asyncio.sleep(0.3)
    assert len(env["store"].answers) == 1
    env["clock"].advance(31.0)
    await wait_for(lambda: task.done(), timeout=8)


@pytest.mark.asyncio
async def test_prize_default_zero_and_idempotent_rewards(env):
    q = make_question(phases_extra=(answer_phase(),))
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    eng.submit_answer(1, "paris", source="automod")
    await asyncio.sleep(0.2)
    env["clock"].advance(31.0)
    await wait_for(lambda: task.done(), timeout=8)
    # prize_pool=0 -> наград нет, но stats применены
    assert env["store"].rewards == []
    assert env["store"].stats_applied

    # prize > 0 -> grant_key идемпотентность
    env2_store = FakeStore(FakeClock())
    sid2 = "99999999-8888-7777-6666-555555555555"
    env2_store.add_session(sid2, prize_pool=1000)
    clock2 = FakeClock()
    env2_store.clock = clock2
    eng2 = sm.V2SessionEngine(
        session_id=sid2, guild_id=GID, channel_id=CID, owner_id=OID,
        plan=sm.build_session_plan([q], config=make_config()),
        config=make_config(), revision_id=7,
        renderer=FakeRenderer(clock2), gate=FakeGate(),
        channel_control=FakeChannelControl(), store=env2_store,
        v2store=FakeV2Store(), mono=clock2.monotonic, wall=clock2.time)
    t2 = asyncio.ensure_future(eng2.run())
    assert await wait_for(lambda: eng2.current and eng2.current[0].published)
    eng2.submit_answer(1, "paris", source="automod")
    await asyncio.sleep(0.2)
    clock2.advance(31.0)
    await wait_for(lambda: t2.done(), timeout=8)
    assert len(env2_store.rewards) == 1
    assert env2_store.rewards[0]["amount"] == 1000
    assert env2_store.rewards[0]["grant_key"] == f"quiz:{sid2}:1"


@pytest.mark.asyncio
async def test_restart_recovery(env):
    # recover_session: in-flight playback failed, rounds cancelled,
    # unfinished session -> cancelled finalize.
    # сессия с 'published' playback и question_open round
    await env["v2store"].save_playback(
        session_id=SID, round_id="r1", revision_id=7,
        question_key="pkg#1", phase_state="published")
    env["store"].rounds["r1"] = {
        "id": "r1", "session_id": SID, "seq": 1, "state": "question_open",
        "deadline_wall": env["clock"].wall + 30,
        "automod_generation": 1, "closed_at": None}
    env["store"].sessions[SID]["state"] = "question_open"
    report = await sm.recover_session(SID, store=env["store"],
                                      v2store=env["v2store"])
    assert report["playback_failed"] == 1
    assert report["rounds_cancelled"] == 1
    assert env["v2store"].playback[(SID, "r1")]["phase_state"] == "failed"
    assert env["store"].rounds["r1"]["state"] == "cancelled"
    assert env["store"].sessions[SID]["state"] == "cancelled"


@pytest.mark.asyncio
async def test_recovery_finished_session_finalizes(env):
    env["store"].sessions[SID]["state"] = "finished"
    env["store"].sessions[SID]["prize_pool"] = 0
    # одна запись ответа для stats
    env["store"].answers[(SID, "r9", 1)] = {
        "session_id": SID, "round_id": "r9", "user_id": 1,
        "answer_source": "automod", "score": 500, "elapsed_ms": 100,
        "matched_answer": "paris"}
    report = await sm.recover_session(SID, store=env["store"],
                                      v2store=env["v2store"])
    assert report["finalized"] is True
    assert env["store"].sessions[SID]["state"] == "finished"
    assert env["store"].stats_applied  # stats применены идемпотентно


@pytest.mark.asyncio
async def test_preflight_requires_gate_and_renderer(env):
    q = make_question()
    plan = sm.build_session_plan([q], config=make_config())
    # без gate -> PreflightFailed -> failed session
    eng = sm.V2SessionEngine(
        session_id=SID, guild_id=GID, channel_id=CID, owner_id=OID,
        plan=plan, config=make_config(), renderer=env["renderer"],
        gate=None, channel_control=env["cc"], store=env["store"],
        v2store=env["v2store"], mono=env["clock"].monotonic,
        wall=env["clock"].time)
    task = asyncio.ensure_future(eng.run())
    assert await wait_for(lambda: task.done(), timeout=5)
    assert eng.state == "failed"
    assert "answer_gate_required" in (eng.error or "")


# ------------------------------------------------------- hardening (P0/P1)


@pytest.mark.asyncio
async def test_single_message_one_publish_per_question(env):
    """Single-message модель: весь QUESTION-контент вопроса —
    ОДИН render plan (merged=True), ОДНА публикация. Никаких
    последовательных шагов/частей в публичном интерфейсе —
    playback-длительность входит в answer window."""
    items = (
        c.ContentItem(kind=c.ItemKind.TEXT, value="stage1"),
        c.ContentItem(kind=c.ItemKind.VIDEO, value="v1",
                      duration_ms=2000),
        c.ContentItem(kind=c.ItemKind.TEXT, value="stage3"),
        c.ContentItem(kind=c.ItemKind.AUDIO, value="a1",
                      duration_ms=1500),
    )
    q = make_question(items=items)
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    rq = eng.current[0]

    def q_steps():
        return [r for r in env["renderer"].requests
                if r.kind == "phase"
                and r.plan.phase == c.PhaseKind.QUESTION]

    # Ровно один publish вопроса; plan merged и содержит ВСЕ items.
    assert len(q_steps()) == 1
    plan = q_steps()[0].plan
    assert plan.extra.get("single_message") is True
    assert plan.step_index == 0
    assert plan.steps_total == 1
    assert len(plan.items) == len(items)
    # Окно открылось сразу; playback (max 2000ms) внутри window.
    assert rq.db_open
    env["clock"].advance(31.0)
    assert await wait_for(lambda: task.done(), timeout=8)


@pytest.mark.asyncio
async def test_multi_pack_revision_binding(env):
    """P0.6: одна сессия из двух пакетов — per-question pack_id/
    revision_id в playback journal; нет self.revision_id or 0."""
    q1 = make_question("pkA#1", ordinal=1)
    q2 = make_question("pkB#1", ordinal=1, aliases=("london",),
                       text="Capital of UK?")
    env["v2store"].revisions[8] = {"pack_id": 2}
    cfg = make_config()
    plan = sm.build_session_plan(
        [q1, q2], config=cfg,
        question_pins={"pkA#1": (1, 7), "pkB#1": (2, 8)})
    assert plan.questions[0].pack_id == 1
    assert plan.questions[0].revision_id == 7
    assert plan.questions[1].pack_id == 2
    assert plan.questions[1].revision_id == 8
    eng = sm.V2SessionEngine(
        session_id=SID, guild_id=GID, channel_id=CID, owner_id=OID,
        plan=plan, config=cfg, revision_id=None,
        revision_pins={1: 7, 2: 8},
        renderer=env["renderer"], gate=env["gate"],
        channel_control=env["cc"], store=env["store"],
        v2store=env["v2store"], mono=env["clock"].monotonic,
        wall=env["clock"].time)
    task = asyncio.ensure_future(eng.run())
    # Ждём ОТКРЫТИЯ окна q1 (db_open), иначе advance перескочит
    # дедлайн, который ещё не выставлен.
    assert await wait_for(
        lambda: eng.current and eng.current[0].db_open, timeout=8)
    # Окно q1 (30s) -> close/reveal -> q2 publish (intermission=0
    # в test config).
    env["clock"].advance(35.0)
    # Ждём ОТКРЫТИЯ окна q2 — playback-запись появляется раньше
    # (на 'publishing'), ориентироваться нужно на db_open.
    assert await wait_for(
        lambda: eng.current
        and eng.current[0].plan.question.question_key == "pkB#1"
        and eng.current[0].db_open,
        timeout=8)
    # Окно q2 (30s) -> финал.
    env["clock"].advance(35.0)
    assert await wait_for(lambda: task.done(), timeout=8)
    revs = {v["question_key"]: v["revision_id"]
            for v in env["v2store"].playback.values()}
    assert revs.get("pkA#1") == 7
    assert revs.get("pkB#1") == 8
    # pins записаны per-pack
    assert env["v2store"].pins[(SID, 1)] == 7
    assert env["v2store"].pins[(SID, 2)] == 8


@pytest.mark.asyncio
async def test_gate_confirm_blocked_exception_rejects(env):
    """P0.4: confirm_blocked exception/False — ответ НЕ засчитывается
    (fail closed, никакого ok=True по умолчанию)."""
    q = make_question()
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)

    async def boom(handle, *, user_id, content, matched):
        raise RuntimeError("automod down")

    env["gate"].confirm_blocked = boom
    eng.submit_answer(1, "paris", source="automod")
    eng.submit_answer(2, "paris", source="admin")   # silent path ок
    await asyncio.sleep(0.3)
    rows = {a["user_id"]: a for a in env["store"].answers.values()}
    assert set(rows) == {2}
    env["clock"].advance(31.0)
    assert await wait_for(lambda: task.done(), timeout=8)


@pytest.mark.asyncio
async def test_restrict_user_failure_safety_abort(env):
    """P0.4/P0.5: restrict_user False -> retry -> не подтверждено ->
    safety abort (сессия не завершается успешно)."""
    q = make_question()
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)

    async def deny(handle, *, user_id, release_at):
        return False

    env["gate"].restrict_user = deny
    eng.submit_answer(1, "paris", source="automod")
    assert await wait_for(lambda: eng.stop_event.is_set(), timeout=8)
    await wait_for(lambda: task.done(), timeout=8)
    assert eng.stop_reason == "safety_abort"
    assert env["store"].sessions[SID]["state"] in \
        {"cancelled", "failed"}


@pytest.mark.asyncio
async def test_settle_uses_received_at_not_processing_time(env):
    """P0.8: ответ, полученный ДО дедлайна, засчитывается даже если
    обработан после; stale (до publish) и late (после deadline)
    по received_at — отсекаются."""
    q = make_question()
    eng = make_engine(env, [q])
    # НЕ запускаем run — собираем RuntimeQuestion вручную.
    qp = eng.plan.questions[0]
    assert qp.usable
    await eng.store.create_round(
        round_id=qp.round_id, session_id=SID, seq=qp.seq,
        question_id=None)
    rnd = env["store"].rounds[qp.round_id]
    rnd["state"] = "question_open"
    rnd["deadline_wall"] = env["clock"].wall + 30.0
    rnd["automod_generation"] = 1
    rq = sm.RuntimeQuestion(plan=qp)
    rq.publish_wall = env["clock"].wall
    rq.publish_mono = env["clock"].mono
    rq.open_wall = rq.publish_wall
    rq.open_mono = rq.publish_mono
    rq.accept_wall = rq.publish_wall
    rq.accept_mono = rq.publish_mono
    rq.deadline_wall = rq.publish_wall + 30.0
    rq.deadline_mono = rq.publish_mono + 30.0
    rq.published = rq.db_open = True
    eng.current = [rq]
    # legits: received до deadline — считаем, даже если "обработка"
    # происходит после deadline (monotonic clock уже дальше).
    eng._mono = lambda: rq.deadline_mono + 100.0
    eng._wall = lambda: rq.deadline_wall + 100.0
    legit = sm.AnswerSubmission(
        user_id=1, content="paris", source="admin",
        received_wall=rq.deadline_wall - 0.5,
        received_mono=rq.deadline_mono - 0.5)
    stale = sm.AnswerSubmission(
        user_id=2, content="paris", source="admin",
        received_wall=rq.publish_wall - 1.0,
        received_mono=rq.publish_mono - 1.0)
    late = sm.AnswerSubmission(
        user_id=3, content="paris", source="admin",
        received_wall=rq.deadline_wall + 1.0,
        received_mono=rq.deadline_mono + 1.0)
    await eng._settle_answer(rq, legit)
    await eng._settle_answer(rq, stale)
    await eng._settle_answer(rq, late)
    rows = {a["user_id"] for a in env["store"].answers.values()}
    assert rows == {1}


@pytest.mark.asyncio
async def test_answer_reveal_only_without_answer_phase(env):
    """P1: вопрос без ANSWER-фазы — обязательный reveal-only шаг
    публикуется post-close с правильным ответом в plan.reveal."""
    q = make_question()   # только QUESTION-фаза
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    env["clock"].advance(31.0)
    assert await wait_for(lambda: task.done(), timeout=8)
    reveals = [r for r in env["renderer"].requests
               if r.kind == "phase" and r.plan is not None
               and r.plan.phase == c.PhaseKind.ANSWER]
    assert reveals, "reveal-only ANSWER step не опубликован"
    plan = reveals[0].plan
    assert plan.reveal is not None
    assert plan.reveal.display_text == "paris"
    assert plan.extra.get("reveal_only") is True




@pytest.mark.asyncio
async def test_question_result_and_empty_final_leaderboard(env):
    """P1: результаты вопроса с очками + финальный рейтинг даже
    при нуле ответов."""
    q = make_question()
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    env["clock"].advance(31.0)   # без ответов -> финал с 0 correct
    assert await wait_for(lambda: task.done(), timeout=8)
    # Single-message reveal: отдельных kind="result" карточек нет —
    # scorer-строки folded в ANSWER-phase publish.
    results = [r for r in env["renderer"].requests if r.kind == "result"]
    assert not results
    reveals = [r for r in env["renderer"].requests
               if r.kind == "phase"
               and r.plan.phase == c.PhaseKind.ANSWER]
    assert reveals
    reveal_text = "\n".join(
        str(it.value) for it in reveals[-1].plan.items
        if it.kind == c.ItemKind.TEXT)
    assert "ответов не было" in reveal_text
    finals = [r for r in env["renderer"].requests
              if r.kind == "leaderboard"]
    assert finals and "Пока никто не ответил" in finals[-1].text


@pytest.mark.asyncio
async def test_stats_failure_blocks_finalize(env):
    """P1: failed stats persistence — finalize_session_state НЕ
    вызывается (recovery доведёт идемпотентно)."""
    q = make_question()

    async def boom(*a, **kw):
        raise RuntimeError("stats db down")

    env["store"].apply_session_stats = boom
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    eng.submit_answer(1, "paris", source="admin")
    await asyncio.sleep(0.3)
    env["clock"].advance(31.0)
    assert await wait_for(lambda: task.done(), timeout=8)
    assert env["store"].finalized == []
    assert "persist_failed" in (eng.error or "")


@pytest.mark.asyncio
async def test_already_played_question_not_consumed(env):
    """P1 durable anti-repeat: question_key со state='done' в
    playback этой сессии пропускается как already_played."""
    q = make_question()
    await env["v2store"].save_playback(
        session_id=SID, round_id="old-r", revision_id=7,
        question_key="pkg#1", phase_state="done")
    eng, task = await run_engine(env, [q])
    assert await wait_for(lambda: task.done(), timeout=8)
    assert eng.state == "finished"
    assert not env["store"].rounds          # раунд не создавался
    assert any(s["reason"] == "already_played" for s in eng.skipped)


@pytest.mark.asyncio
async def test_publish_circuit_breaker_stops_session(env):
    """Regression (live E2E P0): системный publish-сбой (renderer
    падает на каждом phase-шаге) не должен прожигать весь список —
    после PUBLISH_FAIL_BREAKER подряд сессия безопасно останавливается,
    cleanup подтверждён, остальные вопросы не потребляются."""
    qs = [make_question(key=f"pkg#{i}", ordinal=i, text=f"Q{i}?")
          for i in range(1, 5)]
    env["renderer"].fail_pred = lambda r: r.kind == "phase"
    eng, task = await run_engine(env, qs)
    assert await wait_for(lambda: task.done(), timeout=10)
    assert eng.state == "failed"
    assert eng.stop_reason == "safety_abort"
    assert eng._publish_fail_streak == sm.PUBLISH_FAIL_BREAKER
    # Gate открывался ровно для 2 вопросов — Q3/Q4 не потреблены.
    assert len(env["gate"].opened) == sm.PUBLISH_FAIL_BREAKER
    assert len(env["store"].rounds) == sm.PUBLISH_FAIL_BREAKER
    # Channel control восстановлен (slowmode не остался на 0).
    assert env["cc"].restore_calls >= 1


@pytest.mark.asyncio
async def test_diagnose_unblocked_answer_logs_coverage_miss(env, caplog):
    """Shadow matcher: on_message доставляет только НЕзаблокированные
    сообщения. Верный ответ в открытом окне -> automod_coverage_miss
    (без контента ответа, без начисления)."""
    import logging as _logging

    q = make_question(aliases=("Нота Ля", "nota lia"))
    eng = make_engine(env, [q])
    qp = eng.plan.questions[0]
    await eng.store.create_round(
        round_id=qp.round_id, session_id=SID, seq=qp.seq,
        question_id=None)
    rq = sm.RuntimeQuestion(plan=qp)
    rq.publish_wall = env["clock"].wall
    rq.publish_mono = env["clock"].mono
    rq.open_wall = rq.publish_wall
    rq.open_mono = rq.publish_mono
    rq.accept_wall = rq.publish_wall
    rq.accept_mono = rq.publish_mono
    rq.deadline_wall = rq.publish_wall + 30.0
    rq.deadline_mono = rq.publish_mono + 30.0
    rq.published = rq.db_open = True
    rq.gate = SimpleNamespace(meta={"generation": 1})
    eng.current = [rq]

    with caplog.at_level(_logging.INFO, logger="services.quiz_time.v2.session"):
        # Верный ответ внутри окна -> miss логируется.
        eng.diagnose_unblocked_answer(
            42, "нота ля", message_id=111,
            received_wall=rq.publish_wall + 5.0)
        # Тот же user/round повторно — не дублируем.
        eng.diagnose_unblocked_answer(
            42, "НОТА-ЛЯ", message_id=112,
            received_wall=rq.publish_wall + 6.0)
        # Неверный ответ и ответ вне окна — молчим.
        eng.diagnose_unblocked_answer(
            43, "что-то другое", message_id=113,
            received_wall=rq.publish_wall + 7.0)
        eng.diagnose_unblocked_answer(
            44, "нота ля", message_id=114,
            received_wall=rq.deadline_wall + 5.0)
    misses = [r for r in caplog.records
              if "automod_coverage_miss" in r.getMessage()]
    assert len(misses) == 1
    msg = misses[0].getMessage()
    assert "session=" in msg and "question=" in msg
    assert "generation=1" in msg and "message_id=111" in msg
    assert "нота" not in msg.lower() or "Нота" not in msg  # без контента
    # Начислений не было.
    assert not any(e.kind == "answer_accepted" for e in eng.event_log)
    assert any(e.kind == "automod_coverage_miss" for e in eng.event_log)


@pytest.mark.asyncio
async def test_preflight_failure_releases_and_surfaces_diagnostic(env):
    """P0 hotfix: AutoMod exempt-overflow в preflight -> сессия failed,
    engine.error содержит реальную причину (для actionable ephemeral),
    gate.open_round не вызывался (orphan AutoMod rules невозможны —
    правила создаются только после успешного preflight), а
    selection.finalize освобождает question reservations."""
    class _Sel:
        def __init__(self):
            self.finalized: list[str | None] = []

        async def finalize(self, *, reason=None, **kw):
            self.finalized.append(reason)

    sel = _Sel()

    async def _boom(*, guild_id, channel_id, questions):
        raise c.PreflightFailed(
            "cannot_isolate_channel:need_1023_exemptions_max_50")

    env["gate"].preflight = _boom
    eng, task = await run_engine(
        env, [make_question()], selection=sel,
        config=make_config(require_answer_gate=True))
    assert await wait_for(lambda: task.done(), timeout=5)
    assert eng.state == "failed"
    assert "exemptions" in (eng.error or "")
    # Ни одного open_round -> ни одного AutoMod rule не создано.
    assert env["gate"].opened == []
    # Reservations освобождены через selection.finalize.
    assert sel.finalized, "selection.finalize не вызван"


# ------------------------------------------------------- quiztest mode


@pytest.mark.asyncio
async def test_quiztest_mode_skips_stats_and_rewards(env):
    """quiztest: test_mode engine — apply_session_stats и
    record_reward не вызываются даже при правильных ответах;
    сессия финализируется штатно."""
    q = make_question()
    eng, task = await run_engine(env, [q], test_mode=True)
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    eng.submit_answer(1, "paris", source="admin")
    await asyncio.sleep(0.3)
    env["clock"].advance(31.0)
    assert await wait_for(lambda: task.done(), timeout=8)
    assert eng.state == "finished"
    assert env["store"].stats_applied == []
    assert env["store"].rewards == []
    assert env["store"].finalized  # терминальный переход выполнен


@pytest.mark.asyncio
async def test_quiztest_preview_hook_fires_once_per_question(env):
    """preview_hook вызывается ровно один раз при переходе вопроса
    в published; исключение внутри hook'а не ломает сессию."""
    seen: list[str] = []

    async def hook(rq):
        seen.append(rq.plan.question.question_key)

    eng, task = await run_engine(env, [make_question()],
                                 preview_hook=hook)
    assert await wait_for(lambda: eng.current and eng.current[0].published)
    await asyncio.sleep(0.2)
    assert seen == ["pkg#1"]
    env["clock"].advance(31.0)
    assert await wait_for(lambda: task.done(), timeout=8)

    # Upfront publish-confirm повторно не вызывает hook.
    assert seen == ["pkg#1"]


@pytest.mark.asyncio
async def test_quiztest_preview_hook_failure_is_swallowed(env):
    """Ошибка preview hook'а логируется и глотается — сессия
    продолжается (preview никогда не влияет на квиз)."""
    async def boom(rq):
        raise RuntimeError("discord down")

    eng = make_engine(env, [make_question()], preview_hook=boom)
    rq = SimpleNamespace(plan=SimpleNamespace(question=None))
    await eng._safe_preview(rq)  # не должно кинуть
    eng.preview_hook = None
    await eng._safe_preview(rq)  # no-op


@pytest.mark.asyncio
async def test_quiztest_history_cleanup_only_in_test_mode(env):
    """_cleanup_test_history удаляет history-строки сессии только
    при test_mode + наличии selection runtime."""
    class _SelStore:
        def __init__(self):
            self.deleted: list[str] = []

        async def delete_history_for_session(self, sid):
            self.deleted.append(sid)
            return 1

    class _Sel:
        def __init__(self):
            self.store = _SelStore()

        async def finalize(self, **kw):
            return None

    eng = make_engine(env, [make_question()], test_mode=True)
    sel = _Sel()
    eng.selection = sel
    await eng._cleanup_test_history()
    assert sel.store.deleted == [SID]

    eng2 = make_engine(env, [make_question()])
    sel2 = _Sel()
    eng2.selection = sel2
    await eng2._cleanup_test_history()
    assert sel2.store.deleted == []  # обычная сессия — no-op

    eng3 = make_engine(env, [make_question()], test_mode=True)
    await eng3._cleanup_test_history()  # selection=None — no-op


@pytest.mark.asyncio
async def test_recovery_test_mode_skips_stats_and_cleans_history(
        env, monkeypatch):
    """recover_session для test_mode-сессии: stats/rewards не
    применяются, history-строки удаляются, сессия финализируется."""
    deleted: list[str] = []

    async def fake_delete(sid):
        deleted.append(sid)

    monkeypatch.setattr(sm, "_delete_test_history", fake_delete)
    env["store"].sessions[SID]["state"] = "finished"
    env["store"].sessions[SID]["config"] = {"test_mode": True}
    env["store"].sessions[SID]["prize_pool"] = 500
    env["store"].answers[(SID, "r9", 1)] = {
        "session_id": SID, "round_id": "r9", "user_id": 1,
        "answer_source": "automod", "score": 500, "elapsed_ms": 100,
        "matched_answer": "paris"}
    report = await sm.recover_session(SID, store=env["store"],
                                      v2store=env["v2store"])
    assert report["finalized"] is True
    assert env["store"].stats_applied == []
    assert env["store"].rewards == []
    assert deleted == [SID]
