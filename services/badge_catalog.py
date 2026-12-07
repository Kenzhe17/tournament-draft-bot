"""I9.7 — коллекционный каталог значков (20 шт.).

Источник названий и графики: ``assets/roles/catalog.json`` через
``services.role_catalog`` — те же 20 PNG цветовых ролей I8.8
(15 regular + 5 booster), дополнительно зарегистрированные как
custom emoji ``badge_<key>``.

Механика значков не перерабатывается: каждый значок — обычный
``ShopItem(category="icons", cosmetic_type=ICON)``. Покупка,
продажа, экипировка, инвентарь, кейсы и отображение рядом с
никнеймом работают через существующие потоки
(``get_emoji(item.value)`` → ``badge_<key>``).

Цены — по существующей экономике иконок: basic 700 / premium
1750 / elite 3500 / special 5950. Распределение редкостей:
5/5/5/5; booster-серия — special (эксклюзивный дроп Special-кейса).
"""

from __future__ import annotations

from models.shop_item import CosmeticRarity, CosmeticType, ShopItem
from services import role_catalog

# key → редкость. Booster-группа целиком — special.
BADGE_RARITY: dict[str, CosmeticRarity] = {
    "iskra": CosmeticRarity.BASIC,
    "yantar": CosmeticRarity.BASIC,
    "sun": CosmeticRarity.BASIC,
    "lime": CosmeticRarity.BASIC,
    "jade": CosmeticRarity.BASIC,
    "mint": CosmeticRarity.PREMIUM,
    "sky": CosmeticRarity.PREMIUM,
    "sapphire": CosmeticRarity.PREMIUM,
    "iris": CosmeticRarity.PREMIUM,
    "wisteria": CosmeticRarity.PREMIUM,
    "sakura": CosmeticRarity.ELITE,
    "ruby": CosmeticRarity.ELITE,
    "maple": CosmeticRarity.ELITE,
    "pearl": CosmeticRarity.ELITE,
    "shadow": CosmeticRarity.ELITE,
    "moonlight": CosmeticRarity.SPECIAL,
    "dawn": CosmeticRarity.SPECIAL,
    "cosmos": CosmeticRarity.SPECIAL,
    "kitsune": CosmeticRarity.SPECIAL,
    "ether": CosmeticRarity.SPECIAL,
}

# Цены по тиру редкости — те же уровни, что у прежних иконок.
BADGE_PRICE: dict[CosmeticRarity, int] = {
    CosmeticRarity.BASIC: 700,
    CosmeticRarity.PREMIUM: 1750,
    CosmeticRarity.ELITE: 3500,
    CosmeticRarity.SPECIAL: 5950,
}


def badge_emoji_name(key: str) -> str:
    """Имя custom emoji/ключ значения ShopItem.value."""
    return f"badge_{key}"


def badge_ids() -> set[str]:
    """Множество id утверждённых значков каталога."""
    return {badge_emoji_name(r.id) for r in _color_assets()}


def _color_assets():
    """20 цветовых RoleAsset (regular + booster) из каталога I8.8."""
    return [
        r for r in role_catalog.load_catalog()
        if r.group in role_catalog.COLOR_GROUPS
    ]


def badge_shop_items() -> list[ShopItem]:
    """Полный новый каталог значков как ShopItem'ы.

    Название — оригинальное из утверждённого catalog.json;
    value — ключ эмодзи badge_<key>; категория icons — значки
    участвуют в кейсах наравне с прежними иконками.
    """
    items: list[ShopItem] = []
    for asset in _color_assets():
        rarity = BADGE_RARITY.get(asset.id, CosmeticRarity.BASIC)
        note = (
            " Бустерская серия."
            if asset.group == role_catalog.GROUP_BOOSTER else ""
        )
        items.append(ShopItem(
            id=badge_emoji_name(asset.id),
            name=asset.name,
            description=(
                f"Коллекционный значок «{asset.name}» — "
                f"отображается рядом с никнеймом.{note}"
            ),
            price=BADGE_PRICE[rarity],
            cosmetic_type=CosmeticType.ICON,
            rarity=rarity,
            value=badge_emoji_name(asset.id),
            category="icons",
            is_sellable=True,
        ))
    return items
