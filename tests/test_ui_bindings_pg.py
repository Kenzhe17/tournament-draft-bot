"""Phase B hardening: ui_bindings_store на реальном PostgreSQL
(pgserver, изолированный кластер).

Проверяемый контракт (storage/ui_bindings_store.UiBindingsStore):
- мутация = одна PG-транзакция: materialize-row + SELECT FOR UPDATE
  сериализует писателей МЕЖДУ «процессами» (два независимых store
  на одном pool, но разные соединения);
- конкурентные первые upsert'ы не теряют записи — нет lost update;
- upsert разных kind одного guild сериализуются, обе версии растут;
- expected_version CAS: stale writer → BindingsConflictError,
  запись не меняется;
- corrupt JSON → BindingsCorruptError, БЕЗ перезаписи (fail-closed);
- remove атомарен и подчиняется CAS;
- version monotonic: только растёт, дублей item key нет.
"""

from __future__ import annotations

import asyncio
import json

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage.ui_bindings_store import (
    UiBindingsStore,
    BindingsConflictError,
    BindingsCorruptError,
    SETTINGS_KEY,
)

G = 555111
KIND_A = "tournament_hub"
KIND_B = "player_hub"


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_bindings")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=4, max_size=16)
    prev_url = dbmod.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_settings (
                guild_id BIGINT NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (guild_id, key)
            )
        """)
        await conn.execute(
            "DELETE FROM bot_settings WHERE key=$1", SETTINGS_KEY)
    yield pool
    dbmod._pool = None
    dbmod.DATABASE_URL = prev_url
    await pool.close()


def _store() -> UiBindingsStore:
    """Независимый экземпляр store — имитация другого процесса:
    общее состояние только в PG, in-memory кэша нет."""
    return UiBindingsStore()


@pytest.mark.asyncio
async def test_concurrent_first_writes_no_lost_update(pg_pool):
    """Два «процесса» одновременно делают первый upsert —
    обе записи обязаны сохраниться (row-lock сериализует)."""
    s1, s2 = _store(), _store()
    gid = G + 1
    await asyncio.gather(
        s1.upsert(gid, KIND_A, 100, 1001),
        s2.upsert(gid, KIND_B, 200, 2002),
    )
    items_a = await s1.get(gid, KIND_A)
    items_b = await s2.get(gid, KIND_B)
    assert len(items_a) == 1 and items_a[0]["message_id"] == 1001
    assert len(items_b) == 1 and items_b[0]["message_id"] == 2002
    # Обе версии kind выросли до 1.
    assert await s1.current_version(gid, KIND_A) == 1
    assert await s1.current_version(gid, KIND_B) == 1


@pytest.mark.asyncio
async def test_concurrent_same_kind_serialized(pg_pool):
    """10 параллельных upsert одного kind из разных store —
    версии 1..10 без пропусков и дублей."""
    gid = G + 2
    stores = [_store() for _ in range(10)]
    await asyncio.gather(*(
        s.upsert(gid, KIND_A, 300 + i, 9000 + i)
        for i, s in enumerate(stores)))
    items = await _store().get(gid, KIND_A)
    assert len(items) == 10
    versions = {it["version"] for it in items}
    assert versions == set(range(1, 11))
    assert await _store().current_version(gid, KIND_A) == 10


@pytest.mark.asyncio
async def test_cas_conflict_rejects_stale_writer(pg_pool):
    """expected_version CAS: второй писатель со stale expected →
    BindingsConflictError, его запись не применяется."""
    s = _store()
    gid = G + 3
    v1 = await s.upsert(gid, KIND_A, 400, 4001)  # version 1
    assert v1 == 1

    stale, fresh = _store(), _store()
    # Оба прочитали version=1; fresh успевает первым.
    await fresh.upsert(gid, KIND_A, 401, 4002, expected_version=1)
    with pytest.raises(BindingsConflictError):
        await stale.upsert(
            gid, KIND_A, 402, 4003, expected_version=1)
    # Проигравшая запись отсутствует; победившая — на месте.
    items = await s.get(gid, KIND_A)
    assert {it["message_id"] for it in items} == {4001, 4002}
    assert await s.current_version(gid, KIND_A) == 2


@pytest.mark.asyncio
async def test_cas_remove_atomic(pg_pool):
    """remove под row-lock: отсутствующий key → False без записи;
    CAS expected_version mismatch → conflict."""
    s = _store()
    gid = G + 4
    await s.upsert(gid, KIND_A, 500, 5001)
    await s.upsert(gid, KIND_A, 501, 5002)

    assert await s.remove(gid, KIND_A, 999, 9999) is False
    assert len(await s.get(gid, KIND_A)) == 2

    with pytest.raises(BindingsConflictError):
        await s.remove(
            gid, KIND_A, 500, 5001, expected_version=99)
    assert await s.remove(
        gid, KIND_A, 500, 5001, expected_version=2) is True
    items = await s.get(gid, KIND_A)
    assert [it["message_id"] for it in items] == [5002]


@pytest.mark.asyncio
async def test_corrupt_json_fail_closed(pg_pool):
    """Битый JSON в bot_settings → BindingsCorruptError при read И
    при upsert; данные НЕ перезаписываются пустым store."""
    gid = G + 5
    async with pg_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO bot_settings (guild_id, key, value)
               VALUES ($1,$2,'{broken json')
               ON CONFLICT (guild_id, key) DO UPDATE SET value=$3""",
            gid, SETTINGS_KEY, "{broken json")

    s = _store()
    with pytest.raises(BindingsCorruptError):
        await s.get(gid, KIND_A)
    with pytest.raises(BindingsCorruptError):
        await s.upsert(gid, KIND_A, 600, 6001)
    with pytest.raises(BindingsCorruptError):
        await s.remove(gid, KIND_A, 600, 6001)

    # Значение в БД не изменилось — fail-closed, без data loss.
    async with pg_pool.acquire() as conn:
        raw = await conn.fetchval(
            "SELECT value FROM bot_settings "
            "WHERE guild_id=$1 AND key=$2", gid, SETTINGS_KEY)
    assert raw == "{broken json"


@pytest.mark.asyncio
async def test_get_by_message_and_latest(pg_pool):
    """Поиск по сообщению и latest — для restart recovery callback'ов."""
    s = _store()
    gid = G + 6
    await s.upsert(gid, KIND_A, 700, 7001,
                   payload={"template_key": "hub_main"})
    await s.upsert(gid, KIND_A, 701, 7002)

    found = await s.get_by_message(gid, 700, 7001)
    assert found is not None
    assert found["kind"] == KIND_A
    assert found["payload"]["template_key"] == "hub_main"
    assert await s.get_by_message(gid, 700, 9999) is None

    latest = await s.latest(gid, KIND_A)
    assert latest["message_id"] == 7002
    assert latest["version"] == 2
    assert await s.latest(gid, "no_such_kind") is None


@pytest.mark.asyncio
async def test_persistence_across_store_instances(pg_pool):
    """Restart recovery: новый store-инстанс (другой «процесс»)
    видит bindings, записанные ранее."""
    gid = G + 7
    await _store().upsert(gid, KIND_A, 800, 8001)
    s_new = _store()
    items = await s_new.get(gid, KIND_A)
    assert len(items) == 1 and items[0]["message_id"] == 8001


@pytest.mark.asyncio
async def test_absent_row_is_empty_not_corrupt(pg_pool):
    """Отсутствие строки → пустой результат, не ошибка."""
    s = _store()
    assert await s.get(G + 999, KIND_A) == []
    assert await s.current_version(G + 999, KIND_A) == 0
    assert await s.get_by_message(G + 999, 1, 1) is None
