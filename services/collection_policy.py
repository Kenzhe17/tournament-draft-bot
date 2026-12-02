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
    category = (getattr(item, "category", "") or "").strip()
    item_type = (getattr(item, "item_type", "") or "").strip()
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
    # Unknown/legacy categories are denied unless explicitly allowed.
    if category and category not in ALLOWED_CATEGORIES:
        return False
    if item_type and item_type not in ALLOWED_ITEM_TYPES:
        return False
    if item_type == "cosmetic" and cosmetic_type:
        if cosmetic_type not in ALLOWED_COSMETIC_TYPES:
            return False
    return True


def filter_allowed(items: Iterable["ShopItem"]) -> list["ShopItem"]:
    """Keep only policy-allowed items, preserving order."""
    return [i for i in items if item_allowed(i)]
