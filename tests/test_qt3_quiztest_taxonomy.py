"""QT3 — /quiztest category filter uses the SAME taxonomy as the
production custom mode (``/quiz start categories=...``).

Production bug class: quiztest filtered by ``quiz_taxonomy``
categories (``candidate.group`` / TOPICS category) while custom
selection filters by ``quiz_categories`` slugs — the same category
name could match different question sets, and categories like
``doramas``/``kpop`` silently diverged.

These tests use REAL ``VotePoolEntry`` objects and the REAL
``build_snapshot`` filter path (no mocked ``get_cog``/DB):
``load_vote_pool`` is faked at the host boundary only.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

import services.quiz_test_preview as QTP
from services.quiz_categories import question_categories
from services.quiz_taxonomy import question_ir_text
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import vote as V
from services.quiz_time.v2.selection import core as SC
from storage.quiz_time_v2_selection_store import fp_key

FP_VERSION = "qt2-fp/2"


def _qir(key: str, text: str, answer: str = "Ответ"):
    return C.QuestionIR(
        question_key=key, ordinal=1,
        phases=(
            C.Phase(kind=C.PhaseKind.QUESTION, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value=text),)),
            C.Phase(kind=C.PhaseKind.ANSWER, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value=answer),)),
        ),
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES,
                            aliases=(answer,)))


def _entry(i: int, *, cats: tuple[str, ...],
           topics: tuple[str, ...] = ()) -> V.VotePoolEntry:
    q = _qir(f"p1#{i}", text=f"Вопрос {i}?", answer=f"Ответ {i}")
    fp = f"{i:064x}"
    cand = SC.Candidate(
        question_key=q.question_key, pack_id=1, revision_id=10,
        ordinal=i, fingerprint=fp, fingerprint_version=FP_VERSION,
        unsupported_reason=None)
    return V.VotePoolEntry(
        question=q, pack_id=1, revision_id=10, candidate=cand,
        fp_key=fp_key(FP_VERSION, fp), topics=topics, playable=True,
        cats=cats)


class _FakeHost:
    def __init__(self, pool: V.VotePool) -> None:
        self._pool = pool
        self._root = Path(tempfile.mkdtemp(prefix="qt3test_"))

    async def load_vote_pool(self, *, pack_ids, revision_ids=None,
                             config=None):
        return self._pool

    def _asset_root(self):
        return self._root


def _pool(entries: list[V.VotePoolEntry]) -> V.VotePool:
    return V.VotePool(entries=entries, assets={},
                      question_pins={e.question.question_key:
                                     (e.pack_id, e.revision_id)
                                     for e in entries},
                      revision_pins={1: 10})


@pytest.fixture(autouse=True)
def _clear_pool_cache():
    QTP._POOL_CACHE.clear()
    yield
    QTP._POOL_CACHE.clear()


async def _snapshot(host: _FakeHost, **kw):
    args = {"owner_id": 1, "guild_id": 2, "channel_id": 3, "count": 10,
            "category": "", "topic": "", "pack_ids": [1],
            "collection": "", "mode": "custom"}
    args.update(kw)
    return await QTP.build_snapshot(host, **args)


@pytest.mark.asyncio
async def test_category_filter_uses_quiz_categories_slugs():
    """category='аниме' (русский алиас) резолвится в slug 'anime'
    и фильтрует по entry.cats — тем же множеством, что custom-режим."""
    pool = _pool([
        _entry(1, cats=("anime", "movies")),
        _entry(2, cats=("movies",)),
        _entry(3, cats=("kpop",)),
    ])
    sess = await _snapshot(_FakeHost(pool), category="аниме")
    keys = {it.entry.candidate.question_key for it in sess.items}
    assert keys == {"p1#1"}


@pytest.mark.asyncio
async def test_category_filter_kpop_slug():
    pool = _pool([
        _entry(1, cats=("anime",)),
        _entry(2, cats=("kpop", "music")),
    ])
    sess = await _snapshot(_FakeHost(pool), category="kpop")
    keys = {it.entry.candidate.question_key for it in sess.items}
    assert keys == {"p1#2"}


@pytest.mark.asyncio
async def test_category_filter_unknown_leaves_pool():
    """Неизвестная категория -> resolve_categories=[] -> фильтр
    не применяется (как в custom-режиме: cog валидирует раньше)."""
    pool = _pool([_entry(1, cats=("anime",)),
                  _entry(2, cats=("movies",))])
    sess = await _snapshot(_FakeHost(pool), category="no-such-cat")
    assert len(sess.items) == 2


@pytest.mark.asyncio
async def test_category_filter_empty_result():
    pool = _pool([_entry(1, cats=("movies",))])
    sess = await _snapshot(_FakeHost(pool), category="дорамы")
    assert sess.items == []


def test_entry_cats_classification_matches_custom_path():
    """Та же classify-функция, что load_revision_plan использует
    для custom categories=... — проверяем на QuestionIR-тексте."""
    q = _qir("p1#9", text="Угадай персонажа аниме по кадру")
    flat = {"question_key": q.question_key,
            "text": question_ir_text(q),
            "theme_name": q.theme_name or "",
            "round_name": q.round_name or ""}
    c = question_categories(flat, ["аниме"])
    assert "anime" in c["cats"]


# ------------------------------------------------- _preflight_ru


def test_preflight_ru_empty_plan_causes():
    from cogs.quiz_time import _preflight_ru
    base = ("empty_playable_plan:cause=filter_no_playable;"
            "count=30;filters=categories=anime;"
            "packs=[p1:tot=200,match=30,play=150]")
    msg = _preflight_ru(base)
    assert "прошёл проверку контента" in msg
    assert "filter_no_playable" in msg
    assert "packs=[" not in msg  # технические детали не утекают

    msg = _preflight_ru(
        "empty_playable_plan:cause=empty_filter_match;count=30")
    assert "категориям/коллекциям" in msg

    msg = _preflight_ru(
        "empty_playable_plan:cause=selection_blocked:history=240")
    assert "недавно были в игре" in msg

    msg = _preflight_ru("empty_playable_plan:vote_pool_empty p1:0")
    assert "нет доступных вопросов" in msg


def test_preflight_ru_other_reasons():
    from cogs.quiz_time import _preflight_ru
    assert "коллекциям" in _preflight_ru("collection_pool_empty:x")
    assert "ограничения канала" in _preflight_ru(
        "channel_permissions_unsafe:target_unresolved")
    # Русский хвост сохраняется как есть.
    assert "mode=custom" in _preflight_ru(
        "mode_random_no_filters: используйте mode=custom")
    # Незнакомая причина — безопасный fallback с кодом.
    msg = _preflight_ru("some_internal_error:detail")
    assert "some_internal_error" in msg
