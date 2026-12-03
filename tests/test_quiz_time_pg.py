"""PG-интеграция Quiz Time store: импорт пакета, anti-repeat,
идемпотентные ответы/награды, restriction ledger, automod state."""
from __future__ import annotations

import asyncio
import contextlib
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage.quiz_time_store import QuizTimeStore


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_quiz_time")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def store(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    prev_url = dbmod.DATABASE_URL
    prev_pool = dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    s = QuizTimeStore()
    async with pool.acquire() as conn:
        await conn.execute(QuizTimeStore.__init__.__globals__ and __import__(
            "storage.quiz_time_store", fromlist=["DDL"]).DDL)
        for t in (
            "quiz_answers", "quiz_rounds", "quiz_sessions",
            "quiz_restrictions", "quiz_automod_state",
            "quiz_question_history", "quiz_player_stats",
            "quiz_reward_ledger", "quiz_questions", "quiz_packs"):
            with contextlib.suppress(Exception):
                await conn.execute(f"DELETE FROM {t}")
    try:
        yield s
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        await pool.close()


def _pack():
    q = SimpleNamespace(
        ordinal=1, round_name="R", theme_name="T", question_type="text",
        text="2+2?", right_answers=["4"], wrong_answers=["5"],
        cost=None, comments="", showman_comments="", sources=[],
        media=[], fingerprint="fp1", image_phash=None,
        status="active", exclude_reason=None)
    return SimpleNamespace(
        name="PG Pack", version=4, package_id="pg", language="ru",
        difficulty=None, publisher="", restriction="", date="",
        authors=[], sources=[], comments="", tags=[],
        questions=[q], media_files={}, zip_sha256="sha", zip_size=1,
        warnings=[])


@pytest.mark.asyncio
async def test_pack_import_candidate_and_history(store):
    pack_id = await store.import_pack(
        _pack(), guild_id=1, zip_path="p.zip", media_dir="m")
    assert pack_id > 0
    packs = await store.list_packs(guild_id=1)
    assert packs and packs[0]["name"] == "PG Pack"

    qs = await store.list_questions(pack_id)
    assert len(qs) == 1 and qs[0]["status"] == "active"

    # Кандидаты только из approved-пакетов.
    assert await store.candidate_questions(1) == []
    await store.set_pack_status(pack_id, "approved")
    candidates = await store.candidate_questions(1)
    assert candidates and candidates[0]["id"] == qs[0]["id"]

    sid = str(uuid4())
    rid = str(uuid4())
    await store.create_session(
        session_id=sid, guild_id=1, channel_id=10, owner_id=99,
        config={"question_seconds": 30}, pack_ids=[pack_id],
        topic_filter=[], question_count=1, prize_pool=300)
    await store.create_round(
        round_id=rid, session_id=sid, seq=1,
        question_id=qs[0]["id"])
    await store.mark_question_shown(qs[0]["id"], sid, rid)

    shown = await store.recently_shown_question_ids(days=30)
    assert qs[0]["id"] in shown
    rounds = await store.session_rounds(sid)
    assert rounds and str(rounds[0]["id"]) == rid


@pytest.mark.asyncio
async def test_answers_idempotent_scores_rewards_restrictions(store):
    pack_id = await store.import_pack(
        _pack(), guild_id=2, zip_path="p2.zip", media_dir="m2")
    await store.set_pack_status(pack_id, "approved")
    q = (await store.list_questions(pack_id))[0]
    sid = str(uuid4())
    rid = str(uuid4())
    await store.create_session(
        session_id=sid, guild_id=2, channel_id=20, owner_id=98,
        config={}, pack_ids=[pack_id], topic_filter=[],
        question_count=1, prize_pool=300)
    await store.create_round(
        round_id=rid, session_id=sid, seq=1, question_id=q["id"])
    # Атомарный settlement требует открытого раунда с дедлайном и
    # generation fencing — выставляем как в _open_round.
    await store.update_round(
        rid, state="question_open", opened_at=datetime.now(UTC),
        deadline_at=datetime.now(UTC) + timedelta(seconds=60),
        automod_generation=1)

    a1 = await store.record_answer(
        session_id=sid, round_id=rid, user_id=1001,
        answer_source="automod", score=900, elapsed_ms=3000,
        matched_answer="4", received_at=time.time())
    assert a1 is not None
    # Повторное событие того же игрока не даёт вторую запись/очки.
    a1_dup = await store.record_answer(
        session_id=sid, round_id=rid, user_id=1001,
        answer_source="automod", score=900, elapsed_ms=3000,
        matched_answer="4", received_at=time.time())
    assert a1_dup is None
    a2 = await store.record_answer(
        session_id=sid, round_id=rid, user_id=1002,
        answer_source="admin", score=700, elapsed_ms=9000,
        matched_answer="4", received_at=time.time())
    assert a2 is not None

    answers = await store.answers_for_round(rid)
    assert [a["user_id"] for a in answers] == [1001, 1002]
    scores = await store.session_scores(sid)
    assert scores[0]["user_id"] == 1001
    assert scores[0]["total_score"] == 900

    # Reward ledger: grant_key PK, claim lease, complete once.
    key = f"quiz:{sid}:1001"
    r1 = await store.record_reward(
        grant_key=key, session_id=sid, guild_id=2, user_id=1001,
        amount=150, rank=1)
    assert r1 and r1["status"] == "pending"
    r2 = await store.record_reward(
        grant_key=key, session_id=sid, guild_id=2, user_id=1001,
        amount=999, rank=1)
    assert r2["amount"] == 150  # конфликт не перезаписывает

    claimed = await store.claim_reward(key, lease_seconds=60)
    assert claimed and claimed["attempts"] == 1
    assert await store.claim_reward(key, lease_seconds=60) is None
    assert await store.complete_reward(key, attempts=1)
    assert not await store.complete_reward(key, attempts=1)

    # Restrictions ledger lifecycle.
    release_at = datetime.now(UTC) + timedelta(seconds=30)
    rid_row = await store.add_restriction(
        guild_id=2, channel_id=20, user_id=1001, session_id=sid,
        round_id=rid, original_send_messages=None,
        release_after=release_at)
    assert rid_row > 0
    await store.mark_restriction_applied(rid_row)
    pending = await store.pending_release_restrictions(session_id=sid)
    assert any(r["id"] == rid_row for r in pending)
    await store.mark_restriction_released(rid_row)
    assert not any(r["id"] == rid_row
                   for r in await store.pending_release_restrictions())

    # AutoMod state + player stats + public lists.
    st = await store.upsert_automod_state(
        session_id=sid, round_id=rid, guild_id=2, channel_id=20,
        rule_id=555, generation=1, patterns=["(?i)\\b4\\b"],
        status="active")
    assert st > 0
    await store.update_automod_state(st, status="disabled")
    assert await store.active_automod_states(guild_id=2) == []

    await store.upsert_player_stats(2, 1001, 900, 1, 3000, False)
    await store.upsert_player_stats(2, 1001, 100, 1, 5000, False)
    stats = await store.player_stats(2, 1001)
    assert stats["total_score"] == 1000
    assert stats["correct_count"] == 2
    top = await store.top_players(2, limit=5)
    assert top and top[0]["user_id"] == 1001

    await store.update_session(sid, state="finished",
                               finished_at=datetime.now(UTC))
    recent = await store.recent_sessions(2, limit=5)
    assert recent and str(recent[0]["id"]) == sid


@pytest.mark.asyncio
async def test_record_answer_atomic_fencing(store):
    """P0.4: settlement отклоняет ответы после дедлайна, закрытия,
    аннулирования и в терминальной сессии — атомарно в одном INSERT."""
    pack_id = await store.import_pack(
        _pack(), guild_id=3, zip_path="p3.zip", media_dir="m3")
    await store.set_pack_status(pack_id, "approved")
    q = (await store.list_questions(pack_id))[0]
    sid = str(uuid4())
    rid = str(uuid4())
    await store.create_session(
        session_id=sid, guild_id=3, channel_id=30, owner_id=97,
        config={}, pack_ids=[pack_id], topic_filter=[],
        question_count=1, prize_pool=100)
    await store.create_round(
        round_id=rid, session_id=sid, seq=1, question_id=q["id"])

    # Раунд ещё prepared — ответ не принимается.
    assert await store.record_answer(
        session_id=sid, round_id=rid, user_id=1, answer_source="automod",
        score=10, elapsed_ms=1, matched_answer="4", received_at=time.time()) is None

    await store.update_round(
        rid, state="question_open", opened_at=datetime.now(UTC),
        deadline_at=datetime.now(UTC) + timedelta(seconds=60),
        automod_generation=1)
    assert await store.record_answer(
        session_id=sid, round_id=rid, user_id=1, answer_source="automod",
        score=10, elapsed_ms=1, matched_answer="4", received_at=time.time()) is not None

    # Дедлайн в прошлом — отказ.
    await store.update_round(
        rid, deadline_at=datetime.now(UTC) - timedelta(seconds=1))
    assert await store.record_answer(
        session_id=sid, round_id=rid, user_id=2, answer_source="automod",
        score=10, elapsed_ms=1, matched_answer="4", received_at=time.time()) is None
    await store.update_round(
        rid, deadline_at=datetime.now(UTC) + timedelta(seconds=60))

    # Закрытие (closed_at) — отказ.
    await store.update_round(rid, closed_at=datetime.now(UTC))
    assert await store.record_answer(
        session_id=sid, round_id=rid, user_id=3, answer_source="automod",
        score=10, elapsed_ms=1, matched_answer="4", received_at=time.time()) is None
    await store.update_round(rid, closed_at=None)

    # Аннулирование — отказ и для новых, и состояние cancelled.
    await store.annul_round(rid)
    assert await store.record_answer(
        session_id=sid, round_id=rid, user_id=4, answer_source="automod",
        score=10, elapsed_ms=1, matched_answer="4", received_at=time.time()) is None

    # Терминальная сессия — отказ.
    sid2 = str(uuid4())
    rid2 = str(uuid4())
    await store.create_session(
        session_id=sid2, guild_id=3, channel_id=30, owner_id=97,
        config={}, pack_ids=[pack_id], topic_filter=[],
        question_count=1, prize_pool=100)
    await store.create_round(
        round_id=rid2, session_id=sid2, seq=1, question_id=q["id"])
    await store.update_round(
        rid2, state="question_open", opened_at=datetime.now(UTC),
        deadline_at=datetime.now(UTC) + timedelta(seconds=60),
        automod_generation=1)
    await store.update_session(sid2, state="cancelled")
    assert await store.record_answer(
        session_id=sid2, round_id=rid2, user_id=5, answer_source="automod",
        score=10, elapsed_ms=1, matched_answer="4", received_at=time.time()) is None


@pytest.mark.asyncio
async def test_settlement_close_serialization(store):
    """P0.3: record_answer и begin_round_close сериализованы общим
    advisory lock — ответ либо попадает в snapshot до closing, либо
    отклоняется. Реальные конкурентные соединения через пул."""
    pack_id = await store.import_pack(
        _pack(), guild_id=4, zip_path="p4.zip", media_dir="m4")
    await store.set_pack_status(pack_id, "approved")
    q = (await store.list_questions(pack_id))[0]
    sid = str(uuid4())
    rid = str(uuid4())
    await store.create_session(
        session_id=sid, guild_id=4, channel_id=40, owner_id=96,
        config={}, pack_ids=[pack_id], topic_filter=[],
        question_count=1, prize_pool=100)
    await store.create_round(
        round_id=rid, session_id=sid, seq=1, question_id=q["id"])
    await store.update_round(
        rid, state="question_open", opened_at=datetime.now(UTC),
        deadline_at=datetime.now(UTC) + timedelta(seconds=60),
        automod_generation=1)

    async def ans(uid: int):
        return await store.record_answer(
            session_id=sid, round_id=rid, user_id=uid,
            answer_source="automod", score=10, elapsed_ms=1,
            matched_answer="4", received_at=time.time())

    # Burst ответов одновременно с закрытием раунда.
    tasks = [asyncio.create_task(ans(3000 + i)) for i in range(10)]
    close_res = await store.begin_round_close(rid)
    results = await asyncio.gather(*tasks)
    assert close_res is True
    answers = await store.answers_for_round(rid)
    accepted = sum(1 for r in results if r is not None)
    # Инвариант: snapshot содержит ровно закоммиченные до closing ответы.
    assert len(answers) == accepted
    # После closing новые ответы отклоняются.
    assert await ans(3999) is None
    # begin_round_close идемпотентен: повторный вызов — False.
    assert await store.begin_round_close(rid) is False
    # annul_round под тем же lock: удаляет ответы и cancelled.
    await store.annul_round(rid)
    assert await store.answers_for_round(rid) == []
    row = await store.get_round(rid)
    assert row["state"] == "cancelled"


@pytest.mark.asyncio
async def test_finalize_stats_atomic_and_idempotent(store):
    """apply_session_stats: claim+upsert атомарны, повтор — False,
    sessions_needing_finalize находит finished без finalized_at."""
    sid = str(uuid4())
    await store.create_session(
        session_id=sid, guild_id=5, channel_id=50, owner_id=95,
        config={}, pack_ids=[], topic_filter=[],
        question_count=1, prize_pool=0)
    rows = [{"user_id": 5001, "total_score": 300, "correct_count": 1,
             "total_time_ms": 5000, "fastest_ms": 5000},
            {"user_id": 5002, "total_score": 200, "correct_count": 1,
             "total_time_ms": 9000, "fastest_ms": 9000}]
    assert await store.apply_session_stats(sid, 5, rows) is True
    # Повторное применение — False, счётчики не задваиваются.
    assert await store.apply_session_stats(sid, 5, rows) is False
    st = await store.player_stats(5, 5001)
    assert st["total_score"] == 300 and st["sessions_played"] == 1

    # finished без finalized_at → sessions_needing_finalize.
    await store.finalize_session_state(sid, cancelled=False)
    # finalized_at уже установлен — не должен попасть в список.
    assert all(str(s["id"]) != sid
               for s in await store.sessions_needing_finalize())
    # Отдельная finished-сессия без finalized_at — попадает.
    sid2 = str(uuid4())
    await store.create_session(
        session_id=sid2, guild_id=5, channel_id=50, owner_id=95,
        config={}, pack_ids=[], topic_filter=[],
        question_count=1, prize_pool=0)
    await store.update_session(sid2, state="finished")
    assert any(str(s["id"]) == sid2
               for s in await store.sessions_needing_finalize())


@pytest.mark.asyncio
async def test_session_lifecycle_jsonb_roundtrip(store):
    """Полный жизненный цикл сессии через реальный PostgreSQL.

    Регрессия на hotfix: JSONB-колонки (config/pack_ids/topic_filter,
    right_answers/media/...) возвращались str и роняли _run_session
    с ValueError на dict(config). Проверяем, что весь путь
    PostgreSQL -> runtime-потребители отдаёт list/dict.
    """
    pack_id = await store.import_pack(
        _pack(), guild_id=7, zip_path="p2.zip", media_dir="m2")
    questions = await store.list_questions(pack_id)
    q = questions[0]
    assert isinstance(q["right_answers"], list)
    assert q["right_answers"] == ["4"]
    assert isinstance(q["wrong_answers"], list)
    assert isinstance(q["sources"], list)
    assert isinstance(q["media"], list)

    sid = str(uuid4())
    config = {"question_ids": [int(q["id"])],
              "question_seconds": 30, "pause_seconds": 15,
              "prize_shares": [0.5, 0.3, 0.2]}
    await store.create_session(
        session_id=sid, guild_id=7, channel_id=70, owner_id=77,
        config=config, pack_ids=[pack_id], topic_filter=["trivia"],
        question_count=1, prize_pool=100)
    s = await store.get_session(sid)
    assert s["config"] == config
    assert s["pack_ids"] == [pack_id]
    assert s["topic_filter"] == ["trivia"]
    active = await store.active_session_for_guild(7)
    assert active is not None and str(active["id"]) == sid

    rid = str(uuid4())
    await store.create_round(round_id=rid, session_id=sid, seq=1,
                             question_id=int(q["id"]))
    await store.update_round(
        rid, state="question_open", opened_at=datetime.now(UTC),
        deadline_at=datetime.now(UTC) + timedelta(seconds=60),
        automod_generation=1)
    ans = await store.record_answer(
        session_id=sid, round_id=rid, user_id=9001,
        answer_source="admin", score=300, elapsed_ms=1200,
        matched_answer="4", received_at=time.time())
    assert ans is not None and ans["score"] == 300
    assert await store.begin_round_close(rid) is True
    assert await store.begin_round_close(rid) is False
    scores = await store.session_scores(sid)
    assert scores[0]["user_id"] == 9001

    await store.update_session(sid, state="finished")
    assert await store.finalize_session_state(sid, cancelled=False)
    assert not await store.finalize_session_state(sid, cancelled=False)
    rows = [{"user_id": 9001, "total_score": 300, "correct_count": 1,
             "total_time_ms": 1200, "fastest_ms": 1200}]
    assert await store.apply_session_stats(sid, 7, rows) is True
    assert await store.apply_session_stats(sid, 7, rows) is False
    # stats_applied уже выставлен — отдельный claim тоже False.
    assert not await store.claim_session_stats(sid)
    st = await store.player_stats(7, 9001)
    assert st["sessions_played"] == 1
