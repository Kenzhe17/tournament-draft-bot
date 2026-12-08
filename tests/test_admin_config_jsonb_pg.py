"""PG-интеграция: JSONB-десериализация admin_config_store на реальном
PostgreSQL (pgserver, изолированный кластер) + asyncpg.

Регрессия hotfix'а: asyncpg отдаёт json/jsonb колонки как str.
Без декодирования на границе стора settings_service кэшировал
строку, coerce(type="json") пропускал её как есть, а потребители
(event_config → enabled_games) молча получали None — json-настройки
из Control Center не применялись.

Проверяем полный цикл на реальной БД:
set_value → PostgreSQL JSONB → refresh_all/refresh_key →
settings_service.peek/get → event_config.event_settings →
enabled_games; LISTEN/NOTIFY без рестарта; rollback без
двойного JSON-кодирования; аудит/история в Python-типах.
"""

from __future__ import annotations

import asyncio
import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")

from services import event_config, event_games
from services.settings_service import SettingsService
from storage import admin_config_store as store

GUILD = 1196165488565289012
DISABLED_KEY = "events.disabled_types"
DISABLED_TYPES = ["speed", "raffle", "chests", "last_click",
                  "guess_number"]
ENABLED_7 = {"quick_math", "minority", "dice", "growing", "word",
             "krokodil", "history_kz"}


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_jsonb")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri, monkeypatch):
    import storage.db as dbmod
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    prev = dbmod._pool
    dbmod._pool = pool
    await store.init_schema()
    async with pool.acquire() as conn:
        for t in ("admin_config_values", "admin_config_history",
                  "admin_audit_log", "admin_action_requests",
                  "admin_role_permissions", "admin_templates",
                  "admin_service_status"):
            await conn.execute(f"DELETE FROM {t}")
    try:
        yield pool
    finally:
        dbmod._pool = prev
        await pool.close()


@pytest_asyncio.fixture
async def service(pg_pool):
    svc = SettingsService(poll_interval=3600)
    await svc.init()
    try:
        yield svc
    finally:
        await svc.stop()


async def _raw_value(pg_pool, guild_id: int, key: str):
    async with pg_pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT value::text FROM admin_config_values"
            " WHERE guild_id = $1 AND key = $2", guild_id, key)


# ------------------------------------------------------------ store types

@pytest.mark.asyncio
async def test_jsonb_types_roundtrip(pg_pool):
    """list/dict/bool/int/float/str/пустые — все возвращаются
    Python-типами, а не str."""
    cases = [
        ("events.disabled_types", ["a", "b"]),
        ("events.type_weights", {"speed": 2.5, "dice": 0.5}),
        ("events.reward_weights", {}),
        ("feature.welcome_enabled", True),
        ("elo.kill_weight", 0.5),
        ("elo.min_match_elo", 100),
        ("discord.tournament_channels", []),
    ]
    for key, value in cases:
        await store.set_value(777001, key, value, actor_id=42)
        row = await store.get_value(777001, key)
        assert row["value"] == value, (key, row["value"])
        assert not isinstance(row["value"], str) or \
            isinstance(value, str), (key, type(row["value"]))


@pytest.mark.asyncio
async def test_no_double_encoding_in_db(pg_pool):
    """В jsonb-колонках лежит JSON-массив/объект, а не JSON-строка."""
    await store.set_value(777002, DISABLED_KEY, DISABLED_TYPES)
    raw = await _raw_value(pg_pool, 777002, DISABLED_KEY)
    assert raw is not None
    assert raw.startswith("[")  # массив, не "[...]" строка
    assert json.loads(raw) == DISABLED_TYPES

    # history.new_value — тоже массив, не строка
    async with pg_pool.acquire() as conn:
        h = await conn.fetchrow(
            "SELECT new_value::text AS nv, old_value::text AS ov"
            " FROM admin_config_history"
            " WHERE guild_id = $1 AND key = $2", 777002, DISABLED_KEY)
    assert h["nv"].startswith("[")
    assert h["ov"] is None  # первая версия — old_value NULL


# ------------------------------------------------- полный цикл событиях

@pytest.mark.asyncio
async def test_disabled_types_end_to_end(service, pg_pool, monkeypatch):
    """Боевой сценарий: guild-scope disabled_types → ровно 7 типов."""
    monkeypatch.setattr(event_config, "settings_service", service)
    await store.set_value(GUILD, DISABLED_KEY, DISABLED_TYPES,
                          actor_id=1)
    await service.refresh_all()

    got = await service.get(GUILD, DISABLED_KEY)
    assert got == DISABLED_TYPES
    assert isinstance(got, list)
    peeked = service.peek(GUILD, DISABLED_KEY)
    assert peeked == DISABLED_TYPES

    # event_config → enabled_games: ровно 7 разрешённых типов
    s = event_config.event_settings(GUILD)
    assert s["disabled_types"] == DISABLED_TYPES
    enabled = event_games.enabled_games(
        s["disabled_types"], s["type_weights"])
    assert set(enabled) == ENABLED_7
    assert len(enabled) == 7

    # pick_game никогда не выбирает отключённые типы
    rng = random.Random(0)
    for _ in range(300):
        g = event_games.pick_game(enabled, s["type_weights"], rng)
        assert g in ENABLED_7

    # global-scope не затронут
    assert await service.get(None, DISABLED_KEY) == []


@pytest.mark.asyncio
async def test_weights_and_rewards_are_dicts(service, pg_pool,
                                             monkeypatch):
    """type_weights/reward_weights через тот же путь — dict, не str."""
    monkeypatch.setattr(event_config, "settings_service", service)
    tw = {"speed": 3, "raffle": 1}
    rw = {"coins": 60, "xp": 25, "rep": 10, "item": 5}
    await store.set_value(GUILD, "events.type_weights", tw)
    await store.set_value(GUILD, "events.reward_weights", rw)
    await service.refresh_all()

    s = event_config.event_settings(GUILD)
    assert s["type_weights"] == tw
    assert s["reward_weights"] == rw
    enabled = event_games.enabled_games(None, s["type_weights"])
    assert len(enabled) == 12  # без disabled — все типы доступны


# ------------------------------------------------------------- NOTIFY/кэш

@pytest.mark.asyncio
async def test_notify_updates_cache_without_restart(service, pg_pool):
    """LISTEN/NOTIFY: set_value → кэш сервиса обновляется сам."""
    await service.start_sync()
    try:
        # NOTIFY не буферизуется: ждём, пока listener реально
        # подпишется, иначе set_value уйдёт мимо.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10
        while service._listener_conn is None and loop.time() < deadline:
            await asyncio.sleep(0.05)
        assert service._listener_conn is not None
        await asyncio.sleep(0.2)  # add_listener внутри цикла
        await store.set_value(777003, "events.type_weights",
                              {"dice": 5})
        # ждём применения NOTIFY (poll-fallback 3600с не поможет —
        # только listener)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10
        while loop.time() < deadline:
            if service.peek(777003, "events.type_weights") == {"dice": 5}:
                break
            await asyncio.sleep(0.1)
        assert service.peek(777003, "events.type_weights") == {"dice": 5}
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_refresh_key_picks_external_change(service, pg_pool):
    """refresh_key (путь _safe_refresh из NOTIFY) подхватывает
    внешнюю запись."""
    await store.set_value(777004, DISABLED_KEY, ["dice"])
    await service.refresh_key(777004, DISABLED_KEY)
    assert service.peek(777004, DISABLED_KEY) == ["dice"]


# ---------------------------------------------------------------- rollback

@pytest.mark.asyncio
async def test_rollback_restores_array_not_string(service, pg_pool):
    """rollback_to_version не должен создавать JSON-строку вместо
    массива (двойное кодирование через _j(str))."""
    v1 = ["speed", "raffle"]
    await store.set_value(777005, DISABLED_KEY, v1, actor_id=1)
    await store.set_value(777005, DISABLED_KEY, ["dice"], actor_id=1)

    row = await store.rollback_to_version(777005, DISABLED_KEY, 1,
                                          actor_id=1)
    assert row["value"] == v1
    assert isinstance(row["value"], list)

    # в БД — массив, не строка
    raw = await _raw_value(pg_pool, 777005, DISABLED_KEY)
    assert raw.startswith("[")
    assert json.loads(raw) == v1

    # и через сервис — list
    await service.refresh_key(777005, DISABLED_KEY)
    assert service.peek(777005, DISABLED_KEY) == v1


@pytest.mark.asyncio
async def test_history_and_audit_decoded(pg_pool):
    """История и аудит возвращают Python-объекты, не JSON-строки."""
    await store.set_value(777006, DISABLED_KEY, ["a"], actor_id=7)
    await store.set_value(777006, DISABLED_KEY, ["b", "c"], actor_id=7)

    hist = await store.get_history(777006, DISABLED_KEY)
    assert len(hist) == 2
    v2, v1 = hist[0], hist[1]
    assert v2["new_value"] == ["b", "c"]
    assert v2["old_value"] == ["a"]
    assert v1["new_value"] == ["a"]
    assert v1["old_value"] is None

    audit = await store.list_audit(guild_id=777006)
    sets = [a for a in audit if a["action"] == "config.set"]
    assert len(sets) == 2
    new_vals = {json.dumps(a["new_value"], sort_keys=True)
                for a in sets}
    assert json.dumps(["a"], sort_keys=True) in new_vals
    assert json.dumps(["b", "c"], sort_keys=True) in new_vals
    # old_value второй записи — декодированный список
    second = next(a for a in sets if a["new_value"] == ["b", "c"])
    assert second["old_value"] == ["a"]


# ------------------------------------------------------------- scope/кэш

@pytest.mark.asyncio
async def test_guild_and_global_scope(service, pg_pool):
    """Guild row и global row независимы. scope=both резолвит
    effective_gid = guild_id, если он передан, иначе global —
    цепочки «guild → global → default» в коде нет (peek/get
    читают только effective_gid)."""
    await store.set_value(0, "events.type_weights", {"g": 1})
    await store.set_value(777007, "events.type_weights", {"l": 2})
    await service.refresh_all()

    assert await service.get(777007, "events.type_weights") == {"l": 2}
    assert await service.get(None, "events.type_weights") == {"g": 1}
    assert service.peek(777007, "events.type_weights") == {"l": 2}
    # guild без своей записи → default (global не подставляется)
    assert await service.get(888008, "events.type_weights") == {}


@pytest.mark.asyncio
async def test_poll_diff_sees_json_values(service, pg_pool):
    """Poll-fallback (_poll_diff) тоже переносит декодированные
    значения — версия совпадает, кэш обновляется."""
    await store.set_value(777009, DISABLED_KEY, ["word"])
    await service._poll_diff()
    assert service.peek(777009, DISABLED_KEY) == ["word"]


@pytest.mark.asyncio
async def test_scalar_and_nested_values(pg_pool):
    """Вложенные структуры и скаляры не повреждаются."""
    nested = {"a": [{"b": [1, 2, {"c": None}]}, "x"], "n": 3.14}
    await store.set_value(777010, "events.content_word_difficulty_weights",
                          nested)
    row = await store.get_value(777010,
                                "events.content_word_difficulty_weights")
    assert row["value"] == nested
