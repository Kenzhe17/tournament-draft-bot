"""I9.7 — Badge Catalog Reset: каталог, миграция, кейсы, эмодзи."""

from __future__ import annotations

import json

import pytest

from config import (
    BADGE_EMOJI_FALLBACKS,
    BADGE_EMOJIS,
    COLLECTION_BADGE_KEYS,
    get_emoji,
)
from models.shop_item import CosmeticRarity, CosmeticType, ShopItem
from services import role_catalog
from services.badge_catalog import (
    BADGE_PRICE,
    BADGE_RARITY,
    badge_ids,
    badge_shop_items,
)
from storage.case_store import DEFAULT_CASE_DROP_RATES
from storage.shop_items import default_shop_items

import tools.badge_catalog_reset as reset


# ---------------------------------------------------------------- catalog


def test_catalog_has_20_badges():
    items = badge_shop_items()
    assert len(items) == 20
    assert len({i.id for i in items}) == 20
    for it in items:
        assert it.category == "icons"
        assert it.cosmetic_type == CosmeticType.ICON
        assert it.id == it.value == f"badge_{it.id[6:]}"
        assert it.id.startswith("badge_")
        assert it.name.strip()
        assert it.is_sellable is True


def test_catalog_covers_all_role_color_assets():
    expected = {
        f"badge_{r.id}" for r in role_catalog.load_catalog()
        if r.group in role_catalog.COLOR_GROUPS
    }
    assert badge_ids() == expected
    assert len(expected) == 20
    assert {i.id for i in badge_shop_items()} == expected


def test_catalog_names_come_from_role_catalog():
    names = {r.id: r.name for r in role_catalog.load_catalog()}
    for it in badge_shop_items():
        key = it.id[len("badge_"):]
        assert it.name == names[key]


def test_catalog_rarity_and_price_tables():
    for it in badge_shop_items():
        key = it.id[len("badge_"):]
        assert it.rarity == BADGE_RARITY[key]
        assert it.price == BADGE_PRICE[it.rarity]
    # 5/5/5/5 распределение
    counts = {}
    for it in badge_shop_items():
        counts[it.rarity] = counts.get(it.rarity, 0) + 1
    assert counts == {
        CosmeticRarity.BASIC: 5,
        CosmeticRarity.PREMIUM: 5,
        CosmeticRarity.ELITE: 5,
        CosmeticRarity.SPECIAL: 5,
    }
    # booster-серия — special
    for key in ("moonlight", "dawn", "cosmos", "kitsune", "ether"):
        assert BADGE_RARITY[key] == CosmeticRarity.SPECIAL


def test_collection_badge_keys_match_config():
    assert set(COLLECTION_BADGE_KEYS) == {
        it.id[len("badge_"):] for it in badge_shop_items()
    }
    assert len(BADGE_EMOJIS) == 20
    assert len(BADGE_EMOJI_FALLBACKS) == 20


# ---------------------------------------------------------------- emoji


def test_badge_emoji_fallback_without_env(monkeypatch):
    monkeypatch.setitem(BADGE_EMOJIS, "badge_sun", "")
    out = get_emoji("badge_sun")
    assert out == BADGE_EMOJI_FALLBACKS["badge_sun"]
    assert out != ""


def test_badge_emoji_custom_id(monkeypatch):
    monkeypatch.setitem(BADGE_EMOJIS, "badge_sun", "123456789")
    assert get_emoji("badge_sun") == "<:badge_sun:123456789>"


def test_badge_emoji_unknown_returns_empty():
    from config import get_badge_emoji
    assert get_badge_emoji("badge_nonexistent") == ""


# ---------------------------------------------------------------- seeding


def test_default_shop_items_seed_badges_not_legacy_icons():
    items = default_shop_items()
    badge_items = [i for i in items if i.category == "icons"]
    assert len(badge_items) == 20
    assert all(i.id.startswith("badge_") for i in badge_items)
    # bundle_shadow ссылается только на существующие id
    by_id = {i.id: i for i in items}
    bundle = by_id["bundle_shadow"]
    for cid in bundle.bundle:
        assert cid in by_id, f"bundle refs missing {cid}"


# ---------------------------------------------------------------- cases


def test_case_drop_rates_sum_to_one():
    for cid, rates in DEFAULT_CASE_DROP_RATES.items():
        assert abs(sum(rates.values()) - 1.0) < 1e-9, cid
        # ровно один nothing-ключ, монеты и предметы непусты
        assert rates.get("nothing", 0) > 0
        assert any(k.startswith("coins_") for k in rates)
        assert any(k.startswith("item_") for k in rates)


def test_case_rarity_pools_match_badge_rarities():
    badge_rarities = {
        it.rarity.value for it in badge_shop_items()
    }
    for cid, rates in DEFAULT_CASE_DROP_RATES.items():
        for key in rates:
            if key.startswith("item_"):
                rarity = key.split("_", 1)[1]
                assert rarity in badge_rarities, (cid, key)


# ---------------------------------------------------------------- migration


def _shop_fixture() -> dict:
    """Каталог: 2 legacy icon + 1 badge + tag + color_role."""
    def item(iid, cat="tags", ctype="tag"):
        return {
            "id": iid, "name": iid, "description": "", "price": 1,
            "cosmetic_type": ctype, "rarity": "basic", "value": iid,
            "category": cat, "item_type": "cosmetic",
            "is_sellable": True, "is_active": True,
        }

    shop = {
        "icon_letter": item("icon_letter", "icons", "icon"),
        "icon_zzz": item("icon_zzz", "icons", "icon"),
        "badge_sun": item("badge_sun", "icons", "icon"),
        "tag_test": item("tag_test"),
        "color_red": item("color_red", "color_roles", "color"),
        "bundle_mixed": {
            **item("bundle_mixed", "bundles"),
            "bundle": ["icon_letter", "tag_test"],
        },
        "bundle_dead": {
            **item("bundle_dead", "bundles"),
            "bundle": ["icon_zzz"],
        },
    }
    return shop


def test_plan_detects_legacy_and_preserves_rest():
    shop = _shop_fixture()
    inv = {
        "1:2": [
            {"item_id": "icon_letter", "equipped": True},
            {"item_id": "badge_sun", "equipped": False},
            {"item_id": "tag_test", "equipped": False},
        ],
        "1:3": [{"item_id": "tag_test", "equipped": False}],
    }
    ops = {
        "ops": [{"kind": "buy", "item_id": "icon_letter"}],
        "favorites": {"1:2": ["icon_letter", "tag_test", "icon_zzz"]},
    }
    cases = {
        "basic": {"id": "basic", "drop_rates": {"nothing": 1.0}},
        "custom": {"id": "custom", "drop_rates": {"nothing": 1.0}},
    }

    plan = reset.plan_reset(shop, inv, ops, cases)

    assert plan["legacy_badge_ids"] == ["icon_letter", "icon_zzz"]
    # badge_sun не считается legacy, даже если уже есть в каталоге
    assert plan["inventory_total_removed"] == 1
    assert plan["inventory_entries_removed"] == {"1:2": 1}
    assert plan["favorites_total_removed"] == 2
    assert "basic" in plan["cases_updated"]
    assert "custom" not in plan["cases_updated"]
    # 19 badge_* ещё не в каталоге → досев
    assert "badge_sun" not in plan["badges_to_seed"]
    assert "badge_iskra" in plan["badges_to_seed"]
    assert len(plan["badges_to_seed"]) == 19
    # Наборы: смешанный чистится, полностью legacy → deactivate
    assert plan["bundle_fixes"]["bundle_mixed"]["kept"] == ["tag_test"]
    assert plan["bundle_fixes"]["bundle_dead"]["deactivate"] is True


def test_apply_json_full_cycle(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "shop_items.json").write_text(
        json.dumps(_shop_fixture()), encoding="utf-8")
    (data_dir / "player_inventory.json").write_text(json.dumps({
        "1:2": [
            {"guild_id": 1, "user_id": 2, "item_id": "icon_letter",
             "equipped": True},
            {"guild_id": 1, "user_id": 2, "item_id": "tag_test",
             "equipped": False},
        ],
    }), encoding="utf-8")
    (data_dir / "shop_ops.json").write_text(json.dumps({
        "ops": [{"kind": "buy", "item_id": "icon_letter", "price": 5}],
        "favorites": {"1:2": ["icon_letter", "tag_test"]},
    }), encoding="utf-8")
    (data_dir / "cases.json").write_text(json.dumps({
        "basic": {"id": "basic", "name": "Basic", "price": 200,
                  "drop_rates": {"nothing": 1.0}},
    }), encoding="utf-8")

    plan = reset.plan_reset(*reset._load_all(data_dir).values())
    backup = reset.backup_files(data_dir)
    report = reset.apply_json(data_dir, plan)

    assert (backup / "shop_items.json").exists()
    assert (backup / "manifest.json").exists()

    shop = json.loads((data_dir / "shop_items.json").read_text("utf-8"))
    # legacy удалены, badge_* досеяны, остальное сохранено
    assert "icon_letter" not in shop
    assert "icon_zzz" not in shop
    assert "tag_test" in shop
    assert "color_red" in shop
    assert "badge_sun" in shop
    assert "badge_ether" in shop
    assert len([k for k in shop if k.startswith("badge_")]) == 20
    seeded = shop["badge_iskra"]
    assert seeded["category"] == "icons"
    assert seeded["cosmetic_type"] == "icon"

    inv = json.loads(
        (data_dir / "player_inventory.json").read_text("utf-8"))
    assert [c["item_id"] for c in inv["1:2"]] == ["tag_test"]

    ops = json.loads((data_dir / "shop_ops.json").read_text("utf-8"))
    assert ops["favorites"]["1:2"] == ["tag_test"]
    # финансовая история сохранена
    assert ops["ops"] == [{"kind": "buy", "item_id": "icon_letter",
                           "price": 5}]

    cases = json.loads((data_dir / "cases.json").read_text("utf-8"))
    assert cases["basic"]["drop_rates"] == \
        DEFAULT_CASE_DROP_RATES["basic"]


def test_apply_json_idempotent_second_run(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "shop_items.json").write_text("{}", encoding="utf-8")
    plan = reset.plan_reset({}, {}, {}, {})
    reset.apply_json(data_dir, plan)
    shop = json.loads((data_dir / "shop_items.json").read_text("utf-8"))
    assert len([k for k in shop if k.startswith("badge_")]) == 20
    # повторный прогон — ничего не меняет
    plan2 = reset.plan_reset(*reset._load_all(data_dir).values())
    assert plan2["legacy_badge_ids"] == []
    assert plan2["badges_to_seed"] == []


def test_apply_json_bundle_cleanup(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "shop_items.json").write_text(
        json.dumps(_shop_fixture()), encoding="utf-8")
    plan = reset.plan_reset(*reset._load_all(data_dir).values())
    reset.apply_json(data_dir, plan)
    shop = json.loads((data_dir / "shop_items.json").read_text("utf-8"))
    assert shop["bundle_mixed"]["bundle"] == ["tag_test"]
    assert shop["bundle_mixed"]["is_active"] is True
    assert shop["bundle_dead"]["bundle"] == []
    assert shop["bundle_dead"]["is_active"] is False
    # ни одна ссылка на legacy id не осталась в bundle-списках
    for iid, it in shop.items():
        for cid in it.get("bundle") or []:
            assert cid not in plan["legacy_badge_ids"], (iid, cid)


def test_backup_restore_roundtrip(tmp_path):
    """Apply → restore из backup → исходное состояние."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    originals = {
        "shop_items.json": json.dumps(_shop_fixture()),
        "player_inventory.json": json.dumps({"1:2": [
            {"item_id": "icon_letter", "equipped": True}]}),
        "shop_ops.json": json.dumps({"ops": [], "favorites": {}}),
        "cases.json": json.dumps({"basic": {"drop_rates": {}}}),
    }
    for name, text in originals.items():
        (data_dir / name).write_text(text, encoding="utf-8")

    plan = reset.plan_reset(*reset._load_all(data_dir).values())
    backup = reset.backup_files(data_dir)
    reset.apply_json(data_dir, plan)
    # После apply состояние изменилось
    shop_after = json.loads(
        (data_dir / "shop_items.json").read_text("utf-8"))
    assert "icon_letter" not in shop_after

    # Восстановление из резервной копии
    for name in reset.FILES:
        src = backup / name
        if src.exists():
            (data_dir / name).write_text(
                src.read_text(encoding="utf-8"), encoding="utf-8")
    for name, text in originals.items():
        assert (data_dir / name).read_text("utf-8") == text


def test_apply_json_twice_is_noop(tmp_path):
    """Повторный apply идемпотентен (конкурентный/случайный rerun)."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "shop_items.json").write_text(
        json.dumps(_shop_fixture()), encoding="utf-8")
    for _ in range(2):
        plan = reset.plan_reset(*reset._load_all(data_dir).values())
        reset.apply_json(data_dir, plan)
    shop = json.loads((data_dir / "shop_items.json").read_text("utf-8"))
    assert len([k for k in shop if k.startswith("badge_")]) == 20
    assert "icon_letter" not in shop
    plan3 = reset.plan_reset(*reset._load_all(data_dir).values())
    assert plan3["legacy_badge_ids"] == []
    assert plan3["badges_to_seed"] == []
    assert plan3["bundle_fixes"] == {}


# ------------------------------------------------- case economy (P0)


class _Bal:
    def __init__(self):
        self.grants: dict[str, int] = {}
        self.adds: list[int] = []

    async def get_balance(self, g, u):
        return 0

    async def add_balance(self, g, u, amount):
        self.adds.append(amount)

    async def add_balance_once(self, g, u, amount, key):
        if key in self.grants:
            return self.grants[key]
        self.grants[key] = amount
        self.adds.append(amount)
        return amount

    async def subtract_balance(self, g, u, amount):
        pass


class _Inv:
    def __init__(self, owned):
        self._owned = owned

    def get_player_inventory(self, g, u):
        return list(self._owned)

    def add_cosmetic(self, c):
        self._owned.append(c)
        return True


class _Shop:
    def __init__(self, items):
        self._items = {i.id: i for i in items}

    def get_items_by_rarity(self, rarity):
        return [i for i in self._items.values() if i.rarity == rarity]

    def get_item(self, iid):
        return self._items.get(iid)


@pytest.mark.asyncio
async def test_case_duplicate_pays_sell_price_not_full(tmp_path, monkeypatch):
    """P0: дубликат предмета в кейсе → компенсация = sell_price (50%),
    а не 100% цены. Идемпотентно по grant_key."""
    import storage.case_store as cs
    from models.case import Case
    from models.shop_item import PlayerCosmetic

    monkeypatch.setattr(cs, "CASES_FILE", tmp_path / "cases.json")
    monkeypatch.setattr(cs, "CASE_HISTORY_FILE", tmp_path / "hist.json")

    badge = next(i for i in badge_shop_items()
                 if i.rarity == CosmeticRarity.BASIC)
    owned = [PlayerCosmetic(guild_id=1, user_id=2,
                            item_id=badge.id, equipped=False)]
    bal = _Bal()
    monkeypatch.setattr(cs, "user_balance_store", bal)
    monkeypatch.setattr(cs, "inventory_store", _Inv(owned))
    monkeypatch.setattr(cs, "shop_store", _Shop([badge]))

    store = cs.CaseStore()
    store._cases["t"] = Case(
        id="t", name="T", description="", price=100,
        drop_rates={"item_basic": 1.0}, is_active=True)

    res = await store.open_case(1, 2, "t", None, precharged=True,
                                grant_key="caseop:op1")
    assert res["type"] == "coins"
    assert res["value"] == badge.sell_price == badge.price // 2
    assert res["value"] != badge.price
    # Начисление идемпотентно: повторная доставка не дублирует
    assert bal.grants == {"caseop:op1:dup": badge.sell_price}


@pytest.mark.asyncio
async def test_case_open_never_calls_pet_store(tmp_path, monkeypatch):
    """P0: бонусы питомцев (Золотая лапа/Мимик) не применяются
    в кейсах — pet_store не вызывается вообще."""
    import storage.case_store as cs
    from models.case import Case
    import storage.pet_store as pet_mod

    monkeypatch.setattr(cs, "CASES_FILE", tmp_path / "cases.json")
    monkeypatch.setattr(cs, "CASE_HISTORY_FILE", tmp_path / "hist.json")

    calls = []

    async def _boom(*a, **k):
        calls.append(1)
        raise AssertionError("pet_store must not be used")

    monkeypatch.setattr(pet_mod.pet_store, "get_user_pet", _boom)
    monkeypatch.setattr(pet_mod.pet_store, "consume_energy_for_ability",
                        _boom)

    badge = next(i for i in badge_shop_items()
                 if i.rarity == CosmeticRarity.BASIC)
    bal = _Bal()
    monkeypatch.setattr(cs, "user_balance_store", bal)
    monkeypatch.setattr(cs, "inventory_store", _Inv([]))
    monkeypatch.setattr(cs, "shop_store", _Shop([badge]))

    store = cs.CaseStore()
    store._cases["t"] = Case(
        id="t", name="T", description="", price=100,
        drop_rates={"coins_100": 1.0}, is_active=True)
    await store.open_case(1, 2, "t", None, precharged=True,
                          grant_key="caseop:op2")
    assert calls == []
    assert bal.grants.get("caseop:op2") == 100


def test_sell_price_property():
    it = ShopItem(id="x", name="x", description="", price=5950,
                  cosmetic_type=CosmeticType.ICON,
                  rarity=CosmeticRarity.SPECIAL, value="v",
                  category="icons")
    assert it.sell_price == 2975 == int(5950 * 0.5)
    it2 = ShopItem(id="y", name="y", description="", price=701,
                   cosmetic_type=CosmeticType.TAG,
                   rarity=CosmeticRarity.BASIC, value="[Y]",
                   category="tags")
    assert it2.sell_price == 350  # floor(701*0.5)


def test_dry_run_writes_nothing(tmp_path, monkeypatch, capsys):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "shop_items.json").write_text(
        json.dumps(_shop_fixture()), encoding="utf-8")
    before = (data_dir / "shop_items.json").read_text("utf-8")

    monkeypatch.setattr(reset, "DATA_DIR", data_dir)
    monkeypatch.setattr(
        "sys.argv", ["badge_catalog_reset.py", "--data-dir",
                     str(data_dir)])
    assert reset.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["mode"] == "dry_run"
    assert out["legacy_badges_found"] == 2
    assert (data_dir / "shop_items.json").read_text("utf-8") == before
    assert not (data_dir / "backups").exists()
