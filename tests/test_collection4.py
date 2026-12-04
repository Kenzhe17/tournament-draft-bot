"""Collection 4.0 — тесты единого сервиса продажи/подарка,
динамических категорий, редкостей и кейсов.

Unit-уровень: JSON-фолбэк purchase_ops + in-memory баланс
(паттерн tests/test_shop2.py). PG-контракты durable-операций
покрыты test_shop_purchase_ops_pg.py / test_shop_migration_sell_pg.py.
"""

from __future__ import annotations

import pytest

from models.shop_item import (
    CosmeticRarity,
    CosmeticType,
    PlayerCosmetic,
    ShopItem,
)
from storage.shop_store import InventoryStore, ShopStore
from storage.user_balance_store import user_balance_store

import storage.shop_ops_store as ops_mod
import storage.shop_purchase_ops_store as pops_mod
import storage.shop_store as shop_store_mod
import views.inventory2_view as inv2
import views.shop2_view as shop2
from services import collection_service as cs
from services import collection_ui as cui


class _Balance:
    def __init__(self) -> None:
        self.balances: dict[tuple[int, int], int] = {}
        self.grants: dict[str, int] = {}

    async def get_balance(self, g, u):
        return self.balances.get((g, u), 0)

    async def subtract_balance(self, g, u, amount):
        cur = self.balances.get((g, u), 0)
        if cur < amount:
            raise ValueError("Insufficient balance")
        self.balances[(g, u)] = cur - amount

    async def add_balance(self, g, u, amount):
        self.balances[(g, u)] = self.balances.get((g, u), 0) + amount

    async def add_balance_once(self, g, u, amount, key):
        if key in self.grants:
            return self.grants[key]
        await self.add_balance(g, u, amount)
        self.grants[key] = amount
        return amount

    async def grant_stats(self, g, u, base_key, topup_prefix):
        """PG-аналог: committed total + занятые топ-ап суффиксы."""
        total = int(self.grants.get(base_key, 0) or 0)
        suffixes = set()
        plen = len(topup_prefix) + 1
        for key, amount in self.grants.items():
            if key == base_key:
                continue
            if key.startswith(topup_prefix + ":"):
                total += int(amount or 0)
                suffix = key[plen:]
                if suffix.isdigit():
                    suffixes.add(int(suffix))
        return {"total": total, "suffixes": suffixes}


@pytest.fixture
def env(monkeypatch, tmp_path):
    shop_file = tmp_path / "shop_items.json"
    inv_file = tmp_path / "player_inventory.json"

    store = ShopStore()
    inv = InventoryStore()
    ops = ops_mod.ShopOpsStore()
    pops = pops_mod.ShopPurchaseOpsStore()
    pops._use_db = False

    monkeypatch.setattr(shop_store_mod, "SHOP_FILE", shop_file)
    monkeypatch.setattr(shop_store_mod, "INVENTORY_FILE", inv_file)
    monkeypatch.setattr(ops_mod, "OPS_FILE", tmp_path / "shop_ops.json")
    monkeypatch.setattr(pops_mod, "OPS_JSON", tmp_path / "shop_purchase_ops.json")

    # Ленивые `from storage.shop_store import shop_store` внутри
    # функций тоже должны видеть тестовый каталог.
    monkeypatch.setattr(shop_store_mod, "shop_store", store)
    monkeypatch.setattr(shop_store_mod, "inventory_store", inv)
    import services.shop_purchase_service as svc
    for mod, names in (
        (shop_store_mod, {"shop_store": store, "inventory_store": inv}),
        (cs, {"shop_store": store, "inventory_store": inv,
              "shop_ops_store": ops, "purchase_ops_store": pops}),
        (svc, {"shop_store": store, "inventory_store": inv,
               "shop_ops_store": ops, "purchase_ops_store": pops}),
        (ops_mod, {"shop_ops_store": ops}),
        (pops_mod, {"purchase_ops_store": pops}),
        (shop2, {"shop_store": store, "inventory_store": inv,
                 "shop_ops_store": ops}),
        (inv2, {"shop_store": store, "inventory_store": inv}),
    ):
        for attr, val in names.items():
            if hasattr(mod, attr):
                monkeypatch.setattr(mod, attr, val)

    bal = _Balance()
    for name in (
        "get_balance", "subtract_balance", "add_balance",
        "add_balance_once", "grant_stats",
    ):
        monkeypatch.setattr(user_balance_store, name, getattr(bal, name))

    # «Сыграл хотя бы 1 игру» — для gift-проверок.
    async def _played(g, u):
        return True
    monkeypatch.setattr(cs, "_has_played", _played)

    item = ShopItem(
        id="tag_test", name="[TEST]", description="",
        price=500, cosmetic_type=CosmeticType.TAG,
        rarity=CosmeticRarity.BASIC, value="[TEST]",
        category="tags",
    )
    store.add_item(item)
    return {"shop": store, "inv": inv, "ops": ops, "pops": pops,
            "bal": bal, "item": item}


def _give(env, gid, uid, item_id="tag_test", origin_op=None):
    env["inv"].add_cosmetic(PlayerCosmetic(
        guild_id=gid, user_id=uid, item_id=item_id, equipped=False,
        origin_op=origin_op,
    ))


# ------------------------------------------------------------------ sell


@pytest.mark.asyncio
async def test_sell_success_50_percent(env):
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 0
    res = await cs.sell_item(1, 10, "tag_test")
    assert res.ok and res.sell_price == 250
    assert env["bal"].balances[(1, 10)] == 250
    assert not cs._owns(1, 10, "tag_test")
    op = await env["pops"].get(res.op_id)
    assert op["kind"] == "sell" and op["status"] == "done"


@pytest.mark.asyncio
async def test_sell_not_owned(env):
    res = await cs.sell_item(1, 10, "tag_test")
    assert not res.ok


@pytest.mark.asyncio
async def test_sell_policy_denied(env):
    env["shop"].add_item(ShopItem(
        id="frame_x", name="Frame", description="", price=100,
        cosmetic_type=CosmeticType.FRAME, rarity=CosmeticRarity.BASIC,
        value="x", category="frames",
    ))
    _give(env, 1, 10, "frame_x")
    res = await cs.sell_item(1, 10, "frame_x")
    assert not res.ok  # удалённая категория не продаётся


@pytest.mark.asyncio
async def test_sell_not_sellable(env):
    env["shop"].add_item(ShopItem(
        id="svc_x", name="Svc", description="", price=100,
        cosmetic_type=CosmeticType.ICON, rarity=CosmeticRarity.BASIC,
        value="", category="services", item_type="service",
        is_sellable=False,
    ))
    res = await cs.sell_item(1, 10, "svc_x")
    assert not res.ok


@pytest.mark.asyncio
async def test_sell_concurrent_no_double(env):
    _give(env, 1, 10)
    import asyncio
    r1, r2 = await asyncio.gather(
        cs.sell_item(1, 10, "tag_test"),
        cs.sell_item(1, 10, "tag_test"),
    )
    oks = [r for r in (r1, r2) if r.ok]
    assert len(oks) == 1
    assert env["bal"].balances[(1, 10)] == 250  # одна выплата


# ------------------------------------------------------------------ gift


@pytest.mark.asyncio
async def test_gift_success(env):
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 100
    res = await cs.gift_item(1, 10, 20, "tag_test")
    assert res.ok and res.fee == 50
    assert env["bal"].balances[(1, 10)] == 50  # комиссия сгорела
    assert cs._owns(1, 20, "tag_test")
    assert not cs._owns(1, 10, "tag_test")


@pytest.mark.asyncio
async def test_gift_self_denied(env):
    res = await cs.gift_item(1, 10, 10, "tag_test")
    assert not res.ok


@pytest.mark.asyncio
async def test_gift_recipient_duplicate_no_fee(env):
    _give(env, 1, 10)
    _give(env, 1, 20)
    env["bal"].balances[(1, 10)] = 100
    res = await cs.gift_item(1, 10, 20, "tag_test")
    assert not res.ok
    assert env["bal"].balances[(1, 10)] == 100  # комиссия не списана
    assert cs._owns(1, 10, "tag_test")


@pytest.mark.asyncio
async def test_gift_role_denied(env):
    env["shop"].add_item(ShopItem(
        id="role_x", name="Role", description="", price=100,
        cosmetic_type=CosmeticType.ICON, rarity=CosmeticRarity.BASIC,
        value="", category="roles", item_type="role", role_id=1,
    ))
    _give(env, 1, 10, "role_x")
    res = await cs.gift_item(1, 10, 20, "role_x")
    assert not res.ok


@pytest.mark.asyncio
async def test_gift_insufficient_fee(env):
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 10  # fee=50
    res = await cs.gift_item(1, 10, 20, "tag_test")
    assert not res.ok
    assert cs._owns(1, 10, "tag_test")
    assert not cs._owns(1, 20, "tag_test")


@pytest.mark.asyncio
async def test_gift_recovery_item_with_recipient(env):
    """charged gift-op, предмет у получателя С provenance-меткой
    этой операции → done."""
    op_id = env["pops"].new_op_id()
    _give(env, 1, 20, "tag_test", origin_op=f"gift:{op_id}")
    await env["pops"].create(
        op_id, 1, 10, "gift", "tag_test", 50,
        payload={"item_id": "tag_test", "from_user": 10,
                 "to_user": 20, "to_guild": 1, "fee": 50},
    )
    await env["pops"].set_status(op_id, "charged")
    op = await env["pops"].get(op_id)
    status = await cs.recover_gift_op(op)
    assert status == "done"
    assert (await env["pops"].get(op_id))["status"] == "done"


@pytest.mark.asyncio
async def test_gift_recovery_reserved_no_charge_no_refund(env):
    """P0.1: reserved gift-op БЕЗ подтверждённого charge —
    recovery не начисляет возврат и закрывает операцию."""
    env["bal"].balances[(1, 10)] = 0
    op_id = env["pops"].new_op_id()
    await env["pops"].create(
        op_id, 1, 10, "gift", "tag_test", 50,
        payload={"item_id": "tag_test", "from_user": 10,
                 "to_user": 20, "to_guild": 1, "fee": 50},
    )
    # status остаётся reserved — charge() не вызывался.
    op = await env["pops"].get(op_id)
    status = await cs.recover_gift_op(op)
    assert status == "failed"
    assert (await env["pops"].get(op_id))["status"] == "failed"
    # Баланс не изменился — возврата не было.
    assert env["bal"].balances[(1, 10)] == 0
    assert env["bal"].grants == {}


@pytest.mark.asyncio
async def test_gift_recovery_stale_snapshot_terminal(env):
    """Stale snapshot: op уже done — recovery не обрабатывает
    повторно и не трогает состояние."""
    op_id = env["pops"].new_op_id()
    _give(env, 1, 20, "tag_test", origin_op=f"gift:{op_id}")
    await env["pops"].create(
        op_id, 1, 10, "gift", "tag_test", 50,
        payload={"item_id": "tag_test", "from_user": 10,
                 "to_user": 20, "to_guild": 1, "fee": 50},
    )
    await env["pops"].set_status(op_id, "done")
    # Устаревший snapshot со статусом charged.
    stale = dict(await env["pops"].get(op_id))
    stale["status"] = "charged"
    status = await cs.recover_gift_op(stale)
    assert status == "done"
    assert (await env["pops"].get(op_id))["status"] == "done"


@pytest.mark.asyncio
async def test_gift_recovery_untagged_item_is_review(env):
    """P1.1: предмет у получателя БЕЗ provenance-метки — факт
    передачи недоказуем → manual review, без авто-refund."""
    _give(env, 1, 20, "tag_test")  # без origin_op
    env["bal"].balances[(1, 10)] = 0
    op_id = env["pops"].new_op_id()
    await env["pops"].create(
        op_id, 1, 10, "gift", "tag_test", 50,
        payload={"item_id": "tag_test", "from_user": 10,
                 "to_user": 20, "to_guild": 1, "fee": 50},
    )
    await env["pops"].set_status(op_id, "charged")
    op = await env["pops"].get(op_id)
    status = await cs.recover_gift_op(op)
    assert status == "review"
    # Автоматического возврата нет.
    assert env["bal"].balances[(1, 10)] == 0


@pytest.mark.asyncio
async def test_gift_recovery_item_with_sender_refunds(env):
    """charged gift-op, предмет у отправителя → возврат fee."""
    _give(env, 1, 10, "tag_test")
    env["bal"].balances[(1, 10)] = 0
    op_id = env["pops"].new_op_id()
    await env["pops"].create(
        op_id, 1, 10, "gift", "tag_test", 50,
        payload={"item_id": "tag_test", "from_user": 10,
                 "to_user": 20, "to_guild": 1, "fee": 50},
    )
    await env["pops"].set_status(op_id, "charged")
    op = await env["pops"].get(op_id)
    status = await cs.recover_gift_op(op)
    assert status == "refunded"
    assert env["bal"].balances[(1, 10)] == 50


@pytest.mark.asyncio
async def test_gift_recovery_ambiguous_review(env):
    """P1.1: предмет нигде — факт мутации недоказуем →
    manual review БЕЗ автоматического возврата комиссии."""
    env["bal"].balances[(1, 10)] = 0
    op_id = env["pops"].new_op_id()
    await env["pops"].create(
        op_id, 1, 10, "gift", "tag_test", 50,
        payload={"item_id": "tag_test", "from_user": 10,
                 "to_user": 20, "to_guild": 1, "fee": 50},
    )
    await env["pops"].set_status(op_id, "charged")
    op = await env["pops"].get(op_id)
    status = await cs.recover_gift_op(op)
    assert status == "review"
    assert env["bal"].balances[(1, 10)] == 0


# ------------------------------------------------------- move_cosmetic


def test_move_cosmetic_atomic_no_duplicate(env):
    _give(env, 1, 10)
    ok = env["inv"].move_cosmetic(1, 10, 1, 20, "tag_test")
    assert ok
    assert cs._owns(1, 20, "tag_test")
    assert not cs._owns(1, 10, "tag_test")
    # Получатель уже владеет → второй экземпляр невозможен.
    env["shop"].add_item(ShopItem(
        id="icon_y", name="iy", description="", price=1,
        cosmetic_type=CosmeticType.ICON, rarity=CosmeticRarity.BASIC,
        value="icon_paw", category="icons",
    ))
    _give(env, 1, 50, "icon_y")
    _give(env, 1, 60, "icon_y")
    # add_cosmetic отклоняет дубликат у того же владельца.
    assert not env["inv"].add_cosmetic(PlayerCosmetic(
        guild_id=1, user_id=60, item_id="icon_y"))
    # move к владельцу, у которого предмет уже есть → отказ,
    # отправитель сохраняет предмет.
    _give(env, 1, 70, "tag_test")
    assert not env["inv"].move_cosmetic(1, 70, 1, 20, "tag_test")
    assert cs._owns(1, 70, "tag_test")


# -------------------------------------------------------- UI / catalog


def test_rarity_badge_mapping(env):
    for rarity, key in (
        (CosmeticRarity.BASIC, "shop_basic"),
        (CosmeticRarity.PREMIUM, "shop_premium"),
        (CosmeticRarity.ELITE, "shop_elite"),
        (CosmeticRarity.SPECIAL, "shop_special"),
    ):
        assert cui.rarity_rz_key(rarity) == key
        badge = cui.rarity_badge(rarity)
        assert badge  # unicode fallback как минимум


def test_catalog_sections_only_available(env):
    sections = dict(
        (k, (l, d)) for k, l, d in cui.catalog_sections()
    )
    # tag_test — policy-allowed, активен, сезон не задан → tags есть
    assert "tags" in sections
    # запрещённая категория не создаёт раздел
    env["shop"].add_item(ShopItem(
        id="frame_z", name="F", description="", price=1,
        cosmetic_type=CosmeticType.FRAME, rarity=CosmeticRarity.BASIC,
        value="x", category="frames",
    ))
    sections = dict(
        (k, (l, d)) for k, l, d in cui.catalog_sections()
    )
    assert "frames" not in sections


def test_case_item_pool_excludes_removed(env):
    """Пул наград кейса — только policy-allowed предметы."""
    env["shop"].add_item(ShopItem(
        id="icon_pool", name="ip", description="", price=1,
        cosmetic_type=CosmeticType.ICON, rarity=CosmeticRarity.BASIC,
        value="icon_paw", category="icons",
    ))
    pool = shop2._case_item_pool("basic")
    assert all(cui.item_kind(i) in ("icon", "tag") for i in pool)
    assert not any(i.category == "frames" for i in pool)


def test_case_rewards_preview_shows_real_items(env):
    from models.case import Case
    case = Case(
        id="c", name="C", description="", price=100,
        drop_rates={"item_basic": 1.0},
    )
    lines = shop2._case_rewards_preview(case)
    assert lines and "Предмет" in lines[0]
    assert "каталоге" in lines[0]


@pytest.mark.asyncio
async def test_inventory_sections_dynamic(env):
    _give(env, 1, 10)
    sections = dict(inv2._sections(1, 10))
    assert "all" in sections and "equipped" in sections
    assert "tags" in sections
    view = await inv2.build_collection_view(1, 10, "equipped")
    assert view is not None
    view2 = await inv2.build_collection_view(1, 10, "tags")
    assert view2 is not None


@pytest.mark.asyncio
async def test_inventory_view_builds(env):
    _give(env, 1, 10)
    view = await inv2.build_inventory_view(1, 10)
    assert view is not None


