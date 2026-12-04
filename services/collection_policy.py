"""Centralized collection eligibility policy (Global Refactoring 5.0).

Authoritative allow/deny policy for shop items after cleanup.
Every funnel that can grant, sell, equip, gift, case-roll or catalog-manage
an item MUST consult this module — not seed data alone.

Removed by owner decision (SESSION 10):
- pets / eggs / pet safes / wardrobe items
- profile frames, color cosmetics, color roles
- bundles containing removed components

Preserved: icons, tags (incl. tag_shadow), cases, services, roles (non-color).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from models.shop_item import ShopItem

# Categories that must never be purchasable/equippable/grantable.
REMOVED_CATEGORIES: frozenset[str] = frozenset(
    {
        "frames",
        "color_roles",
        "pets",
        "wardrobe",
        "eggs",
    }
)

# item_type values removed from the catalog.
REMOVED_ITEM_TYPES: frozenset[str] = frozenset(
    {"pet", "egg", "wardrobe", "pet_safe"}
)

# cosmetic_type values removed from the catalog.
REMOVED_COSMETIC_TYPES: frozenset[str] = frozenset({"color", "frame"})

# Explicitly allowed categories (defense in depth for legacy DB rows whose
# category string may be unexpected — unknown categories are DENIED).
ALLOWED_CATEGORIES: frozenset[str] = frozenset(
    {"icons", "tags", "services", "roles", "cases", "bundles"}
)

ALLOWED_ITEM_TYPES: frozenset[str] = frozenset(
    {"cosmetic", "role", "service", "case"}
)

ALLOWED_COSMETIC_TYPES: frozenset[str] = frozenset({"icon", "tag"})

DENIED_MESSAGE = "Этот предмет больше недоступен."


def _cosmetic_type_value(item: "ShopItem") -> str:
    ct = getattr(item, "cosmetic_type", None)
    return getattr(ct, "value", ct) or ""


def item_allowed(item: "ShopItem | None") -> bool:
    """Return True iff the item may participate in active gameplay flows.

    Denies removed categories/types even if an old PostgreSQL/JSON row
    still marks the item active.
    """
    if item is None:
        return False
    # Задокументированная совместимость: атрибут, ОТСУТСТВУЮЩИЙ
    # у объекта целиком (тестовые double/legacy-обёртки), не
    # считается «неизвестным значением» — реальные строки
    # shop_items/shop JSON всегда несут category/item_type.
    # Значение, которое ЕСТЬ, но пустое/неизвестное — fail-closed.
    _MISSING = object()
    category_raw = getattr(item, "category", _MISSING)
    item_type_raw = getattr(item, "item_type", _MISSING)
    category = "" if category_raw is _MISSING else (
        category_raw or "").strip()
    item_type = "" if item_type_raw is _MISSING else (
        item_type_raw or "").strip()
    cosmetic_type = _cosmetic_type_value(item)

    if category in REMOVED_CATEGORIES:
        return False
    if item_type in REMOVED_ITEM_TYPES:
        return False
    # cosmetic_type значим только для item_type="cosmetic":
    # role/service предметы хранят legacy-значения (color/icon)
    # как заполнители и не являются цветовой косметикой.
    if item_type == "cosmetic" and cosmetic_type in REMOVED_COSMETIC_TYPES:
        return False
    # Fail-closed: присутствующее, но пустое/неизвестное значение
    # запрещает участие в активных потоках. Полностью отсутствующий
    # атрибут — compat-режим (см. выше), не даёт льготы удалённым
    # категориям: REMOVED_* проверки выше уже отработали.
    if category_raw is not _MISSING and (
            not category or category not in ALLOWED_CATEGORIES):
        return False
    if item_type_raw is not _MISSING and (
            not item_type or item_type not in ALLOWED_ITEM_TYPES):
        return False
    # cosmetic_type проверяется только для cosmetic и только когда
    # задан — задокументированная совместимость для role/service
    # (legacy-заполнители) и старых тестовых записей без поля.
    if item_type == "cosmetic" and cosmetic_type:
        if cosmetic_type not in ALLOWED_COSMETIC_TYPES:
            return False
    return True


def filter_allowed(items: Iterable["ShopItem"]) -> list["ShopItem"]:
    """Keep only policy-allowed items, preserving order."""
    return [i for i in items if item_allowed(i)]
