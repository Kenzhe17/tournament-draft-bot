"""Storage для системы магазина и косметики."""

import json
import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from models.shop_item import ShopItem, PlayerCosmetic

if TYPE_CHECKING:
    pass

from config import DATA_DIR  # noqa: E402 — единый путь из config
from storage.file_writer_lock import (
    WriterLockHeld, acquire_writer_lock)
from storage.json_atomic import atomic_write_json
SHOP_FILE = DATA_DIR / "shop_items.json"
INVENTORY_FILE = DATA_DIR / "player_inventory.json"

logger = logging.getLogger(__name__)


# Исходы durable-мутации инвентаря (tri-state).
#
# committed       — запись подтверждена на диске;
# not_committed   — запись ДОКАЗАННО не выполнена (pre-replace
#                   сбой либо файл проверенно содержит старое
#                   состояние) — безопасно повторять/возвращать;
# unknown         — исход НЕОДНОЗНАЧЕН: os.replace мог выполниться,
#                   а последующий шаг упасть. Вызывающий код обязан
#                   перечитать authoritative durable state под
#                   блокировкой и проверить provenance — до этого
#                   возврат денег/предметов запрещён.
WRITE_COMMITTED = "committed"
WRITE_NOT_COMMITTED = "not_committed"
WRITE_UNKNOWN = "unknown"


class WriteOutcome(str):
    """Исход durable-мутации инвентаря.

    ``bool(outcome)`` — True только для committed: неизвестный
    исход записи консервативно трактуется как неуспех, но
    вызывающий код различает tri-state прямым сравнением
    с WRITE_COMMITTED / WRITE_NOT_COMMITTED / WRITE_UNKNOWN.
    """

    def __bool__(self) -> bool:
        return self == WRITE_COMMITTED


class ShopStore:
    """Хранилище товаров магазина."""

    def __init__(self) -> None:
        self._items: dict[str, ShopItem] = {}  # item_id -> ShopItem
        self._use_db = True  # Использовать PostgreSQL
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.load()

    def load(self) -> None:
        """Загрузить товары из файла."""
        if not SHOP_FILE.exists():
            return

        try:
            with open(SHOP_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                for item_id, item_data in data.items():
                    self._items[item_id] = ShopItem.from_dict(item_data)
        except (json.JSONDecodeError, KeyError):
            self._items = {}

    def save(self) -> None:
        """Сохранить товары в файл."""
        data = {
            item_id: item.to_dict()
            for item_id, item in self._items.items()
        }
        atomic_write_json(SHOP_FILE, data)

    def get_item(self, item_id: str) -> ShopItem | None:
        """Получить товар по ID (включая скрытые — для инвентаря/продажи)."""
        return self._items.get(item_id)

    def get_all_items(self) -> list[ShopItem]:
        """Получить все активные товары (видимые в магазине)."""
        return [i for i in self._items.values() if i.is_active]

    def get_items_by_category(self, category: str) -> list[ShopItem]:
        """Получить активные товары по категории."""
        return [
            item for item in self._items.values()
            if item.category == category and item.is_active
        ]

    def get_items_by_rarity(self, rarity) -> list[ShopItem]:
        """Получить товары по редкости (только icons и tags, без roles)."""
        items = [
            item for item in self._items.values()
            if item.rarity == rarity and item.is_active
            and item.category in ["icons", "tags"]
        ]
        return items

    def get_all_items_raw(self) -> list[ShopItem]:
        """Все товары включая скрытые (для админки/миграции)."""
        return list(self._items.values())

    def replace_all(self, items: list[ShopItem]) -> None:
        """Полностью заменить каталог (синхронизация из PG).

        Скрытые товары (is_active=False) сохраняются в _items —
        покупки в инвентаре не затрагиваются.
        """
        self._items = {item.id: item for item in items}
        self.save()

    def upsert_item(self, item: ShopItem) -> None:
        """Создать/обновить один товар без затрагивания остальных."""
        self._items[item.id] = item
        self.save()

    def add_item(self, item: ShopItem) -> None:
        """Добавить/обновить товар (upsert по стабильному id)."""
        self._items[item.id] = item
        self.save()

    def update_item(self, item: ShopItem) -> bool:
        """Обновить существующий товар, сохраняя его id."""
        if item.id not in self._items:
            return False
        self._items[item.id] = item
        self.save()
        return True

    def clear_all(self) -> None:
        """Очистить все товары."""
        self._items = {}
        if SHOP_FILE.exists():
            SHOP_FILE.unlink()
        self.save()

    def enable_db(self) -> None:
        """Включить режим базы данных."""
        self._use_db = True


class InventoryStore:
    """Хранилище инвентаря игроков."""

    def __init__(self) -> None:
        self._inventory: dict[str, list[PlayerCosmetic]] = {}  # guild_id:user_id -> list of cosmetics
        self._use_db = True  # Использовать PostgreSQL
        self._mtime: float | None = None
        # Fail-closed: файл существует, но не парсится — мутации
        # запрещены, иначе ближайший save() затёр бы данные пустым
        # инвентарём. Читаем только то, что удалось загрузить.
        self._corrupt = False
        # B1 single-writer contract: player_inventory.json имеет
        # ровно одного писателя — процесс-владельца файла. OS-lock
        # на <file>.lock удерживается processes-lifetime; второй
        # процесс (второй инстанс бота, отдельный recovery worker,
        # web-процесс) получает WriterLockHeld → fail closed, а не
        # stale-snapshot перезапись. Внутри процесса повторный
        # инстанс разделяет тот же lock (один writer).
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        try:
            self._writer_lock = acquire_writer_lock(INVENTORY_FILE)
        except WriterLockHeld as e:
            raise RuntimeError(
                "Inventory single-writer contract violated: "
                f"{INVENTORY_FILE} already has a writer process"
            ) from e
        self.load()

    def _file_mtime(self) -> float | None:
        try:
            return INVENTORY_FILE.stat().st_mtime
        except OSError:
            return None

    def load(self) -> None:
        """Загрузить инвентарь из файла."""
        self._inventory = {}
        self._corrupt = False
        self._mtime = self._file_mtime()
        if self._mtime is None:
            return

        try:
            with open(INVENTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                for key, cosmetics_data in data.items():
                    self._inventory[key] = [PlayerCosmetic.from_dict(c) for c in cosmetics_data]
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            # Битый файл: НЕ обнуляем «успешно» — фиксируем
            # повреждение, мутации fail-closed до восстановления
            # файла (внешняя правка изменит mtime → load() повторится).
            self._inventory = {}
            self._corrupt = True
            logger.error(
                "Инвентарь %s повреждён — мутации заблокированы "
                "до восстановления файла", INVENTORY_FILE,
            )

    def _refresh_if_changed(self) -> None:
        """Подхватить внешние изменения файла (CLI-сброс и т.п.).

        Сброс прогресса может выполняться отдельным процессом —
        без этого in-memory кэш продолжал бы отдавать старые вещи
        и ближайший save() перезаписал бы очищенный файл.
        """
        if self._file_mtime() != self._mtime:
            self.load()

    def _clone_state(self) -> dict[str, list[PlayerCosmetic]]:
        """Глубокая (по записям) копия состояния для copy-on-write."""
        import copy as _copy
        return {
            key: [_copy.copy(c) for c in cosmetics]
            for key, cosmetics in self._inventory.items()
        }

    def _serialize_state(
        self, state: dict[str, list[PlayerCosmetic]]
    ) -> dict:
        return {
            key: [cosmetic.to_dict() for cosmetic in cosmetics]
            for key, cosmetics in state.items()
        }

    def _persist(
        self, state: dict[str, list[PlayerCosmetic]]
    ) -> WriteOutcome:
        """Durable-запись нового состояния ДО подтверждения мутации.

        Сначала атомарная запись файла, потом — и только при успехе —
        подмена in-memory состояния. Исход — tri-state:

        - committed: файл подтверждённо содержит новое состояние;
        - not_committed: сбой ДО os.replace либо файл проверенно
          содержит прежнее состояние — мутация доказанно не
          произошла, повтор безопасен;
        - unknown: os.replace мог выполниться, а последующий шаг
          упасть (или файл содержит состояние, отличное и от
          нового, и от прежнего). Память НЕ подменяется;
          вызывающий обязан перечитать файл под блокировкой.
        """
        data = self._serialize_state(state)
        previous = self._serialize_state(self._inventory)
        existed = INVENTORY_FILE.exists()
        try:
            atomic_write_json(INVENTORY_FILE, data)
        except Exception:  # noqa: BLE001
            logger.exception(
                "Inventory save failed — classifying write outcome"
            )
            return self._resolve_write_outcome(
                state, data, previous, existed
            )
        self._inventory = state
        self._mtime = self._file_mtime()
        return WriteOutcome(WRITE_COMMITTED)

    def _resolve_write_outcome(
        self,
        state: dict[str, list[PlayerCosmetic]],
        intended: dict,
        previous: dict,
        existed: bool,
    ) -> WriteOutcome:
        """Классифицировать неоднозначный сбой atomic_write_json.

        Читаем ФАКТИЧЕСКОЕ содержимое файла: совпадение с новым
        состоянием → committed (подменяем память, как при успехе);
        с прежним → not_committed; отсутствует при отсутствии до
        записи → not_committed; нечитаемо/иное → unknown.
        """
        try:
            current = json.loads(
                INVENTORY_FILE.read_text(encoding="utf-8")
            )
        except FileNotFoundError:
            current = None
        except Exception:  # noqa: BLE001
            logger.exception(
                "Inventory file unreadable after failed write"
            )
            return WriteOutcome(WRITE_UNKNOWN)
        if current is None:
            # Файла нет: если его не было и до записи — запись
            # доказанно не дошла; если был — данные пропали,
            # исход неизвестен.
            return WriteOutcome(
                WRITE_NOT_COMMITTED if not existed else WRITE_UNKNOWN
            )
        if current == intended:
            # os.replace закоммитился — фиксируем как успех.
            self._inventory = state
            self._mtime = self._file_mtime()
            return WriteOutcome(WRITE_COMMITTED)
        if current == previous:
            return WriteOutcome(WRITE_NOT_COMMITTED)
        return WriteOutcome(WRITE_UNKNOWN)

    def save(self) -> None:
        """Сохранить инвентарь в файл (legacy-точка входа).

        Fail-closed: при повреждённом файле или ошибке записи
        исключение пробрасывается, in-memory состояние не меняется.
        """
        if self._corrupt:
            raise RuntimeError(
                "Inventory file corrupt — refusing to overwrite"
            )
        if self._persist(self._clone_state()) != WRITE_COMMITTED:
            raise RuntimeError("Inventory save failed")

    def _get_key(self, guild_id: int, user_id: int) -> str:
        """Получить ключ для хранения."""
        return f"{guild_id}:{user_id}"

    def get_player_inventory(self, guild_id: int, user_id: int) -> list[PlayerCosmetic]:
        """Получить инвентарь игрока."""
        self._refresh_if_changed()
        key = self._get_key(guild_id, user_id)
        return self._inventory.get(key, [])

    def _writable(self) -> bool:
        """True — мутация допустима (файл читаем, не corrupt)."""
        return not self._corrupt

    @property
    def corrupt(self) -> bool:
        """True — файл инвентаря нечитаем: in-memory состояние
        НЕ является доказанным (содержимое на диске неизвестно).
        Recovery обязан трактовать это как «состояние неизвестно»,
        а не как «предметов нет»."""
        return self._corrupt

    @staticmethod
    def _new_iid() -> str:
        return uuid.uuid4().hex[:16]

    def assign_iid(
        self, guild_id: int, user_id: int, item_id: str
    ) -> str | None:
        """Присвоить durable iid legacy-записи (у которой iid="").

        Возвращает iid ТОЛЬКО при подтверждённой durable-записи —
        иначе None (unknown-исход тоже None: идентичность нельзя
        считать существующей, не доказав запись). Повторный вызов
        идемпотентен: уже размеченная запись возвращает свой iid.
        """
        self._refresh_if_changed()
        if not self._writable():
            return None
        key = self._get_key(guild_id, user_id)
        src = self._inventory.get(key) or []
        target = next(
            (c for c in src if c.item_id == item_id), None
        )
        if target is None:
            return None
        if target.iid:
            return target.iid
        state = self._clone_state()
        new_iid = self._new_iid()
        for c in state.get(key, []):
            if c.item_id == item_id and not c.iid:
                c.iid = new_iid
                break
        if self._persist(state) != WRITE_COMMITTED:
            return None
        return new_iid

    def add_cosmetic(self, cosmetic: PlayerCosmetic) -> WriteOutcome:
        """Добавить косметический предмет в инвентарь.

        Каждая запись получает durable iid (ownership generation),
        если у неё его ещё нет — идентичность экземпляра нужна
        recovery sell/gift для отличия повторно приобретённого
        предмета с тем же item_id.

        Copy-on-write: durable-запись файла предшествует подмене
        in-memory состояния. Исход — tri-state WriteOutcome:
        committed — мутация подтверждена; not_committed —
        доказанно не выполнена; unknown — требуется перечитывание
        файла под блокировкой. ``bool(outcome)`` — True только
        для committed.
        """
        self._refresh_if_changed()
        if not self._writable():
            return WriteOutcome(WRITE_NOT_COMMITTED)
        if not cosmetic.iid:
            cosmetic.iid = self._new_iid()
        key = self._get_key(cosmetic.guild_id, cosmetic.user_id)
        for existing in self._inventory.get(key, []):
            if existing.item_id == cosmetic.item_id:
                return WriteOutcome(WRITE_NOT_COMMITTED)  # Уже есть
        state = self._clone_state()
        state.setdefault(key, []).append(cosmetic)
        return self._persist(state)

    def equip_cosmetic(
        self, guild_id: int, user_id: int, item_id: str
    ) -> WriteOutcome:
        """Экипировать косметический предмет (copy-on-write)."""
        self._refresh_if_changed()
        if not self._writable():
            return WriteOutcome(WRITE_NOT_COMMITTED)
        key = self._get_key(guild_id, user_id)
        src = self._inventory.get(key)
        if not src:
            return WriteOutcome(WRITE_NOT_COMMITTED)

        # Найти предмет и его тип
        target_cosmetic = None
        target_type = None
        for cosmetic in src:
            if cosmetic.item_id == item_id:
                target_cosmetic = cosmetic
                # Получить тип предмета
                item = shop_store.get_item(item_id)
                if item:
                    target_type = item.cosmetic_type.value
                break

        if not target_cosmetic or not target_type:
            return WriteOutcome(WRITE_NOT_COMMITTED)

        state = self._clone_state()
        new_list = state[key]
        # Снять все предметы того же типа (кроме текущего)
        for cosmetic in new_list:
            if cosmetic.item_id != item_id:
                item = shop_store.get_item(cosmetic.item_id)
                if item and item.cosmetic_type.value == target_type:
                    cosmetic.equipped = False
        # Экипировать текущий предмет
        for cosmetic in new_list:
            if cosmetic.item_id == item_id:
                cosmetic.equipped = True
                break
        return self._persist(state)

    def unequip_cosmetic(
        self, guild_id: int, user_id: int, item_id: str
    ) -> WriteOutcome:
        """Снять косметический предмет (copy-on-write)."""
        self._refresh_if_changed()
        if not self._writable():
            return WriteOutcome(WRITE_NOT_COMMITTED)
        key = self._get_key(guild_id, user_id)
        src = self._inventory.get(key)
        if not src:
            return WriteOutcome(WRITE_NOT_COMMITTED)
        if not any(c.item_id == item_id for c in src):
            return WriteOutcome(WRITE_NOT_COMMITTED)
        state = self._clone_state()
        for cosmetic in state[key]:
            if cosmetic.item_id == item_id:
                cosmetic.equipped = False
                break
        return self._persist(state)

    def get_equipped_cosmetics(self, guild_id: int, user_id: int) -> list[PlayerCosmetic]:
        """Получить экипированные косметические предметы."""
        inventory = self.get_player_inventory(guild_id, user_id)
        return [cosmetic for cosmetic in inventory if cosmetic.equipped]

    def remove_cosmetic(
        self,
        guild_id: int,
        user_id: int,
        item_id: str,
        iid: str | None = None,
    ) -> WriteOutcome:
        """Удалить косметический предмет из инвентаря (copy-on-write).

        ``iid`` — durable-идентичность экземпляра: при передаче
        удаляется ТОЛЬКО запись с этим iid, повторно приобретённый
        предмет с тем же item_id не затрагивается. Без iid —
        прежняя семантика (все записи с item_id; ограничение
        «один экземпляр на item_id» делает её однозначной).
        """
        self._refresh_if_changed()
        if not self._writable():
            return WriteOutcome(WRITE_NOT_COMMITTED)
        key = self._get_key(guild_id, user_id)
        src = self._inventory.get(key)
        if not src:
            return WriteOutcome(WRITE_NOT_COMMITTED)

        def _match(c: PlayerCosmetic) -> bool:
            return c.item_id == item_id and (iid is None or c.iid == iid)

        if not any(_match(c) for c in src):
            return WriteOutcome(WRITE_NOT_COMMITTED)
        state = self._clone_state()
        state[key] = [c for c in state[key] if not _match(c)]
        return self._persist(state)

    def remove_item(self, guild_id: int, user_id: int, item_id: str) -> WriteOutcome:
        """Удалить предмет из инвентаря (алиас для remove_cosmetic)."""
        return self.remove_cosmetic(guild_id, user_id, item_id)

    def move_cosmetic(
        self,
        from_guild: int,
        from_user: int,
        to_guild: int,
        to_user: int,
        item_id: str,
        origin_op: str | None = None,
        iid: str | None = None,
    ) -> WriteOutcome:
        """Атомарно (в пределах процесса) перенести предмет.

        Проверяет владение отправителем и отсутствие предмета у
        получателя ДО мутации; обе стороны изменяются в копии
        состояния и сохраняются одним durable write — получатель
        не может оказаться владельцем двух экземпляров, отправитель
        не теряет предмет без записи у получателя. Экипировка не
        переносится: запись у получателя всегда equipped=False.

        ``origin_op`` — durable-идентификатор операции переноса
        (напр. "gift:{op_id}"): provenance-запись у получателя,
        доказывающая именно ЭТУ мутацию.

        ``iid`` — durable-идентичность переносимого ЭКЗЕМПЛЯРА:
        запись у получателя наследует тот же iid (та же
        ownership generation), поэтому recovery может отличить
        перенесённый экземпляр от повторно приобретённого с тем
        же item_id. Без iid переносится первый найденный экземпляр.

        Исход — tri-state WriteOutcome: committed — перенос
        подтверждён на диске; not_committed — доказанно не
        выполнен; unknown — файл надо перечитать под блокировкой,
        возврат/повтор только после проверки факта.
        """
        self._refresh_if_changed()
        if not self._writable():
            return WriteOutcome(WRITE_NOT_COMMITTED)
        from_key = self._get_key(from_guild, from_user)
        to_key = self._get_key(to_guild, to_user)
        src = self._inventory.get(from_key)
        if not src:
            return WriteOutcome(WRITE_NOT_COMMITTED)
        src_cos = next(
            (
                c for c in src
                if c.item_id == item_id and (iid is None or c.iid == iid)
            ),
            None,
        )
        if src_cos is None:
            return WriteOutcome(WRITE_NOT_COMMITTED)
        dst = self._inventory.get(to_key, [])
        if any(c.item_id == item_id for c in dst):
            return WriteOutcome(WRITE_NOT_COMMITTED)
        state = self._clone_state()
        src_iid = src_cos.iid
        state[from_key] = [
            c for c in state[from_key]
            if not (
                c.item_id == item_id
                and (src_iid == "" or c.iid == src_iid)
            )
        ]
        from models.shop_item import PlayerCosmetic
        state.setdefault(to_key, []).append(PlayerCosmetic(
            guild_id=to_guild,
            user_id=to_user,
            item_id=item_id,
            equipped=False,
            origin_op=origin_op,
            iid=src_iid or self._new_iid(),
        ))
        return self._persist(state)

    def transfer_cosmetic(self, from_guild: int, from_user: int, to_guild: int, to_user: int, item_id: str) -> dict:
        """Перенести предмет от одного игрока к другому.
        
        Args:
            from_guild: Sender's guild ID
            from_user: Sender's user ID
            to_guild: Receiver's guild ID
            to_user: Receiver's user ID
            item_id: Item ID to transfer
            
        Returns:
            Dict with transfer details: {
                'success': bool,
                'compensated': bool,
                'compensation_amount': int,
                'item_name': str,
                'item_price': int
            }
        """
        item = shop_store.get_item(item_id)
        if not item:
            return {
                'success': False,
                'compensated': False,
                'compensation_amount': 0,
                'item_name': '',
                'item_price': 0
            }

        # Remove from sender
        removed = self.remove_cosmetic(from_guild, from_user, item_id)
        if not removed:
            return {
                'success': False,
                'compensated': False,
                'compensation_amount': 0,
                'item_name': item.name,
                'item_price': item.price
            }

        # Check if receiver already has this item
        receiver_inventory = self.get_player_inventory(to_guild, to_user)
        has_item = any(cosmetic.item_id == item_id for cosmetic in receiver_inventory)

        if has_item:
            # Receiver already has item - compensate sender
            compensation = item.price
            from models.shop_item import PlayerCosmetic
            cosmetic = PlayerCosmetic(
                guild_id=from_guild,
                user_id=from_user,
                item_id=item_id,
                equipped=False
            )
            self.add_cosmetic(cosmetic)  # Return item to sender
            return {
                'success': False,
                'compensated': True,
                'compensation_amount': compensation,
                'item_name': item.name,
                'item_price': item.price
            }

        # Add to receiver
        from models.shop_item import PlayerCosmetic
        cosmetic = PlayerCosmetic(
            guild_id=to_guild,
            user_id=to_user,
            item_id=item_id,
            equipped=False
        )
        self.add_cosmetic(cosmetic)

        return {
            'success': True,
            'compensated': False,
            'compensation_amount': 0,
            'item_name': item.name,
            'item_price': item.price
        }

    def enable_db(self) -> None:
        """Включить режим базы данных."""
        self._use_db = True

    async def purchase_item(self, guild_id: int, user_id: int, item_id: str, guild) -> bool:
        """Купить предмет (косметика или роль).

        Args:
            guild_id: ID сервера
            user_id: ID пользователя
            item_id: ID предмета
            guild: Discord guild object для назначения ролей

        Returns:
            True если успешно, False если ошибка
        """
        item = shop_store.get_item(item_id)
        if not item or not item.is_active:
            return False

        # Услуги не являются предметами инвентаря.
        if item.item_type == "service":
            return False

        # Check required level
        if item.required_level > 0:
            from storage.player_stats_store import player_stats_store
            stats = await player_stats_store.get(guild_id, user_id)
            if not stats or stats.level < item.required_level:
                return False

        # Handle different item types
        if item.item_type == "role":
            # Assign Discord role
            if item.role_id:
                from utils.role_manager import apply_role
                success = await apply_role(guild, user_id, item.role_id)
                if success:
                    # Add to inventory as "owned" role — успех
                    # только при подтверждённой durable-записи
                    # либо уже существующей записи (повторная
                    # выдача). Неизвестный исход записи → False:
                    # роль при этом могла назначиться, решение —
                    # за reconciliation/recovery контура.
                    cosmetic = PlayerCosmetic(
                        guild_id=guild_id,
                        user_id=user_id,
                        item_id=item_id,
                        equipped=True  # Roles are always "equipped"
                    )
                    if self.add_cosmetic(cosmetic):
                        return True
                    return any(
                        c.item_id == item_id
                        for c in self.get_player_inventory(
                            guild_id, user_id
                        )
                    )
                return False
            return False
        else:
            # Handle cosmetic items
            cosmetic = PlayerCosmetic(
                guild_id=guild_id,
                user_id=user_id,
                item_id=item_id,
                equipped=False
            )
            if self.add_cosmetic(cosmetic):
                return True
            return any(
                c.item_id == item_id
                for c in self.get_player_inventory(guild_id, user_id)
            )


# Глобальные экземпляры
shop_store = ShopStore()

# inventory_store — lazy: Control Center (отдельный web-процесс)
# импортирует shop_store ради каталога, но НЕ должен становиться
# вторым писателем инвентаря. Экземпляр создаётся при первом
# обращении — в bot-процессе это происходит на импорте сервисов
# (fail-fast на старте), в web-процессе — никогда.
_inventory_store_instance: InventoryStore | None = None


def __getattr__(name: str):
    global _inventory_store_instance
    if name == "inventory_store":
        if _inventory_store_instance is None:
            _inventory_store_instance = InventoryStore()
        return _inventory_store_instance
    raise AttributeError(
        f"module {__name__!r} has no attribute {name!r}")
