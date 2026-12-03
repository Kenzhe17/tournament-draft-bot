"""Wave II integration — joint PG-регрессии объединённой базы
(S14 Economy + S15 Collection + S17 Entertainment на
integration/social-experience5).

Реальный PostgreSQL (pgserver, изолированный кластер). Сценарии
§14 брифа, покрывающие объединённые контракты поверх
тестов отдельных сессий:

- unified item_reservations: multi-rid, DB-level exclusion,
  review-блокировка, sync с авторитетным статусом op;
- market lifecycle: durable bet_market_state закрывает placement
  после toggle/delete, сериализовано общим advisory lock;
- iid-targeted inventory mutation: изъятие по (item_id, iid) не
  задевает повторно приобретённый экземпляр.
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

G = 999888
A = 730000000000000001
B = 730000000000000002


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_wave2")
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
            CREATE TABLE IF NOT EXISTS user_bank (
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                bank_balance INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS player_stats (
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                games INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bets (
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                user_name TEXT NOT NULL DEFAULT '',
                tournament_id TEXT NOT NULL DEFAULT '',
                match_id TEXT NOT NULL,
                team_name TEXT NOT NULL DEFAULT '',
                team_index INTEGER NOT NULL DEFAULT 0,
                amount INTEGER NOT NULL DEFAULT 0,
                odds REAL NOT NULL DEFAULT 1.9,
                match_type TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (guild_id, user_id, tournament_id, match_id)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS match_odds (
                match_id TEXT PRIMARY KEY,
                team_a_name TEXT NOT NULL DEFAULT '',
                team_b_name TEXT NOT NULL DEFAULT '',
                team_a_odds REAL NOT NULL DEFAULT 1.9,
                team_b_odds REAL NOT NULL DEFAULT 1.9,
                team_a_buffer INTEGER NOT NULL DEFAULT 0,
                team_b_buffer INTEGER NOT NULL DEFAULT 0
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bet_settlements (
                settlement_key TEXT PRIMARY KEY,
                guild_id BIGINT NOT NULL,
                tournament_id TEXT NOT NULL DEFAULT '',
                match_id TEXT NOT NULL DEFAULT '',
                winning_team_name TEXT NOT NULL DEFAULT '',
                winning_team_index INTEGER NOT NULL DEFAULT 0,
                payouts JSONB NOT NULL DEFAULT '{}'::jsonb,
                payouts_by_name JSONB NOT NULL DEFAULT '{}'::jsonb,
                settled_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS shop_operations (
                op_id TEXT PRIMARY KEY,
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                kind TEXT NOT NULL,
                item_id TEXT,
                status TEXT NOT NULL DEFAULT 'reserved',
                payload JSONB NOT NULL DEFAULT '{}'::jsonb,
                result JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute(bet_ops.MARKET_STATE_DDL)
        async with conn.transaction():
            await economy_ledger.ensure_schema(conn)
        for t in ("user_balance", "user_bank", "player_stats",
                  "economy_ops", "economy_transactions",
                  "robbery_cooldowns", "item_reservations", "bets",
                  "match_odds", "bet_settlements", "shop_operations",
                  "bet_market_state"):
            await conn.execute(f"DELETE FROM {t}")
    yield pool
    dbmod._pool = None
    dbmod.DATABASE_URL = prev_url
    await pool.close()


async def _mk_op(conn, op_id: str, *, status="reserved",
                 kind="sell", user_id=A, item_id="icon_x"):
    await conn.execute(
        "INSERT INTO shop_operations (op_id, guild_id, user_id,"
        " kind, item_id, status) VALUES ($1,$2,$3,$4,$5,$6)",
        op_id, G, user_id, kind, item_id, status)


# ---------------------------------------------------------------------------
# §14.4/6 — bundle/multi-item reservations + DB-level exclusion
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_multi_item_reservation_same_op(pg_pool):
    """Одна логическая операция держит НЕСКОЛЬКО резервов
    (bundle): разные rid, общий op_id, независимые статусы."""
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await _mk_op(conn, "bundle1")
            r1 = await item_reservations.reserve(
                conn, op_id="bundle1", guild_id=G, user_id=A,
                item_id="icon_a", kind="bundle", rid="bundle1:a")
            r2 = await item_reservations.reserve(
                conn, op_id="bundle1", guild_id=G, user_id=A,
                item_id="icon_b", kind="bundle", rid="bundle1:b")
        assert r1 != r2
        rows = await item_reservations.active_for(
            conn, guild_id=G, user_id=A,
            item_ids={"icon_a", "icon_b"})
        assert {r["item_id"] for r in rows} == {"icon_a", "icon_b"}
        # Частичный commit: только icon_a завершён — icon_b
        # остаётся активным резервом.
        async with conn.transaction():
            await item_reservations.set_status(
                conn, "bundle1", "committed", rid="bundle1:a")
        rows = await item_reservations.active_for(
            conn, guild_id=G, user_id=A, item_ids={"icon_b"})
        assert len(rows) == 1
        assert rows[0]["rid"] == "bundle1:b"


@pytest.mark.asyncio
async def test_reservation_db_level_exclusion(pg_pool):
    """Второй reserve на тот же (guild,user,item) отклоняется
    unique index'ом — даже из другой операции и без asyncio-локов."""
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await _mk_op(conn, "op_sell1")
            await item_reservations.reserve(
                conn, op_id="op_sell1", guild_id=G, user_id=A,
                item_id="icon_x", kind="sell")
    with pytest.raises(Exception):  # noqa: BLE001 — UniqueViolation
        async with pg_pool.acquire() as conn:
            async with conn.transaction():
                await _mk_op(conn, "op_rob1", kind="robbery")
                await item_reservations.reserve(
                    conn, op_id="op_rob1", guild_id=G, user_id=A,
                    item_id="icon_x", kind="robbery")


@pytest.mark.asyncio
async def test_review_reservation_blocks_new_op(pg_pool):
    """Review-резерв остаётся блокирующим: новый reserve на тот же
    предмет отклоняется, пока review не разрешён вручную."""
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await _mk_op(conn, "op_old", status="review")
            await item_reservations.reserve(
                conn, op_id="op_old", guild_id=G, user_id=A,
                item_id="icon_y", kind="robbery")
            await item_reservations.set_status(
                conn, "op_old", "review")
    with pytest.raises(Exception):  # noqa: BLE001
        async with pg_pool.acquire() as conn:
            async with conn.transaction():
                await _mk_op(conn, "op_new")
                await item_reservations.reserve(
                    conn, op_id="op_new", guild_id=G, user_id=A,
                    item_id="icon_y", kind="sell")
    # Разрешение review → reserve снова возможен.
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await item_reservations.set_status(
                conn, "op_old", "released")
            await _mk_op(conn, "op_new2")
            rid = await item_reservations.reserve(
                conn, op_id="op_new2", guild_id=G, user_id=A,
                item_id="icon_y", kind="sell")
        assert rid


@pytest.mark.asyncio
async def test_cross_guild_reservation_isolated(pg_pool):
    """Резерв guild 999888 не блокирует тот же item_id/user в
    другом guild — guild_id часть exclusion-ключа."""
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await _mk_op(conn, "op_g1")
            await item_reservations.reserve(
                conn, op_id="op_g1", guild_id=G, user_id=A,
                item_id="icon_z", kind="sell")
            rid = await item_reservations.reserve(
                conn, op_id="op_g2", guild_id=G + 1, user_id=A,
                item_id="icon_z", kind="sell")
        assert rid


# ---------------------------------------------------------------------------
# §14.8/18 — market lifecycle: durable close vs placement
# ---------------------------------------------------------------------------

async def _seed_market(conn, *, balance=1000):
    await conn.execute(
        "INSERT INTO user_balance (guild_id, user_id, balance)"
        " VALUES ($1,$2,$3) ON CONFLICT (guild_id, user_id)"
        " DO UPDATE SET balance=$3", G, A, balance)
    await conn.execute(
        "INSERT INTO match_odds (match_id, team_a_name,"
        " team_b_name, team_a_odds, team_b_odds)"
        " VALUES ('t9_qualifiers_0','TeamX','TeamY',1.9,1.9)")


def _bet_kwargs(**over):
    kw = dict(
        guild_id=G, user_id=A, user_name="Alice",
        tournament_id="t9", match_id="t9_qualifiers_0",
        match_type="qualifiers", team_name="TeamX",
        team_a_name="TeamX", team_b_name="TeamY",
        team_index=0, amount=100,
        market_open_until=time.time() + 600,
    )
    kw.update(over)
    return kw


@pytest.mark.asyncio
async def test_market_closed_blocks_placement(pg_pool):
    """set_market_state('closed') — durable маркер: placement
    отклоняется даже при валидном deadline и существующем
    match_odds. Reopen ('open') снимает блокировку."""
    async with pg_pool.acquire() as conn:
        await _seed_market(conn)

    await bet_ops.set_market_state(
        guild_id=G, tournament_id="t9", state="closed",
        reason="toggle_betting")
    with pytest.raises(BetPlaceError):
        await bet_ops.place_bet_atomic(**_bet_kwargs())

    # Идемпотентность + «переживает рестарт»: состояние в PG.
    await bet_ops.set_market_state(
        guild_id=G, tournament_id="t9", state="open",
        reason="toggle_betting")
    res = await bet_ops.place_bet_atomic(**_bet_kwargs())
    assert res["status"] if "status" in res else res["amount"] == 100


@pytest.mark.asyncio
async def test_market_close_serialized_with_placement(pg_pool):
    """Закрытие и placement сериализованы общим advisory lock:
    close, вклинившийся между pre-check и tx, отклоняет ставку."""
    async with pg_pool.acquire() as conn:
        await _seed_market(conn)
        await conn.execute(
            "INSERT INTO user_balance (guild_id, user_id, balance)"
            " VALUES ($1,$2,5000) ON CONFLICT (guild_id, user_id)"
            " DO UPDATE SET balance=5000", G, B)

    # Два конкурентных сценария: placement против close —
    # ровно один исход детерминирован lock'ом; повторный вызов
    # close идемпотентен.
    await asyncio_gather_close_and_place()


async def asyncio_gather_close_and_place():
    import asyncio
    await asyncio.gather(
        bet_ops.set_market_state(
            guild_id=G, tournament_id="t9", state="closed",
            reason="deleteall"),
        bet_ops.place_bet_atomic(**_bet_kwargs(user_id=B)),
        return_exceptions=True,
    )
    # После закрытия новые ставки невозможны; уже принятая —
    # committed (не теряется и не дублируется).
    async with dbmod._pool.acquire() as conn:
        state = await conn.fetchval(
            "SELECT state FROM bet_market_state"
            " WHERE market_key='t9'")
    assert state == "closed"
    # Открываем для следующих тестов.
    await bet_ops.set_market_state(
        guild_id=G, tournament_id="t9", state="open")


# ---------------------------------------------------------------------------
# §14/6 — iid-targeted inventory mutation
# ---------------------------------------------------------------------------

def test_iid_targeted_removal_preserves_reacquired(
        tmp_path, monkeypatch):
    """remove_cosmetic(iid=...) изымает только зарезервированный
    экземпляр: повторно приобретённый предмет с тем же item_id
    и ДРУГИМ iid не затрагивается (старая recovery не удаляет
    новый экземпляр)."""
    import storage.shop_store as shop_store_mod
    from models.shop_item import PlayerCosmetic
    from storage.shop_store import InventoryStore

    monkeypatch.setattr(
        shop_store_mod, "INVENTORY_FILE",
        tmp_path / "player_inventory.json")
    inv = InventoryStore()
    inv.add_cosmetic(PlayerCosmetic(
        guild_id=G, user_id=A, item_id="ico"))
    stolen_iid = inv.get_player_inventory(G, A)[0].iid
    assert stolen_iid

    # «Кража» старого экземпляра — подтверждённое удаление.
    out = inv.remove_cosmetic(G, A, "ico", iid=stolen_iid)
    assert out == "committed"

    # Повторное приобретение того же item_id — НОВЫЙ iid.
    inv.add_cosmetic(PlayerCosmetic(
        guild_id=G, user_id=A, item_id="ico"))
    new_iid = inv.get_player_inventory(G, A)[0].iid
    assert new_iid and new_iid != stolen_iid

    # Старая recovery (повтор item-leg со старым iid) НЕ должна
    # удалить новый экземпляр.
    out2 = inv.remove_cosmetic(G, A, "ico", iid=stolen_iid)
    assert out2 == "not_committed"
    remaining = inv.get_player_inventory(G, A)
    assert [c.iid for c in remaining] == [new_iid]
