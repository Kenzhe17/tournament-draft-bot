"""P0-01: воспроизведение рассинхрона team-membership на
синтетическом PostgreSQL (pgserver, изолированный кластер).

Проблема (см. docs/experience4/fix_verification.md и отчёт):
read-path ``get_by_member_in_guild`` читает ТОЛЬКО in-memory кэш
``_teams`` (загружается один раз в bot.py setup), а write-path
``join_team``/``create`` проверяет таблицу ``teams`` напрямую.

Два подтверждённых механизма расхождения:

1. **Дублирующее членство (multi_team_members)** — legacy-данные,
   где один user_id оказался в ``members`` двух команд одного
   guild (гонка до атомарного join / ручные правки). Кэш возвращает
   ПРОИЗВОЛЬНУЮ из двух команд, а join/create падают с
   ``user_in_other_team``/``already_in_team``. Детектор —
   ``squad_schema._audit_legacy_teams`` → ``multi_team_members``.

2. **Протухший/пустой кэш** — ``load_from_postgres`` упал при
   старте или второй инстанс бота пишет в ту же БД: кэш не знает о
   членстве → UI «нет команды», а join/create отвечают
   «уже в команде». Кэш не имеет периодической инвалидации.

Тест демонстрирует ОБА механизма и ожидаемое поведение после
исправления (см. patch request в docs/experience4/patches/).
"""

from __future__ import annotations

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from models.team import Team
from storage import squad_schema
from storage.team_store import TeamStoreError, team_store

G = 888001
USER = 1071029705584689174  # player из P0-01
CAPTAIN_A = 700000000000000001
CAPTAIN_B = 700000000000000002
CAPTAIN_C = 700000000000000003


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_p001")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=8)
    prev_url = dbmod.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS teams (
                team_id TEXT PRIMARY KEY,
                team_name TEXT NOT NULL,
                password TEXT NOT NULL DEFAULT '',
                captain_id BIGINT NOT NULL,
                guild_id BIGINT NOT NULL,
                members BIGINT[] NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await squad_schema.ensure_squad_schema(conn)
        for t in ("team_invites", "team_applications", "team_lfg",
                  "team_audit", "squad_hub_state", "teams"):
            await conn.execute(f"DELETE FROM {t}")
    team_store._teams.clear()
    team_store._roster.clear()
    try:
        yield pool
    finally:
        team_store._teams.clear()
        team_store._roster.clear()
        dbmod._pool = None
        dbmod.DATABASE_URL = prev_url
        await pool.close()


async def _insert_team(conn, team_id: str, name: str, captain: int,
                       members: list[int], gid: int = G) -> None:
    await conn.execute(
        """INSERT INTO teams (team_id, team_name, password,
               password_hash, captain_id, guild_id, members,
               join_mode, recruiting, purpose, description,
               requirements, logo_url, created_at, updated_at)
           VALUES ($1,$2,'',$3,$4,$5,$6,'open',TRUE,'casual','',
                   '{}'::jsonb,'',now(),now())""",
        team_id, name, "", captain, gid, members)


async def _reload_cache() -> None:
    team_store._teams.clear()
    team_store._roster.clear()
    await team_store.load_from_postgres()


# ----------------------------------------------------------------------
# Сценарий 1: дублирующее членство в PG (multi_team_members)
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_duplicate_membership_divergence(pg_pool):
    """USER в members двух команд → кэш произволен, join/create
    fail-closed по DB. Это и есть P0-01: «у меня команда X» и
    «вы уже в другой команде» одновременно."""
    async with pg_pool.acquire() as conn:
        await _insert_team(conn, "team-a", "Alpha", CAPTAIN_A,
                           [CAPTAIN_A, USER])
        await _insert_team(conn, "team-b", "Beta", CAPTAIN_B,
                           [CAPTAIN_B, USER])
        await _insert_team(conn, "team-c", "Gamma", CAPTAIN_C,
                           [CAPTAIN_C])

    await _reload_cache()

    # Read-path: возвращает ОДНУ из двух команд (dict-order) —
    # недетерминированно для пользователя.
    found = team_store.get_by_member_in_guild(G, USER)
    assert found is not None
    assert found.team_id in ("team-a", "team-b")

    # Write-path: join в третью команду → DB-истина → ошибка.
    with pytest.raises(TeamStoreError) as ei:
        await team_store.join_team("team-c", USER, G, via="open")
    assert ei.value.code == "user_in_other_team"

    # Create новой команды тем же пользователем → already_in_team.
    with pytest.raises(TeamStoreError) as ei2:
        await team_store.create(Team(
            team_id="", team_name="Delta", captain_id=USER,
            guild_id=G, members=[USER]))
    assert ei2.value.code == "already_in_team"

    # Детектор squad_schema видит коррупцию.
    async with pg_pool.acquire() as conn:
        report = await squad_schema._audit_legacy_teams(conn)
    assert any(e["user_id"] == USER
               for e in report["multi_team_members"])


# ----------------------------------------------------------------------
# Сценарий 2: пустой/протухший кэш vs PG-истина
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_stale_empty_cache_shows_no_team_but_db_has_one(
        pg_pool):
    """Кэш пуст (load_from_postgres не отработал / второй инстанс):
    UI говорит «нет команды», но join/create отвечают
    «уже в команде»."""
    async with pg_pool.acquire() as conn:
        for t in ("team_invites", "team_applications", "team_lfg",
                  "team_audit", "squad_hub_state", "teams"):
            await conn.execute(f"DELETE FROM {t}")
        await _insert_team(conn, "team-x", "XRay", CAPTAIN_A,
                           [CAPTAIN_A, USER])

    # Имитируем startup-fail: кэш НЕ загружен.
    team_store._teams.clear()
    team_store._roster.clear()

    assert team_store.get_by_member_in_guild(G, USER) is None
    assert team_store.get_by_member(USER) is None

    # Write-path видит PG-истину.
    async with pg_pool.acquire() as conn:
        await _insert_team(conn, "team-y", "Yankee", CAPTAIN_B,
                           [CAPTAIN_B])
    with pytest.raises(TeamStoreError) as ei:
        await team_store.join_team("team-y", USER, G, via="open")
    assert ei.value.code == "user_in_other_team"

    with pytest.raises(TeamStoreError) as ei2:
        await team_store.create(Team(
            team_id="", team_name="Zulu", captain_id=USER,
            guild_id=G, members=[USER]))
    assert ei2.value.code == "already_in_team"


# ----------------------------------------------------------------------
# Сценарий 3: обратное расхождение — ghost-команда в кэше
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_ghost_team_in_cache_after_db_delete(pg_pool):
    """Команда удалена в БД (другой инстанс/ручная правка), но кэш
    её ещё держит → UI показывает несуществующую команду."""
    async with pg_pool.acquire() as conn:
        for t in ("team_invites", "team_applications", "team_lfg",
                  "team_audit", "squad_hub_state", "teams"):
            await conn.execute(f"DELETE FROM {t}")
        await _insert_team(conn, "team-g", "Ghost", CAPTAIN_A,
                           [CAPTAIN_A, USER])

    await _reload_cache()
    assert team_store.get_by_member_in_guild(G, USER) is not None

    # Удаляем напрямую в БД, минуя store (эмуляция второго инстанса).
    async with pg_pool.acquire() as conn:
        await conn.execute("DELETE FROM teams WHERE team_id = 'team-g'")

    # Кэш всё ещё «помнит» команду.
    ghost = team_store.get_by_member_in_guild(G, USER)
    assert ghost is not None and ghost.team_id == "team-g"

    # А DB-операции над ней уже невозможны.
    with pytest.raises(TeamStoreError) as ei:
        await team_store.join_team("team-g", CAPTAIN_B, G, via="open")
    assert ei.value.code == "team_not_found"
