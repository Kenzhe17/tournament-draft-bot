"""PG-интеграция EXTENSION CONTRACT (EVENTS EXPANSION foundation).

Проверяем на реальном PostgreSQL (pgserver):
- event_content_store работает с extension game_id:
  import (валидация через spec.catalog), pick с резервацией,
  release_event, cycle-state — те же гарантии, что у legacy;
- event_store принимает произвольный game_type extension-id
  (поле — свободный текст, реестр не зашит в DDL);
- patch_actions must_absent — first-correct гонка на
  extension-ключах (ровно один победитель);
- settle() — ровно один исход (повторный settle → None),
  outcome вычисляется из зафиксированного снимка actions.
"""

from __future__ import annotations

import asyncio
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")

from services import event_types  # noqa: E402
from services.event_types import (  # noqa: E402
    CatalogSpec, GameSpec, InputMode, UiSpec)
from storage import event_store as es  # noqa: E402
from storage.event_content_store import EventContentStore  # noqa: E402


# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _clean_registry():
    event_types.reset_for_tests()
    yield
    event_types.reset_for_tests()


def _spec(game_id="zz_pg_game", **kw):
    def make_config(prize, settings, rng, *, content=None):
        return {"content": content, "secret": "x"}

    def public_payload(config, *, now=None, start_ts=None):
        return {"puzzle": "?"}

    def validate_action(ctx):
        from services.event_types import ActionVerdict
        return ActionVerdict(ok=True, patch={"t": 1})

    def compute_outcome(config, actions, prize, now):
        return {"winners": [], "reason": "timeout",
                "payout": None, "detail": ""}

    base = dict(
        game_id=game_id, title="PG test", category="test",
        duration=30.0, input_mode=InputMode.BUTTON_CHOICE,
        ui=UiSpec(), make_config=make_config,
        public_payload=public_payload,
        validate_action=validate_action,
        compute_outcome=compute_outcome)
    base.update(kw)
    return GameSpec(**base)


def _catalog(game_id):
    def validate(data):
        errs = []
        ents = (data or {}).get("entries")
        if not isinstance(ents, list) or not ents:
            return ["entries required"]
        seen = set()
        for i, e in enumerate(ents):
            if not isinstance(e, dict) or not e.get("id"):
                errs.append(f"entries[{i}]: id required")
                continue
            if e["id"] in seen:
                errs.append(f"dup {e['id']}")
            seen.add(e["id"])
            if not str(e.get("prompt") or "").strip():
                errs.append(f"entries[{i}]: prompt required")
            if e.get("answer") is None:
                errs.append(f"entries[{i}]: answer required")
        return errs

    def bundled():
        return {"schema_version": 1, "content_version": "pg1",
                "locale": "ru", "game": game_id,
                "entries": [{"id": "b1", "prompt": "1+1?",
                             "answer": "2", "category": "math",
                             "difficulty": "easy",
                             "enabled": True}]}

    return CatalogSpec(validate=validate, bundled=bundled,
                       bundled_version=lambda: "pg1",
                       entry_fields=("prompt", "answer"),
                       required_fields=("prompt", "answer"))


def _entries(prefix, n):
    return [{"id": f"{prefix}_{i:03d}", "prompt": f"Q{i}?",
             "answer": f"A{i}", "category": "cat",
             "difficulty": "easy", "enabled": True}
            for i in range(n)]


CONTENT_TABLES = (
    "event_content_entries", "event_content_catalog",
    "event_content_cycle_state", "event_content_draws",
    "event_content_reservations",
)
EVENT_TABLES = (
    "spontaneous_events", "event_channel_state",
)


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_ext_found")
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
    """event_store поверх того же кластера + очистка таблиц."""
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
    monkeypatch.setattr(es.event_store, "_ddl_done", set())
    try:
        yield es.event_store
    finally:
        dbmod._pool = prev


def _deadline(seconds=60):
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


# ------------------------------------------------- content store ext

@pytest.mark.asyncio
async def test_extension_catalog_pick_reserve_release(
        content_store):
    """Extension game_id в event_content_*: import валидируется
    spec.catalog.validate, pick резервирует, release освобождает,
    цикл без повторов — как у legacy."""
    spec = _spec("zz_pg_game", catalog=_catalog("zz_pg_game"))
    event_types.register(spec)
    game = "zz_pg_game"
    await content_store.import_catalog(
        game, _entries("q", 5), replace=True, source="test",
        version="t1")
    rng = random.Random(1)
    seen = []
    for i in range(5):
        e = await content_store.pick(
            game, guild_id="g1", event_id=f"ev{i}", rng=rng)
        assert e is not None and e["id"] not in seen
        seen.append(e["id"])
    # Все 5 использованы → следующий pick → None (все под
    # резервациями активных событий).
    e6 = await content_store.pick(
        game, guild_id="g2", event_id="evX", rng=rng)
    assert e6 is None
    # release_event освобождает → выдача продолжается.
    for i in range(5):
        await content_store.release_event(f"ev{i}")
    e7 = await content_store.pick(
        game, guild_id="g2", event_id="evY", rng=rng)
    assert e7 is not None
    await content_store.release_event("evY")
    st = await content_store.state(game, "g2")
    assert st["cycle_count"] == 0 or st["used"]


@pytest.mark.asyncio
async def test_extension_catalog_import_validation(content_store):
    """import_catalog → _validate_final → spec.validate:
    невалидный каталог отклоняется атомарно."""
    spec = _spec("zz_pg_bad", catalog=_catalog("zz_pg_bad"))
    event_types.register(spec)
    game = "zz_pg_bad"
    with pytest.raises(Exception):
        await content_store.import_catalog(
            game, [{"id": "x1"}], replace=True, source="test")
    stats = await content_store.catalog_stats(game)
    assert stats["total"] == 0


@pytest.mark.asyncio
async def test_extension_catalog_disabled_categories(
        content_store):
    spec = _spec("zz_pg_cat", catalog=_catalog("zz_pg_cat"))
    event_types.register(spec)
    game = "zz_pg_cat"
    entries = _entries("a", 3) + [
        {**e, "id": f"b_{i}", "category": "other"}
        for i, e in enumerate(_entries("b", 2))]
    await content_store.import_catalog(
        game, entries, replace=True, source="test")
    rng = random.Random(2)
    for _ in range(2):
        e = await content_store.pick(
            game, guild_id="gc", event_id="e1",
            disabled_categories={"other"}, rng=rng)
        assert e is not None and e["category"] == "cat"
        await content_store.release_event("e1")


# ------------------------------------------------------- event_store

@pytest.mark.asyncio
async def test_event_store_extension_game_type(event_db):
    """game_type — свободный текст: extension-id принимается,
    state-машина и partial unique index работают так же."""
    store = event_db
    row = await store.create(
        "ext00001", 1, 300, "zz_pg_game",
        {"type": "coins", "amount": 100, "item_id": None},
        {"started_ts": 1.0, "secret": "hidden"}, _deadline())
    assert row is not None and row["state"] == "active"
    row2 = await store.create(
        "ext00002", 1, 300, "speed",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline())
    assert row2 is None  # один активный слот на канал
    got = await store.get("ext00001")
    cfg = got["config"]
    if isinstance(cfg, str):
        cfg = json.loads(cfg)
    assert cfg["secret"] == "hidden"  # JSONB round-trip


@pytest.mark.asyncio
async def test_patch_actions_must_absent_first_correct(event_db):
    """Гонка first-correct на extension-ключах: два
    одновременных patch с must_absent=['winner'] — ровно один
    проходит (JSONB-гард на уровне PG)."""
    store = event_db
    await store.create(
        "ext00010", 2, 400, "zz_race",
        {"type": "coins", "amount": 50, "item_id": None},
        {}, _deadline())
    results = await asyncio.gather(
        store.patch_actions("ext00010", {"winner": 11},
                            must_absent=["winner"]),
        store.patch_actions("ext00010", {"winner": 22},
                            must_absent=["winner"]),
        store.patch_actions("ext00010", {"winner": 33},
                            must_absent=["winner"]))
    assert sum(1 for r in results if r) == 1
    row = await store.get("ext00010")
    acts = row["actions"]
    if isinstance(acts, str):
        acts = json.loads(acts)
    assert acts["winner"] in (11, 22, 33)


@pytest.mark.asyncio
async def test_settle_exactly_once_extension(event_db):
    """settle: outcome из снимка actions; повторный settle
    возвращает None — ровно один исход."""
    store = event_db
    await store.create(
        "ext00020", 3, 500, "zz_settle",
        {"type": "xp", "amount": 10, "item_id": None},
        {"started_ts": 1.0}, _deadline())
    await store.patch_actions("ext00020", {"mv:1": "a"})

    seen = {}

    def builder(row):
        acts = row.get("actions") or {}
        if isinstance(acts, str):
            acts = json.loads(acts)
        seen["actions"] = dict(acts)
        w = acts.get("winner")
        return {"winners": [int(w)] if w else [],
                "reason": "done", "payout": 10 if w else None,
                "detail": ""}

    first = await store.settle("ext00020", builder)
    assert first is not None and first["state"] == "settling"
    # actions попали в снимок билдера.
    assert seen["actions"].get("mv:1") == "a"
    second = await store.settle("ext00020", builder)
    assert second is None  # уже settling — не пересчитываем
    # finish ровно один раз.
    f1 = await store.finish("ext00020", "finished",
                            {"reason": "done", "winners": []})
    assert f1 is not None
    f2 = await store.finish("ext00020", "finished", {})
    assert f2 is None
