"""Session 06 Player Hub: get_daily_status на реальном
PostgreSQL (pgserver, изолированный кластер).

Контракт (services/player_hub.get_daily_status):
- читает bonus_cooldowns БЕЗ начисления — read-only статус;
- свежий claim (кулдаун 12ч) → claimable=False + next_available_ts;
- истёкший кулдаун → claimable=True;
- отсутствие строки → claimable=True, streak=0;
- без DATABASE_URL → None (не маскируем «неизвестно» под «можно»).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import config
import services.player_hub as phub
import storage.db as dbmod

G = 5550001
U = 610000000000000099


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_phub_daily")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=8)
    prev_db_url = dbmod.DATABASE_URL
    prev_cfg_url = config.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    config.DATABASE_URL = pg_uri
    dbmod._pool = pool
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bonus_cooldowns (
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                last_claim TIMESTAMP,
                last_streak_date DATE,
                streak INTEGER DEFAULT 1,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
        await conn.execute("DELETE FROM bonus_cooldowns")
    try:
        yield pool
    finally:
        dbmod._pool = None
        dbmod.DATABASE_URL = prev_db_url
        config.DATABASE_URL = prev_cfg_url
        await pool.close()


@pytest.mark.asyncio
async def test_daily_status_cooldown_and_claimable(pg_pool):
    """Свежий claim → cooldown; >12ч → claimable; без строки →
    claimable со streak=0."""
    now = datetime.now()
    async with pg_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO bonus_cooldowns
               (guild_id, user_id, last_claim, last_streak_date,
                streak)
               VALUES ($1,$2,$3,$4,$5)""",
            G, U, now - timedelta(hours=1),
            (now - timedelta(days=1)).date(), 4)

    st = await phub.get_daily_status(G, U)
    assert st is not None
    assert st.claimable is False
    assert st.streak == 4
    assert st.next_available_ts > int(now.timestamp())

    async with pg_pool.acquire() as conn:
        await conn.execute(
            "UPDATE bonus_cooldowns SET last_claim=$3 "
            "WHERE guild_id=$1 AND user_id=$2",
            G, U, now - timedelta(hours=13))
    st2 = await phub.get_daily_status(G, U)
    assert st2.claimable is True
    assert st2.streak == 4

    st3 = await phub.get_daily_status(G, U + 1)
    assert st3.claimable is True and st3.streak == 0


@pytest.mark.asyncio
async def test_daily_status_no_db_returns_none(monkeypatch):
    """Без DATABASE_URL — None, не подменяем «неизвестно»."""
    monkeypatch.setattr(config, "DATABASE_URL", "")
    st = await phub.get_daily_status(G, U)
    assert st is None
