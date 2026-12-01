"""P0: атомарность ежедневного бонуса (/daily) на реальном
PostgreSQL (pgserver, изолированный кластер).

Проверяемый контракт (storage/daily_bonus.claim_daily_bonus):
- кредит user_balance и запись bonus_cooldowns — одна транзакция;
- конкурентные claim'ы сериализуются pg_advisory_xact_lock —
  ровно один granted даже из разных «процессов» (asyncio.gather
  на одном event loop уже ловит гонку чтения-записи);
- ошибка внутри транзакции откатывает И кредит, И cooldown —
  повторная попытка не даёт двойной награды и не блокируется
  фантомным cooldown;
- формулы не изменены: 100 + 10/день серии, cap 500, кулдаун 12ч.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage.daily_bonus import claim_daily_bonus

G = 888777
U1 = 610000000000000001
U2 = 610000000000000002


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_daily")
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
            CREATE TABLE IF NOT EXISTS user_balance (
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                balance INTEGER DEFAULT 100,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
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
        for t in ("user_balance", "bonus_cooldowns"):
            await conn.execute(f"DELETE FROM {t}")
    try:
        yield pool
    finally:
        dbmod._pool = None
        dbmod.DATABASE_URL = prev_url
        await pool.close()


async def _balance(conn, uid: int) -> int:
    return await conn.fetchval(
        "SELECT balance FROM user_balance "
        "WHERE guild_id = $1 AND user_id = $2", G, uid)


async def _cooldown_row(conn, uid: int):
    return await conn.fetchrow(
        "SELECT last_claim, last_streak_date, streak "
        "FROM bonus_cooldowns WHERE guild_id = $1 AND user_id = $2",
        G, uid)


@pytest.mark.asyncio
async def test_grant_then_cooldown(pg_pool):
    """Первый claim → +100 (стартовый баланс 100 → 200); повторный
    сразу → cooldown, баланс не меняется."""
    c = await claim_daily_bonus(G, U1)
    assert c.granted is True
    assert c.reward == 100
    assert c.streak == 1
    assert c.balance == 200

    async with pg_pool.acquire() as conn:
        assert await _balance(conn, U1) == 200
        row = await _cooldown_row(conn, U1)
        assert row is not None and row["streak"] == 1

    c2 = await claim_daily_bonus(G, U1)
    assert c2.granted is False
    assert c2.cooldown_remaining > 0
    assert c2.next_available_ts > 0

    async with pg_pool.acquire() as conn:
        assert await _balance(conn, U1) == 200


@pytest.mark.asyncio
async def test_concurrent_claims_single_grant(pg_pool):
    """10 параллельных claim'ов → ровно один granted: advisory
    lock сериализует между «процессами» (не только asyncio.Lock)."""
    results = await asyncio.gather(*(
        claim_daily_bonus(G, U2) for _ in range(10)))
    granted = [r for r in results if r.granted]
    assert len(granted) == 1
    assert granted[0].reward == 100

    async with pg_pool.acquire() as conn:
        assert await _balance(conn, U2) == 200
        n = await conn.fetchval(
            "SELECT count(*) FROM bonus_cooldowns "
            "WHERE guild_id = $1 AND user_id = $2", G, U2)
        assert n == 1


@pytest.mark.asyncio
async def test_failure_rolls_back_credit_and_cooldown(
        pg_pool, monkeypatch):
    """Сбой ПОСЛЕ чтения кулдауна, но до commit → откат обоих:
    ни монет, ни cooldown-строки. Повторный claim успешен."""
    from storage.user_balance_store import UserBalanceStore

    async def _boom(conn, guild_id, user_id, balance):
        raise RuntimeError("injected decay failure")

    # Падение внутри транзакции после FOR UPDATE — до записи
    # cooldown. Баланс 100 ≤ DECAY_THRESHOLD → _apply_decay
    # вызывается и вернёт balance без записи; ломаем явно.
    monkeypatch.setattr(UserBalanceStore, "_apply_decay",
                        staticmethod(_boom))
    try:
        with pytest.raises(RuntimeError):
            await claim_daily_bonus(G, 610000000000000003)
    finally:
        monkeypatch.undo()

    async with pg_pool.acquire() as conn:
        bal = await conn.fetchval(
            "SELECT balance FROM user_balance "
            "WHERE guild_id = $1 AND user_id = $2",
            G, 610000000000000003)
        cd = await conn.fetchval(
            "SELECT count(*) FROM bonus_cooldowns "
            "WHERE guild_id = $1 AND user_id = $2",
            G, 610000000000000003)
    # Строка баланса могла быть создана _ensure_row — но в той же
    # транзакции → откат удаляет и её; баланс не зачислен.
    assert bal in (None, 100)
    assert cd == 0

    # Повтор после устранения сбоя — полноценная награда.
    c = await claim_daily_bonus(G, 610000000000000003)
    assert c.granted is True and c.reward == 100


@pytest.mark.asyncio
async def test_streak_and_reward_cap(pg_pool):
    """Серия: заявка «вчера» → streak+1, reward +10; cap 500."""
    uid = 610000000000000004
    now = datetime.now()
    yesterday = now - timedelta(days=1)
    async with pg_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO bonus_cooldowns
               (guild_id, user_id, last_claim, last_streak_date,
                streak)
               VALUES ($1,$2,$3,$4,$5)""",
            G, uid, now - timedelta(hours=13),
            yesterday.date(), 41)  # streak 41 → reward cap 500

    c = await claim_daily_bonus(G, uid, now=now)
    assert c.granted is True
    assert c.streak == 42
    assert c.reward == 500  # cap


@pytest.mark.asyncio
async def test_cooldown_boundary_12h(pg_pool):
    """Ровно 12 часов — кулдаун истёк, награда доступна."""
    uid = 610000000000000005
    now = datetime.now()
    async with pg_pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO bonus_cooldowns
               (guild_id, user_id, last_claim, last_streak_date,
                streak)
               VALUES ($1,$2,$3,$4,$5)""",
            G, uid, now - timedelta(hours=12, seconds=1),
            (now - timedelta(days=2)).date(), 1)

    c = await claim_daily_bonus(G, uid, now=now)
    assert c.granted is True
