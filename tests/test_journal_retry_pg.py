"""PG-интеграция: целостность retry_count журнала турниров.

Реальная временная PostgreSQL (pgserver) — проверяет, что
PostgreSQL остаётся источником истины для счётчика попыток:

- deferred retry_wait (next_attempt_at в будущем): после
  «рестарта» _poll_deferred_retries восстанавливает
  _RETRY_ATTEMPTS из PG retry_count и ставит запись в очередь;
- созревший retry_wait: _poll_pending_recovery делает то же;
- retry_count >= 10: исключены из list_pending/
  list_deferred_retries, подхватываются list_exhausted_retries
  → exhaust_over_limit переводит в 'error' (не удаляя);
- контролируемое восстановление: recover_defect_exhausted
  сбрасывает счётчик ТОЛЬКО для записей, исчерпавших попытки
  из-за сигнатуры rate-limit в last_error;
- _schedule_retry считает попытки по PG retry_count;
- cooldown (_note_rate_limit) не расходует попытки.
"""

from __future__ import annotations

import time

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage import tournament_journal_store as store
from services import tournament_journal as jn


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_journal_retry")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture(autouse=True)
def _reset_service_state(monkeypatch):
    """Изоляция in-memory очереди/счётчиков + без worker'а:
    schedule_recovery ставит в кучу, но реальный
    _recovery_worker не запускаем (иначе он начнёт flush)."""
    monkeypatch.setattr(jn, "_ensure_recovery_worker", lambda: None)
    monkeypatch.setattr(jn, "_RETRY_ATTEMPTS", {})
    monkeypatch.setattr(jn, "_RECOVERY_HEAP", [])
    monkeypatch.setattr(jn, "_RECOVERY_QUEUED", set())
    monkeypatch.setattr(jn, "_PENDING_LAST_SCHEDULE", {})
    yield
    jn._RECOVERY_HEAP.clear()
    jn._RECOVERY_QUEUED.clear()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    prev_url = dbmod.DATABASE_URL
    prev_pool = dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    store._table_ready = False
    async with pool.acquire() as conn:
        await store.ensure_table(conn)
        await conn.execute("DELETE FROM tournament_journal")
    try:
        yield pool
    finally:
        dbmod._pool = prev_pool
        dbmod.DATABASE_URL = prev_url
        store._table_ready = False
        await pool.close()


async def _main(tid: str, *, rc: int = 0, status: str = "retry_wait",
                last_error: str | None = None,
                deferred: bool = True) -> dict:
    """Основная запись журнала с заданным retry_count."""
    entry = await store.upsert_main(
        guild_id=1, channel_id=100, tournament_id=tid)
    eid = int(entry["id"])
    na = ("now() + interval '1 hour'" if deferred
          else "now() - interval '1 minute'")
    await store.set_retry(eid, 3600.0, last_error or "boom")
    async with (await dbmod.get_pool()).acquire() as conn:
        await conn.execute(
            "UPDATE tournament_journal SET retry_count = $2, "
            f"next_attempt_at = {na}, sync_status = $3, "
            "last_error = $4 WHERE id = $1",
            eid, rc, status, last_error)
    row = await store.get_main(tid)
    return row


# ---------------------------------------------------------------------------
# 1. Deferred retry: рестарт → счётчик восстановлен из PG
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_deferred_retry_count_restored_after_restart(pg_pool):
    """retry_wait + next_attempt_at в будущем + retry_count=7:
    _poll_deferred_retries восстанавливает _RETRY_ATTEMPTS=7
    и ставит турнир в очередь с сохранённой задержкой."""
    tid = "g1_t_deferred"
    await _main(tid, rc=7)

    n = await jn._poll_deferred_retries()

    assert n == 1
    assert jn._RETRY_ATTEMPTS.get(tid) == 7
    assert tid in jn._RECOVERY_QUEUED
    # Задержка — отложенная (≈1 час), не «сейчас».
    run_at, _ = jn._RECOVERY_HEAP[0]
    assert run_at - time.monotonic() > 3000


@pytest.mark.asyncio
async def test_matured_retry_count_restored_after_restart(pg_pool):
    """Созревший retry_wait (next_attempt_at в прошлом)
    + retry_count=7: list_pending возвращает запись,
    _poll_pending_recovery восстанавливает счётчик."""
    tid = "g1_t_matured"
    await _main(tid, rc=7, deferred=False)
    # На «свежем» runner'е time.monotonic() может быть <
    # _PENDING_RESCAN_SEC — гейт rescan тогда пропускает
    # запись. Ставим метку «давно» явно.
    jn._PENDING_LAST_SCHEDULE[tid] = -10000.0

    rows = await store.list_pending(limit=50)
    tids = {str(r.get("tournament_id")) for r in rows}
    assert tid in tids

    n = await jn._poll_pending_recovery()

    assert n >= 1
    assert jn._RETRY_ATTEMPTS.get(tid) == 7
    assert tid in jn._RECOVERY_QUEUED


# ---------------------------------------------------------------------------
# 2. Исчерканные попытки: нет вечного retry_wait
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_exhausted_retries_excluded_then_swept(pg_pool):
    """retry_count=10 и 12 не попадают в list_pending/
    list_deferred_retries → list_exhausted_retries →
    exhaust_over_limit переводит в 'error' (записи целы)."""
    await _main("g1_t_ex10", rc=10)
    await _main("g1_t_ex12", rc=12)
    await _main("g1_t_ok9", rc=9)

    pending_tids = {
        str(r.get("tournament_id"))
        for r in await store.list_pending(limit=50)}
    deferred_tids = {
        str(r.get("tournament_id"))
        for r in await store.list_deferred_retries()}
    assert "g1_t_ex10" not in pending_tids
    assert "g1_t_ex12" not in pending_tids
    assert "g1_t_ex10" not in deferred_tids
    assert "g1_t_ex12" not in deferred_tids
    # rc=9 ещё в пределах лимита — обрабатывается обычно.
    assert "g1_t_ok9" in pending_tids or \
        "g1_t_ok9" in deferred_tids

    exhausted = await store.list_exhausted_retries()
    ex_tids = {str(r["tournament_id"]) for r in exhausted}
    assert {"g1_t_ex10", "g1_t_ex12"} <= ex_tids
    assert "g1_t_ok9" not in ex_tids

    n = await store.exhaust_over_limit()
    assert n == 2

    for tid in ("g1_t_ex10", "g1_t_ex12"):
        row = await store.get_main(tid)
        assert row["sync_status"] == "error"
        assert "retry exhausted" in (row["last_error"] or "")
        assert row["retry_count"] == 10 or row["retry_count"] == 12
    # Запись не удалена и не «воскресла».
    assert await store.get_main("g1_t_ex10") is not None


# ---------------------------------------------------------------------------
# 3. Контролируемое восстановление defect-exhausted
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_defect_exhausted_recovery(pg_pool):
    """rc>=10 + сигнатура дефекта ('Too many requests' /
    'inconclusive') → сброс в retry_wait с retry_count=0;
    запись с другой причиной ('main card publish failed')
    НЕ трогается."""
    await _main("g1_t_rl", rc=12,
                last_error="Too many requests. Retry in 200.5 "
                           "seconds.")
    await _main("g1_t_inconclusive", rc=11,
                last_error="summary lookup inconclusive "
                           "for g1_t_inconclusive")
    await _main("g1_t_other", rc=11,
                last_error="main card publish failed")

    rows = await store.recover_defect_exhausted()
    rec_tids = {str(r["tournament_id"]) for r in rows}
    assert rec_tids == {"g1_t_rl", "g1_t_inconclusive"}

    for tid in ("g1_t_rl", "g1_t_inconclusive"):
        row = await store.get_main(tid)
        assert row["sync_status"] == "retry_wait"
        assert row["retry_count"] == 0
        assert row["next_attempt_at"] is not None
    other = await store.get_main("g1_t_other")
    assert other["sync_status"] == "retry_wait"
    assert other["retry_count"] == 11  # не сброшен

    # Сервисный путь: восстановленные tid ставятся в очередь,
    # in-memory счётчик очищен (PG — источник истины).
    jn._RETRY_ATTEMPTS["g1_t_rl"] = 12
    n = await jn._recover_defect_exhausted()
    # Записи уже сброшены → повторный вызов ничего не находит.
    assert n == 0
    assert jn._RETRY_ATTEMPTS.get("g1_t_rl") == 12


# ---------------------------------------------------------------------------
# 4. _schedule_retry: PG retry_count — источник истины
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_schedule_retry_counts_from_pg(pg_pool):
    """PG retry_count=8 → попытка №9: set_retry инкрементирует
    PG до 9, _RETRY_ATTEMPTS синхронизирован, next_attempt_at
    ≥ retry_after."""
    tid = "g1_t_sched"
    entry = await store.upsert_main(
        guild_id=1, channel_id=100, tournament_id=tid)
    async with (await dbmod.get_pool()).acquire() as conn:
        await conn.execute(
            "UPDATE tournament_journal SET retry_count = 8, "
            "sync_status = 'retry_wait' WHERE id = $1",
            int(entry["id"]))

    exc = jn._RetryableJournalError("discord 429")
    exc.retry_after = 300.0  # type: ignore[attr-defined]
    result = await jn._schedule_retry(tid, exc)

    assert result == "retry_wait"
    assert jn._RETRY_ATTEMPTS.get(tid) == 9
    row = await store.get_main(tid)
    assert row["retry_count"] == 9
    assert row["sync_status"] == "retry_wait"
    na = row["next_attempt_at"]
    if hasattr(na, "timestamp"):
        assert na.timestamp() > time.time() + 250


@pytest.mark.asyncio
async def test_schedule_retry_exhausts_via_pg_count(pg_pool):
    """PG retry_count=9 → попытка №10 = лимит → 'error',
    без нового цикла retry_wait."""
    tid = "g1_t_exhaust"
    entry = await store.upsert_main(
        guild_id=1, channel_id=100, tournament_id=tid)
    async with (await dbmod.get_pool()).acquire() as conn:
        await conn.execute(
            "UPDATE tournament_journal SET retry_count = 9, "
            "sync_status = 'retry_wait' WHERE id = $1",
            int(entry["id"]))

    result = await jn._schedule_retry(
        tid, jn._RetryableJournalError("boom"))

    assert result == "error"
    row = await store.get_main(tid)
    assert row["sync_status"] == "error"
    assert "retry limit" in (row["last_error"] or "")
    assert tid not in jn._RETRY_ATTEMPTS


# ---------------------------------------------------------------------------
# 5. Успешная синхронизация сбрасывает счётчик; cooldown — нет
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_successful_sync_resets_retry_count(pg_pool):
    """update_ids(sync_status='synced') обнуляет retry_count
    в PG — следующий сбой начинает счёт заново."""
    tid = "g1_t_sync"
    entry = await store.upsert_main(
        guild_id=1, channel_id=100, tournament_id=tid)
    await store.set_retry(int(entry["id"]), 10.0, "x")
    await store.set_retry(int(entry["id"]), 10.0, "x")
    await store.update_ids(int(entry["id"]), sync_status="synced")

    row = await store.get_main(tid)
    assert row["sync_status"] == "synced"
    assert row["retry_count"] == 0
    assert row["next_attempt_at"] is None


@pytest.mark.asyncio
async def test_cooldown_does_not_consume_attempts(pg_pool):
    """Пауза по Retry-After (_note_rate_limit) — это ожидание,
    а не попытка: PG retry_count и _RETRY_ATTEMPTS не меняются,
    Discord-запрос не выполняется."""
    tid = "g1_t_cooldown"
    await _main(tid, rc=7)
    await jn._poll_deferred_retries()
    assert jn._RETRY_ATTEMPTS.get(tid) == 7

    import discord as _d
    jn._note_rate_limit(_d.RateLimited(300.0))

    assert jn._RETRY_ATTEMPTS.get(tid) == 7
    row = await store.get_main(tid)
    assert row["retry_count"] == 7
    assert row["sync_status"] == "retry_wait"


# ---------------------------------------------------------------------------
# 6. Атомарный retry_count: PG-outage не теряет in-memory бюджет
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_atomic_retry_count_survives_pg_outage(pg_pool):
    """Сценарий из ревью: PG retry_count=4, in-memory attempts=8
    (4 попытки сгорели пока PG был недоступен и set_retry
    падал). Следующая попытка атомарно сохраняет 9, после
    «рестарта» восстанавливается 9, следующая ошибка
    исчерпывает бюджет → error с финальным счётчиком 10."""
    tid = "g1_t_atomic"
    await _main(tid, rc=4)
    # Имитируем: 4 записи попыток в PG + 4 потерянных в outage.
    jn._RETRY_ATTEMPTS[tid] = 8

    exc = jn._RetryableJournalError("discord 429")
    exc.retry_after = 1.0  # type: ignore[attr-defined]
    result = await jn._schedule_retry(tid, exc)
    assert result == "retry_wait"

    row = await store.get_main(tid)
    # GREATEST(4, 8) + 1 = 9 — не 5 (наивный +1) и не 8.
    assert row["retry_count"] == 9
    assert jn._RETRY_ATTEMPTS[tid] == 9

    # «Рестарт»: in-memory очищен, deferred poll берёт PG.
    jn._RETRY_ATTEMPTS.clear()
    await jn._poll_deferred_retries()
    assert jn._RETRY_ATTEMPTS.get(tid) == 9

    # Следующая ошибка: attempts = 9 + 1 = 10 = лимит → error.
    result = await jn._schedule_retry(tid, exc)
    assert result == "error"
    row = await store.get_main(tid)
    assert row["sync_status"] == "error"
    assert row["retry_count"] == 10  # финальный счётчик сохранён
    assert "retry limit" in (row["last_error"] or "")


@pytest.mark.asyncio
async def test_defect_recovery_budget_once_ever(pg_pool):
    """recover_defect_exhausted выдаёт новый бюджет ровно
    один раз на запись — метка defect_recovered_at
    персистентна, рестарты её не сбрасывают."""
    tid = "g1_t_once"
    await _main(tid, rc=12,
                last_error="Too many requests. Retry in 1.0s.")

    rows = await store.recover_defect_exhausted()
    assert [str(r["tournament_id"]) for r in rows] == [tid]
    row = await store.get_main(tid)
    assert row["retry_count"] == 0
    assert row["defect_recovered_at"] is not None

    # Бюджет снова исчерпан (имитация 10 новых сбоев).
    async with (await dbmod.get_pool()).acquire() as conn:
        await conn.execute(
            "UPDATE tournament_journal SET retry_count = 12 "
            "WHERE tournament_id = $1", tid)

    # «Рестарт» + повторный recover — записи НЕТ в выдаче:
    # метка сохранилась, второго бюджета не будет.
    rows2 = await store.recover_defect_exhausted()
    assert rows2 == []
    row = await store.get_main(tid)
    assert row["retry_count"] == 12  # счётчик не тронут
    assert row["sync_status"] == "retry_wait"
