"""PG-интеграция: спонтанные события 2.0 на реальном PostgreSQL
(pgserver, изолированный кластер).

Проверяем:
- event_store: атомарный claim одного активного события на канал,
  patch_actions (jsonb ||), finish() ровно один раз, кулдаун
  переживает «перезапуск» (новый инстанс store);
- event_reward_store: record/claim/complete/retry как у legacy;
- add_xp_once: ровно один XP-грант по grant_key, уровни растут;
- apply_reward: идемпотентность coins/xp/rep по grant_key;
- старые drop_coin_rewards продолжают работать рядом.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")

from storage import db as _dbmod  # noqa: E402
from storage import event_store as es  # noqa: E402
from storage import event_reward_store as ers  # noqa: E402
from storage import player_stats_store as pss  # noqa: E402
from storage.user_balance_store import user_balance_store  # noqa: E402
from services import event_rewards  # noqa: E402


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_events2")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri, monkeypatch):
    import storage.db as dbmod
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    prev = dbmod._pool
    dbmod._pool = pool
    await dbmod.init_db()
    async with pool.acquire() as conn:
        await conn.execute(es.DDL)
        await conn.execute(es.INDEX_DDL)
        await conn.execute(es.CHANNEL_DDL)
        await conn.execute(ers.DDL)
        await conn.execute(ers.INDEX_DDL)
        await conn.execute(pss.XP_GRANTS_DDL)
        await conn.execute(user_balance_store._GRANT_DDL)
        for t in ("spontaneous_events", "event_channel_state",
                  "event_rewards", "event_item_marks",
                  "player_xp_grants",
                  "drop_coin_rewards", "match_coin_grants",
                  "user_balance", "player_stats",
                  "rep_balance", "rep_balance_grants",
                  "reputation_transactions", "rep_giver_state",
                  "rep_invites", "rep_boosts"):
            try:
                await conn.execute(f"DELETE FROM {t}")
            except Exception:
                pass
    monkeypatch.setattr(es.event_store, "_ddl_done", set())
    monkeypatch.setattr(ers.event_reward_store, "_ddl_done", set())
    try:
        yield pool
    finally:
        dbmod._pool = prev
        await pool.close()


def _deadline(seconds=60):
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


# ------------------------------------------------------------ event_store

@pytest.mark.asyncio
async def test_event_store_one_active_per_channel(pg_pool):
    """Частичный UNIQUE-индекс: второй create на том же канале
    возвращает None — атомарный claim естественный+manual."""
    store = es.event_store
    row = await store.create(
        "evt00001", 1, 100, "speed",
        {"type": "coins", "amount": 100, "item_id": None},
        {"started_ts": 1.0}, _deadline())
    assert row is not None and row["state"] == "active"
    # Другой event_id, тот же канал — отказ.
    row2 = await store.create(
        "evt00002", 1, 100, "raffle",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline())
    assert row2 is None
    # Другой канал — можно.
    row3 = await store.create(
        "evt00003", 1, 101, "raffle",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline())
    assert row3 is not None
    # После settle+finish слот освобождается (finished только
    # из settling с сохранённым outcome — строгое переходы).
    settled = await store.settle(
        "evt00001", {"winners": [], "reason": "test",
                     "payout": None, "detail": ""})
    assert settled is not None
    closed = await store.finish("evt00001", "finished",
                                {"reason": "test"})
    assert closed is not None
    again = await store.finish("evt00001", "finished", {})
    assert again is None  # второй финализатор отклонён
    row4 = await store.create(
        "evt00004", 1, 100, "dice",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline())
    assert row4 is not None


@pytest.mark.asyncio
async def test_event_store_actions_patch_and_finish(pg_pool):
    store = es.event_store
    await store.create(
        "evt00010", 2, 200, "raffle",
        {"type": "xp", "amount": 50, "item_id": None},
        {}, _deadline())
    await store.patch_actions("evt00010", {"p:11": 1})
    await store.patch_actions("evt00010", {"p:22": 1, "p:33": 1})
    row = await store.get("evt00010")
    actions = row["actions"]
    if isinstance(actions, str):
        import json
        actions = json.loads(actions)
    assert actions == {"p:11": 1, "p:22": 1, "p:33": 1}
    # patch после finish не применяется (state='active' в WHERE)
    await store.settle("evt00010", {"winners": [],
                                    "reason": "test",
                                    "payout": None, "detail": ""})
    await store.finish("evt00010", "finished", {"winners": [11]})
    await store.patch_actions("evt00010", {"p:44": 1})
    row = await store.get("evt00010")
    actions = row["actions"]
    if isinstance(actions, str):
        import json
        actions = json.loads(actions)
    assert "p:44" not in actions


@pytest.mark.asyncio
async def test_event_store_cooldown_persists(pg_pool):
    """Кулдаун в event_channel_state — «переживает рестарт»
    (читается из БД, не из памяти)."""
    store = es.event_store
    until = datetime.now(timezone.utc) + timedelta(minutes=15)
    started = datetime.now(timezone.utc) - timedelta(seconds=5)
    await store.mark_started(3, 300, until, "speed", "evt00020",
                             started_at=started)
    assert await store.cooldown_active(3, 300) is True
    assert await store.last_event_type(3, 300) == "speed"
    # «Рестарт»: новый инстанс на той же БД видит кулдаун.
    fresh = es.EventStore()
    fresh._ddl_done = {_dbmod.DATABASE_URL or "default"}
    # cooldown_active идёт через self-методы — используем тот же
    # pool; новый инстанс просто не имеет _ddl_done-кэша.
    assert await fresh.cooldown_active(3, 300) is True
    past = datetime.now(timezone.utc) - timedelta(seconds=1)
    await store.mark_started(3, 301, past, "dice", "evt00021",
                             started_at=datetime.now(timezone.utc))
    assert await store.cooldown_active(3, 301) is False


@pytest.mark.asyncio
async def test_ensure_channel_state_never_overwrites_newer(pg_pool):
    """Guarded backfill: сравнение по last_event_started_at
    (момент старта), а не cooldown_until — старое событие не
    перезаписывает состояние более нового ДАЖЕ при другой
    продолжительности cooldown; своё — может."""
    store = es.event_store
    now = datetime.now(timezone.utc)
    new_start = now - timedelta(minutes=1)
    old_start = now - timedelta(minutes=30)
    # «Новое» событие: старт 1 мин назад, cooldown 5 мин.
    await store.mark_started(
        5, 500, now + timedelta(minutes=5), "dice", "new01",
        started_at=new_start)
    # Backfill СТАРОГО события (старт 30 мин назад) с БОЛЬШИМ
    # cooldown_until (60 мин) — recency по started_at, не по
    # until: не должен ничего изменить.
    await store.ensure_channel_state(
        5, 500, now + timedelta(minutes=60), "speed", "old01",
        started_at=old_start)
    pool = await store._pool()
    async with pool.acquire() as conn:
        r = await conn.fetchrow(
            "SELECT cooldown_until, last_event_type, last_event_id,"
            " last_event_started_at "
            "FROM event_channel_state "
            "WHERE guild_id=5 AND channel_id=500")
    assert str(r["last_event_id"]) == "new01"
    assert str(r["last_event_type"]) == "dice"
    assert abs((r["cooldown_until"]
                - (now + timedelta(minutes=5)))
               .total_seconds()) < 2
    # Backfill того ЖЕ события — проходит (идемпотентен).
    await store.ensure_channel_state(
        5, 500, now + timedelta(minutes=5), "dice", "new01",
        started_at=new_start)
    # Пустой канал: INSERT создаёт запись.
    await store.ensure_channel_state(
        5, 501, old_start + timedelta(minutes=15), "raffle",
        "old02", started_at=old_start)
    assert await store.last_event_type(5, 501) == "raffle"


@pytest.mark.asyncio
async def test_ensure_channel_state_newer_start_wins(pg_pool):
    """Обратный случай: backfill события, стартовавшего ПОЗЖЕ
    записанного, обновляет состояние (даже при меньшем
    cooldown_until — cooldown мог уменьшиться в настройках)."""
    store = es.event_store
    now = datetime.now(timezone.utc)
    # Сначала «старое» через backfill.
    await store.ensure_channel_state(
        6, 600, now + timedelta(minutes=60), "speed", "oldA",
        started_at=now - timedelta(minutes=40))
    # «Новое» событие стартовало позже, но cooldown короче —
    # по started_at оно новее и обязано перезаписать.
    await store.ensure_channel_state(
        6, 600, now + timedelta(minutes=5), "dice", "newB",
        started_at=now - timedelta(minutes=2))
    assert await store.last_event_type(6, 600) == "dice"
    state = await store.get_channel_state(6, 600)
    assert str(state["last_event_id"]) == "newB"
    assert await store.cooldown_active(6, 600) is True


@pytest.mark.asyncio
async def test_event_store_overdue_uses_close_at(pg_pool):
    """overdue() учитывает скрытый close_at (growing burn,
    last_click) — событие закрывается по раннему дедлайну."""
    store = es.event_store
    now = datetime.now(timezone.utc)
    # deadline 60s, close 1s назад → overdue.
    await store.create(
        "evt00030", 4, 400, "growing",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, now + timedelta(seconds=60),
        close_at=now - timedelta(seconds=1))
    rows = await store.overdue()
    ids = {r["event_id"] for r in rows}
    assert "evt00030" in ids


@pytest.mark.asyncio
async def test_patch_actions_pg_guards(pg_pool):
    """PG-уровень: must_absent не даёт перезаписать winner;
    патч после эффективного дедлайна отклоняется."""
    store = es.event_store
    await store.create(
        "evt00040", 5, 500, "speed",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline())
    # Первый winner фиксируется.
    assert await store.patch_actions(
        "evt00040", {"winner": 11}, must_absent=["winner"]) is True
    # Второй winner — тот же ключ запрещён must_absent.
    assert await store.patch_actions(
        "evt00040", {"winner": 22}, must_absent=["winner"]) is False
    row = await store.get("evt00040")
    actions = row["actions"]
    if isinstance(actions, str):
        import json
        actions = json.loads(actions)
    assert actions["winner"] == 11
    # Просроченное событие: патч отклонён по дедлайну БД.
    await store.create(
        "evt00041", 5, 501, "speed",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, datetime.now(timezone.utc) - timedelta(seconds=1))
    assert await store.patch_actions(
        "evt00041", {"p:1": 1}) is False


@pytest.mark.asyncio
async def test_finish_rejects_invalid_transitions(pg_pool):
    """Строгие переходы: active→finished запрещён (нет
    обязательства), settling→cancelled запрещён, finished без
    outcome в result отклоняется."""
    store = es.event_store
    await store.create(
        "evt00060", 7, 700, "speed",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline())
    # active → finished напрямую: отказ.
    assert await store.finish("evt00060", "finished",
                              {"outcome": {}}) is None
    row = await store.get("evt00060")
    assert row["state"] == "active"
    # cancelled из active — разрешён (send_failed).
    await store.create(
        "evt00062", 7, 701, "speed",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline())
    assert await store.finish("evt00062", "cancelled",
                              {"reason": "send_failed"}) is not None
    # settling → cancelled: отказ.
    await store.settle("evt00060", {"winners": [],
                                    "reason": "t", "payout": None,
                                    "detail": ""})
    assert await store.finish("evt00060", "cancelled") is None
    # settling → finished с outcome в result — разрешён.
    assert await store.finish("evt00060", "finished",
                              {"grant": "none"}) is not None


@pytest.mark.asyncio
async def test_patch_result_merges_only_finished(pg_pool):
    """patch_result — jsonb || мёрж grant/rewards в result
    завершённого события; settling/active не трогает."""
    store = es.event_store
    # active-событие: patch_result отклонён.
    await store.create(
        "evt00080", 9, 900, "speed",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline())
    assert await store.patch_result(
        "evt00080", {"grant": "credited"}) is False
    # finishing flow → patch_result мёржит, outcome сохраняется.
    await store.settle("evt00080", {"winners": [1],
                                    "reason": "x", "payout": 100,
                                    "detail": ""})
    await store.finish("evt00080", "finished",
                       {"grant": "queued",
                        "outcome": {"winners": [1]}})
    assert await store.patch_result("evt00080", {
        "grant": "credited",
        "rewards": {"1": {"status": "credited",
                          "mode": "comp:100"}}}) is True
    row = await store.get("evt00080")
    res = row["result"]
    if isinstance(res, str):
        import json as _j
        res = _j.loads(res)
    assert res["grant"] == "credited"
    assert res["rewards"]["1"]["mode"] == "comp:100"
    # outcome не перезаписан.
    assert res["outcome"]["winners"] == [1]


@pytest.mark.asyncio
async def test_slowmode_snapshot_lifecycle(pg_pool):
    """slowmode_original/applied — durable снимок чат-ивента:
    set только для active, после finish перезапись запрещена,
    slowmode_done мёржится в result и выводит строку из
    list_slowmode_pending."""
    store = es.event_store
    await store.create(
        "evt00090", 10, 950, "guess_number",
        {"type": "coins", "amount": 350, "item_id": None},
        {"answer_mode": "chat", "number": 7}, _deadline())
    # До set_slowmode — NULL.
    row = await store.get("evt00090")
    assert row["slowmode_original"] is None
    assert row["slowmode_applied"] is None
    # Снимок до изменения канала.
    assert await store.set_slowmode("evt00090", 0, 5) is True
    row = await store.get("evt00090")
    assert row["slowmode_original"] == 0
    assert row["slowmode_applied"] == 5
    # Повторный set на active перезаписывает (идемпотентный
    # retry apply) — допустимо до finish.
    assert await store.set_slowmode("evt00090", 10, 5) is True
    row = await store.get("evt00090")
    assert row["slowmode_original"] == 10
    # Завершение события.
    await store.settle("evt00090", {"winners": [],
                                    "reason": "timeout",
                                    "payout": None, "detail": ""})
    await store.finish("evt00090", "finished",
                       {"reason": "timeout"})
    # После finish set_slowmode отклонён — restore читает
    # сохранённый снимок.
    assert await store.set_slowmode("evt00090", 0, 5) is False
    # В pending-листе до пометки done.
    pending = await store.list_slowmode_pending()
    ids = {str(r["event_id"]) for r in pending}
    assert "evt00090" in ids
    # slowmode_done мёржится в result finished-строки.
    assert await store.patch_result(
        "evt00090", {"slowmode_done": True}) is True
    pending = await store.list_slowmode_pending()
    ids = {str(r["event_id"]) for r in pending}
    assert "evt00090" not in ids


@pytest.mark.asyncio
async def test_result_message_id_dedup_and_missing_sweep(pg_pool):
    """result_message_id: первый успешный send фиксируется,
    повторный set НЕ перезаписывает чужой id; свипер видит
    только finished чат-ивенты с победителем и NULL id."""
    store = es.event_store
    await store.create(
        "evt00091", 11, 951, "word",
        {"type": "xp", "amount": 40, "item_id": None},
        {"answer_mode": "chat", "word": "тест"}, _deadline())
    # active — свипер не видит.
    missing = await store.list_missing_result_messages()
    assert "evt00091" not in {
        str(r["event_id"]) for r in missing}
    await store.settle("evt00091", {"winners": [5],
                                    "reason": "correct_answer",
                                    "payout": 40, "detail": ""})
    await store.finish("evt00091", "finished", {
        "reason": "correct_answer", "grant": "credited",
        "outcome": {"winners": [5]}})
    # Победитель есть, id ещё не сохранён — в свипере.
    missing = await store.list_missing_result_messages()
    assert "evt00091" in {str(r["event_id"]) for r in missing}
    # Первый id фиксируется.
    await store.set_result_message_id("evt00091", 111)
    # Другой id НЕ перезаписывает (dedupe против двойной
    # публикации).
    await store.set_result_message_id("evt00091", 222)
    row = await store.get("evt00091")
    assert row["result_message_id"] == 111
    # Из свипера убрано.
    missing = await store.list_missing_result_messages()
    assert "evt00091" not in {
        str(r["event_id"]) for r in missing}


@pytest.mark.asyncio
async def test_result_claim_lease_and_sync_pending(pg_pool):
    """claim_result_post — durable lease: один издатель
    результата; после result_message_id claim закрыт;
    list_result_sync_pending видит только опубликованные."""
    store = es.event_store
    await store.create(
        "evt00092", 12, 952, "krokodil",
        {"type": "rep", "amount": 5, "item_id": None},
        {"answer_mode": "chat", "word": "загадка"},
        _deadline())
    await store.settle("evt00092", {"winners": [9],
                                    "reason": "correct_answer",
                                    "payout": 5, "detail": ""})
    await store.finish("evt00092", "finished", {
        "reason": "correct_answer", "grant": "queued",
        "outcome": {"winners": [9]}})
    # claim до публикации — один успешный.
    assert await store.claim_result_post(
        "evt00092", "proc-a", 300) is True
    # параллельный claim тем же/другим процессом — False,
    # пока lease жив.
    assert await store.claim_result_post(
        "evt00092", "proc-b", 300) is False
    # mid публикуется → claim больше не нужен/невозможен.
    await store.set_result_message_id("evt00092", 555)
    assert await store.claim_result_post(
        "evt00092", "proc-c", 300) is False
    # sync-pending: mid задан, winners есть → виден.
    rows = await store.list_result_sync_pending()
    assert "evt00092" in {str(r["event_id"]) for r in rows}
    # без победителя — не виден.
    await store.create(
        "evt00093", 13, 953, "word",
        {"type": "coins", "amount": 10, "item_id": None},
        {"answer_mode": "chat"}, _deadline())
    await store.settle("evt00093", {"winners": [],
                                    "reason": "timeout",
                                    "payout": None, "detail": ""})
    await store.finish("evt00093", "finished",
                       {"reason": "timeout"})
    rows = await store.list_result_sync_pending()
    assert "evt00093" not in {str(r["event_id"]) for r in rows}


@pytest.mark.asyncio
async def test_slowmode_pending_includes_settling(pg_pool):
    """slowmode-обязательство видно свиперу и для settling —
    выплата не должна блокировать возврат slowmode; без
    ограничения по времени."""
    store = es.event_store
    await store.create(
        "evt00094", 14, 954, "guess_number",
        {"type": "coins", "amount": 10, "item_id": None},
        {"answer_mode": "chat"}, _deadline())
    assert await store.set_slowmode("evt00094", 0, 5) is True
    await store.settle("evt00094", {"winners": [3],
                                    "reason": "correct_answer",
                                    "payout": 10, "detail": ""})
    # settling — ещё не finished, но обязательство уже
    # должно быть видно.
    rows = await store.list_slowmode_pending()
    assert "evt00094" in {str(r["event_id"]) for r in rows}
    # mark_slowmode_done работает и для settling.
    await store.mark_slowmode_done("evt00094")
    rows = await store.list_slowmode_pending()
    assert "evt00094" not in {str(r["event_id"]) for r in rows}
    await store.finish("evt00094", "finished",
                       {"reason": "correct_answer"})


@pytest.mark.asyncio
async def test_slowmode_done_survives_finish_transition(pg_pool):
    """slowmode_done, выставленный во время settling (ранний
    restore сразу после settle), НЕ затирается finish():
    finish мёржит result, а не перезаписывает — иначе
    свипер повторял бы restore уже закрытого
    обязательства."""
    store = es.event_store
    await store.create(
        "evt00095", 15, 955, "guess_number",
        {"type": "coins", "amount": 10, "item_id": None},
        {"answer_mode": "chat"}, _deadline())
    assert await store.set_slowmode("evt00095", 0, 5) is True
    await store.settle("evt00095", {"winners": [4],
                                    "reason": "correct_answer",
                                    "payout": 10, "detail": ""})
    # Ранний restore: settling → mark_slowmode_done.
    await store.mark_slowmode_done("evt00095")
    row = await store.get("evt00095")
    res = row["result"]
    if isinstance(res, str):
        import json as _j
        res = _j.loads(res)
    assert (res or {}).get("slowmode_done") is True
    # finish() со своим result — slowmode_done обязан
    # сохраниться (merge, не overwrite).
    await store.finish("evt00095", "finished", {
        "reason": "correct_answer", "grant": "credited",
        "outcome": {"winners": [4]}})
    row = await store.get("evt00095")
    res = row["result"]
    if isinstance(res, str):
        import json as _j
        res = _j.loads(res)
    res = res or {}
    assert res.get("slowmode_done") is True
    assert res.get("grant") == "credited"
    assert (res.get("outcome") or {}).get("winners") == [4]
    # И строка не возвращается в pending.
    rows = await store.list_slowmode_pending()
    assert "evt00095" not in {str(r["event_id"]) for r in rows}


@pytest.mark.asyncio
async def test_settle_uses_atomic_actions_snapshot(pg_pool):
    """settle(builder): outcome вычисляется из снимка actions,
    зафиксированного FOR UPDATE — патч, пришедший «между», не
    теряется и не попадает в чужой итог."""
    store = es.event_store
    await store.create(
        "evt00070", 8, 800, "speed",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline())
    await store.patch_actions("evt00070", {"winner": 42})
    seen = {}

    def builder(row):
        import json as _j
        acts = row["actions"]
        if isinstance(acts, str):
            acts = _j.loads(acts)
        seen["actions"] = dict(acts)
        return {"winners": [int(acts["winner"])],
                "reason": "first_click", "payout": 100,
                "detail": ""}

    settled = await store.settle("evt00070", builder)
    assert settled is not None
    assert seen["actions"].get("winner") == 42
    row = await store.get("evt00070")
    res = row["result"]
    if isinstance(res, str):
        import json
        res = json.loads(res)
    assert res["outcome"]["winners"] == [42]
    # Патч после settle отклонён PG-гардом — снимок финален.
    assert await store.patch_actions(
        "evt00070", {"p:1": 1}) is False


@pytest.mark.asyncio
async def test_settle_state_machine(pg_pool):
    """active → settling → finished: settle атомарен и хранит
    outcome; settling держит слот канала; patch закрыт."""
    store = es.event_store
    await store.create(
        "evt00050", 6, 600, "raffle",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline())
    outcome = {"winners": [9], "reason": "raffle",
               "payout": 100, "detail": ""}
    settled = await store.settle("evt00050", outcome)
    assert settled is not None and settled["state"] == "settling"
    # Повторный settle — None (единственный финализатор).
    assert await store.settle("evt00050", {"outcome": {}}) is None
    # Settling держит слот: новый create на канале → None.
    assert await store.create(
        "evt00051", 6, 600, "dice",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline()) is None
    # Действия в settling закрыты.
    assert await store.patch_actions(
        "evt00050", {"p:1": 1}) is False
    # outcome сохранён в result.
    row = await store.get("evt00050")
    res = row["result"]
    if isinstance(res, str):
        import json
        res = json.loads(res)
    assert res["outcome"]["winners"] == [9]
    # finish settling → finished.
    closed = await store.finish("evt00050", "finished",
                                {"grant": "credited"})
    assert closed is not None and closed["state"] == "finished"
    # Слот освобождён.
    assert await store.create(
        "evt00052", 6, 600, "dice",
        {"type": "coins", "amount": 100, "item_id": None},
        {}, _deadline()) is not None


# ------------------------------------------------------- event_rewards

@pytest.mark.asyncio
async def test_event_reward_lifecycle(pg_pool):
    store = ers.event_reward_store
    row = await store.record("event:e1:1", "coins", 1, 42,
                             amount=250, item_id=None)
    assert row["status"] == "pending"
    # идемпотентно
    row2 = await store.record("event:e1:1", "coins", 1, 42,
                              amount=999)
    assert int(row2["amount"]) == 250
    claimed = await store.claim_key("event:e1:1")
    assert claimed is not None
    assert await store.claim_key("event:e1:1") is None  # lease занят
    ok = await store.complete("event:e1:1",
                              int(claimed["attempts"]))
    assert ok is True


@pytest.mark.asyncio
async def test_apply_reward_coins_idempotent(pg_pool):
    """coins: add_balance_once дедуплицирует по grant_key."""
    row = {"grant_key": "event:coins:1", "kind": "coins",
           "guild_id": 1, "user_id": 42, "amount": 300,
           "item_id": None}
    await event_rewards.apply_reward(row)
    await event_rewards.apply_reward(row)  # повтор — без дубля
    bal = await user_balance_store.get_balance(1, 42)
    assert bal == 300 + 100  # 100 стартовый бонус + 300
    # Третий вызов — всё ещё 400.
    await event_rewards.apply_reward(row)
    assert await user_balance_store.get_balance(1, 42) == 400


@pytest.mark.asyncio
async def test_apply_reward_xp_idempotent(pg_pool):
    row = {"grant_key": "event:xp:1", "kind": "xp",
           "guild_id": 1, "user_id": 42, "amount": 300,
           "item_id": None}
    await event_rewards.apply_reward(row)
    await event_rewards.apply_reward(row)
    stats = await pss.player_stats_store.get(1, 42)
    # 300 XP при xp_next=250 → level 2, xp=50.
    assert stats.level == 2
    assert stats.xp == 50
    # уровень не вырос повторно
    stats2 = await pss.player_stats_store.get(1, 42)
    assert stats2.level == 2 and stats2.xp == 50


@pytest.mark.asyncio
async def test_apply_reward_rep_idempotent(pg_pool):
    row = {"grant_key": "event:rep:1", "kind": "rep",
           "guild_id": 1, "user_id": 42, "amount": 2,
           "item_id": None}
    await event_rewards.apply_reward(row)
    await event_rewards.apply_reward(row)
    stats = await pss.player_stats_store.get(1, 42)
    assert int(stats.reputation or 0) == 2
    info = await __import__(
        "storage.rep_balance_store", fromlist=["x"]
    ).rep_balance_store.get_info(1, 42)
    assert info["balance"] >= 2 or info["earned_total"] >= 2


@pytest.mark.asyncio
async def test_apply_reward_item_missing_catalog_retries(pg_pool):
    """Отсутствующий предмет — ошибка (retry), приз не
    подменяется молча."""
    row = {"grant_key": "event:item:1", "kind": "item",
           "guild_id": 1, "user_id": 42, "amount": 0,
           "item_id": "no_such_item"}
    with pytest.raises(Exception):
        await event_rewards.apply_reward(row)


@pytest.mark.asyncio
async def test_apply_reward_item_real_inventory_and_dup_comp(
        pg_pool, tmp_path, monkeypatch):
    """Item-награда на реальном InventoryStore (JSON-файл):
    выдача подтверждается файлом, повтор — без дубля, а дубль
    разрешается компенсацией монетами через add_balance_once
    (реальный PG ledger, ключ ``<grant_key>:comp``)."""
    import json
    from types import SimpleNamespace
    import storage.shop_store as ss

    item = SimpleNamespace(id="sword", name="Меч", is_active=True)
    monkeypatch.setattr(ss.shop_store, "get_item",
                        lambda iid: item if iid == "sword" else None)
    inv_file = tmp_path / "player_inventory.json"
    inv_file.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ss, "INVENTORY_FILE", inv_file)
    ss.inventory_store.load()  # подхватить tmp-файл

    row = {"grant_key": "event:item:real", "kind": "item",
           "guild_id": 1, "user_id": 42, "amount": 0,
           "item_id": "sword"}
    assert await event_rewards.apply_reward(row) == "item"
    # Retry того же grant: mark 'item' + файл содержит предмет
    # (наша выдача до крэша) → 'owned', БЕЗ компенсации.
    assert await event_rewards.apply_reward(row) == "owned"
    data = json.loads(inv_file.read_text(encoding="utf-8"))
    assert len(data.get("1:42", [])) == 1

    # Другой grant: предмет УЖЕ был до выплаты → mark 'comp',
    # сумма заморожена в amount=77 (не из текущей настройки).
    row2 = {"grant_key": "event:item:real2", "kind": "item",
            "guild_id": 1, "user_id": 42, "amount": 77,
            "item_id": "sword"}
    assert await event_rewards.apply_reward(row2) == "comp:77"
    # Повтор — тот же ключ :comp, без дубля.
    assert await event_rewards.apply_reward(row2) == "comp:77"
    async with pg_pool.acquire() as conn:
        grant = await conn.fetchrow(
            "SELECT amount FROM match_coin_grants "
            "WHERE match_id = 'event:item:real2:comp' "
            "AND user_id = 42")
    assert grant is not None and int(grant["amount"]) == 77
    bal = await user_balance_store.get_balance(1, 42)
    await event_rewards.apply_reward(row2)
    assert await user_balance_store.get_balance(1, 42) == bal


@pytest.mark.asyncio
async def test_set_deadlines_rewrites_only_active(pg_pool):
    """set_deadlines: игровой таймер пересчитывается от
    фактической публикации карточки — deadline_at/close_at
    обновляются только пока событие state='active'; после
    перехода в settling/finished дедлайны не трогаются."""
    store = es.event_store
    d0 = _deadline(seconds=90)
    await store.create(
        "evt00096", 16, 956, "guess_number",
        {"type": "coins", "amount": 10, "item_id": None},
        {"answer_mode": "chat"}, d0)
    # Публикация была позже старта: дедлайн сдвигается
    # вперёд, close_at (None) остаётся None.
    d1 = _deadline(seconds=120)
    assert await store.set_deadlines("evt00096", d1, None) \
        is True
    row = await store.get("evt00096")
    got = row["deadline_at"]
    if got.tzinfo is None:
        got = got.replace(tzinfo=timezone.utc)
    assert abs((got - d1).total_seconds()) < 2
    assert row["close_at"] is None
    # settling → set_deadlines отклонён (state-guard).
    await store.settle("evt00096", {"winners": [],
                                    "reason": "timeout",
                                    "payout": 0, "detail": ""})
    d2 = _deadline(seconds=10)
    assert await store.set_deadlines("evt00096", d2, None) \
        is False
    row = await store.get("evt00096")
    got = row["deadline_at"]
    if got.tzinfo is None:
        got = got.replace(tzinfo=timezone.utc)
    assert abs((got - d1).total_seconds()) < 2
