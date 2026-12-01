"""PG-интеграция memory_quiz (EVENT EXTENSION CONTRACT v1).

Реальный PostgreSQL (pgserver + asyncpg):
- config с sequence/answer/started_ts переживает JSONB round-trip;
- восстановление активной игры после «рестарта» (list_active →
  config → public_payload concealed, validate_action работает);
- first-correct гонка: patch_actions must_absent=['winner'] —
  ровно один победитель;
- settle ровно один раз, outcome через spec.compute_outcome;
- conceal_failed → no_winner без выплаты.
"""

from __future__ import annotations

import asyncio
import json
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")

from services import event_types  # noqa: E402
from services.event_types import ActionContext  # noqa: E402
from services.event_types import memory_quiz as mq  # noqa: E402
from storage import event_store as es  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_registry():
    event_types.reset_for_tests()
    # reset_for_tests очищает и _discovered — модуль уже в
    # sys.modules, поэтому регистрируем SPEC вручную.
    event_types.register(mq.SPEC)
    yield
    event_types.reset_for_tests()


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_memquiz")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pool(pg_uri):
    p = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    yield p
    await p.close()


@pytest_asyncio.fixture
async def event_db(pool, monkeypatch):
    import storage.db as dbmod
    async with pool.acquire() as conn:
        await conn.execute(es.DDL)
        await conn.execute(es.INDEX_DDL)
        await conn.execute(es.CHANNEL_DDL)
        for t in ("spontaneous_events", "event_channel_state"):
            try:
                await conn.execute(f"DELETE FROM {t}")
            except Exception:
                pass
    prev = dbmod._pool
    dbmod._pool = pool
    monkeypatch.setattr(es.event_store, "_ddl_done", False)
    try:
        yield es.event_store
    finally:
        dbmod._pool = prev


def _deadline(seconds=60):
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def _config(*, started_ago: float, seed: int = 11):
    """Config как после engine prepare: make_config + started_ts."""
    cfg = mq.make_config({"type": "coins", "amount": 350},
                         {}, random.Random(seed))
    cfg["started_ts"] = time.time() - started_ago
    cfg["cooldown_s"] = 900
    return cfg


def _json(v):
    return json.loads(v) if isinstance(v, str) else v


def _answer_text(cfg):
    ans = cfg["answer"]
    if cfg["style"] == "alnum":
        return " ".join(ans.lower())
    return " ".join(ans)


@pytest.mark.asyncio
async def test_jsonb_roundtrip_and_restart_recovery(event_db):
    """Рестарт в answer-фазе: config из PG → concealed payload,
    validate_action принимает верный ответ."""
    store = event_db
    cfg = _config(started_ago=mq.SHOW_SECONDS + 10)
    row = await store.create(
        "mq000001", 11, 600, mq.GAME_ID,
        {"type": "coins", "amount": 350, "item_id": None},
        cfg, _deadline())
    assert row is not None and row["state"] == "active"

    # «Рестарт»: читаем активные события как _restore_sessions.
    rows = await store.list_active()
    restored = next(r for r in rows
                    if r["event_id"] == "mq000001")
    rcfg = _json(restored["config"])
    # sequence/answer/private-поля пережили JSONB.
    assert rcfg["sequence"] == cfg["sequence"]
    assert rcfg["answer"] == cfg["answer"]
    assert rcfg["started_ts"] == pytest.approx(cfg["started_ts"])

    now = time.time()
    # public_payload после рестарта — скрытая карточка.
    payload = mq.public_payload(rcfg, now=now,
                                start_ts=rcfg["started_ts"])
    assert "❓" in payload["puzzle"]
    assert mq.display_sequence(rcfg) not in str(payload)
    assert rcfg["answer"] not in str(payload)

    # engine зафиксировал успешную conceal-правку (phase marker).
    await store.patch_actions("mq000001", {"phase_edit_ok:20": 1})
    got = await store.get("mq000001")
    ractions = _json(got["actions"])

    # validate_action на восстановленном config.
    ctx = ActionContext(
        game_id=mq.GAME_ID, event_id="mq000001", guild_id=11,
        channel_id=600, user_id=4242, kind="chat", action=None,
        text=_answer_text(rcfg), now=now, config=rcfg,
        actions=ractions, prize={"type": "coins", "amount": 350},
        rng=random.Random(0))
    verdict = mq.validate_action(ctx)
    assert verdict is not None and verdict.ok
    assert verdict.finish == "correct_answer"

    # и в show-фазе ответы отклоняются (started_ago < show).
    cfg_show = _config(started_ago=1.0, seed=12)
    row2 = await store.create(
        "mq000002", 12, 601, mq.GAME_ID,
        {"type": "coins", "amount": 100, "item_id": None},
        cfg_show, _deadline())
    assert row2 is not None
    got2 = await store.get("mq000002")
    scfg = _json(got2["config"])
    ctx2 = ActionContext(
        game_id=mq.GAME_ID, event_id="mq000002", guild_id=12,
        channel_id=601, user_id=1, kind="chat", action=None,
        text=_answer_text(scfg), now=time.time(), config=scfg,
        actions={}, prize={}, rng=random.Random(0))
    assert mq.validate_action(ctx2) is None


@pytest.mark.asyncio
async def test_first_correct_race_and_settle_once(event_db):
    """Два одновременных правильных ответа — один winner;
    settle ровно один раз через spec.compute_outcome."""
    store = event_db
    cfg = _config(started_ago=mq.SHOW_SECONDS + 5)
    await store.create(
        "mq000010", 21, 610, mq.GAME_ID,
        {"type": "coins", "amount": 500, "item_id": None},
        cfg, _deadline())
    await store.patch_actions("mq000010", {"phase_edit_ok:20": 1})

    results = await asyncio.gather(
        store.patch_actions("mq000010", {"winner": 101,
                                         "winner_ts": time.time()},
                            must_absent=["winner"]),
        store.patch_actions("mq000010", {"winner": 202,
                                         "winner_ts": time.time()},
                            must_absent=["winner"]))
    assert sum(1 for r in results if r) == 1

    spec = event_types.get_spec(mq.GAME_ID)
    assert spec is not None

    def builder(row):
        return event_types.spec_compute_outcome(
            spec, _json(row["config"]), _json(row["actions"]),
            _json(row["prize"]), time.time())

    first = await store.settle("mq000010", builder)
    assert first is not None and first["state"] == "settling"
    outcome = _json(first.get("result") or {}).get("outcome") or {}
    assert outcome["winners"] and len(outcome["winners"]) == 1
    assert outcome["reason"] == "correct_answer"
    assert outcome["payout"] == 500

    second = await store.settle("mq000010", builder)
    assert second is None
    f = await store.finish("mq000010", "finished",
                           {"reason": "correct_answer",
                            "winners": outcome["winners"]})
    assert f is not None


@pytest.mark.asyncio
async def test_conceal_failed_settles_no_winner(event_db):
    """actions['conceal_failed'] → outcome no_winner, payout None —
    выплата блокируется даже при записанном winner."""
    store = event_db
    cfg = _config(started_ago=mq.SHOW_SECONDS + 5)
    await store.create(
        "mq000020", 22, 620, mq.GAME_ID,
        {"type": "coins", "amount": 500, "item_id": None},
        cfg, _deadline())
    await store.patch_actions(
        "mq000020",
        {"winner": 55, "winner_ts": time.time(),
         "conceal_failed": 1})
    spec = event_types.get_spec(mq.GAME_ID)

    def builder(row):
        return event_types.spec_compute_outcome(
            spec, _json(row["config"]), _json(row["actions"]),
            _json(row["prize"]), time.time())

    settled = await store.settle("mq000020", builder)
    outcome = _json((settled or {}).get("result") or {}) \
        .get("outcome") or {}
    assert outcome["winners"] == []
    assert outcome["reason"] == "conceal_failed"
    assert outcome["payout"] is None
