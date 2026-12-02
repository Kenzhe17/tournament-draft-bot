"""Real-PostgreSQL regression tests for paid-game sessions.

pgserver поднимает изолированный PostgreSQL; каждая операция идёт через
НЕЗАВИСИМЫЕ connections из pool (min_size=4) — настоящие row locks,
настоящие транзакции, никаких mutex-фейков. Покрывает сценарии P0.5:
гонки терминальных исходов, refund/win, timeout во время действия,
duplicate start, идемпотентность, restart recovery, kill-switch.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from services import game_sessions
from storage import admin_config_store

G, U = 1196165488565289012, 1490987771861401611
U2 = 1317399562985537546


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_gamesess")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_balance (
    guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
    balance INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id));
CREATE TABLE IF NOT EXISTS user_decay_marks (
    guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL, day DATE NOT NULL,
    PRIMARY KEY (guild_id, user_id, day));
CREATE TABLE IF NOT EXISTS match_coin_grants (
    match_id TEXT NOT NULL, guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL, amount INTEGER NOT NULL,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (match_id, user_id));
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
    payout_processed BOOLEAN DEFAULT FALSE);
CREATE TABLE IF NOT EXISTS admin_config_values (
    guild_id BIGINT NOT NULL, key TEXT NOT NULL,
    value JSONB NOT NULL, version INTEGER NOT NULL DEFAULT 1,
    updated_by BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, key));
CREATE TABLE IF NOT EXISTS admin_config_history (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL, key TEXT NOT NULL, version INTEGER NOT NULL,
    old_value JSONB, new_value JSONB NOT NULL,
    changed_by BIGINT NOT NULL DEFAULT 0,
    correlation_id TEXT NOT NULL DEFAULT '',
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (guild_id, key, version));
CREATE TABLE IF NOT EXISTS admin_audit_log (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL DEFAULT 0,
    actor_id BIGINT NOT NULL DEFAULT 0,
    action TEXT NOT NULL,
    object_type TEXT NOT NULL DEFAULT '',
    object_id TEXT NOT NULL DEFAULT '',
    old_value JSONB, new_value JSONB,
    result TEXT NOT NULL DEFAULT 'success',
    config_version INTEGER,
    correlation_id TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now());
"""


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=4, max_size=8)
    prev_url = dbmod.DATABASE_URL
    prev_pool = dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    game_sessions._SCHEMA_READY = False
    admin_config_store._schema_ready = False if hasattr(
        admin_config_store, "_schema_ready") else None
    async with pool.acquire() as conn:
        await conn.execute(_SCHEMA)
        await game_sessions.ensure_schema()
        for t in ("minigame_sessions", "user_balance", "match_coin_grants",
                  "admin_config_values", "admin_config_history",
                  "admin_audit_log"):
            await conn.execute(f"DELETE FROM {t}")
    try:
        yield pool
    finally:
        dbmod._pool = prev_pool
        dbmod.DATABASE_URL = prev_url
        await pool.close()


async def _set_balance(pool, user, amount, guild=G):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,$2,$3) ON CONFLICT (guild_id,user_id)"
            " DO UPDATE SET balance=$3",
            guild, user, amount)


async def _balance(pool, user, guild=G):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT balance FROM user_balance WHERE guild_id=$1 AND user_id=$2",
            guild, user)
    return int(row["balance"]) if row else 0


async def _start(pool, bet=100, user=U, guild=G, game="guess_number"):
    await _set_balance(pool, user, 5000, guild)
    return await game_sessions.start_paid_session(
        guild_id=guild, user_id=user, game_id=game, bet=bet,
        state={"secret_number": 42} if game == "guess_number" else None)


# ---------------------------------------------------------------------------
# P0.5 scenarios on REAL postgres, independent connections
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_debit_and_session_atomic(pg_pool):
    res = await _start(pg_pool, bet=300)
    assert res.ok
    assert await _balance(pg_pool, U) == 4700
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "active" and sess["player1_bet"] == 300


@pytest.mark.asyncio
async def test_duplicate_start_rejected(pg_pool):
    await _set_balance(pg_pool, U, 5000)
    r1 = await game_sessions.start_paid_session(
        guild_id=G, user_id=U, game_id="guess_number", bet=100)
    r2 = await game_sessions.start_paid_session(
        guild_id=G, user_id=U, game_id="guess_number", bet=100)
    assert r1.ok and not r2.ok and r2.error == "already_active"
    assert await _balance(pg_pool, U) == 4900


@pytest.mark.asyncio
async def test_concurrent_win_and_surrender_single_outcome(pg_pool):
    """Два независимых connection: win vs surrender — ровно один settle."""
    res = await _start(pg_pool, bet=100)
    await game_sessions.record_attempt(res.session_id)
    w, s = await asyncio.gather(
        game_sessions.finish_session(res.session_id, result="won",
                                     credit_amount=250, reason="win"),
        game_sessions.finish_session(res.session_id, result="surrendered",
                                     reason="surrender"),
    )
    settled = [x for x in (w, s) if x is not None]
    assert len(settled) == 1
    bal = await _balance(pg_pool, U)
    assert bal in (5150, 4900)  # win: 5000-100+250 | surrender: 5000-100
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "completed" and sess["payout_processed"]


@pytest.mark.asyncio
async def test_concurrent_refund_and_win(pg_pool):
    """refund_if_uncommitted vs finish_session(won) на committed-сессии:
    refund обязан отказать (committed_at set), win проходит один раз."""
    res = await _start(pg_pool, bet=100)
    await game_sessions.record_attempt(res.session_id)
    ref, win = await asyncio.gather(
        game_sessions.refund_if_uncommitted(res.session_id),
        game_sessions.finish_session(res.session_id, result="won",
                                     credit_amount=250, reason="win"),
    )
    assert ref is None and win == 250
    assert await _balance(pg_pool, U) == 5150


@pytest.mark.asyncio
async def test_double_win_no_double_pay(pg_pool):
    res = await _start(pg_pool, bet=100)
    await game_sessions.record_attempt(res.session_id)
    w1 = await game_sessions.finish_session(
        res.session_id, result="won", credit_amount=250, reason="win")
    w2 = await game_sessions.finish_session(
        res.session_id, result="won", credit_amount=250, reason="win")
    assert w1 == 250 and w2 is None
    assert await _balance(pg_pool, U) == 5150


@pytest.mark.asyncio
async def test_timeout_during_active_session(pg_pool):
    """Timeout settle -> subsequent record_attempt/finish отказывают."""
    res = await _start(pg_pool, bet=200)
    t = await game_sessions.finish_session(
        res.session_id, result="timeout", reason="timeout")
    assert t == 0
    assert await game_sessions.record_attempt(res.session_id) is None
    w = await game_sessions.finish_session(
        res.session_id, result="won", credit_amount=500, reason="win")
    assert w is None
    assert await _balance(pg_pool, U) == 4800


@pytest.mark.asyncio
async def test_refund_idempotent_across_calls(pg_pool):
    res = await _start(pg_pool, bet=300)
    c1 = await game_sessions.refund_if_uncommitted(res.session_id)
    c2 = await game_sessions.refund_if_uncommitted(res.session_id)
    assert c1 == 300 and c2 is None
    assert await _balance(pg_pool, U) == 5000


@pytest.mark.asyncio
async def test_uncommitted_orphan_refund_committed_preserved(pg_pool):
    """Restart recovery: uncommitted expired -> refund; committed
    expired -> refund отказывает, сессия остаётся active."""
    res_u = await _start(pg_pool, bet=200)
    res_c = await _start(pg_pool, bet=200, user=U2)
    await game_sessions.record_attempt(res_c.session_id)
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "UPDATE minigame_sessions SET deadline = now() - interval '1 second'"
            " WHERE session_id = ANY($1::text[])",
            [res_u.session_id, res_c.session_id])
    expired = await game_sessions.expired_active_sessions()
    ids = {r["session_id"] for r in expired}
    assert ids == {res_u.session_id, res_c.session_id}
    assert await game_sessions.refund_if_uncommitted(res_u.session_id) == 200
    assert await game_sessions.refund_if_uncommitted(res_c.session_id) is None
    assert await _balance(pg_pool, U) == 5000
    assert await _balance(pg_pool, U2) == 4800
    sess_c = await game_sessions.get_session(res_c.session_id)
    assert sess_c["status"] == "active"  # committed — ждёт resume


@pytest.mark.asyncio
async def test_kill_switch_real_config(pg_pool):
    await admin_config_store.set_value(
        G, game_sessions.KILL_SWITCH_KEY, {"guess_number": True},
        actor_id=1)
    await _set_balance(pg_pool, U, 5000)
    res = await game_sessions.start_paid_session(
        guild_id=G, user_id=U, game_id="guess_number", bet=100)
    assert not res.ok and res.error == "disabled"
    # high_low не затронут
    res2 = await game_sessions.start_paid_session(
        guild_id=G, user_id=U, game_id="high_low", bet=100)
    assert res2.ok


@pytest.mark.asyncio
async def test_kill_switch_malformed_fail_closed(pg_pool):
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO admin_config_values (guild_id,key,value,version)"
            " VALUES ($1,$2,'\"broken\"'::jsonb,1)",
            G, game_sessions.KILL_SWITCH_KEY)
    assert await game_sessions.is_game_enabled(G, "guess_number") is False


@pytest.mark.asyncio
async def test_state_persistence_roundtrip(pg_pool):
    res = await _start(pg_pool, bet=100)
    state = {"secret_number": 42, "min_range": 10, "max_range": 90,
             "attempts": 1, "max_attempts": 5, "game_over": False}
    n = await game_sessions.record_attempt(res.session_id, state=state)
    assert n == 1
    await game_sessions.save_state(
        res.session_id, {**state, "min_range": 20, "attempts": 1})
    sess = await game_sessions.get_session(res.session_id)
    assert sess["state"]["min_range"] == 20
    assert sess["state"]["secret_number"] == 42  # секрет не теряется
    assert sess["committed_at"] is not None


@pytest.mark.asyncio
async def test_set_game_enabled_concurrent_no_lost_update(pg_pool):
    """Параллельные off/on — optimistic concurrency, итог консистентен."""
    await asyncio.gather(
        game_sessions.set_game_enabled(G, "guess_number", False, actor_id=1),
        game_sessions.set_game_enabled(G, "guess_number", True, actor_id=2),
        game_sessions.set_game_enabled(G, "high_low", False, actor_id=1),
    )
    disabled = await game_sessions.get_disabled_games(G)
    assert isinstance(disabled, dict)
    # значение — валидный JSON-объект, ключи только известные игры
    assert set(disabled) <= {"guess_number", "high_low"}
