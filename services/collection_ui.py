"""Collection 4.0 — общие UI-хелперы каталога и редкостей.

Единый источник для shop2/inventory2 views:
- маппинг CosmeticRarity → rz_* emoji-ключи (shop_basic…shop_special);
- подписи редкости и «назначения» предмета;
- динамические категории каталога из реально доступных товаров
  (collection_policy + сезонные окна), без выдуманных разделов.

badge_* ключи emoji-реестра — только визуальные ресурсы: здесь
они не создают товары, достижения или выдачу предметов.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models.shop_item import ShopItem

# CosmeticRarity → ключ shop-редкости из utils/design/emojis.py
# (104-key registry, категория shop_rarity). Не смешивать с
# шестью редкостями Whoami (whoami_*).
RARITY_RZ_KEY = {
    "basic": "shop_basic",
    "premium": "shop_premium",
    "elite": "shop_elite",
    "special": "shop_special",
}

RARITY_LABEL_RU = {
    "basic": "Basic",
    "premium": "Premium",
    "elite": "Elite",
    "special": "Special",
}

RARITY_ORDER = ["basic", "premium", "elite", "special"]

# Внутренний key категории → (label, описание) для селектов.
CATEGORY_LABELS = {
    "icons": ("ЗНАЧКИ", "значки и эмблемы профиля"),
    "tags": ("ТЕГИ", "текстовые теги и титулы"),
    "bundles": ("НАБОРЫ", "комплекты предметов"),
    "roles": ("РОЛИ", "Discord-роли и доступы"),
    "services": ("УСЛУГИ", "сервисы сервера"),
    "cases": ("КЕЙСЫ", "открытие кейсов с наградами"),
}

# Предпочтительный порядок разделов главного меню.
CATEGORY_ORDER = ["icons", "tags", "bundles", "roles", "services", "cases"]

# Назначение предмета для карточки (короткая строка «зачем»).
PURPOSE_BY_KIND = {
    "icon": "Значок в профиле и у имени",
    "tag": "Тег у ника на сервере",
    "role": "Discord-роль с доступами",
    "service": "Услуга сервера",
    "bundle": "Набор предметов",
    "case": "Кейс с случайной наградой",
}

PURPOSE_BY_CATEGORY = {
    "icons": "Значок в профиле и у имени",
    "tags": "Тег у ника на сервере",
    "roles": "Discord-роль с доступами",
    "services": "Услуга сервера",
    "bundles": "Набор предметов",
    "cases": "Кейс с случайной наградой",
}


def _rarity_str(item_or_rarity) -> str:
    """Нормализовать редкость: ShopItem | CosmeticRarity | str."""
    if hasattr(item_or_rarity, "rarity"):
        raw = getattr(item_or_rarity.rarity, "value", item_or_rarity.rarity)
    elif hasattr(item_or_rarity, "value"):
        raw = item_or_rarity.value
    else:
        raw = item_or_rarity
    return str(raw or "basic")


def rarity_value(item: "ShopItem") -> str:
    """Строковое значение редкости (basic/premium/elite/special)."""
    rarity = getattr(item, "rarity", None)
    return getattr(rarity, "value", rarity) or "basic"


def rarity_rz_key(item_or_rarity) -> str:
    """Ключ rz-emoji редкости магазина; неизвестное → shop_basic."""
    return RARITY_RZ_KEY.get(_rarity_str(item_or_rarity), "shop_basic")


def rarity_badge(item_or_rarity, *, guild=None) -> str:
    """Отображаемый бейдж редкости: '⭐ Premium'.

    Использует rz_* registry; при отсутствии custom emoji —
    Unicode fallback спецификации. Никогда не падает.
    """
    try:
        from utils.design.emojis import rz_em
        key = rarity_rz_key(item_or_rarity)
        value = _rarity_str(item_or_rarity)
        emoji = rz_em(key, guild=guild)
        label = RARITY_LABEL_RU.get(value, value.capitalize() or "—")
        return f"{emoji} {label}".strip()
    except Exception:  # noqa: BLE001
        return "—"


def item_kind(item: "ShopItem") -> str:
    """Вид предмета для отображения: icon/tag/role/service/bundle/case."""
    if getattr(item, "bundle", None):
        return "bundle"
    item_type = getattr(item, "item_type", "") or ""
    if item_type == "service":
        return "service"
    if item_type == "role":
        return "role"
    if item_type == "case":
        return "case"
    ct = getattr(item, "cosmetic_type", None)
    value = getattr(ct, "value", ct) or ""
    return value if value in ("icon", "tag") else "icon"


def purpose_of(item: "ShopItem") -> str:
    """Назначение предмета одной строкой."""
    kind = item_kind(item)
    if kind in PURPOSE_BY_KIND:
        return PURPOSE_BY_KIND[kind]
    return PURPOSE_BY_CATEGORY.get(
        getattr(item, "category", "") or "", "Предмет коллекции"
    )


def category_key_of(item: "ShopItem") -> str:
    """Ключ раздела каталога для товара."""
    if item_kind(item) == "service":
        return "services"
    cat = (getattr(item, "category", "") or "").strip()
    return cat or "other"


def category_label(key: str) -> tuple[str, str]:
    """(LABEL, description) раздела; неизвестный → humanized key."""
    if key in CATEGORY_LABELS:
        return CATEGORY_LABELS[key]
    return (key.upper()[:20], "")


def catalog_sections() -> list[tuple[str, str, str]]:
    """Динамические разделы магазина из реального каталога.

    Возвращает [(key, label, desc)] только для категорий,
    в которых есть активные policy-allowed товары. Порядок —
    CATEGORY_ORDER, затем остальные по алфавиту. Кейсы
    добавляются отдельно по case_store (не ShopItem).
    """
    from services.collection_policy import filter_allowed
    from services.shop_purchase_service import item_available_now
    from storage.shop_store import shop_store

    try:
        items = shop_store.get_all_items()
    except Exception:  # noqa: BLE001
        items = []
    items = filter_allowed(items)
    present: dict[str, int] = {}
    for it in items:
        if not item_available_now(it):
            continue
        key = category_key_of(it)
        present[key] = present.get(key, 0) + 1

    keys = [k for k in CATEGORY_ORDER if k in present]
    keys += sorted(k for k in present if k not in CATEGORY_ORDER)
    return [(k, *category_label(k)) for k in keys]
