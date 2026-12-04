"""Модели для системы магазина и косметики."""

from dataclasses import dataclass
from enum import Enum
from typing import Any


class CosmeticType(str, Enum):
    """Тип косметического предмета."""
    COLOR = "color"  # Цвет текста
    ICON = "icon"  # Значок (эмодзи)
    TAG = "tag"  # Текстовый тег
    FRAME = "frame"  # Рамка профиля


class CosmeticRarity(str, Enum):
    """Редкость косметического предмета."""
    BASIC = "basic"  # Базовый
    PREMIUM = "premium"  # Премиум
    ELITE = "elite"  # Элитный
    SPECIAL = "special"  # Спецэффект


@dataclass
class ShopItem:
    """Товар в магазине."""
    id: str
    name: str
    description: str
    price: int
    cosmetic_type: CosmeticType
    rarity: CosmeticRarity
    value: str  # Значение (hex код цвета, эмодзи, текст тега)
    category: str  # Для группировки в магазине
    item_type: str = "cosmetic"  # "cosmetic", "role" или "service"
    role_id: int | None = None  # Discord role ID (для ролей)
    required_level: int = 0  # Требуемый уровень для покупки
    is_sellable: bool = True  # Можно ли продать предмет
    is_active: bool = True  # Доступен ли товар в каталоге
    available_from: str | None = None  # ISO-дата начала сезонной продажи
    available_until: str | None = None  # ISO-дата конца сезонной продажи
    bundle: list[str] | None = None  # ID компонентов для набора
    rep_price: int | None = None  # Фиксированная цена REP (None = по тарифу)

    def to_dict(self) -> dict[str, Any]:
        """Сериализовать в словарь."""
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "price": self.price,
            "cosmetic_type": self.cosmetic_type.value,
            "rarity": self.rarity.value,
            "value": self.value,
            "category": self.category,
            "item_type": self.item_type,
            "role_id": self.role_id,
            "required_level": self.required_level,
            "is_sellable": self.is_sellable,
            "is_active": self.is_active,
            "available_from": self.available_from,
            "available_until": self.available_until,
            "bundle": self.bundle,
            "rep_price": self.rep_price,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ShopItem":
        """Десериализовать из словаря."""
        # Handle invalid cosmetic_type values gracefully
        cosmetic_type_str = data.get("cosmetic_type", "color")
        try:
            cosmetic_type = CosmeticType(cosmetic_type_str)
        except ValueError:
            # If the type is invalid, default to ICON
            cosmetic_type = CosmeticType.ICON

        return cls(
            id=data.get("id", ""),
            name=data.get("name", ""),
            description=data.get("description", ""),
            price=data.get("price", 0),
            cosmetic_type=cosmetic_type,
            rarity=CosmeticRarity(data.get("rarity", "basic")),
            value=data.get("value", ""),
            category=data.get("category", ""),
            item_type=data.get("item_type", "cosmetic"),
            role_id=data.get("role_id"),
            required_level=data.get("required_level", 0),
            is_sellable=data.get("is_sellable", True),
            is_active=data.get("is_active", True),
            available_from=data.get("available_from"),
            available_until=data.get("available_until"),
            bundle=data.get("bundle"),
            rep_price=data.get("rep_price"),
        )


@dataclass
class PlayerCosmetic:
    """Косметический предмет игрока."""
    guild_id: int
    user_id: int
    item_id: str
    equipped: bool = False  # Экипирован или нет
    # Provenance durable-операции, породившей эту запись
    # (напр. "gift:{op_id}", "purchase:{op_id}"). None — запись
    # создана до введения provenance или внешним путём.
    origin_op: str | None = None
    # Durable-идентичность ЭКЗЕМПЛЯРА предмета (ownership
    # generation): переживает смену владельца при переносе и
    # отличает повторно приобретённый предмет с тем же item_id.
    # Пусто — legacy-запись до введения идентичности.
    iid: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Сериализовать в словарь."""
        return {
            "guild_id": self.guild_id,
            "user_id": self.user_id,
            "item_id": self.item_id,
            "equipped": self.equipped,
            "origin_op": self.origin_op,
            "iid": self.iid,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlayerCosmetic":
        """Десериализовать из словаря."""
        return cls(
            guild_id=data.get("guild_id", 0),
            user_id=data.get("user_id", 0),
            item_id=data.get("item_id", ""),
            equipped=data.get("equipped", False),
            origin_op=data.get("origin_op"),
            iid=data.get("iid") or "",
        )
