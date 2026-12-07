"""Инициализация товаров магазина.

Важно: seeding — ТОЛЬКО upsert по стабильным id. Товары,
добавленные администратором в рантайме, не удаляются.
"""
import json
import os
from config import replace_emojis


from models.shop_item import ShopItem, CosmeticType, CosmeticRarity
from storage.shop_store import shop_store


def _color_role_items() -> list[ShopItem]:
    """Цветные роли из env SHOP_COLOR_ROLES (JSON).

    Формат: {"emerald": {"name": "Emerald", "role_id": 123,
    "price": 2000, "rarity": "premium", "color": "#57F287"}, ...}
    Роли не дают прав — только цвет ника. Активен один цвет.
    """
    raw = os.getenv("SHOP_COLOR_ROLES", "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []
    rarity_map = {
        "basic": CosmeticRarity.BASIC,
        "premium": CosmeticRarity.PREMIUM,
        "elite": CosmeticRarity.ELITE,
        "special": CosmeticRarity.SPECIAL,
    }
    items: list[ShopItem] = []
    for key, cfg in data.items():
        if not isinstance(cfg, dict):
            continue
        role_id = cfg.get("role_id")
        if not role_id:
            continue
        items.append(ShopItem(
            id=f"color_{key}",
            name=cfg.get("name", key.title()),
            description=cfg.get("description", "Цветная роль — меняет цвет вашего ника."),
            price=int(cfg.get("price", 2000)),
            cosmetic_type=CosmeticType.COLOR,
            rarity=rarity_map.get(str(cfg.get("rarity", "premium")), CosmeticRarity.PREMIUM),
            value=str(cfg.get("color", "#FFFFFF")),
            category="color_roles",
            item_type="role",
            role_id=int(role_id),
            is_sellable=False,
        ))
    return items


def default_shop_items() -> list[ShopItem]:
    """Статический каталог товаров по умолчанию.

    Используется для идемпотентного сидинга: отсутствующие id
    добавляются, существующие (в т.ч. изменённые через Control
    Center) не перезаписываются.
    """


    # Коллекционные значки I9.7 — 20 утверждённых PNG цветовых
    # ролей I8.8 как custom emoji badge_<key>. Старые иконки
    # удаляются миграцией tools/badge_catalog_reset.py.
    from services.badge_catalog import badge_shop_items
    icons = badge_shop_items()

    # Текстовые теги и титулы (Titles & Badges)
    tags = [
        # (400 монет)
        ShopItem(
            id="tag_pro",
            name="[PRO]",
            description="",
            price=700,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.BASIC,
            value="[PRO]",
            category="tags"
        ),
        ShopItem(
            id="tag_sweet",
            name="[SWEET]",
            description="",
            price=700,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.BASIC,
            value="[SWEET]",
            category="tags"
        ),
        ShopItem(
            id="tag_vip",
            name="[VIP]",
            description="",
            price=700,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.BASIC,
            value="[VIP]",
            category="tags"
        ),
        # (1 000 монет)
        ShopItem(
            id="tag_mvp",
            name="[MVP]",
            description="",
            price=1750,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.PREMIUM,
            value="[MVP]",
            category="tags"
        ),
        ShopItem(
            id="tag_king",
            name="[KING]",
            description="",
            price=1750,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.PREMIUM,
            value="[KING]",
            category="tags"
        ),
        ShopItem(
            id="tag_boss",
            name="[BOSS]",
            description="",
            price=1750,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.PREMIUM,
            value="[BOSS]",
            category="tags"
        ),
        ShopItem(
            id="tag_love",
            name="[LOVE]",
            description="",
            price=1750,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.PREMIUM,
            value="[LOVE]",
            category="tags"
        ),
        ShopItem(
            id="tag_cry",
            name="[CRY]",
            description="",
            price=1750,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.PREMIUM,
            value="[CRY]",
            category="tags"
        ),
        ShopItem(
            id="tag_hate",
            name="[HATE]",
            description="",
            price=1750,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.PREMIUM,
            value="[HATE]",
            category="tags"
        ),
        ShopItem(
            id="tag_wow",
            name="[WOW]",
            description="",
            price=1750,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.PREMIUM,
            value="[WOW]",
            category="tags"
        ),
        ShopItem(
            id="tag_oof",
            name="[OOF]",
            description="",
            price=1750,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.PREMIUM,
            value="[OOF]",
            category="tags"
        ),
        ShopItem(
            id="tag_damn",
            name="[DAMN]",
            description="",
            price=1750,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.PREMIUM,
            value="[DAMN]",
            category="tags"
        ),
        # (2 250 монет)
        ShopItem(
            id="tag_god",
            name="[GOD]",
            description="",
            price=3500,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.ELITE,
            value="[GOD]",
            category="tags"
        ),
        ShopItem(
            id="tag_sex",
            name="[SEX]",
            description="",
            price=3500,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.ELITE,
            value="[SEX]",
            category="tags"
        ),
        ShopItem(
            id="tag_legend",
            name="[LEGEND]",
            description="",
            price=3500,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.ELITE,
            value="[LEGEND]",
            category="tags"
        ),
        # (3 750 монет)
        ShopItem(
            id="tag_404",
            name="[404]",
            description="",
            price=5950,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.SPECIAL,
            value="[404]",
            category="tags"
        ),
        ShopItem(
            id="tag_xxx",
            name="[XXX]",
            description="",
            price=5950,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.SPECIAL,
            value="[XXX]",
            category="tags"
        ),
        ShopItem(
            id="tag_ego",
            name="[EGO]",
            description="",
            price=5950,
            cosmetic_type=CosmeticType.TAG,
            rarity=CosmeticRarity.SPECIAL,
            value="[EGO]",
            category="tags"
        ),
    ]

    # Услуги (не инвентарь, не косметика, не роль)
    services = [
        ShopItem(
            id="nickname_change",
            name="Смена ника",
            description="Изменение вашего ника на сервере Discord. Услугу можно приобретать повторно.",
            price=1000,
            cosmetic_type=CosmeticType.ICON,  # не используется для услуг
            rarity=CosmeticRarity.BASIC,
            value="",
            category="services",
            item_type="service",
            is_sellable=False,
        ),
    ]

    # Рамки профиля (FRAME) — отображаются в карточках/именах бота
    frames = [
        ShopItem(
            id="frame_ember",
            name="Уголёк",
            description="Тёплая рамка профиля.",
            price=1200,
            cosmetic_type=CosmeticType.FRAME,
            rarity=CosmeticRarity.BASIC,
            value="🔥",
            category="frames",
        ),
        ShopItem(
            id="frame_nova",
            name="Вспышка",
            description="Яркая рамка для активных игроков.",
            price=2500,
            cosmetic_type=CosmeticType.FRAME,
            rarity=CosmeticRarity.PREMIUM,
            value="⚡",
            category="frames",
        ),
        ShopItem(
            id="frame_void",
            name="Бездна",
            description="Тёмная элитная рамка.",
            price=6000,
            cosmetic_type=CosmeticType.FRAME,
            rarity=CosmeticRarity.SPECIAL,
            value="🌑",
            category="frames",
        ),
    ]

    # Цветные роли Discord (только цвет ника, без прав)
    color_roles = _color_role_items()

    # Тематический набор: покупка выдаёт все компоненты разом
    bundle = ShopItem(
        id="bundle_shadow",
        name="SHADOW COLLECTION",
        description="Набор: тег [SHADOW], значок и рамка «Бездна».",
        price=8000,
        cosmetic_type=CosmeticType.TAG,
        rarity=CosmeticRarity.SPECIAL,
        value="[SHADOW]",
        category="bundles",
        bundle=["tag_shadow", "badge_shadow", "frame_void"],
    )
    # Компонент набора, которого ещё нет в каталоге
    shadow_tag = ShopItem(
        id="tag_shadow",
        name="[SHADOW]",
        description="Тёмный тег из коллекции SHADOW.",
        price=3500,
        cosmetic_type=CosmeticType.TAG,
        rarity=CosmeticRarity.ELITE,
        value="[SHADOW]",
        category="tags",
    )

    return (icons + tags + services + frames + color_roles
            + [shadow_tag, bundle])


def initialize_shop_items() -> None:
    """Идемпотентный сидинг каталога (JSON-режим без DATABASE_URL).

    НЕ удаляет существующие товары: панельные правки и товары,
    созданные через Control Center, сохраняются. При наличии
    PostgreSQL авторитетным источником является shop_catalog.sync_to_store().
    """
    for item in default_shop_items():
        if shop_store.get_item(item.id) is None:
            shop_store.add_item(item)


# Инициализировать товары при импорте (безопасно: только добавление)
initialize_shop_items()
