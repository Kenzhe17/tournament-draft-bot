"""PG-тесты settlement-safe drain_blocked_minigame_sessions.

SESSION 10 safety gate: возвраты идут через durable shop_operations
(kind=minigame_refund), идемпотентны, учитывают payout_processed,
MAX_BALANCE-остаток и повторный запуск.
"""

from __future__ import annotations

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from storage.minigame_store import drain_blocked_minigame_sessions
from storage.user_balance_store import user_balance_store

G, U1, U2 = 555, 1001, 1002

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS user_balance (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    balance INTEGER DEFAULT 100,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS match_coin_grants (
    match_id TEXT NOT NULL,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    amount INTEGER NOT NULL,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (match_id, user_id)
);
CREATE TABLE IF NOT EXISTS shop_operations (
    op_id TEXT PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    price INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS minigame_sessions (
    session_id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL,
    guild_id BIGINT NOT NULL,
    player1_id BIGINT NOT NULL,
    player1_bet INTEGER NOT NULL,
    player2_id BIGINT,
    player2_bet INTEGER,
    status TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    winner_id BIGINT,
    winnings INTEGER,
    payout_processed BOOLEAN DEFAULT FALSE
);
"""


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_mgd")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pool(pg_uri, monkeypatch):
    # Drain — migration-операция: тесты миграционного drain
    # явно включают gate (default OFF, fail-closed).
    monkeypatch.setenv("MIGRATION_OPERATIONS_ENABLED", "1")
    p = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    async with p.acquire() as conn:
        await conn.execute(SCHEMA_DDL)
        for t in ("user_balance", "match_coin_grants",
                  "shop_operations", "minigame_sessions"):
            await conn.execute(f"DELETE FROM {t}")
    prev_url, prev_pool = dbmod.DATABASE_URL, dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = p
    try:
        yield p
    finally:
        dbmod._pool = None
        dbmod.DATABASE_URL = prev_url
        await p.close()


async def _balance(pool, uid):
    row = await pool.fetchrow(
        "SELECT balance FROM user_balance WHERE guild_id=$1 AND user_id=$2",
        G, uid)
    return int(row["balance"]) if row else 0


async def _set_balance(pool, uid, amount):
    await pool.execute(
        "INSERT INTO user_balance (guild_id, user_id, balance) "
        "VALUES ($1,$2,$3) ON CONFLICT (guild_id,user_id) "
        "DO UPDATE SET balance=$3",
        G, uid, amount)


async def _add_session(pool, sid, status, p1=U1, b1=100,
                       p2=None, b2=None, game="guess_number",
                       winner=None, winnings=0, paid=False):
    await pool.execute(
        """INSERT INTO minigame_sessions
           (session_id, game_id, guild_id, player1_id, player1_bet,
            player2_id, player2_bet, status, winner_id, winnings,
            payout_processed)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",
        sid, game, G, p1, b1, p2, b2, status, winner, winnings, paid)


@pytest.mark.asyncio
async def test_drain_waiting_refunds_only_player1(pool):
    """waiting: списана только ставка p1 — p2-бет не возвращается."""
    await _set_balance(pool, U1, 0)
    await _add_session(pool, "s_wait", "waiting", b1=100)
    n = await drain_blocked_minigame_sessions()
    assert n == 1
    assert await _balance(pool, U1) == 100
    row = await pool.fetchrow(
        "SELECT status, payout_processed FROM minigame_sessions "
        "WHERE session_id='s_wait'")
    assert row["status"] == "cancelled"
    assert row["payout_processed"] is True


@pytest.mark.asyncio
async def test_drain_active_refunds_both_and_is_idempotent(pool):
    """active: обе ставки; повторный запуск не дублирует."""
    await _set_balance(pool, U1, 0)
    await _set_balance(pool, U2, 0)
    await _add_session(pool, "s_act", "active", b1=100,
                       p2=U2, b2=250)
    await drain_blocked_minigame_sessions()
    assert await _balance(pool, U1) == 100
    assert await _balance(pool, U2) == 250
    # Повторный запуск: сессия cancelled — не трогается.
    await drain_blocked_minigame_sessions()
    assert await _balance(pool, U1) == 100
    assert await _balance(pool, U2) == 250
    # И durable-операции не дублируются.
    ops = await pool.fetch(
        "SELECT op_id FROM shop_operations WHERE kind='minigame_refund'")
    assert len(ops) == 2


@pytest.mark.asyncio
async def test_drain_completed_unpaid_payout_held_for_review(pool):
    """P0 §3: completed + payout_processed=FALSE — ambiguous.

    Legacy process_payout начислял монеты ДО установки флага:
    crash между ними неотличим от «не выплачено». Авто-выплата
    запрещена — обязательство сохраняется для manual review,
    баланс и payout_processed не меняются."""
    await _set_balance(pool, U1, 0)
    await _add_session(pool, "s_done", "completed", b1=100,
                       p2=U2, b2=100, winner=U1, winnings=180,
                       paid=False)
    n = await drain_blocked_minigame_sessions()
    assert n == 0
    # Никаких начислений: ни winnings, ни возврата ставок.
    assert await _balance(pool, U1) == 0
    assert await _balance(pool, U2) == 0
    row = await pool.fetchrow(
        "SELECT status, payout_processed FROM minigame_sessions "
        "WHERE session_id='s_done'")
    assert row["status"] == "completed"
    assert row["payout_processed"] is False


@pytest.mark.asyncio
async def test_drain_launchable_game_untouched(pool):
    """blackjack (status=ready): сессия не закрывается."""
    await _set_balance(pool, U1, 50)
    await _add_session(pool, "s_bj", "active", game="blackjack",
                       b1=100, p2=U2, b2=100)
    await drain_blocked_minigame_sessions()
    assert await _balance(pool, U1) == 50
    row = await pool.fetchrow(
        "SELECT status FROM minigame_sessions WHERE session_id='s_bj'")
    assert row["status"] == "active"


@pytest.mark.asyncio
async def test_drain_refund_pending_retries_debt(pool):
    """refund_pending-статус: повторный проход досчитывает долг."""
    await _set_balance(pool, U1, 0)
    # Имитируем прерванный drain: refund_pending без операций —
    # первый проход создаст возврат и закроет.
    await _add_session(pool, "s_rp", "refund_pending", b1=70)
    n = await drain_blocked_minigame_sessions()
    assert n == 1
    assert await _balance(pool, U1) == 70
    row = await pool.fetchrow(
        "SELECT status FROM minigame_sessions WHERE session_id='s_rp'")
    assert row["status"] == "cancelled"
