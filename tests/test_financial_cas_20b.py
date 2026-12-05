"""SESSION 20B — financial recovery CAS + betting closure regressions.

Real PostgreSQL (pgserver). Покрывает:

- B2: ``shop_purchase_ops_store.set_status`` terminal-guard —
  stale worker не перезаписывает done/refunded/failed/review;
- B2: ``item_reservations.set_status`` terminal-guard —
  committed/released не перезаписываются;
- B4: конкурентное close-vs-stake — durable market closure
  авторитетна, placement после committed close отклоняется,
  повторный close идемпотентен.
"""

from __future__ import annotations

import time

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
from services import bet_ops
from services.bet_ops import BetPlaceError
from storage import economy_ledger, item_reservations
from storage.shop_purchase_ops_store import purchase_ops_store

G = 999777
A = 740000000000000001
B = 740000000000000002


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_20b")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=8)
    prev_url = dbmod.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    async with pool.acquire() as conn:
        for ddl in (
            """CREATE TABLE IF NOT EXISTS user_balance (
                guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
                balance INTEGER DEFAULT 100,
                PRIMARY KEY (guild_id, user_id))""",
            """CREATE TABLE IF NOT EXISTS user_bank (
                guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
                bank_balance INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id))""",
            """CREATE TABLE IF NOT EXISTS player_stats (
                guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                games INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id))""",
            """CREATE TABLE IF NOT EXISTS bets (
                guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
                user_name TEXT NOT NULL DEFAULT '',
                tournament_id TEXT NOT NULL DEFAULT '',
                match_id TEXT NOT NULL,
                team_name TEXT NOT NULL DEFAULT '',
                team_index INTEGER NOT NULL DEFAULT 0,
                amount INTEGER NOT NULL DEFAULT 0,
                odds REAL NOT NULL DEFAULT 1.9,
                match_type TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (guild_id, user_id,
                             tournament_id, match_id))""",
            """CREATE TABLE IF NOT EXISTS match_odds (
                match_id TEXT PRIMARY KEY,
                team_a_name TEXT NOT NULL DEFAULT '',
                team_b_name TEXT NOT NULL DEFAULT '',
                team_a_odds REAL NOT NULL DEFAULT 1.9,
                team_b_odds REAL NOT NULL DEFAULT 1.9,
                team_a_buffer INTEGER NOT NULL DEFAULT 0,
                team_b_buffer INTEGER NOT NULL DEFAULT 0)""",
            """CREATE TABLE IF NOT EXISTS bet_settlements (
                settlement_key TEXT PRIMARY KEY,
                guild_id BIGINT NOT NULL,
                tournament_id TEXT NOT NULL DEFAULT '',
                match_id TEXT NOT NULL DEFAULT '',
                winning_team_name TEXT NOT NULL DEFAULT '',
                winning_team_index INTEGER NOT NULL DEFAULT 0,
                payouts JSONB NOT NULL DEFAULT '{}'::jsonb,
                payouts_by_name JSONB NOT NULL DEFAULT '{}'::jsonb,
                settled_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
            """CREATE TABLE IF NOT EXISTS shop_operations (
                op_id TEXT PRIMARY KEY,
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                kind TEXT NOT NULL,
                item_id TEXT,
                price INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'reserved',
                payload JSONB NOT NULL DEFAULT '{}'::jsonb,
                result JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
            bet_ops.MARKET_STATE_DDL,
        ):
            await conn.execute(ddl)
        async with conn.transaction():
            await economy_ledger.ensure_schema(conn)
        for t in ("user_balance", "user_bank", "player_stats",
                  "economy_ops_v2", "economy_transactions",
                  "bets", "match_odds", "bet_settlements",
                  "shop_operations", "bet_market_state"):
            await conn.execute(f"DELETE FROM {t}")
    yield pool
    dbmod._pool = None
    dbmod.DATABASE_URL = prev_url
    await pool.close()


async def _mk_shop_op(conn, op_id: str, status: str = "reserved"):
    await conn.execute(
        "INSERT INTO shop_operations (op_id, guild_id, user_id,"
        " kind, item_id, status) VALUES ($1,$2,$3,'sell',$4,$5)",
        op_id, G, A, "icon_x", status)


async def _shop_status(conn, op_id: str) -> str:
    return await conn.fetchval(
        "SELECT status FROM shop_operations WHERE op_id=$1", op_id)


# ---------------------------------------------------------------------------
# B2 — shop_operations set_status terminal guard
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_shop_ops_set_status_cannot_overwrite_terminal(pg_pool):
    """Stale worker: set_status не может перевести терминальный
    статус в другой. done→charged, done→refunded, review→failed —
    всё блокируется; same-status merge разрешён."""
    async with pg_pool.acquire() as conn:
        await _mk_shop_op(conn, "cas_done", status="charged")

    # Легитимный переход charged→done работает.
    await purchase_ops_store.set_status("cas_done", "done")
    async with pg_pool.acquire() as conn:
        assert await _shop_status(conn, "cas_done") == "done"

    # Stale worker пытается откатить done→charged / →refunded.
    await purchase_ops_store.set_status("cas_done", "charged")
    await purchase_ops_store.set_status("cas_done", "refunded")
    async with pg_pool.acquire() as conn:
        assert await _shop_status(conn, "cas_done") == "done"

    # Same-status evidence merge разрешён (payload ||).
    await purchase_ops_store.set_status(
        "cas_done", "done", payload={"note": "audit"})
    async with pg_pool.acquire() as conn:
        payload = await conn.fetchval(
            "SELECT payload FROM shop_operations WHERE op_id=$1",
            "cas_done")
        if isinstance(payload, str):
            import json as _json
            payload = _json.loads(payload)
        assert (payload or {}).get("note") == "audit"

    # failed — терминал: failed→charged заблокирован.
    async with pg_pool.acquire() as conn:
        await _mk_shop_op(conn, "cas_fail", status="reserved")
    await purchase_ops_store.set_status("cas_fail", "failed")
    await purchase_ops_store.set_status("cas_fail", "charged")
    async with pg_pool.acquire() as conn:
        assert await _shop_status(conn, "cas_fail") == "failed"

    # review — терминал для авто-путей: review→done заблокирован.
    async with pg_pool.acquire() as conn:
        await _mk_shop_op(conn, "cas_review", status="charged")
    await purchase_ops_store.set_status("cas_review", "review")
    await purchase_ops_store.set_status("cas_review", "done")
    async with pg_pool.acquire() as conn:
        assert await _shop_status(conn, "cas_review") == "review"


@pytest.mark.asyncio
async def test_shop_ops_transition_still_allows_explicit_cas(pg_pool):
    """transition() с явными from_statuses не затронут guard'ом —
    CAS-переходы из терминала (settle_pending_refund и т.п.)
    продолжают работать."""
    async with pg_pool.acquire() as conn:
        await _mk_shop_op(conn, "cas_tr", status="charged")
    ok = await purchase_ops_store.transition(
        "cas_tr", ["charged", "refunded"], "refunded")
    assert ok is True
    # Повторный CAS из неверного статуса — False, статус цел.
    ok2 = await purchase_ops_store.transition(
        "cas_tr", ["charged"], "done")
    assert ok2 is False
    async with pg_pool.acquire() as conn:
        assert await _shop_status(conn, "cas_tr") == "refunded"


# ---------------------------------------------------------------------------
# B2 — item_reservations set_status terminal guard
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_item_reservation_terminal_guard(pg_pool):
    """committed/released — терминалы: stale worker не может
    перезаписать (committed→released вернёт 0 строк, статус
    сохранён). Переходы из reserved/review работают."""
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await item_reservations.reserve(
                conn, op_id="rsv1", guild_id=G, user_id=A,
                item_id="icon_r", kind="sell")
        n = await item_reservations.set_status(
            conn, "rsv1", "committed")
        assert n == 1
        # Stale worker пытается «освободить» подтверждённый резерв.
        n2 = await item_reservations.set_status(
            conn, "rsv1", "released")
        assert n2 == 0
        row = await item_reservations.get(conn, "rsv1")
        assert row["status"] == "committed"

        # review→committed (operator resolve) разрешён.
        await item_reservations.reserve(
            conn, op_id="rsv2", guild_id=G, user_id=B,
            item_id="icon_r2", kind="robbery")
        await item_reservations.set_status(conn, "rsv2", "review")
        n3 = await item_reservations.set_status(
            conn, "rsv2", "committed")
        assert n3 == 1

        # released — терминал: released→reserved заблокирован.
        await item_reservations.reserve(
            conn, op_id="rsv3", guild_id=G, user_id=A,
            item_id="icon_r3", kind="sell")
        await item_reservations.set_status(conn, "rsv3", "released")
        n4 = await item_reservations.set_status(
            conn, "rsv3", "reserved")
        assert n4 == 0
        row3 = await item_reservations.get(conn, "rsv3")
        assert row3["status"] == "released"


# ---------------------------------------------------------------------------
# B4 — betting market closure: concurrent close vs stake
# ---------------------------------------------------------------------------

async def _seed_bet_market(conn, tid="t20b"):
    await conn.execute(
        "INSERT INTO match_odds (match_id, team_a_name,"
        " team_b_name, team_a_odds, team_b_odds)"
        " VALUES ('m20b','Alpha','Beta',1.9,1.9)"
        " ON CONFLICT (match_id) DO NOTHING")
    for uid in (A, B):
        await conn.execute(
            "INSERT INTO user_balance (guild_id, user_id, balance)"
            " VALUES ($1,$2,5000) ON CONFLICT (guild_id, user_id)"
            " DO UPDATE SET balance=5000", G, uid)


def _bet_kwargs(user_id: int, tid="t20b") -> dict:
    return dict(
        guild_id=G, user_id=user_id, user_name=f"u{user_id}",
        tournament_id=tid, match_id="m20b",
        match_type="semi", team_name="Alpha",
        team_a_name="Alpha", team_b_name="Beta",
        team_index=0, amount=100,
        market_open_until=time.time() + 3600,
    )


@pytest.mark.asyncio
async def test_bet_close_vs_stake_concurrent(pg_pool):
    """Конкурентные placement (2 пользователя) против durable
    close: advisory lock сериализует; после committed close
    новые ставки отклоняются, повторный close идемпотентен,
    состояние переживает «рестарт» (durable PG)."""
    import asyncio

    async with pg_pool.acquire() as conn:
        await _seed_bet_market(conn)

    results = await asyncio.gather(
        bet_ops.set_market_state(
            guild_id=G, tournament_id="t20b", state="closed",
            reason="concurrent_test"),
        bet_ops.place_bet_atomic(**_bet_kwargs(A)),
        bet_ops.place_bet_atomic(**_bet_kwargs(B)),
        return_exceptions=True,
    )
    close_res = results[0]
    assert close_res is None  # set_market_state не бросает

    # «Restart»: состояние читается из PG, не из памяти.
    async with pg_pool.acquire() as conn:
        state = await conn.fetchval(
            "SELECT state FROM bet_market_state"
            " WHERE market_key='t20b'")
    assert state == "closed"

    # Placement после committed close — всегда отклонён.
    with pytest.raises(BetPlaceError):
        await bet_ops.place_bet_atomic(**_bet_kwargs(A))

    # Повторный close идемпотентен.
    await bet_ops.set_market_state(
        guild_id=G, tournament_id="t20b", state="closed",
        reason="again")
    async with pg_pool.acquire() as conn:
        state2 = await conn.fetchval(
            "SELECT state FROM bet_market_state"
            " WHERE market_key='t20b'")
    assert state2 == "closed"

    # Инвариант: любой committed bet был размещён ДО close —
    # после закрытия ставок не прибавилось.
    async with pg_pool.acquire() as conn:
        n_bets = await conn.fetchval(
            "SELECT count(*) FROM bets WHERE tournament_id='t20b'")
    placed = sum(
        1 for r in results[1:]
        if isinstance(r, dict) and r.get("amount") == 100)
    assert n_bets == placed

    # Reopen для изоляции следующих тестов.
    await bet_ops.set_market_state(
        guild_id=G, tournament_id="t20b", state="open")


@pytest.mark.asyncio
async def test_bet_settlement_cannot_run_twice(pg_pool):
    """Tournament settlement не может выполниться дважды:
    bet_settlements PK + проверка внутри place tx."""
    async with pg_pool.acquire() as conn:
        await _seed_bet_market(conn, tid="t20c")
    # Размещаем ставку при открытом рынке.
    res = await bet_ops.place_bet_atomic(**_bet_kwargs(A, tid="t20c"))
    assert res["amount"] == 100

    # Имитируем settlement: вставляем bet_settlements и закрываем.
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO bet_settlements (settlement_key,"
            " guild_id, tournament_id, match_id)"
            " VALUES ('t20c:m20b',$1,'t20c','m20b')"
            " ON CONFLICT DO NOTHING", G)
    await bet_ops.set_market_state(
        guild_id=G, tournament_id="t20c", state="closed",
        reason="settled")
    # Повторный settlement не создаёт вторых записей (PK).
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO bet_settlements (settlement_key,"
            " guild_id, tournament_id, match_id)"
            " VALUES ('t20c:m20b',$1,'t20c','m20b')"
            " ON CONFLICT DO NOTHING", G)
        n = await conn.fetchval(
            "SELECT count(*) FROM bet_settlements"
            " WHERE settlement_key='t20c:m20b'")
    assert n == 1
    with pytest.raises(BetPlaceError):
        await bet_ops.place_bet_atomic(**_bet_kwargs(B, tid="t20c"))
    await bet_ops.set_market_state(
        guild_id=G, tournament_id="t20c", state="open")
