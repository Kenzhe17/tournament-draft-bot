# -*- coding: utf-8 -*-
"""PG-интеграция closest_guess (EVENT EXTENSION CONTRACT v1).

Реальный PostgreSQL (pgserver):
- bundled-каталог closest_guess: seed_bundled → pick с
  резервацией → release_event; записи содержат приватный
  answer, но pick возвращает payload как есть (config
  собирается make_config'ом);
- import_catalog невалидных записей отклоняется атомарно;
- patch_actions must_absent: гонка двух попыток одного
  игрока — ровно одна проходит;
- settle ровно один раз, outcome считается из снимка actions
  реальным spec.compute_outcome;
- JSONB round-trip: config с answer переживает create/get.
"""

from __future__ import annotations

import asyncio
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")

from services import event_types  # noqa: E402
from services.event_types import closest_guess as cg  # noqa: E402
from storage import event_store as es  # noqa: E402
from storage.event_content_store import EventContentStore  # noqa: E402

GAME = "closest_guess"
CONTENT_TABLES = (
    "event_content_entries", "event_content_catalog",
    "event_content_cycle_state", "event_content_draws",
    "event_content_reservations",
)
EVENT_TABLES = ("spontaneous_events", "event_channel_state")


@pytest.fixture(autouse=True)
def _registered():
    event_types.register(cg.SPEC)
    yield
    event_types.register(cg.SPEC)


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_closest")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pool(pg_uri):
    p = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    yield p
    await p.close()


@pytest_asyncio.fixture
async def content_store(pool):
    s = EventContentStore(pool)
    await s.ensure_schema()
    async with pool.acquire() as conn:
        for t in CONTENT_TABLES:
            await conn.execute(f"DELETE FROM {t}")
    return s


@pytest_asyncio.fixture
async def event_db(pool, monkeypatch):
    import storage.db as dbmod
    async with pool.acquire() as conn:
        await conn.execute(es.DDL)
        await conn.execute(es.INDEX_DDL)
        await conn.execute(es.CHANNEL_DDL)
        for t in EVENT_TABLES:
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


def _cfg(entry):
    return cg.make_config(
        {"type": "coins", "amount": 100}, {},
        random.Random(0), content=entry)


# ------------------------------------------------- каталог: bundled → PG

@pytest.mark.asyncio
async def test_bundled_seed_and_pick(content_store):
    """bundled-каталог сидится идемпотентно, pick возвращает
    запись с приватным answer и резервирует её."""
    cat = cg.bundled_catalog()
    assert cat is not None
    entries = cat["entries"]
    assert len(entries) >= 200
    # seed_bundled: первая загрузка → inserted; повтор → skipped
    r1 = await content_store.seed_bundled(GAME, entries,
                                          cg.bundled_version())
    assert r1["inserted"] == len(entries)
    r2 = await content_store.seed_bundled(GAME, entries,
                                          cg.bundled_version())
    assert r2["skipped"] == len(entries)
    stats = await content_store.catalog_stats(GAME)
    assert stats["total"] == len(entries)
    # pick возвращает payload записи (с answer — он нужен
    # make_config; публично не показывается)
    e = await content_store.pick(GAME, guild_id="g1",
                                 event_id="ev1",
                                 rng=random.Random(0))
    assert e is not None and e["id"]
    assert cg.parse_number(e["answer"]) is not None
    cfg = _cfg(e)
    assert cfg["content_id"] == e["id"]
    # config собирается корректно из PG-записи
    assert Decimal(cfg["answer"]) == cg.parse_number(e["answer"])
    await content_store.release_event("ev1")


@pytest.mark.asyncio
async def test_import_rejects_invalid_entry(content_store):
    """import_catalog валидирует через spec.catalog.validate —
    запись без answer отклоняется атомарно."""
    with pytest.raises(Exception):
        await content_store.import_catalog(
            GAME,
            [{"id": "cg_bad_001", "enabled": True,
              "difficulty": "easy", "category": "misc",
              "question": "Вопрос без ответа?",
              "unit": "шт.", "min": "1", "max": "10",
              "precision": 0}],
            replace=True, source="test")
    stats = await content_store.catalog_stats(GAME)
    assert stats["total"] == 0


@pytest.mark.asyncio
async def test_pick_cycle_no_repeat(content_store):
    """Циклическая выдача: использованные id не повторяются
    до полного цикла; release_event возвращает в пул."""
    entries = cg.bundled_catalog()["entries"][:10]
    await content_store.import_catalog(
        GAME, entries, replace=True, source="test", version="t")
    rng = random.Random(7)
    seen = []
    for i in range(10):
        e = await content_store.pick(
            GAME, guild_id="gc", event_id=f"ev{i}", rng=rng)
        assert e is not None and e["id"] not in seen
        seen.append(e["id"])
    # Все 10 под резервациями активных событий → pick None
    e11 = await content_store.pick(
        GAME, guild_id="gc", event_id="evX", rng=rng)
    assert e11 is None
    for i in range(10):
        await content_store.release_event(f"ev{i}")
    e12 = await content_store.pick(
        GAME, guild_id="gc", event_id="evY", rng=rng)
    assert e12 is not None
    await content_store.release_event("evY")


# ------------------------------------------------- event_store: config/actions

@pytest.mark.asyncio
async def test_event_config_jsonb_roundtrip(event_db):
    """config с приватным answer переживает create/get как
    JSONB; actions с guess:<uid> — тоже."""
    store = event_db
    entry = cg.bundled_catalog()["entries"][0]
    cfg = _cfg(entry)
    cfg["started_ts"] = 1.0
    row = await store.create(
        "cg000010", 1, 300, GAME,
        {"type": "coins", "amount": 100, "item_id": None},
        cfg, _deadline())
    assert row is not None and row["state"] == "active"
    got = await store.get("cg000010")
    gcfg = got["config"]
    if isinstance(gcfg, str):
        gcfg = json.loads(gcfg)
    assert gcfg["answer"] == entry["answer"]
    # guess-ответ атомарно через patch_actions
    ok = await store.patch_actions(
        "cg000010", {"guess:42": f"{cfg['answer']}|1.5"},
        must_absent=["guess:42"])
    assert ok is True
    got = await store.get("cg000010")
    acts = got["actions"]
    if isinstance(acts, str):
        acts = json.loads(acts)
    assert acts["guess:42"].startswith(cfg["answer"] + "|")


@pytest.mark.asyncio
async def test_guess_race_one_attempt(event_db):
    """Два одновременных patch guess:<uid> с must_absent —
    ровно один проходит (одна попытка на игрока атомарно)."""
    store = event_db
    await store.create(
        "cg000011", 2, 400, GAME,
        {"type": "coins", "amount": 50, "item_id": None},
        {"started_ts": 1.0}, _deadline())
    results = await asyncio.gather(
        store.patch_actions("cg000011", {"guess:7": "1|1.0"},
                            must_absent=["guess:7"]),
        store.patch_actions("cg000011", {"guess:7": "2|2.0"},
                            must_absent=["guess:7"]),
        store.patch_actions("cg000011", {"guess:8": "3|3.0"},
                            must_absent=["guess:8"]),
    )
    # guess:7 — ровно один успех; guess:8 (другой игрок) — тоже один
    assert sum(1 for r in results[:2] if r) == 1
    assert results[2] is True
    row = await store.get("cg000011")
    acts = row["actions"]
    if isinstance(acts, str):
        acts = json.loads(acts)
    assert "guess:7" in acts and "guess:8" in acts
    # сохранённое значение — единственный победитель гонки
    assert acts["guess:7"] in ("1|1.0", "2|2.0")


@pytest.mark.asyncio
async def test_settle_outcome_closest(event_db):
    """settle: реальный spec.compute_outcome на снимке actions;
    ровно один исход, повторный settle → None."""
    store = event_db
    entry = cg.bundled_catalog()["entries"][1]
    cfg = _cfg(entry)
    correct = cfg["answer"]
    near = str(Decimal(correct) + Decimal("0.25"))
    await store.create(
        "cg000012", 3, 500, GAME,
        {"type": "xp", "amount": 10, "item_id": None},
        cfg, _deadline())
    await store.patch_actions(
        "cg000012",
        {"guess:1": f"{near}|1.0",
         "guess:2": f"{correct}|2.0"})

    def builder(row):
        acts = row.get("actions") or {}
        if isinstance(acts, str):
            acts = json.loads(acts)
        return cg.compute_outcome(cfg, acts,
                                  {"type": "xp", "amount": 10},
                                  999.0)

    first = await store.settle("cg000012", builder)
    assert first is not None and first["state"] == "settling"
    outcome = first["result"]["outcome"]
    assert outcome["winners"] == [2]      # точный ответ ближе
    assert outcome["reason"] == "closest_answer"
    assert outcome["payout"] == 10
    second = await store.settle("cg000012", builder)
    assert second is None


@pytest.mark.asyncio
async def test_settle_no_answers_no_winner(event_db):
    """Без валидных guess-записей — штатный no_winner."""
    store = event_db
    entry = cg.bundled_catalog()["entries"][2]
    cfg = _cfg(entry)
    await store.create(
        "cg000013", 4, 600, GAME,
        {"type": "coins", "amount": 100, "item_id": None},
        cfg, _deadline())
    await store.patch_actions(
        "cg000013", {"guess:1": "мусор|1.0"})

    def builder(row):
        acts = row.get("actions") or {}
        if isinstance(acts, str):
            acts = json.loads(acts)
        return cg.compute_outcome(cfg, acts,
                                  {"type": "coins", "amount": 100},
                                  999.0)

    first = await store.settle("cg000013", builder)
    assert first is not None
    outcome = first["result"]["outcome"]
    assert outcome["winners"] == []
    assert outcome["reason"] == "no_answers"
    assert outcome["payout"] is None
