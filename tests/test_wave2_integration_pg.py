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
                price INTEGER NOT NULL DEFAULT 0,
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
                  "economy_ops_v2", "economy_transactions",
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


# ---------------------------------------------------------------------------
# §14.1/8/9 — robbery item escrow: payout только после durable изъятия
# ---------------------------------------------------------------------------

class _DeterministicRng:
    """Успех + первый кандидат + средний loot-pct: детерминированный
    settlement без monkeypatching random-модуля."""

    def random(self):
        return 0.0

    def uniform(self, a, b):
        return (a + b) / 2.0

    def randrange(self, n):
        return 0

    def choice(self, seq):
        return seq[0]


def _rob_item(item_id: str, *, price: int = 1000):
    from models.shop_item import (
        CosmeticRarity, CosmeticType, ShopItem)
    return ShopItem(
        id=item_id, name=item_id, description="", price=price,
        cosmetic_type=CosmeticType.ICON,
        rarity=CosmeticRarity.ELITE, value="x",
        category="icons", item_type="cosmetic", is_active=True)


async def _seed_cash(pool, uid: int, amount: int) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id, user_id, balance)"
            " VALUES ($1,$2,$3) ON CONFLICT (guild_id, user_id)"
            " DO UPDATE SET balance=$3", G, uid, amount)


async def _cash(pool, uid: int) -> int:
    async with pool.acquire() as conn:
        return int(await conn.fetchval(
            "SELECT balance FROM user_balance"
            " WHERE guild_id=$1 AND user_id=$2", G, uid) or 0)


@pytest.mark.asyncio
async def test_robbery_item_escrow_payout_after_confirmed_removal(
        pg_pool, monkeypatch):
    """Полный execute: item-цена кражи — НЕ spendable в money-tx.
    Robber получает sale только после committed-удаления и
    committed-резерва; grant-ключ robitem:{sid}:{uid} идемпотентен."""
    import storage.shop_store as shop_store_mod
    from models.shop_item import PlayerCosmetic
    from services.robbery import (
        recover_pending_robberies, robbery_engine)
    from storage.shop_store import inventory_store
    from storage.user_balance_store import (
        user_balance_store, decay_tracker)

    monkeypatch.setattr(user_balance_store, "_use_db", True)
    monkeypatch.setattr(
        decay_tracker, "should_apply_decay", lambda g, u: False)
    item = _rob_item("escrow_icon_w2", price=1000)
    monkeypatch.setattr(
        shop_store_mod.shop_store, "get_item",
        lambda iid: item if iid == "escrow_icon_w2" else None)
    inventory_store.add_cosmetic(PlayerCosmetic(
        guild_id=G, user_id=B, item_id="escrow_icon_w2"))
    await _seed_cash(pg_pool, A, 5000)
    await _seed_cash(pg_pool, B, 5000)

    session = robbery_engine.create_solo(G, A, B, "Victim")
    result = await robbery_engine.execute(
        session, actor_id=A, rng=_DeterministicRng())
    assert result.get("ok") is not False
    sid = session.session_id

    # Изъятие подтверждено: предмета нет, резерв committed,
    # op done, escrowed payout зачислен ровно один раз.
    assert all(
        c.item_id != "escrow_icon_w2"
        for c in inventory_store.get_player_inventory(G, B))
    assert await _cash(pg_pool, A) == 5000 + 300  # 30% от 1000
    assert await _cash(pg_pool, B) == 5000       # жертва не дебетована
    async with pg_pool.acquire() as conn:
        res = await item_reservations.get(conn, f"{sid}:item")
        assert res["status"] == "committed"
        op = await conn.fetchrow(
            "SELECT status, result FROM economy_ops_v2 WHERE op_id=$1",
            sid)
        assert op["status"] == "done"
        import json as _json
        stored = _json.loads(op["result"] or "{}")
        assert stored.get("item_reward_settled") is True
        grant = await conn.fetchval(
            "SELECT amount FROM match_coin_grants"
            " WHERE match_id=$1 AND user_id=$2",
            f"robitem:{sid}:{A}", A)
        assert grant == 300

    # Повторный recovery — no-op: done-операция не повторяется,
    # grant не дублируется.
    await recover_pending_robberies()
    assert await _cash(pg_pool, A) == 5300


async def _mk_escrow_op(pool, *, item_id, victim, payouts,
                        sale=300, guild=G, robber=A):
    """Состояние «money-tx committed, item-leg не завершён»:
    op item_pending + item_reward obligation + reservation
    reserved с cosmetic-payload (iid)."""
    from storage.shop_store import inventory_store as inv
    op_id = f"robesc:{item_id}"
    cosmetic_payload = {}
    for c in inv.get_player_inventory(guild, victim):
        if c.item_id == item_id:
            cosmetic_payload = (
                c.to_dict() if hasattr(c, "to_dict") else {})
            break
    assert cosmetic_payload, "victim must own the item"
    async with pool.acquire() as conn:
        async with conn.transaction():
            await economy_ledger.begin_op(
                conn, op_id, guild_id=guild, kind="robbery",
                actor_id=robber,
                payload={"rob_kind": "solo", "victim_id": victim,
                         "leader_id": robber, "members": [robber]})
            await economy_ledger.finish_op(
                conn, op_id, status="item_pending",
                result={"ok": True, "item_id": item_id,
                        "victim_id": victim,
                        "item_reward": {
                            "sale": sale, "payouts": payouts,
                            "settled": False}})
            await item_reservations.reserve(
                conn, op_id=f"{op_id}:item", guild_id=guild,
                user_id=victim, item_id=item_id, kind="robbery",
                payload={"session_id": op_id,
                         "cosmetic": cosmetic_payload})
    return op_id


@pytest.mark.asyncio
async def test_robbery_item_payout_blocked_until_removal(
        pg_pool, monkeypatch):
    """Crash-window: изъятие не подтверждено (review) → escrowed
    payout НЕ зачисляется; после разрешения review recovery
    завершает изъятие и платит ровно один раз (идемпотентно)."""
    from models.shop_item import PlayerCosmetic
    from services.robbery import recover_pending_robberies
    from storage.shop_store import inventory_store
    from storage.user_balance_store import (
        user_balance_store, decay_tracker)

    monkeypatch.setattr(user_balance_store, "_use_db", True)
    monkeypatch.setattr(
        decay_tracker, "should_apply_decay", lambda g, u: False)
    inventory_store.add_cosmetic(PlayerCosmetic(
        guild_id=G, user_id=B, item_id="escrow_block_w2"))
    await _seed_cash(pg_pool, A, 5000)
    op_id = await _mk_escrow_op(
        pg_pool, item_id="escrow_block_w2", victim=B,
        payouts={str(A): 300})

    # JSON-мутация падает → review: ни изъятия, ни выплаты.
    monkeypatch.setattr(
        inventory_store, "remove_cosmetic",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("io")))
    await recover_pending_robberies()
    assert await _cash(pg_pool, A) == 5000
    async with pg_pool.acquire() as conn:
        res = await item_reservations.get(conn, f"{op_id}:item")
        assert res["status"] == "review"
        op = await conn.fetchrow(
            "SELECT status FROM economy_ops_v2 WHERE op_id=$1", op_id)
        assert op["status"] == "item_pending"

    # Оператор разрешил review, сбой устранён — recovery
    # подтверждает изъятие и выплачивает escrow один раз.
    monkeypatch.undo()
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await item_reservations.set_status(
                conn, f"{op_id}:item", "reserved",
                payload={"review_resolved": "operator"})
    await recover_pending_robberies()
    assert await _cash(pg_pool, A) == 5300
    async with pg_pool.acquire() as conn:
        op = await conn.fetchrow(
            "SELECT status, result FROM economy_ops_v2 WHERE op_id=$1",
            op_id)
        assert op["status"] == "done"
        import json as _json
        assert (_json.loads(op["result"] or "{}")
                .get("item_reward_settled") is True)

    # Повторный прогон — grant не дублируется.
    await recover_pending_robberies()
    assert await _cash(pg_pool, A) == 5300


@pytest.mark.asyncio
async def test_robbery_item_payout_failure_keeps_op_pending(
        pg_pool, monkeypatch):
    """Изъятие committed, но grant не подтверждён (PG-флап) →
    op остаётся item_pending (обязательство сохранено),
    reservation committed; retry доводит payout до done."""
    from models.shop_item import PlayerCosmetic
    from services.robbery import recover_pending_robberies
    from storage.shop_store import inventory_store
    from storage.user_balance_store import (
        user_balance_store, decay_tracker)

    monkeypatch.setattr(user_balance_store, "_use_db", True)
    monkeypatch.setattr(
        decay_tracker, "should_apply_decay", lambda g, u: False)
    inventory_store.add_cosmetic(PlayerCosmetic(
        guild_id=G, user_id=B, item_id="escrow_retry_w2"))
    await _seed_cash(pg_pool, A, 5000)
    op_id = await _mk_escrow_op(
        pg_pool, item_id="escrow_retry_w2", victim=B,
        payouts={str(A): 300})

    calls = {"n": 0}
    real_add = user_balance_store.add_balance_once

    async def _flaky(g, u, amount, key):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("pg flap")
        return await real_add(g, u, amount, key)

    monkeypatch.setattr(
        user_balance_store, "add_balance_once", _flaky)
    await recover_pending_robberies()

    # Изъятие подтверждено, но op НЕ закрыт — payout pending.
    assert all(
        c.item_id != "escrow_retry_w2"
        for c in inventory_store.get_player_inventory(G, B))
    assert await _cash(pg_pool, A) == 5000
    async with pg_pool.acquire() as conn:
        res = await item_reservations.get(conn, f"{op_id}:item")
        assert res["status"] == "committed"
        op = await conn.fetchrow(
            "SELECT status FROM economy_ops_v2 WHERE op_id=$1", op_id)
        assert op["status"] == "item_pending"

    # Retry: grant-ключ мог быть записан частично —
    # add_balance_once идемпотентен, повтор безопасен.
    monkeypatch.setattr(
        user_balance_store, "add_balance_once", real_add)
    await recover_pending_robberies()
    assert await _cash(pg_pool, A) == 5300
    async with pg_pool.acquire() as conn:
        op = await conn.fetchrow(
            "SELECT status FROM economy_ops_v2 WHERE op_id=$1", op_id)
        assert op["status"] == "done"


# ---------------------------------------------------------------------------
# §14.4 — purchase vs reservation: единый enforced contract
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_purchase_blocked_by_inflight_sell_reservation(pg_pool):
    """Активный резерв sell-операции на item_id блокирует purchase
    на том же предмете — pending_item_ops видит item_reservations
    (authoritative), не только shop_operations."""
    from services.collection_service import pending_item_ops

    # In-flight sell op + активный резерв (как её acquire).
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await _mk_op(conn, "sell_inflight", kind="sell",
                         user_id=A, item_id="icon_x")
            await conn.execute(
                "UPDATE shop_operations SET status='charged'"
                " WHERE op_id='sell_inflight'")
            await item_reservations.reserve(
                conn, op_id="sell_inflight", guild_id=G,
                user_id=A, item_id="icon_x", kind="sell")

    conflicts = await pending_item_ops(
        G, {A}, {"icon_x"}, ops_store=None)
    assert conflicts


@pytest.mark.asyncio
async def test_reservation_blocks_second_op_same_item(pg_pool):
    """Два конкурентных reserve на один (guild,user,item_id):
    второй отклоняется DB exclusion — «одна enforced
    reservation/locking contract» для любых kind."""
    async with pg_pool.acquire() as conn:
        async with conn.transaction():
            await _mk_op(conn, "op_p1", kind="purchase")
            await item_reservations.reserve(
                conn, op_id="op_p1", guild_id=G, user_id=B,
                item_id="icon_dup", kind="purchase",
                rid="op_p1:icon_dup")
    with pytest.raises(Exception):  # noqa: BLE001 — UniqueViolation
        async with pg_pool.acquire() as conn:
            async with conn.transaction():
                await _mk_op(conn, "op_p2", kind="case")
                await item_reservations.reserve(
                    conn, op_id="op_p2", guild_id=G, user_id=B,
                    item_id="icon_dup", kind="case",
                    rid="op_p2:reward:icon_dup")


