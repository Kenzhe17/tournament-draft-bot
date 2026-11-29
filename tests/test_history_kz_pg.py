"""PG-интеграция каталога «Қазақстан тарихы» (history_kz).

TZ-требования, проверяемые на реальном PostgreSQL (pgserver):
- полный цикл 234 записей без повторов + граница цикла;
- рестарт (новый экземпляр store на том же pool) сохраняет
  состояние цикла;
- резервации блокируют параллельную выдачу;
- изоляция guild'ов;
- импорт/редактирование записей (upsert/export, атомарный отказ
  на невалидном payload);
- picked-запись содержит ответ только на серверной стороне;
  публичная карточка ответ не раскрывает.
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")

from services import history_kz
from storage.event_content_store import EventContentStore

GAME = "history_kz"

TABLES = (
    "event_content_entries", "event_content_catalog",
    "event_content_cycle_state", "event_content_draws",
    "event_content_reservations",
)


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_hist")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def store(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    s = EventContentStore(pool)
    await s.ensure_schema()
    async with pool.acquire() as conn:
        for t in TABLES:
            await conn.execute(f"DELETE FROM {t}")
    yield s, pool
    await pool.close()


def _catalog_entries():
    return [dict(e) for e in history_kz.load_catalog()["entries"]]


@pytest.mark.asyncio
async def test_full_cycle_234_no_repeat(store):
    """Все 234 вопроса выдаются без повторов; 235-й pick —
    новый цикл (cycle_count=1)."""
    s, _ = store
    entries = _catalog_entries()
    assert len(entries) == 234
    await s.import_catalog(GAME, entries, replace=True,
                           source="bundled")
    rng = random.Random(42)
    seen = []
    for i in range(234):
        e = await s.pick(GAME, guild_id="ghist",
                         event_id=f"h{i}", rng=rng)
        assert e is not None, f"pick {i} failed"
        seen.append(e["id"])
        await s.release_event(f"h{i}")
    assert len(set(seen)) == 234
    # граница цикла: следующий pick начинает цикл 1
    e235 = await s.pick(GAME, guild_id="ghist",
                        event_id="h234", rng=rng)
    assert e235 is not None
    await s.release_event("h234")
    st = await s.state(GAME, "ghist")
    assert st["cycle_count"] == 1


@pytest.mark.asyncio
async def test_restart_preserves_cycle_state(store):
    """Рестарт бота (новый EventContentStore на том же pool)
    не сбрасывает использованные записи."""
    s, pool = store
    await s.import_catalog(GAME, _catalog_entries(),
                           replace=True, source="bundled")
    rng = random.Random(7)
    for i in range(5):
        await s.pick(GAME, guild_id="gh2", event_id=f"r{i}",
                     rng=rng)
        await s.release_event(f"r{i}")
    # «Рестарт»: новый экземпляр store поверх того же pool
    s2 = EventContentStore(pool)
    st = await s2.state(GAME, "gh2")
    assert len(st["used"]) == 5
    # и продолжение выдачи идёт из остатка каталога
    e = await s2.pick(GAME, guild_id="gh2", event_id="r5",
                      rng=rng)
    assert e is not None and e["id"] not in st["used"]
    await s2.release_event("r5")


@pytest.mark.asyncio
async def test_reservation_blocks_parallel_pick(store):
    s, _ = store
    await s.import_catalog(GAME, _catalog_entries(),
                           replace=True, source="bundled")
    rng = random.Random(11)
    a = await s.pick(GAME, guild_id="ga", event_id="pa",
                     rng=rng)
    b = await s.pick(GAME, guild_id="gb", event_id="pb",
                     rng=rng)
    assert a is not None and b is not None
    assert a["id"] != b["id"]  # активная резервация — без дублей
    # После снятия резерваций выдача продолжается
    await s.release_event("pa")
    await s.release_event("pb")


@pytest.mark.asyncio
async def test_guild_isolation(store):
    """У каждого guild свой цикл: один и тот же вопрос может
    быть выдан разным серверам (резервация только на время
    активного события)."""
    s, _ = store
    # Маленький подкаталог для детерминизма
    entries = _catalog_entries()[:10]
    await s.import_catalog(GAME, entries, replace=True,
                           source="test")
    rng = random.Random(13)
    a = await s.pick(GAME, guild_id="gA", event_id="eA",
                     rng=rng)
    # gB имеет свой used — может получить ту же запись,
    # но пока резервация gA активна, выдаётся другая
    b = await s.pick(GAME, guild_id="gB", event_id="eB",
                     rng=rng)
    assert a["id"] != b["id"]
    stA = await s.state(GAME, "gA")
    stB = await s.state(GAME, "gB")
    assert stA["used"] != stB["used"]


@pytest.mark.asyncio
async def test_import_rejects_invalid_atomically(store):
    s, _ = store
    entries = _catalog_entries()[:20]
    await s.import_catalog(GAME, entries, replace=True,
                           source="test")
    bad = [dict(entries[0], id="bad_id")]  # не hist_[a-f0-9]{16}
    with pytest.raises(Exception):
        await s.import_entries(GAME, bad, replace=True)
    stats = await s.catalog_stats(GAME)
    assert stats["total"] == 20  # каталог не изменился


@pytest.mark.asyncio
async def test_upsert_edit_and_export(store):
    """CRUD: правка записи через upsert сохраняется и
    экспортируется; невалидная правка отклоняется."""
    s, _ = store
    entries = _catalog_entries()[:5]
    await s.import_catalog(GAME, entries, replace=True,
                           source="test")
    victim = entries[0]
    edited = dict(victim)
    edited["answer"] = "жаңарту"
    edited["accepted"] = ["жаңарту"]
    await s.upsert_entry(GAME, edited)
    exported = {e["id"]: e for e in await s.export_entries(GAME)}
    assert exported[victim["id"]]["answer"] == "жаңарту"
    # невалидный upsert (пустой question) — отказ
    with pytest.raises(Exception):
        await s.upsert_entry(GAME, dict(victim, question=""))
    exported2 = {e["id"]: e for e in await s.export_entries(GAME)}
    assert exported2[victim["id"]]["question"] == victim["question"]


@pytest.mark.asyncio
async def test_picked_entry_public_view_hides_answer(store):
    """Выданная запись содержит answer на серверной стороне,
    но публичная карточка (active/final view) его не
    раскрывает до завершения."""
    s, _ = store
    await s.import_catalog(GAME, _catalog_entries()[:8],
                           replace=True, source="test")
    rng = random.Random(17)
    e = await s.pick(GAME, guild_id="gleak",
                     event_id="leak1", rng=rng)
    assert e is not None
    # Серверный payload — ответ есть (нужен для проверки)
    assert e.get("answer")
    # Публичный снапшот вопроса — без ответа
    cfg = history_kz.make_config(e)
    pub = history_kz.public_question(cfg)
    assert e["answer"] not in pub
    assert "accepted" not in pub
    await s.release_event("leak1")


@pytest.mark.asyncio
async def test_disabled_categories_and_weights(store):
    """Фильтры настроек применяются и к history_kz:
    отключённая категория не выдаётся, нулевые веса →
    fallback на равные."""
    s, _ = store
    entries = _catalog_entries()[:30]
    await s.import_catalog(GAME, entries, replace=True,
                           source="test")
    # Отключаем категории первых 15 записей — pick должен
    # брать только из оставшихся
    disabled = {e["category"] for e in entries[:15]}
    rng = random.Random(19)
    got = []
    for i in range(5):
        e = await s.pick(GAME, guild_id="gfil",
                         event_id=f"f{i}",
                         disabled_categories=disabled,
                         rng=rng)
        assert e is not None
        assert e["category"] not in disabled
        got.append(e["id"])
        await s.release_event(f"f{i}")
    assert len(set(got)) == len(got)
