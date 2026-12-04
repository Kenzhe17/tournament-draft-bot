"""PG-интеграционные тесты Collection 4.0 sell/gift durable-операций.

Реальная PostgreSQL через pgserver: продажа и подарок идут через
тот же ``shop_operations`` + ``match_coin_grants`` контур, что и
покупки — проверяется атомарность списания/возврата комиссии,
идемпотентность повторного вызова и восстановление после
имитации краша (операция остаётся charged → recover_* доводит
до терминального состояния без двойных эффектов).
"""

from __future__ import annotations

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

from models.shop_item import (
    CosmeticRarity,
    CosmeticType,
    ShopItem,
)
from storage.shop_store import InventoryStore, ShopStore
from storage.user_balance_store import user_balance_store
import storage.user_balance_store as ubs_mod

import storage.db as dbmod
import storage.shop_ops_store as ops_mod
import storage.shop_purchase_ops_store as pops_mod
import storage.shop_store as shop_store_mod
from services import collection_service as cs
from storage.shop_purchase_ops_store import purchase_ops_store

G = 888
U1, U2 = 5151, 6262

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
CREATE TABLE IF NOT EXISTS player_stats (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    name TEXT DEFAULT '',
    reputation INTEGER DEFAULT 0,
    games INTEGER DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS rep_balance (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    balance INTEGER NOT NULL DEFAULT 0,
    earned_total INTEGER NOT NULL DEFAULT 0,
    spent_total INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS rep_balance_grants (
    grant_key TEXT PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    amount INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_coll4")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=10)
    async with pool.acquire() as conn:
        await conn.execute(SCHEMA_DDL)
        for table in (
            "user_balance", "match_coin_grants", "shop_operations",
            "player_stats", "rep_balance", "rep_balance_grants",
        ):
            await conn.execute(f"DELETE FROM {table}")
    prev_url = dbmod.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    try:
        yield pool
    finally:
        dbmod._pool = None
        dbmod.DATABASE_URL = prev_url
        await pool.close()


@pytest.fixture
def env(monkeypatch, tmp_path, pg_pool):
    """JSON-инвентарь в tmp + реальный PG для баланса/операций."""
    shop_file = tmp_path / "shop_items.json"
    inv_file = tmp_path / "player_inventory.json"
    pops_json = tmp_path / "shop_purchase_ops.json"

    monkeypatch.setattr(shop_store_mod, "SHOP_FILE", shop_file)
    monkeypatch.setattr(shop_store_mod, "INVENTORY_FILE", inv_file)
    monkeypatch.setattr(
        pops_mod, "OPS_JSON", pops_json
    )
    monkeypatch.setattr(
        ops_mod, "OPS_FILE", tmp_path / "shop_ops.json"
    )
    monkeypatch.setattr(
        ubs_mod.decay_tracker, "should_apply_decay", lambda g, u: False
    )
    monkeypatch.setattr(
        ubs_mod.decay_tracker, "mark_processed", lambda g, u: None
    )

    shop = ShopStore()
    inv = InventoryStore()
    ops = ops_mod.ShopOpsStore()

    monkeypatch.setattr(cs, "shop_store", shop)
    monkeypatch.setattr(cs, "inventory_store", inv)
    monkeypatch.setattr(cs, "shop_ops_store", ops)
    # Recovery-контур (shop_purchase_service) и ленивые
    # `from storage.shop_store import inventory_store` должны
    # видеть ТЕ ЖЕ хранилища, что и live-поток — иначе COW/mtime
    # дают расхождение памяти и файла между инстансами.
    import services.shop_purchase_service as svc_mod
    monkeypatch.setattr(svc_mod, "shop_store", shop)
    monkeypatch.setattr(svc_mod, "inventory_store", inv)
    monkeypatch.setattr(svc_mod, "shop_ops_store", ops)
    monkeypatch.setattr(svc_mod, "purchase_ops_store", purchase_ops_store)
    monkeypatch.setattr(shop_store_mod, "shop_store", shop)
    monkeypatch.setattr(shop_store_mod, "inventory_store", inv)
    purchase_ops_store._use_db = True
    purchase_ops_store._ddl_done = False
    user_balance_store._use_db = True

    item = ShopItem(
        id="icon_pg", name="[PG Icon]", description="", price=1000,
        cosmetic_type=CosmeticType.ICON, rarity=CosmeticRarity.PREMIUM,
        value="pg_icon", category="icons", is_sellable=True,
    )
    shop.add_item(item)

    # Оба игрока «играли» — требование gift.
    async def _fake_stats(guild_id, user_id):
        class _S:
            games = 3
        return _S()

    monkeypatch.setattr(
        "storage.player_stats_store.player_stats_store.get",
        _fake_stats,
    )
    return {"shop": shop, "inv": inv, "item": item, "pool": pg_pool}


async def _set_balance(pool, amount, g=G, u=U1):
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO user_balance (guild_id, user_id, balance)
            VALUES ($1,$2,$3)
            ON CONFLICT (guild_id, user_id) DO UPDATE SET balance=$3
            """,
            g, u, amount,
        )


async def _balance(pool, g=G, u=U1):
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT balance FROM user_balance "
            "WHERE guild_id=$1 AND user_id=$2",
            g, u,
        )


def _owns(env, u, item_id="icon_pg", g=G):
    return any(
        c.item_id == item_id
        for c in env["inv"].get_player_inventory(g, u)
    )


def _grant(env, u, item_id="icon_pg", g=G):
    from models.shop_item import PlayerCosmetic
    env["inv"].add_cosmetic(PlayerCosmetic(
        guild_id=g, user_id=u, item_id=item_id, equipped=False,
    ))


@pytest.mark.asyncio
async def test_sell_pg_durable_done(env):
    """Продажа: durable op done, выплата 50% ровно один раз."""
    await _set_balance(env["pool"], 100)
    _grant(env, U1)

    res = await cs.sell_item(G, U1, "icon_pg", guild=None)
    assert res.ok
    assert res.sell_price == 500
    # Баланс: 100 + 500 = 600
    assert await _balance(env["pool"]) == 600
    assert not _owns(env, U1)

    op = await purchase_ops_store.recent(guild_id=G, limit=5)
    sell_ops = [o for o in op if o["kind"] == "sell"]
    assert sell_ops and sell_ops[0]["status"] == "done"

    # Повторная продажа — предмета нет.
    res2 = await cs.sell_item(G, U1, "icon_pg", guild=None)
    assert not res2.ok
    assert await _balance(env["pool"]) == 600


@pytest.mark.asyncio
async def test_sell_pg_crash_before_remove_recovers(env):
    """Краш между charged и удалением: recovery завершает done
    без повторного начисления (ключ sellop:{op_id})."""
    await _set_balance(env["pool"], 0)
    _grant(env, U1)

    # Имитируем: предмет ещё у игрока, монеты уже начислены,
    # op в charged — recover_sell_op должен подтвердить done.
    item = env["item"]
    op_id = purchase_ops_store.new_op_id()
    await purchase_ops_store.create(
        op_id, G, U1, "sell", item.id, 500,
        payload={
            "item_name": item.name,
            "item_type": item.item_type,
            "role_id": None,
            "cosmetic": next(
                c.to_dict() for c in env["inv"].get_player_inventory(G, U1)
            ),
            "ready": True,
        },
    )
    credited = await cs._credit_sale_once(G, U1, 500, op_id)
    assert credited == 500
    await purchase_ops_store.set_status(op_id, "charged")
    assert await _balance(env["pool"]) == 500

    from services.shop_purchase_service import _recover_sell_op
    await _recover_sell_op(await purchase_ops_store.get(op_id), None)

    op = await purchase_ops_store.get(op_id)
    assert op["status"] == "done"
    assert not _owns(env, U1)
    # Начисление не дублировалось.
    assert await _balance(env["pool"]) == 500


@pytest.mark.asyncio
async def test_gift_pg_durable_done_and_idempotent_fee(env):
    """Подарок: комиссия 10% списана durable-операцией, предмет
    у получателя, повторный вызов не создаёт второй экземпляр."""
    await _set_balance(env["pool"], 2000, u=U1)
    _grant(env, U1)

    res = await cs.gift_item(G, U1, U2, "icon_pg")
    assert res.ok
    assert res.fee == 100  # 10% от 1000
    assert await _balance(env["pool"], u=U1) == 1900
    assert _owns(env, U2) and not _owns(env, U1)

    op = await purchase_ops_store.recent(guild_id=G, limit=5)
    gift_ops = [o for o in op if o["kind"] == "gift"]
    assert gift_ops and gift_ops[0]["status"] == "done"

    # Повтор: у отправителя предмета нет → отказ без списаний.
    res2 = await cs.gift_item(G, U1, U2, "icon_pg")
    assert not res2.ok
    assert await _balance(env["pool"], u=U1) == 1900


@pytest.mark.asyncio
async def test_gift_pg_crash_recovers_by_item_location(env):
    """Краш после charge до/после move: recovery по фактическому
    расположению предмета — done у получателя или refund у
    отправителя, без двойных эффектов."""
    await _set_balance(env["pool"], 2000, u=U1)
    _grant(env, U1)

    item = env["item"]
    op_id = purchase_ops_store.new_op_id()
    await purchase_ops_store.create(
        op_id, G, U1, "gift", item.id, 100,
        payload={
            "item_id": item.id, "from_user": U1, "to_user": U2,
            "to_guild": G, "fee": 100,
        },
    )
    charge = await purchase_ops_store.charge(op_id, G, U1, 100)
    assert charge == "charged"
    assert await _balance(env["pool"], u=U1) == 1900

    # Имитация: move выполнен, set_status(done) потерян.
    # Provenance-метка операции — как в live move_cosmetic.
    env["inv"].move_cosmetic(
        G, U1, G, U2, item.id, origin_op=f"gift:{op_id}"
    )
    await purchase_ops_store.set_status(op_id, "charged")

    op = await purchase_ops_store.get(op_id)
    outcome = await cs.recover_gift_op(op)
    assert outcome == "done"
    assert (await purchase_ops_store.get(op_id))["status"] == "done"
    assert _owns(env, U2) and not _owns(env, U1)
    # Комиссия НЕ возвращена — подарок завершён.
    assert await _balance(env["pool"], u=U1) == 1900


@pytest.mark.asyncio
async def test_gift_pg_not_transferred_refunds_fee(env):
    """Предмет остался у отправителя → возврат комиссии по
    giftref:{op_id}, операция refunded."""
    await _set_balance(env["pool"], 2000, u=U1)
    _grant(env, U1)

    item = env["item"]
    op_id = purchase_ops_store.new_op_id()
    await purchase_ops_store.create(
        op_id, G, U1, "gift", item.id, 100,
        payload={
            "item_id": item.id, "from_user": U1, "to_user": U2,
            "to_guild": G, "fee": 100,
        },
    )
    await purchase_ops_store.charge(op_id, G, U1, 100)
    assert await _balance(env["pool"], u=U1) == 1900

    op = await purchase_ops_store.get(op_id)
    outcome = await cs.recover_gift_op(op)
    assert outcome == "refunded"
    assert _owns(env, U1) and not _owns(env, U2)
    assert await _balance(env["pool"], u=U1) == 2000


# ------------------------------------------------- hardening regressions


@pytest.mark.asyncio
async def test_gift_pg_reserved_no_charge_no_refund(env):
    """P0.1: reserved gift (charge не подтверждён) → recovery
    закрывает op failed, баланс и предметы НЕ меняются."""
    await _set_balance(env["pool"], 1000, u=U1)
    _grant(env, U1)

    op_id = purchase_ops_store.new_op_id()
    await purchase_ops_store.create(
        op_id, G, U1, "gift", "icon_pg", 100,
        payload={
            "item_id": "icon_pg", "from_user": U1, "to_user": U2,
            "to_guild": G, "fee": 100,
        },
    )
    # charge() не вызывался — статус остаётся reserved.
    op = await purchase_ops_store.get(op_id)
    assert op["status"] == "reserved"

    outcome = await cs.recover_gift_op(op)
    assert outcome == "failed"
    assert (await purchase_ops_store.get(op_id))["status"] == "failed"
    assert await _balance(env["pool"], u=U1) == 1000
    assert _owns(env, U1) and not _owns(env, U2)
    # Никаких giftref-грантов в match_coin_grants.
    async with env["pool"].acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM match_coin_grants "
            "WHERE match_id LIKE 'giftref%'"
        )
    assert n == 0


@pytest.mark.asyncio
async def test_gift_pg_concurrent_sweeper(env):
    """Live gift vs periodic sweeper: один исход — done с одной
    передачей либо refunded; двойной комиссии/экземпляра нет."""
    import asyncio
    from services.shop_purchase_service import recover_sell_pending

    await _set_balance(env["pool"], 1000, u=U1)
    _grant(env, U1)

    async def _sweep():
        await asyncio.sleep(0.01)
        return await recover_sell_pending(None)

    res, _ = await asyncio.gather(
        cs.gift_item(G, U1, U2, "icon_pg"),
        _sweep(),
    )
    assert res.ok
    tagged = [
        c for c in env["inv"].get_player_inventory(G, U2)
        if c.item_id == "icon_pg"
    ]
    assert len(tagged) == 1
    assert tagged[0].origin_op == f"gift:{res.op_id}"
    assert not _owns(env, U1)
    # Комиссия 100 списана ровно один раз.
    assert await _balance(env["pool"], u=U1) == 900
    op = await purchase_ops_store.get(res.op_id)
    assert op["status"] == "done"


@pytest.mark.asyncio
async def test_sell_pg_concurrent_sweeper(env):
    """Live sell vs sweeper: одна выплата sellop:{op_id},
    предмет удалён, op done."""
    import asyncio
    from services.shop_purchase_service import recover_sell_pending

    await _set_balance(env["pool"], 100, u=U1)
    _grant(env, U1)

    async def _sweep():
        await asyncio.sleep(0.01)
        return await recover_sell_pending(None)

    res, _ = await asyncio.gather(
        cs.sell_item(G, U1, "icon_pg", guild=None),
        _sweep(),
    )
    assert res.ok
    assert await _balance(env["pool"], u=U1) == 600
    assert not _owns(env, U1)
    op = await purchase_ops_store.get(res.op_id)
    assert op["status"] == "done"
    # Ровно один грант выручки.
    async with env["pool"].acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM match_coin_grants "
            "WHERE match_id = $1", f"sellop:{res.op_id}"
        )
    assert n == 1


@pytest.mark.asyncio
async def test_gift_pg_stale_recovery_after_done(env):
    """Stale recovery после done: терминальная операция не
    обрабатывается повторно — ни refund, ни повторной мутации."""
    await _set_balance(env["pool"], 1000, u=U1)
    _grant(env, U1)

    res = await cs.gift_item(G, U1, U2, "icon_pg")
    assert res.ok
    op_id = res.op_id
    bal_after = await _balance(env["pool"], u=U1)

    # «Устаревший» snapshot со статусом charged.
    stale = dict(await purchase_ops_store.get(op_id))
    stale["status"] = "charged"
    outcome = await cs.recover_gift_op(stale)
    assert outcome == "done"
    assert (await purchase_ops_store.get(op_id))["status"] == "done"
    assert await _balance(env["pool"], u=U1) == bal_after
    assert _owns(env, U2) and not _owns(env, U1)


@pytest.mark.asyncio
async def test_gift_pg_partial_refund_debt(env):
    """P0.5: cap-aware частичный возврат комиссии — долг
    refund_pending сохраняется и досчитывается только остатком
    по новым giftrefp-ключам."""
    # Баланс у cap → возврат 100 зачислит лишь часть.
    await _set_balance(env["pool"], 100000, u=U1)
    _grant(env, U1)

    op_id = purchase_ops_store.new_op_id()
    await purchase_ops_store.create(
        op_id, G, U1, "gift", "icon_pg", 100,
        payload={
            "item_id": "icon_pg", "from_user": U1, "to_user": U2,
            "to_guild": G, "fee": 100,
        },
    )
    assert await purchase_ops_store.charge(op_id, G, U1, 100) == "charged"
    # После списания 99900; «поднимаем» баланс к cap, чтобы
    # возврат уперся в MAX_BALANCE.
    await _set_balance(env["pool"], 99990, u=U1)

    op = await purchase_ops_store.get(op_id)
    outcome = await cs.recover_gift_op(op)
    # Предмет у отправителя, не передан → возврат; cap → частично.
    assert outcome == "charged"
    op = await purchase_ops_store.get(op_id)
    assert op["payload"].get("refund_pending", 0) > 0
    assert await _balance(env["pool"], u=U1) == 100000

    # Освобождаем место — досчёт возвращает ТОЛЬКО остаток.
    await _set_balance(env["pool"], 0, u=U1)
    op = await purchase_ops_store.get(op_id)
    remaining = await cs.settle_gift_refund(op)
    assert remaining == 0
    # 10 уже зачислено первым проходом + 90 топ-апом = fee 100.
    assert await _balance(env["pool"], u=U1) == 90
    # Суммарно giftref* вернуло ровно fee=100, без повторов.
    async with env["pool"].acquire() as conn:
        total = await conn.fetchval(
            "SELECT COALESCE(SUM(amount),0) FROM match_coin_grants "
            "WHERE match_id LIKE 'giftref%' AND user_id=$1",
            U1,
        )
        keys = await conn.fetch(
            "SELECT match_id, amount FROM match_coin_grants "
            "WHERE match_id LIKE 'giftref%' AND user_id=$1",
            U1,
        )
    assert total == 100
    assert len(keys) >= 1


@pytest.mark.asyncio
async def test_gift_pg_duplicate_refund_paths_single_credit(env):
    """P0.5: возврат через recover_gift_op и прямой
    settle_gift_refund — ровно один набор giftref-грантов."""
    await _set_balance(env["pool"], 1000, u=U1)
    _grant(env, U1)

    op_id = purchase_ops_store.new_op_id()
    await purchase_ops_store.create(
        op_id, G, U1, "gift", "icon_pg", 100,
        payload={
            "item_id": "icon_pg", "from_user": U1, "to_user": U2,
            "to_guild": G, "fee": 100,
        },
    )
    await purchase_ops_store.charge(op_id, G, U1, 100)

    # Путь 1 — settlement напрямую.
    op = await purchase_ops_store.get(op_id)
    assert await cs.settle_gift_refund(op) == 0
    # Путь 2 — recovery по «старому» snapshot.
    stale = dict(await purchase_ops_store.get(op_id))
    stale["status"] = "charged"
    outcome = await cs.recover_gift_op(stale)
    assert outcome == "refunded"

    assert await _balance(env["pool"], u=U1) == 1000
    async with env["pool"].acquire() as conn:
        total = await conn.fetchval(
            "SELECT COALESCE(SUM(amount),0) FROM match_coin_grants "
            "WHERE match_id LIKE 'giftref%' AND user_id=$1",
            U1,
        )
    assert total == 100


# ------------------------------------------------------------------
# Wave II closure — unified item_reservations contract
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_purchase_pg_acquires_and_commits_reservations(env):
    """purchase() держит durable item_reservations на каждый
    компонент ДО charge и переводит их в committed после done —
    тот же enforced contract, что у sell/gift/case/robbery."""
    import services.shop_purchase_service as svc
    from storage import item_reservations as itemres

    await _set_balance(env["pool"], 5000, u=U1)
    async with env["pool"].acquire() as conn:
        await conn.execute(
            "INSERT INTO rep_balance (guild_id, user_id, balance)"
            " VALUES ($1,$2,100) ON CONFLICT (guild_id, user_id)"
            " DO UPDATE SET balance=100", G, U1)
    res = await svc.purchase(G, U1, "icon_pg")
    assert res.ok, res
    assert _owns(env, U1)

    ops = await purchase_ops_store.recent(guild_id=G, limit=10)
    pop = [o for o in ops if o["kind"] == "purchase"]
    assert pop, "purchase op must be recorded"
    op_id = pop[0]["op_id"]
    assert pop[0]["status"] == "done"

    async with env["pool"].acquire() as conn:
        rows = await itemres.get_all(conn, op_id)
    assert len(rows) == 1
    r = rows[0]
    assert r["kind"] == "purchase"
    assert r["item_id"] == "icon_pg"
    assert r["status"] == "committed"
    assert r["rid"] == f"{op_id}:icon_pg"


@pytest.mark.asyncio
async def test_sell_blocked_by_purchase_reservation(env):
    """In-flight purchase reservation на item_id блокирует sell
    того же предмета — единый exclusion между grant- и
    removal-операциями."""
    from storage import item_reservations as itemres

    await _set_balance(env["pool"], 5000, u=U1)
    _grant(env, U1)

    # Симулируем зарезервированную покупку того же item_id.
    async with env["pool"].acquire() as conn:
        async with conn.transaction():
            await itemres.reserve(
                conn, op_id="pop_inflight", guild_id=G,
                user_id=U1, item_id="icon_pg", kind="purchase",
                rid="pop_inflight:icon_pg")

    res = await cs.sell_item(G, U1, "icon_pg")
    assert not res.ok
    # Предмет на месте, деньги не двигались.
    assert _owns(env, U1)
    assert await _balance(env["pool"], u=U1) == 5000
    # Чистим seeded-резерв: таблица не очищается фикстурой,
    # активный резерв заблокировал бы icon_pg в следующих тестах.
    async with env["pool"].acquire() as conn:
        async with conn.transaction():
            await itemres.set_status(
                conn, "pop_inflight", "released")


@pytest.mark.asyncio
async def test_gift_blocked_by_active_reservation(env):
    """Gift-операция над предметом с активным резервом другой
    операции отклоняется — removal-стороны делят один
    exclusion-контракт."""
    from storage import item_reservations as itemres
    from models.shop_item import PlayerCosmetic

    # Отдельный item_id: exclusion-index не даст пересечься
    # с резервами соседних тестов (таблица не чистится фикстурой).
    item2 = ShopItem(
        id="icon_pg_g", name="[PG Icon G]", description="",
        price=1000, cosmetic_type=CosmeticType.ICON,
        rarity=CosmeticRarity.PREMIUM, value="pg_icon_g",
        category="icons", is_sellable=True,
    )
    env["shop"].add_item(item2)
    env["inv"].add_cosmetic(PlayerCosmetic(
        guild_id=G, user_id=U1, item_id="icon_pg_g",
        equipped=False))

    await _set_balance(env["pool"], 5000, u=U1)

    async with env["pool"].acquire() as conn:
        async with conn.transaction():
            await itemres.reserve(
                conn, op_id="rob_inflight", guild_id=G,
                user_id=U1, item_id="icon_pg_g", kind="robbery",
                rid="rob_inflight:item")

    res = await cs.gift_item(G, U1, U2, "icon_pg_g")
    assert not res.ok
    assert any(c.item_id == "icon_pg_g"
               for c in env["inv"].get_player_inventory(G, U1))
    assert not any(c.item_id == "icon_pg_g"
                   for c in env["inv"].get_player_inventory(G, U2))
    assert await _balance(env["pool"], u=U1) == 5000
