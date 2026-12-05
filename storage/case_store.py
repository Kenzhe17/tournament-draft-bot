"""Storage для системы кейсов."""

import json
import logging
import random
from pathlib import Path
from typing import TYPE_CHECKING, Any

from models.case import Case
from models.shop_item import CosmeticRarity
from storage.shop_store import shop_store
from storage.user_balance_store import user_balance_store
from storage.shop_store import inventory_store

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    pass

from config import DATA_DIR  # noqa: E402 — единый путь из config
from storage.json_atomic import atomic_write_json
CASES_FILE = DATA_DIR / "cases.json"
CASE_HISTORY_FILE = DATA_DIR / "case_history.json"


class ItemGrantUncertain(Exception):
    """Исход записи предмета-награды в инвентарь НЕИЗВЕСТЕН.

    atomic write мог закоммититься, а ответ потеряться — нельзя
    ни сообщать успех, ни делать refund. Операция кейса остаётся
    charged и разрешается recover_pending по case_reward
    (идемпотентная довыдача проверит фактическое владение).
    """

    def __init__(self, item_id: str):
        super().__init__(f"item grant uncertain: {item_id}")
        self.item_id = item_id


class CaseStore:
    """Хранилище кейсов."""

    def __init__(self) -> None:
        self._cases: dict[str, Case] = {}  # case_id -> Case
        self._use_db = True  # Использовать PostgreSQL
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.load()

    def load(self) -> None:
        """Загрузить кейсы из файла."""
        if not CASES_FILE.exists():
            self._initialize_default_cases()
            return

        try:
            with open(CASES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                for case_id, case_data in data.items():
                    self._cases[case_id] = Case.from_dict(case_data)
            
            # Проверить и обновить старые drop_rates
            self._update_drop_rates_if_needed()
            
            # Обновить названия кейсов - убрать стандартные эмодзи
            self._update_case_names()
        except (json.JSONDecodeError, KeyError):
            self._initialize_default_cases()
    
    def _update_case_names(self) -> None:
        """Обновить названия кейсов - убрать стандартные эмодзи."""
        name_mapping = {
            "📦 Basic Case": "Basic",
            "🎁 Premium Case": "Premium",
            "💎 Elite Case": "Elite",
            "✨ Special Case": "Special",
        }
        updated = False
        for case_id, case in self._cases.items():
            if case.name in name_mapping:
                case.name = name_mapping[case.name]
                updated = True
        if updated:
            self.save()

    def _update_drop_rates_if_needed(self) -> None:
        """Миграция старых кейсов: только ДОБАВЛЯЕМ недостающие ключи.

        Ранее метод перезаписывал drop_rates всякий раз, когда
        `nothing` отличался от 0.50 — это молча уничтожало
        админские настройки вероятностей. Теперь кастомные
        коэффициенты сохраняются; корректируем только кейсы,
        у которых вообще нет распознаваемых ключей.
        """
        updated = False
        for case in self._cases.values():
            keys = set(case.drop_rates.keys())
            has_structure = any(
                k.startswith(("item_", "coins_", "nothing")) for k in keys
            )
            if has_structure:
                continue
            # Пустой/нераспознанный формат — применяем стандарт
            case.drop_rates = {
                "item_basic": 0.10,
                "coins_100": 0.12,
                "coins_200": 0.10,
                "coins_300": 0.08,
                "coins_400": 0.06,
                "coins_500": 0.04,
                "nothing": 0.50,
            }
            updated = True
        if updated:
            self.save()

    def save(self) -> None:
        """Сохранить кейсы в файл."""
        data = {
            case_id: case.to_dict()
            for case_id, case in self._cases.items()
        }
        atomic_write_json(CASES_FILE, data)

    def _initialize_default_cases(self) -> None:
        """Инициализировать кейсы по умолчанию."""
        self._cases = {
            "basic": Case(
                id="basic",
                name="Basic",
                description="Базовые предметы",
                price=200,
                drop_rates={
                    "item_basic": 0.10,
                    "coins_100": 0.12,
                    "coins_200": 0.10,
                    "coins_300": 0.08,
                    "coins_400": 0.06,
                    "coins_500": 0.04,
                    "nothing": 0.50,
                },
                is_active=True
            ),
            "premium": Case(
                id="premium",
                name="Premium",
                description="Редкие предметы",
                price=500,
                drop_rates={
                    "item_premium": 0.10,
                    "coins_250": 0.12,
                    "coins_500": 0.10,
                    "coins_750": 0.08,
                    "coins_1000": 0.06,
                    "coins_1250": 0.04,
                    "nothing": 0.50,
                },
                is_active=True
            ),
            "elite": Case(
                id="elite",
                name="Elite",
                description="Легендарные предметы",
                price=1000,
                drop_rates={
                    "item_elite": 0.10,
                    "coins_500": 0.12,
                    "coins_1000": 0.10,
                    "coins_1500": 0.08,
                    "coins_2000": 0.06,
                    "coins_2500": 0.04,
                    "nothing": 0.50,
                },
                is_active=True
            ),
            "special": Case(
                id="special",
                name="Special",
                description="Эксклюзивные предметы",
                price=2000,
                drop_rates={
                    "item_special": 0.10,
                    "coins_1000": 0.12,
                    "coins_2000": 0.10,
                    "coins_3000": 0.08,
                    "coins_4000": 0.06,
                    "coins_5000": 0.04,
                    "nothing": 0.50,
                },
                is_active=True
            ),
        }
        self.save()

    def get_case(self, case_id: str) -> Case | None:
        """Получить кейс по ID."""
        return self._cases.get(case_id)

    def get_all_cases(self) -> list[Case]:
        """Получить все кейсы."""
        return [case for case in self._cases.values() if case.is_active]

    def add_case(self, case: Case) -> None:
        """Добавить кейс."""
        self._cases[case.id] = case
        self.save()

    async def open_case(self, guild_id: int, user_id: int, case_id: str, guild, precharged: bool = False,
                        grant_key: str | None = None,
                        on_pending_reward=None) -> dict[str, Any]:
        """Открыть кейс.

        Args:
            guild_id: ID сервера
            user_id: ID пользователя
            case_id: ID кейса
            guild: Discord guild object
            precharged: True — списание уже выполнено durable-операцией
                shop_operations (списание и статус charged атомарны);
                проверка баланса и subtract_balance пропускаются.
            grant_key: Ключ идемпотентного гранта монет
                (add_balance_once) для durable-режима. None — обычное
                add_balance (legacy).
            on_pending_reward: async callback(desc) — вызывается
                СРАЗУ после выбора конкретной награды, ДО её выдачи.
                Durable-режим пишет desc в shop_operations.payload
                (case_reward): recovery может довести выдачу до конца
                или вернуть деньги, но не оба сразу.

        Returns:
            Словарь с результатом: {"type": "item"/"coins"/"nothing", "value": ..., "rarity": ...}
        """
        case = self.get_case(case_id)
        if not case:
            return {"type": "error", "value": "Кейс не найден"}

        if not precharged:
            # Проверить баланс
            balance = await user_balance_store.get_balance(guild_id, user_id)
            if balance < case.price:
                return {"type": "error", "value": "Недостаточно монет"}

            # Снять стоимость
            await user_balance_store.subtract_balance(guild_id, user_id, case.price)

        # Выбрать результат по drop rates
        roll = random.random()
        cumulative = 0.0

        for drop_type, rate in case.drop_rates.items():
            cumulative += rate
            if roll <= cumulative:
                break
        else:
            drop_type = "nothing"

        # Обработать результат

        async def _persist_reward(desc: dict) -> None:
            """Зафиксировать выбранную награду ДО её выдачи."""
            if on_pending_reward is not None:
                try:
                    await on_pending_reward(desc)
                except Exception as exc:
                    logger.error(f"case reward persist failed: {exc}")
                    raise

        async def _grant_coins(amount: int, key_suffix: str = "") -> None:
            if grant_key:
                await user_balance_store.add_balance_once(
                    guild_id, user_id, amount,
                    f"{grant_key}{key_suffix}",
                )
            else:
                await user_balance_store.add_balance(guild_id, user_id, amount)

        if drop_type == "nothing":
            await _persist_reward({"kind": "nothing"})
            result = {"type": "nothing", "value": "Ничего", "rarity": "common"}
        elif drop_type.startswith("coins_"):
            coins_amount = int(drop_type.split("_")[1])

            await _persist_reward({"kind": "coins", "amount": coins_amount, "gkey": grant_key or ""})
            await _grant_coins(coins_amount)
            result = {"type": "coins", "value": coins_amount, "rarity": "common"}
        elif drop_type.startswith("item_"):
            # Выбрать случайный предмет по редкости
            rarity_str = drop_type.replace("item_", "")
            rarity_map = {
                "basic": CosmeticRarity.BASIC,
                "premium": CosmeticRarity.PREMIUM,
                "elite": CosmeticRarity.ELITE,
                "special": CosmeticRarity.SPECIAL,
            }
            rarity = rarity_map.get(rarity_str)
            if rarity:
                # Ensure shop items are loaded
                if not shop_store._items:
                    from storage.shop_items import initialize_shop_items
                    initialize_shop_items()

                from services.collection_policy import filter_allowed
                items = filter_allowed(shop_store.get_items_by_rarity(rarity))
                # Fallback to coins if no items of this rarity
                if not items:
                    fallback_coins = case.price // 2
                    await _persist_reward({"kind": "coins", "amount": fallback_coins, "key_suffix": ":fb", "gkey": (grant_key or "") + ":fb"})
                    await _grant_coins(fallback_coins, ":fb")
                    result = {"type": "coins", "value": fallback_coins, "rarity": "common"}
                else:
                    item = random.choice(items)
                    # Проверить есть ли уже этот предмет в инвентаре
                    player_inventory = inventory_store.get_player_inventory(guild_id, user_id)
                    has_item = any(cosmetic.item_id == item.id for cosmetic in player_inventory)

                    if has_item:
                        # Предмет уже есть - выдать полную стоимость
                        await _persist_reward({"kind": "coins", "amount": item.price, "key_suffix": ":dup", "gkey": (grant_key or "") + ":dup"})
                        await _grant_coins(item.price, ":dup")
                        result = {"type": "coins", "value": item.price, "rarity": "common"}
                    else:
                        # Добавить в инвентарь — tri-state outcome:
                        # committed — предмет на диске; unknown —
                        # запись МОГЛА закоммититься (нельзя ни
                        # сообщать успех, ни возвращать деньги —
                        # recovery доведёт по case_reward); иное —
                        # запись доказанно не выполнена → ошибка
                        # кейса → безопасный refund.
                        # Исторические name/rarity — в дескрипторе:
                        # история показывает факт на момент выдачи,
                        # а не текущий каталог.
                        await _persist_reward({
                            "kind": "item", "item_id": item.id,
                            "name": item.name,
                            "rarity": str(
                                getattr(item.rarity, "value", "")
                                or "")})
                        from models.shop_item import PlayerCosmetic
                        from storage.shop_store import (
                            WRITE_COMMITTED, WRITE_UNKNOWN,
                        )
                        cosmetic = PlayerCosmetic(
                            guild_id=guild_id,
                            user_id=user_id,
                            item_id=item.id,
                            equipped=False
                        )
                        res = inventory_store.add_cosmetic(cosmetic)
                        if res == WRITE_UNKNOWN:
                            raise ItemGrantUncertain(item.id)
                        if res != WRITE_COMMITTED:
                            raise RuntimeError(
                                "inventory write not committed"
                            )
                        result = {"type": "item", "value": item.name, "rarity": item.rarity.value, "item_id": item.id}
            else:
                result = {"type": "nothing", "value": "Ничего", "rarity": "common"}
        else:
            await _persist_reward({"kind": "nothing"})
            result = {"type": "nothing", "value": "Ничего", "rarity": "common"}

        # Записать в историю (JSON legacy + durable PG — только
        # подтверждённые открытия: pending/error сюда не доходят)
        self._add_to_history(guild_id, user_id, case_id, result)
        await self._record_pg_history(
            guild_id, user_id, case, result, grant_key=grant_key
        )

        return result

    # ------------------------------------------------------------------
    # Cases 2.0 — durable opening history (additive PG)
    # ------------------------------------------------------------------

    _PG_DDL = """
    CREATE TABLE IF NOT EXISTS case_openings (
        id BIGSERIAL PRIMARY KEY,
        guild_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        case_id TEXT NOT NULL,
        case_name TEXT NOT NULL DEFAULT '',
        price INTEGER NOT NULL DEFAULT 0,
        result_type TEXT NOT NULL,
        result_value TEXT NOT NULL DEFAULT '',
        rarity TEXT NOT NULL DEFAULT '',
        item_id TEXT,
        op_ref TEXT NOT NULL DEFAULT '',
        opened_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """
    _PG_INDEX = """
    CREATE INDEX IF NOT EXISTS case_openings_user_idx
        ON case_openings (guild_id, user_id, opened_at DESC)
    """
    _pg_ready_url: str | None = None

    async def _record_pg_history(
        self, guild_id: int, user_id: int, case: "Case",
        result: dict, *, grant_key: str | None,
    ) -> None:
        """Дurable запись подтверждённого открытия (best-effort).

        Сбой PG НЕ отменяет выданную награду — JSON-история уже
        записана; покрытие фиксируется в отчёте SESSION 21.
        """
        try:
            from storage import db as _db
            from storage.db import get_pool

            if not _db.DATABASE_URL:
                return
            op_ref = ""
            if grant_key and grant_key.startswith("caseop:"):
                op_ref = grant_key.split(":", 1)[1]
            pool = await get_pool()
            async with pool.acquire() as conn:
                # Authoritative per-connection check — кэш по
                # DATABASE_URL ненадёжен при смене физической БД.
                exists = await conn.fetchval(
                    "SELECT to_regclass('case_openings') IS NOT NULL"
                )
                if not exists:
                    await conn.execute(self._PG_DDL)
                    await conn.execute(self._PG_INDEX)
                await conn.execute(
                    """
                    INSERT INTO case_openings
                        (guild_id, user_id, case_id, case_name, price,
                         result_type, result_value, rarity, item_id,
                         op_ref)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                    """,
                    int(guild_id), int(user_id), str(case.id),
                    str(case.name or ""), int(case.price or 0),
                    str(result.get("type") or ""),
                    str(result.get("value") or ""),
                    str(result.get("rarity") or ""),
                    result.get("item_id"),
                    op_ref,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("case_openings history write failed: %s", exc)

    # ------------------------------------------------------------------
    # Cases 2.0 — authoritative durable history (SESSION 21 P0.6)
    # ------------------------------------------------------------------
    #
    # Confirmed opening = ТОЛЬКО при одновременном выполнении:
    #   guild_id/user_id совпадают (SQL),
    #   kind='case', status='done' (авторитетный shop_operations),
    #   payload.case_id отсутствует ИЛИ совпадает с item_id
    #     (противоречивая identity → reject),
    #   payload.case_reward — валидный дескриптор:
    #     kind='coins'   → amount — положительное целое;
    #     kind='item'    → item_id — непустая строка;
    #     kind='nothing' → подтверждённый zero-reward исход.
    #   kind вне списка / битые поля → reject (НЕ «nothing»).
    #
    # Доказательство награды — закоммиченный case_reward в payload
    # (пишется ДО выдачи). status='done' без валидного case_reward
    # не считается открытием: set_status_verified подтверждает
    # статус, а не каждый payload-филд.
    #
    # Journal (case_openings) — presentation-слой: строка с op_ref
    # подтверждается ТОЛЬКО если op проходит все проверки выше, и
    # отображаемые поля берутся из OP evidence, а не из журнала
    # (журнал не может противоречить авторитетной операции).
    # Строки без op_ref и неверифицированные — unverified bucket:
    # не показываются и не считаются confirmed openings.
    #
    # Историческая цена — op.price (фактически списанная), НЕ
    # текущая цена каталога. Rarity/item identity — из
    # case_reward дескриптора (name/rarity сохраняются при записи
    # для item-наград); отсутствующие исторические данные не
    # выдумываются — показывается item_id и rarity ''.

    _REWARD_VALID_SQL = """
        AND (
            (o.payload->'case_reward'->>'kind' = 'coins'
             AND CASE
                 WHEN (o.payload->'case_reward'->>'amount')
                      ~ '^[0-9]+$'
                 THEN (o.payload->'case_reward'->>'amount')::bigint
                 ELSE 0 END > 0)
            OR (o.payload->'case_reward'->>'kind' = 'item'
                AND COALESCE(
                    o.payload->'case_reward'->>'item_id', '') <> '')
            OR (o.payload->'case_reward'->>'kind' = 'nothing')
        )
        AND (o.payload->>'case_id' IS NULL
             OR o.payload->>'case_id' = o.item_id)
    """

    _HISTORY_SQL = """
        WITH ops AS (
            SELECT o.op_id, o.item_id, o.price, o.payload,
                   o.updated_at,
                   o.payload->'case_reward' AS reward
            FROM shop_operations o
            WHERE o.guild_id=$1 AND o.user_id=$2
              AND o.kind='case' AND o.status='done'
              AND o.payload ? 'case_reward'
        """ + _REWARD_VALID_SQL + """
            ORDER BY o.updated_at DESC
            LIMIT 500
        ),
        jrnl AS (
            SELECT j.id, j.op_ref, j.case_id AS j_case_id,
                   j.case_name AS j_case_name, j.price AS j_price,
                   j.rarity AS j_rarity, j.item_id AS j_item_id,
                   j.opened_at AS j_opened_at,
                   o.op_id AS v_op_id, o.item_id AS v_case_id,
                   o.price AS v_price, o.reward AS v_reward,
                   o.updated_at AS v_done_at
            FROM case_openings j
            JOIN ops o ON o.op_id = j.op_ref
            WHERE j.guild_id=$1 AND j.user_id=$2 AND j.op_ref <> ''
            ORDER BY j.opened_at DESC, j.id DESC
            LIMIT 500
        ),
        dedup_jrnl AS (
            SELECT DISTINCT ON (op_ref) *
            FROM jrnl
            ORDER BY op_ref, j_opened_at ASC, id ASC
        ),
        rows AS (
            SELECT 'op' AS src, o.op_id AS ref,
                   o.item_id AS case_id, o.price,
                   o.reward, o.updated_at AS opened_at,
                   NULL::text AS j_case_name, NULL::int AS j_price,
                   NULL::text AS j_rarity, NULL::text AS j_item_id
            FROM ops o
            WHERE NOT EXISTS (
                SELECT 1 FROM dedup_jrnl d WHERE d.op_ref = o.op_id)
            UNION ALL
            SELECT 'jrnl', d.op_ref,
                   COALESCE(NULLIF(d.j_case_id, ''), d.v_case_id),
                   COALESCE(d.v_price, d.j_price),
                   d.v_reward, d.j_opened_at,
                   d.j_case_name, d.j_price, d.j_rarity, d.j_item_id
            FROM dedup_jrnl d
        )
        SELECT * FROM rows ORDER BY opened_at DESC
        LIMIT $3 OFFSET $4
    """

    _HISTORY_COUNT_SQL = """
        WITH ops AS (
            SELECT o.op_id, o.item_id, o.price, o.payload,
                   o.updated_at
            FROM shop_operations o
            WHERE o.guild_id=$1 AND o.user_id=$2
              AND o.kind='case' AND o.status='done'
              AND o.payload ? 'case_reward'
        """ + _REWARD_VALID_SQL + """
        ),
        jrnl AS (
            SELECT j.op_ref, j.opened_at, j.id,
                   o.op_id AS v_op_id
            FROM case_openings j
            JOIN ops o ON o.op_id = j.op_ref
            WHERE j.guild_id=$1 AND j.user_id=$2 AND j.op_ref <> ''
        ),
        dedup_jrnl AS (
            SELECT DISTINCT ON (op_ref) op_ref
            FROM jrnl
            ORDER BY op_ref, opened_at ASC, id ASC
        ),
        rows AS (
            SELECT o.op_id AS ref FROM ops o
            WHERE NOT EXISTS (
                SELECT 1 FROM dedup_jrnl d WHERE d.op_ref = o.op_id)
            UNION ALL
            SELECT d.op_ref FROM dedup_jrnl d
        )
        SELECT COUNT(*) FROM rows
    """

    _UNVERIFIED_COUNT_SQL = """
        SELECT COUNT(*) FROM case_openings j
        WHERE j.guild_id=$1 AND j.user_id=$2
          AND (j.op_ref = '' OR NOT EXISTS (
              SELECT 1 FROM shop_operations o
              WHERE o.op_id = j.op_ref
                AND o.guild_id = j.guild_id
                AND o.user_id = j.user_id
                AND o.kind = 'case' AND o.status = 'done'
                AND o.payload ? 'case_reward'
        """ + _REWARD_VALID_SQL.replace("o.payload", "o.payload") + """))
    """

    async def _history_page_pg(
        self, guild_id: int, user_id: int, *,
        limit: int, offset: int,
    ) -> tuple[list[dict[str, Any]], int, int]:
        """(confirmed rows page, total confirmed, unverified count).

        Ошибки БД пробрасываются — «история недоступна» ≠
        «история пуста» (вызывающий показывает unavailable)."""
        from storage import db as _db
        from storage.db import get_pool

        if not _db.DATABASE_URL:
            return [], 0, 0
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.execute(self._PG_DDL)
            has_ops = await conn.fetchval(
                "SELECT to_regclass('shop_operations') IS NOT NULL"
            )
            if not has_ops:
                # Нет authoritative op-store — confirmed истории
                # не существует; journal-строки все unverified.
                unverified = int(await conn.fetchval(
                    "SELECT COUNT(*) FROM case_openings "
                    "WHERE guild_id=$1 AND user_id=$2",
                    int(guild_id), int(user_id)) or 0)
                return [], 0, unverified
            rows = await conn.fetch(
                self._HISTORY_SQL,
                int(guild_id), int(user_id),
                int(limit), int(offset),
            )
            total = int(await conn.fetchval(
                self._HISTORY_COUNT_SQL,
                int(guild_id), int(user_id)) or 0)
            unverified = int(await conn.fetchval(
                self._UNVERIFIED_COUNT_SQL,
                int(guild_id), int(user_id)) or 0)
        out = [self._history_row(dict(r)) for r in rows]
        return out, total, unverified

    def _history_row(self, r: dict[str, Any]) -> dict[str, Any]:
        """Нормализовать SQL-строку → view-словарь.

        Отображаемые поля — ТОЛЬКО из authoritative op evidence
        (reward/price/case_id); journal-поля используются лишь
        как historical name fallback и opened_at."""
        reward = r.get("reward")
        if isinstance(reward, str):
            try:
                reward = json.loads(reward)
            except json.JSONDecodeError:
                reward = {}
        reward = reward if isinstance(reward, dict) else {}
        kind = str(reward.get("kind") or "")

        case_id = str(r.get("case_id") or "")
        case = self.get_case(case_id) if case_id else None
        # Историческое имя: journal case_name (записано при
        # открытии) → текущий каталог → case_id. Не выдумываем.
        case_name = str(
            r.get("j_case_name") or "") or str(
            getattr(case, "name", "") or "") or case_id
        # Историческая цена — из операции (v_price уже в price
        # для op-src; для jrnl — COALESCE(v_price, j_price)).
        price = int(r.get("price") or 0)

        result_type = ""
        result_value = ""
        rarity = ""
        item_id = None
        if kind == "coins":
            result_type = "coins"
            result_value = str(reward.get("amount") or "")
        elif kind == "item":
            result_type = "item"
            item_id = str(reward.get("item_id") or "") or None
            # Имя: историческое из дескриптора → текущий каталог
            # → item_id (identity, не выдуманное имя).
            result_value = str(
                reward.get("name") or "")
            if not result_value and item_id:
                item = shop_store.get_item(item_id)
                result_value = str(
                    getattr(item, "name", "") or "") or item_id
            # Rarity: историческая из дескриптора → journal
            # (jrnl-src) → '' (не выдумываем из текущего каталога).
            rarity = str(reward.get("rarity") or "")
            if not rarity:
                rarity = str(r.get("j_rarity") or "")
        elif kind == "nothing":
            result_type = "nothing"
            result_value = "Ничего"
        else:
            # Не должно произойти (SQL-фильтр), но fail closed:
            # не показываем malformed как успешное открытие.
            result_type = ""
            result_value = ""

        return {
            "case_id": case_id,
            "case_name": case_name,
            "price": price,
            "result_type": result_type,
            "result_value": result_value,
            "rarity": rarity,
            "item_id": item_id,
            "op_ref": str(r.get("ref") or ""),
            "opened_at": r.get("opened_at"),
            "src": str(r.get("src") or ""),
        }

    async def get_case_history_pg(
        self, guild_id: int, user_id: int, *,
        limit: int = 10, offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Страница подтверждённых открытий (bounded SQL)."""
        rows, _total, _unv = await self._history_page_pg(
            guild_id, user_id, limit=limit, offset=offset)
        return rows

    async def count_case_history_pg(
        self, guild_id: int, user_id: int,
    ) -> int:
        _rows, total, _unv = await self._history_page_pg(
            guild_id, user_id, limit=1, offset=0)
        return total

    async def case_history_status_pg(
        self, guild_id: int, user_id: int,
    ) -> tuple[int, int]:
        """(confirmed_total, unverified_count) для футера истории."""
        _rows, total, unv = await self._history_page_pg(
            guild_id, user_id, limit=1, offset=0)
        return total, unv

    def _add_to_history(self, guild_id: int, user_id: int, case_id: str, result: dict[str, Any]) -> None:
        """Добавить запись в историю открытий."""
        history = self._load_history()
        key = f"{guild_id}:{user_id}"

        if key not in history:
            history[key] = []

        history[key].append({
            "case_id": case_id,
            "result": result,
            "opened_at": str(__import__("datetime").datetime.now())
        })

        # Хранить только последние 50 открытий
        if len(history[key]) > 50:
            history[key] = history[key][-50:]

        self._save_history(history)

    def _load_history(self) -> dict:
        """Загрузить историю из файла."""
        if not CASE_HISTORY_FILE.exists():
            return {}

        try:
            with open(CASE_HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, KeyError):
            return {}

    def _save_history(self, history: dict) -> None:
        """Сохранить историю в файл."""
        atomic_write_json(CASE_HISTORY_FILE, history)

    def get_case_history(self, guild_id: int, user_id: int) -> list[dict]:
        """Получить историю открытий пользователя."""
        history = self._load_history()
        key = f"{guild_id}:{user_id}"
        return history.get(key, [])

    def enable_db(self) -> None:
        """Включить режим базы данных."""
        self._use_db = True


# Глобальный экземпляр
case_store = CaseStore()
