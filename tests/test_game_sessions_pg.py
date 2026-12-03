"""Real-PostgreSQL regression tests for paid-game sessions.

pgserver поднимает изолированный PostgreSQL; каждая операция идёт через
НЕЗАВИСИМЫЕ connections из pool (min_size=4) — настоящие row locks,
настоящие транзакции, никаких mutex-фейков. Покрывает сценарии P0.5:
гонки терминальных исходов, refund/win, timeout во время действия,
duplicate start, идемпотентность, restart recovery, kill-switch.
"""

from __future__ import annotations

import asyncio
import json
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
        for t in ("minigame_sessions", "minigame_actions", "user_balance",
                  "match_coin_grants", "admin_config_values",
                  "admin_config_history", "admin_audit_log"):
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


# ---------------------------------------------------------------------------
# P0.1–P0.4: transactional action engine on REAL postgres
# ---------------------------------------------------------------------------

def _guess_compute(guess: int, secret: int = 42):
    """Минимальная копия guess_number compute для тестов engine."""
    def compute(st, sess):
        if st.get("game_over"):
            raise game_sessions.ActionReject("game_over")
        mn, mx = int(st.get("min_range", 1)), int(st.get("max_range", 100))
        if guess < mn or guess > mx:
            raise game_sessions.ActionReject("out_of_range")
        attempts = int(st.get("attempts", 0))
        max_att = int(st.get("max_attempts", 5))
        bet = int(sess["player1_bet"])
        ns = dict(st)
        ns["attempts"] = attempts + 1
        if guess == secret:
            ns["game_over"] = True
            w = bet * 5 // 2
            return {"state": ns, "counts_attempt": True,
                    "action_result": {"kind": "won", "winnings": w},
                    "terminal": {"result": "won", "reason": "win",
                                 "credit_amount": w}}
        if attempts + 1 >= max_att:
            ns["game_over"] = True
            return {"state": ns, "counts_attempt": True,
                    "action_result": {"kind": "lost"},
                    "terminal": {"result": "lost",
                                 "reason": "attempts_exhausted",
                                 "credit_amount": 0}}
        if guess < secret:
            ns["min_range"] = guess + 1
            hint = "bigger"
        else:
            ns["max_range"] = guess - 1
            hint = "smaller"
        return {"state": ns, "counts_attempt": True,
                "action_result": {"kind": "hint", "hint": hint},
                "terminal": None}
    return compute


_GUESS_STATE = {"secret_number": 42, "min_range": 1, "max_range": 100,
                "attempts": 0, "max_attempts": 5, "game_over": False,
                "_gen": 0}


async def _start_guess(pool, bet=100, user=U, state=None):
    await _set_balance(pool, user, 5000)
    return await game_sessions.start_paid_session(
        guild_id=G, user_id=user, game_id="guess_number", bet=bet,
        state=state if state is not None else dict(_GUESS_STATE))


@pytest.mark.asyncio
async def test_apply_action_win_atomic_and_replay(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    out = await game_sessions.apply_action(
        res.session_id, action_id="a1", guild_id=G, user_id=U,
        compute=_guess_compute(42))
    assert out.ok and not out.replayed
    assert out.terminal["result"] == "won" and out.terminal["credited"] == 250
    assert await _balance(pg_pool, U) == 5150
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "completed" and sess["attempts"] == 1
    assert sess["ended_reason"] == "win" and sess["settled_amount"] == 250

    rep = await game_sessions.apply_action(
        res.session_id, action_id="a1", guild_id=G, user_id=U,
        compute=_guess_compute(43))
    assert rep.ok and rep.replayed
    assert rep.action_result == out.action_result
    assert rep.terminal["result"] == "won"
    assert await _balance(pg_pool, U) == 5150
    sess2 = await game_sessions.get_session(res.session_id)
    assert sess2["attempts"] == 1


@pytest.mark.asyncio
async def test_apply_action_keeps_absolute_deadline(pg_pool):
    """rev.5: game deadline is absolute (view timeout) — actions do
    NOT slide it. Recovery lease is extended only by claim_orphan."""
    res = await _start_guess(pg_pool, bet=100)
    before = (await game_sessions.get_session(res.session_id))["deadline"]
    out = await game_sessions.apply_action(
        res.session_id, action_id="h1", guild_id=G, user_id=U,
        compute=_guess_compute(10))
    assert out.ok and out.terminal is None
    assert out.state["min_range"] == 11 and out.state["attempts"] == 1
    sess = await game_sessions.get_session(res.session_id)
    assert sess["committed_at"] is not None
    assert sess["deadline"] == before
    bad = await game_sessions.apply_action(
        res.session_id, action_id="h2", guild_id=G, user_id=U,
        compute=_guess_compute(5))
    assert not bad.ok and bad.error == "out_of_range"
    sess = await game_sessions.get_session(res.session_id)
    assert sess["attempts"] == 1


@pytest.mark.asyncio
async def test_apply_action_expired_rejected(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "UPDATE minigame_sessions SET deadline = now() - interval '1s'"
            " WHERE session_id=$1", res.session_id)
    out = await game_sessions.apply_action(
        res.session_id, action_id="x1", guild_id=G, user_id=U,
        compute=_guess_compute(42))
    assert not out.ok and out.error == "expired"
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "active" and sess["attempts"] == 0


@pytest.mark.asyncio
async def test_apply_action_wrong_user_rejected(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    out = await game_sessions.apply_action(
        res.session_id, action_id="w1", guild_id=G, user_id=U2,
        compute=_guess_compute(42))
    assert not out.ok and out.error == "forbidden"


@pytest.mark.asyncio
async def test_apply_action_terminal_rolls_back_on_bad_payout(pg_pool):
    res = await _start_guess(pg_pool, bet=100)

    def bad_compute(st, sess):
        return {"state": {**st, "game_over": True},
                "counts_attempt": True,
                "action_result": {"kind": "won"},
                "terminal": {"result": "won", "reason": "win",
                             "credit_amount": 999999}}

    with pytest.raises(ValueError):
        await game_sessions.apply_action(
            res.session_id, action_id="bad1", guild_id=G, user_id=U,
            compute=bad_compute)
    assert await _balance(pg_pool, U) == 4900
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "active" and sess["attempts"] == 0
    async with pg_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT count(*) FROM minigame_actions WHERE session_id=$1",
            res.session_id)
    assert n == 0


@pytest.mark.asyncio
async def test_concurrent_actions_single_outcome(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    barrier = asyncio.Event()

    async def fire(guess, aid):
        await barrier.wait()
        return await game_sessions.apply_action(
            res.session_id, action_id=aid, guild_id=G, user_id=U,
            compute=_guess_compute(guess))

    t1 = asyncio.create_task(fire(42, "c1"))
    t2 = asyncio.create_task(fire(50, "c2"))
    barrier.set()
    o1, o2 = await asyncio.gather(t1, t2)
    oks = [o for o in (o1, o2) if o.ok]
    assert len(oks) == 1
    win = oks[0]
    assert win.terminal["result"] == "won" and win.terminal["credited"] == 250
    other = o2 if o1 is win else o1
    assert not other.ok and other.error == "not_active"
    assert await _balance(pg_pool, U) == 5150
    sess = await game_sessions.get_session(res.session_id)
    assert sess["attempts"] == 1


@pytest.mark.asyncio
async def test_action_vs_timeout_single_outcome(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    barrier = asyncio.Event()

    async def fire_action():
        await barrier.wait()
        return await game_sessions.apply_action(
            res.session_id, action_id="tw1", guild_id=G, user_id=U,
            compute=_guess_compute(42))

    async def fire_timeout():
        await barrier.wait()
        return await game_sessions.finish_session(
            res.session_id, result="timeout", reason="timeout")

    ta = asyncio.create_task(fire_action())
    tt = asyncio.create_task(fire_timeout())
    barrier.set()
    out, t_out = await asyncio.gather(ta, tt)
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "completed"
    if out.ok and out.terminal and out.terminal["result"] == "won":
        assert t_out is None
        assert sess["ended_reason"] == "win"
        assert await _balance(pg_pool, U) == 5150
    else:
        assert sess["ended_reason"] == "timeout"
        assert await _balance(pg_pool, U) == 4900


@pytest.mark.asyncio
async def test_gen_fencing_stale_view_rejected(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    sess = await game_sessions.get_session(res.session_id)
    st = dict(sess["state"]); st["_gen"] = int(st.get("_gen", 0)) + 1
    await _expire(pg_pool, res.session_id)
    new_ver = await game_sessions.claim_orphan(
        res.session_id,
        expected_state_version=int(sess["state_version"] or 0),
        new_state=st, claim_seconds=240)
    assert new_ver is not None
    out = await game_sessions.apply_action(
        res.session_id, action_id="f1", guild_id=G, user_id=U,
        compute=_guess_compute(42), expected_gen=0)
    assert not out.ok and out.error == "stale_view"
    out2 = await game_sessions.apply_action(
        res.session_id, action_id="f2", guild_id=G, user_id=U,
        compute=_guess_compute(42), expected_gen=1)
    assert out2.ok


@pytest.mark.asyncio
async def test_claim_orphan_cas_and_no_state_overwrite(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    await game_sessions.apply_action(
        res.session_id, action_id="p1", guild_id=G, user_id=U,
        compute=_guess_compute(10))
    sess = await game_sessions.get_session(res.session_id)
    v = int(sess["state_version"])
    await _expire(pg_pool, res.session_id)
    bad = await game_sessions.claim_orphan(
        res.session_id, expected_state_version=v - 1,
        new_state={**sess["state"], "_gen": 99}, claim_seconds=100)
    assert bad is None
    st = dict(sess["state"]); st["_gen"] = int(st.get("_gen", 0)) + 1
    ok = await game_sessions.claim_orphan(
        res.session_id, expected_state_version=v, new_state=st,
        claim_seconds=100)
    assert ok == v + 1
    sess2 = await game_sessions.get_session(res.session_id)
    assert sess2["state"]["min_range"] == 11
    assert sess2["state"]["_gen"] == 1
    assert sess2["recovery_claimed_at"] is not None


@pytest.mark.asyncio
async def test_settle_cas_failure_rolls_back_credit(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    # RuntimeError должен выйти за пределы transaction context —
    # тогда весь tx (включая credit) откатывается.
    with pytest.raises(RuntimeError):
        async with pg_pool.acquire() as conn:
            async with conn.transaction():
                sess = await conn.fetchrow(
                    "SELECT * FROM minigame_sessions WHERE session_id=$1"
                    " FOR UPDATE", res.session_id)
                credited1 = await game_sessions._settle_in_tx(
                    conn, dict(sess), result="won", credit_amount=250,
                    reason="win")
                assert credited1 == 250
                await game_sessions._settle_in_tx(
                    conn, dict(sess), result="won", credit_amount=250,
                    reason="win")
    assert await _balance(pg_pool, U) == 4900
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "active" and sess["payout_processed"] is False
    async with pg_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT count(*) FROM match_coin_grants"
            " WHERE match_id=$1", f"mgsettle:{res.session_id}")
    assert n == 0


@pytest.mark.asyncio
async def test_technical_refund_committed_and_idempotent(pg_pool):
    res = await _start_guess(pg_pool, bet=300)
    await game_sessions.apply_action(
        res.session_id, action_id="t1", guild_id=G, user_id=U,
        compute=_guess_compute(10))
    c1 = await game_sessions.technical_refund(
        res.session_id, reason="owner_abort")
    assert c1 == 300 and await _balance(pg_pool, U) == 5000
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "completed"
    assert sess["ended_reason"] == "technical_refund:owner_abort"
    c2 = await game_sessions.technical_refund(
        res.session_id, reason="owner_abort")
    assert c2 is None and await _balance(pg_pool, U) == 5000


@pytest.mark.asyncio
async def test_finish_session_forbids_refunded_and_bad_payout(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    with pytest.raises(ValueError):
        await game_sessions.finish_session(
            res.session_id, result="refunded", credit_amount=100)
    with pytest.raises(ValueError):
        await game_sessions.finish_session(
            res.session_id, result="cancelled")
    with pytest.raises(ValueError):
        await game_sessions.finish_session(
            res.session_id, result="lost", credit_amount=50)
    with pytest.raises(ValueError):
        await game_sessions.finish_session(
            res.session_id, result="won", credit_amount=2000)
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "active"
    assert await _balance(pg_pool, U) == 4900


@pytest.mark.asyncio
async def test_invalid_bet_rejected(pg_pool):
    await _set_balance(pg_pool, U, 5000)
    for bad in (0, -50, 2_000_000, "100"):
        res = await game_sessions.start_paid_session(
            guild_id=G, user_id=U, game_id="guess_number", bet=bad)
        assert not res.ok and res.error == "invalid_bet"
    assert await _balance(pg_pool, U) == 5000


@pytest.mark.asyncio
async def test_kill_switch_concurrent_both_games_preserved(pg_pool):
    await asyncio.gather(
        game_sessions.set_game_enabled(G, "guess_number", False, actor_id=1),
        game_sessions.set_game_enabled(G, "high_low", False, actor_id=2),
    )
    disabled = await game_sessions.get_disabled_games(G)
    assert disabled.get("guess_number") is True
    assert disabled.get("high_low") is True


@pytest.mark.asyncio
async def test_extend_deadline_no_state_overwrite(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    await game_sessions.apply_action(
        res.session_id, action_id="e1", guild_id=G, user_id=U,
        compute=_guess_compute(10))
    sess = await game_sessions.get_session(res.session_id)
    v, st = sess["state_version"], dict(sess["state"])
    ok = await game_sessions.extend_deadline(res.session_id, 9999)
    assert ok
    sess2 = await game_sessions.get_session(res.session_id)
    assert sess2["state_version"] == v
    assert sess2["state"] == st
    assert sess2["deadline"] > sess["deadline"]


@pytest.mark.asyncio
async def test_recovery_coordless_backoff_via_extend(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "UPDATE minigame_sessions SET deadline = now() - interval '1s'"
            " WHERE session_id=$1", res.session_id)
    assert await game_sessions.extend_deadline(res.session_id, 600)
    expired = await game_sessions.expired_active_sessions()
    assert res.session_id not in {r["session_id"] for r in expired}


# ---------------------------------------------------------------------------
# rev.4: lifecycle fencing, reconcile, audit
# ---------------------------------------------------------------------------

async def _expire(pool, session_id, seconds_ago=1):
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE minigame_sessions SET deadline = now() - interval '1 second'"
            " WHERE session_id=$1", session_id)


@pytest.mark.asyncio
async def test_lifecycle_timeout_before_deadline_rejected(pg_pool):
    """Тайм-аут до durable deadline не может списать ставку."""
    res = await _start_guess(pg_pool, bet=100)
    out = await game_sessions.lifecycle_settle(
        res.session_id, kind="timeout")
    assert not out.settled and out.error == "not_expired"
    assert await _balance(pg_pool, U) == 4900
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "active"


@pytest.mark.asyncio
async def test_lifecycle_timeout_uncommitted_refund(pg_pool):
    res = await _start_guess(pg_pool, bet=300)
    await _expire(pg_pool, res.session_id)
    out = await game_sessions.lifecycle_settle(
        res.session_id, kind="timeout")
    assert out.settled and out.refunded and out.credited == 300
    assert out.ended_reason == "timeout_refund"
    assert await _balance(pg_pool, U) == 5000


@pytest.mark.asyncio
async def test_lifecycle_timeout_committed_forfeit(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    await game_sessions.apply_action(
        res.session_id, action_id="lc1", guild_id=G, user_id=U,
        compute=_guess_compute(10))
    await _expire(pg_pool, res.session_id)
    out = await game_sessions.lifecycle_settle(
        res.session_id, kind="timeout")
    assert out.settled and not out.refunded
    assert out.ended_reason == "timeout"
    assert await _balance(pg_pool, U) == 4900


@pytest.mark.asyncio
async def test_stale_gen_lifecycle_timeout_and_cancel(pg_pool):
    """Stale View после recovery не может завершить сессию —
    ни timeout, ни cancel."""
    res = await _start_guess(pg_pool, bet=100)
    await game_sessions.apply_action(
        res.session_id, action_id="sg1", guild_id=G, user_id=U,
        compute=_guess_compute(10))
    sess = await game_sessions.get_session(res.session_id)
    st = dict(sess["state"]); st["_gen"] = int(st.get("_gen", 0)) + 1
    await _expire(pg_pool, res.session_id)
    await game_sessions.claim_orphan(
        res.session_id,
        expected_state_version=int(sess["state_version"]),
        new_state=st, claim_seconds=240)
    for kind in ("timeout", "cancel", "surrender"):
        out = await game_sessions.lifecycle_settle(
            res.session_id, kind=kind, expected_gen=0)
        assert not out.settled and out.error == "stale_view", kind
    assert await _balance(pg_pool, U) == 4900
    sess2 = await game_sessions.get_session(res.session_id)
    assert sess2["status"] == "active"
    # Новый gen работает.
    ok = await game_sessions.lifecycle_settle(
        res.session_id, kind="cancel", expected_gen=1)
    assert ok.settled and not ok.refunded  # committed -> surrender
    assert await _balance(pg_pool, U) == 4900


@pytest.mark.asyncio
async def test_lifecycle_cancel_atomic_both_ways(pg_pool):
    """cancel: uncommitted -> refund, committed -> surrender —
    атомарно, без промежуточного состояния."""
    r1 = await _start_guess(pg_pool, bet=200)
    c1 = await game_sessions.lifecycle_settle(
        r1.session_id, kind="cancel")
    assert c1.settled and c1.refunded and c1.credited == 200
    assert await _balance(pg_pool, U) == 5000

    r2 = await _start_guess(pg_pool, bet=200, user=U2)
    await game_sessions.apply_action(
        r2.session_id, action_id="cb1", guild_id=G, user_id=U2,
        compute=_guess_compute(10))
    c2 = await game_sessions.lifecycle_settle(
        r2.session_id, kind="cancel")
    assert c2.settled and not c2.refunded
    assert c2.ended_reason == "surrender"
    assert await _balance(pg_pool, U2) == 4800


@pytest.mark.asyncio
async def test_concurrent_duplicate_start(pg_pool):
    """Параллельные start на реальных connections: ровно один ok,
    остальные already_active — без необработанного UniqueViolation."""
    await _set_balance(pg_pool, U, 5000)
    barrier = asyncio.Event()

    async def fire():
        await barrier.wait()
        return await game_sessions.start_paid_session(
            guild_id=G, user_id=U, game_id="guess_number", bet=100,
            state=dict(_GUESS_STATE))

    tasks = [asyncio.create_task(fire()) for _ in range(6)]
    barrier.set()
    results = await asyncio.gather(*tasks)
    oks = [r for r in results if r.ok]
    assert len(oks) == 1
    assert all((not r.ok and r.error == "already_active")
               for r in results if not r.ok)
    assert await _balance(pg_pool, U) == 4900
    async with pg_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT count(*) FROM minigame_sessions"
            " WHERE player1_id=$1 AND status='active'", U)
    assert n == 1


@pytest.mark.asyncio
async def test_claim_orphan_requires_expired_deadline(pg_pool):
    """Recovery claim не захватывает сессию с продлённым deadline —
    даже с правильным state_version."""
    res = await _start_guess(pg_pool, bet=100)
    sess = await game_sessions.get_session(res.session_id)
    st = dict(sess["state"]); st["_gen"] = 1
    # deadline в будущем (только что создана) -> claim must fail.
    new_ver = await game_sessions.claim_orphan(
        res.session_id,
        expected_state_version=int(sess["state_version"]),
        new_state=st, claim_seconds=240)
    assert new_ver is None
    # После реального истечения — claim проходит.
    await _expire(pg_pool, res.session_id)
    new_ver = await game_sessions.claim_orphan(
        res.session_id,
        expected_state_version=int(sess["state_version"]),
        new_state=st, claim_seconds=240)
    assert new_ver is not None


@pytest.mark.asyncio
async def test_technical_refund_durable_audit(pg_pool):
    res = await _start_guess(pg_pool, bet=200)
    await game_sessions.apply_action(
        res.session_id, action_id="ta1", guild_id=G, user_id=U,
        compute=_guess_compute(10))
    credited = await game_sessions.technical_refund(
        res.session_id, reason="owner_abort", actor_id=999,
        expected_guild_id=G)
    assert credited == 200
    async with pg_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM admin_audit_log"
            " WHERE action='game.technical_refund'"
            " AND object_id=$1", res.session_id)
    assert row is not None
    assert int(row["actor_id"]) == 999
    assert int(row["guild_id"]) == G
    nv = row["new_value"]
    if isinstance(nv, str):
        nv = json.loads(nv)
    assert nv["op_id"] == f"mgsettle:{res.session_id}"
    assert nv["amount"] == 200 and nv["reason"] == "owner_abort"
    # Wrong guild -> reject.
    res2 = await _start_guess(pg_pool, bet=100, user=U2)
    assert await game_sessions.technical_refund(
        res2.session_id, reason="x", expected_guild_id=12345) is None
    assert await game_sessions.get_session(res2.session_id) is not None


@pytest.mark.asyncio
async def test_replay_returns_actual_credited_capped(pg_pool, monkeypatch):
    """MAX_BALANCE cap: replay возвращает ФАКТИЧЕСКИЙ credited."""
    import storage.user_balance_store as ubs
    monkeypatch.setattr(
        ubs.decay_tracker, "should_apply_decay",
        lambda *a, **k: False)
    await _set_balance(pg_pool, U, 100000)
    res = await game_sessions.start_paid_session(
        guild_id=G, user_id=U, game_id="guess_number", bet=100,
        state=dict(_GUESS_STATE))
    out = await game_sessions.apply_action(
        res.session_id, action_id="cap1", guild_id=G, user_id=U,
        compute=_guess_compute(42))
    # 99900 + 250 -> cap 100000 => credited = 100
    assert out.terminal["credited"] == 100
    sess = await game_sessions.get_session(res.session_id)
    assert sess["settled_amount"] == 100
    rep = await game_sessions.apply_action(
        res.session_id, action_id="cap1", guild_id=G, user_id=U,
        compute=_guess_compute(43))
    assert rep.replayed and rep.terminal["credited"] == 100
    assert await _balance(pg_pool, U) == 100000


@pytest.mark.asyncio
async def test_peek_action_reconcile(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    assert await game_sessions.peek_action(res.session_id, "nope") is None
    await game_sessions.apply_action(
        res.session_id, action_id="pk1", guild_id=G, user_id=U,
        compute=_guess_compute(10))
    stored = await game_sessions.peek_action(res.session_id, "pk1")
    assert stored is not None
    assert stored["action_result"]["kind"] == "hint"
    assert stored["state_version"] >= 1


@pytest.mark.asyncio
async def test_timeout_vs_action_deterministic(pg_pool):
    """Valid winning action vs expired timeout — обе стороны
    детерминированы durable deadline."""
    # deadline в будущем: action выигрывает, timeout -> not_expired.
    res = await _start_guess(pg_pool, bet=100)
    out, t = await asyncio.gather(
        game_sessions.apply_action(
            res.session_id, action_id="dt1", guild_id=G, user_id=U,
            compute=_guess_compute(42)),
        game_sessions.lifecycle_settle(res.session_id, kind="timeout"),
    )
    assert out.ok and out.terminal["result"] == "won"
    # timeout либо увидел свежий deadline (not_expired), либо
    # уже завершённую сессию (not_active) — в обоих случаях
    # ставка не списана.
    assert not t.settled and t.error in ("not_expired", "not_active")
    assert await _balance(pg_pool, U) == 5150

    # deadline в прошлом: action -> expired, committed timeout -> forfeit.
    res2 = await _start_guess(pg_pool, bet=100, user=U2)
    await game_sessions.apply_action(
        res2.session_id, action_id="dt2c", guild_id=G, user_id=U2,
        compute=_guess_compute(10))
    await _expire(pg_pool, res2.session_id)
    out2 = await game_sessions.apply_action(
        res2.session_id, action_id="dt2", guild_id=G, user_id=U2,
        compute=_guess_compute(42))
    assert not out2.ok and out2.error == "expired"
    t2 = await game_sessions.lifecycle_settle(
        res2.session_id, kind="timeout")
    assert t2.settled and t2.ended_reason == "timeout"
    assert await _balance(pg_pool, U2) == 4900


@pytest.mark.asyncio
async def test_manual_review_lifecycle_pg(pg_pool):
    """manual_review: CAS freeze, audited, tech-refund escape hatch,
    stuck_sessions listing — на реальном PG."""
    res = await _start_guess(pg_pool, bet=100)
    await game_sessions.record_attempt(
        res.session_id, state={"_gen": 0, "_boot": "x"})
    assert await game_sessions.mark_manual_review(
        res.session_id, reason="coord_less", actor_id=7) is True
    assert await game_sessions.mark_manual_review(
        res.session_id, reason="again") is False
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "manual_review"
    assert sess["ended_reason"] == "manual_review:coord_less"
    # apply_action/lifecycle отвергают frozen session.
    out = await game_sessions.apply_action(
        res.session_id, action_id="mr1", guild_id=G, user_id=U,
        compute=_guess_compute(10))
    assert not out.ok
    # stuck list
    stuck = await game_sessions.stuck_sessions()
    assert res.session_id in [r["session_id"] for r in stuck]
    # audit row
    async with pg_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT count(*) FROM admin_audit_log"
            " WHERE action='game.manual_review' AND object_id=$1",
            res.session_id)
    assert n == 1
    # game_abort escape hatch работает и для manual_review.
    credited = await game_sessions.technical_refund(
        res.session_id, reason="owner_abort", actor_id=7,
        expected_guild_id=G)
    assert credited == 100
    assert await _balance(pg_pool, U) == 5000


@pytest.mark.asyncio
async def test_defer_orphan_bounded_pg(pg_pool):
    res = await _start_guess(pg_pool, bet=100)
    await game_sessions.record_attempt(
        res.session_id, state={"_gen": 0})
    n1 = await game_sessions.defer_orphan(res.session_id, 600)
    n2 = await game_sessions.defer_orphan(res.session_id, 600)
    assert n1 == 1 and n2 == 2
    sess = await game_sessions.get_session(res.session_id)
    assert sess["state"]["_defer_count"] == 2
    assert sess["status"] == "active"
    # resume-failure counter
    r1 = await game_sessions.fail_resume_delivery(
        res.session_id, 120, escalate_after=2)
    assert r1 == (1, False)
    # Успешная доставка до лимита сбрасывает счётчик и pending.
    await game_sessions.clear_resume_failures(res.session_id)
    sess = await game_sessions.get_session(res.session_id)
    assert sess["state"]["_resume_failures"] == 0
    assert sess["state"]["_delivery_pending"] is False
    r2 = await game_sessions.fail_resume_delivery(
        res.session_id, 120, escalate_after=1)
    assert r2 == (1, True)
    sess = await game_sessions.get_session(res.session_id)
    assert sess["status"] == "manual_review"
