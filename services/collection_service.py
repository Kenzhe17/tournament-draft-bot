"""Collection 4.0 — единый authoritative service операций с предметами.

Объединяет продажу и передачу (gift) предметов каталога. Покупки и
кейсы остаются в ``services/shop_purchase_service`` (durable ops);
здесь — kind="sell" и kind="gift" поверх того же
``shop_purchase_ops_store``: тот же op_id → charge → мутация → done
жизненный цикл и тот же ``recover_pending`` dispatch.

Инварианты:
- Все проверки (catalog existence, collection_policy, is_sellable,
  владение, дубликат у получателя, баланс/комиссия, актуальная цена)
  повторяются внутри per-user lock(ов) НЕПОСРЕДСТВЕННО перед мутацией.
- Live- и recovery-пути используют ОДИН locking contract: sell —
  ``_user_lock(gid, uid)``, gift — обе стороны в стабильном порядке;
  после блокировки операция перечитывается из authoritative store,
  терминальные статусы не обрабатываются повторно.
- Продажа: коэффициент выкупа не меняется (50% от цены, floor).
  Начисление — идемпотентный грант ``sellop:{op_id}``; недоплата
  из-за MAX_BALANCE сохраняется как ``refund_pending``-долг и
  досчитывается ``sellopp:{op_id}:{n}`` топ-апами. Предмет
  удаляется только после ПОЛНОГО подтверждённого кредита.
- Подарок: комиссия 10% от цены, сгорает. Возврат — только
  ``giftref:{op_id}`` / ``giftrefp:{op_id}:{n}`` ключи; shopref
  грант к gift-операциям не применяется никогда.
- Provenance: запись предмета у получателя несёт ``origin_op``
  ("gift:{op_id}"). Факт передачи доказывается ТОЛЬКО этой
  меткой + отсутствием у отправителя; неоднозначное состояние —
  manual review без автоматического refund/grant.
- Success (ok=True) возвращается только после подтверждённой
  durable-мутации И подтверждённого терминального статуса операции.
"""

from __future__ import annotations

import logging
import math
from contextlib import AsyncExitStack
from dataclasses import dataclass

import discord

from models.shop_item import ShopItem
from storage.shop_ops_store import shop_ops_store
from storage.shop_purchase_ops_store import purchase_ops_store
from storage.shop_store import inventory_store, shop_store
from storage.user_balance_store import user_balance_store, _max_balance

logger = logging.getLogger(__name__)

SELL_RATE = 0.5          # выкуп 50% — существующий коэффициент, не менять
GIFT_FEE_RATE = 0.10     # комиссия за передачу — существующая механика

PENDING_STATUSES = ("reserved", "charged", "unknown")
TERMINAL_STATUSES = ("done", "refunded", "failed", "review")

# Лимит топ-апов за ОДИН проход settle — НЕ лимит жизни
# обязательства: долг живёт в refund_pending и досчитывается
# следующими sweep'ами, пока не погашен (write-off запрещён).
SETTLE_ATTEMPTS_PER_CALL = 5


@dataclass
class SellResult:
    ok: bool
    message: str
    item: ShopItem | None = None
    sell_price: int = 0
    op_id: str | None = None
    pending: bool = False   # операция завершится автоматически
    unknown: bool = False   # исход не подтверждён — manual review
    state: str = ""         # done | pending | unknown | failed


@dataclass
class GiftResult:
    ok: bool
    message: str
    item: ShopItem | None = None
    fee: int = 0
    op_id: str | None = None
    pending: bool = False
    unknown: bool = False
    state: str = ""


def sell_price_for(item: ShopItem) -> int:
    """Фактическая цена продажи: 50% от цены каталога (floor)."""
    return math.floor(int(item.price or 0) * SELL_RATE)


def gift_fee_for(item: ShopItem) -> int:
    """Комиссия за передачу предмета: 10% от цены каталога."""
    return int(int(item.price or 0) * GIFT_FEE_RATE)


def _owns(guild_id: int, user_id: int, item_id: str) -> bool:
    return any(
        c.item_id == item_id
        for c in inventory_store.get_player_inventory(guild_id, user_id)
    )


def _owns_iid(
    guild_id: int, user_id: int, item_id: str, iid: str
) -> bool:
    """True — у пользователя запись КОНКРЕТНОГО экземпляра (iid).

    Отличает перенесённый/проданный экземпляр от повторно
    приобретённого предмета с тем же item_id (другая ownership
    generation). Пустой iid не матчится — identity должна быть
    доказана, «примерно тот же предмет» не считается.
    """
    if not iid:
        return False
    return any(
        c.item_id == item_id and c.iid == iid
        for c in inventory_store.get_player_inventory(guild_id, user_id)
    )


def _owns_origin(
    guild_id: int, user_id: int, item_id: str, origin_op: str
) -> bool:
    """True — у пользователя запись предмета с ТОЧНОЙ provenance-меткой."""
    return any(
        c.item_id == item_id and c.origin_op == origin_op
        for c in inventory_store.get_player_inventory(guild_id, user_id)
    )


async def _has_played(guild_id: int, user_id: int) -> bool:
    """Требование «хотя бы 1 игра» — как в legacy /economy gift."""
    from storage.player_stats_store import player_stats_store
    try:
        stats = await player_stats_store.get(guild_id, user_id)
    except Exception:
        return False
    return bool(stats and getattr(stats, "games", 0) >= 1)


# ------------------------------------------------- pending-op reservation


async def pending_item_ops(
    guild_id: int,
    user_ids: set[int] | list[int],
    item_ids: set[str] | list[str],
    ops_store=None,
    include_review: bool = True,
) -> list[dict]:
    """Незавершённые операции, затрагивающие указанные предметы.

    Конфликт = любая операция над предметом/пользователем в
    статусе pending ИЛИ review (review — владение не доказано,
    новые мутации блокируются до разрешения), где item_id
    (или компонент бандла в payload, или item_id зафиксированной
    case-награды) совпадает и затронутый пользователь — sender
    (user_id/from_user) либо получатель подарка (to_user).

    Фильтрация по guild_id: операции другого сервера никогда не
    блокируют действия здесь, даже при совпадении user_id/item_id.

    ``ops_store`` — store durable-операций ВЫЗЫВАЮЩЕГО контура:
    проверка обязана видеть тот же authoritative store, в который
    будет писаться операция (в тестах биндинги могут различаться).
    """
    users = {int(u) for u in user_ids if u}
    items = {str(i) for i in item_ids if i}
    store = ops_store or purchase_ops_store
    try:
        ops = await store.pending(include_review=include_review)
    except Exception:  # noqa: BLE001
        logger.exception("pending_item_ops: pending() failed")
        raise
    out = []
    for op in ops:
        op_guild = op.get("guild_id")
        if op_guild is not None and int(op_guild) != int(guild_id):
            continue  # cross-guild изоляция
        if op.get("kind") not in ("sell", "gift", "purchase", "case"):
            continue
        payload = op.get("payload") or {}
        touched_items = {
            op.get("item_id"),
            payload.get("item_id"),
        } | set(payload.get("components") or [])
        reward = payload.get("case_reward")
        if isinstance(reward, dict):
            touched_items.add(reward.get("item_id"))
        touched_items.discard(None)
        if not (touched_items & items):
            continue
        touched_users = {
            op.get("user_id"),
            payload.get("from_user"),
            payload.get("to_user"),
        }
        touched_users.discard(None)
        touched_users = {int(u) for u in touched_users}
        if touched_users & users:
            out.append(op)

    # Authoritative item_reservations (Wave II): durable резервы
    # robbery/sell/gift — DB-level exclusion, не только SELECT
    # по shop_operations. Только в DB-режиме: JSON-fallback
    # (store._use_db=False, dev/тесты без PG) не имеет
    # authoritative reservation-хранилища. Ошибка чтения в
    # DB-режиме → raise (fail-closed).
    if not getattr(store, "_use_db", True):
        return out
    try:
        from storage.db import get_pool
        from storage.economy_ledger import ensure_schema
        from storage import item_reservations as itemres

        pool = await get_pool()
        async with pool.acquire() as conn:
            await ensure_schema(conn)
            for uid in sorted(users):
                rows = await itemres.active_for(
                    conn, guild_id=guild_id, user_id=uid,
                    item_ids=items,
                )
                out.extend(rows)
    except Exception:  # noqa: BLE001
        logger.exception("pending_item_ops: item_reservations failed")
        raise
    return out


class _ReservationConflict(Exception):
    """Активный резерв/конфликт item_reservations."""


async def _acquire_item_reservation(
    op_id: str,
    guild_id: int,
    owner_id: int,
    item_id: str,
    kind: str,
    payload: dict | None = None,
    iid: str | None = None,
    ops_store=None,
) -> str:
    """Захватить durable-резерв предмета для shop-операции.

    Атомарно с проверкой авторизации операции: строка
    ``shop_operations`` блокируется FOR UPDATE и обязана быть
    ``reserved`` — резерв создаётся только для живого durable
    intent, не для уже исполненной/чужой операции. PG недоступен
    → исключение → вызывающий fail-closed.
    JSON-fallback режим (``_use_db=False``) не имеет PG-резервов —
    возвращает синтетический rid, реальной durable-блокировки нет
    (как и у самого ops store в этом режиме).
    ``ops_store`` — store, в котором создан op (purchase ops
    могут жить в shop_purchase_service.purchase_ops_store,
    отключённом от PG независимо от этого модуля).
    Возвращает rid резерва.
    """
    store = ops_store or purchase_ops_store
    if not getattr(store, "_use_db", True):
        return f"json:{op_id}:{item_id}"
    from storage import item_reservations as itemres
    from storage.db import get_pool
    from storage.economy_ledger import ensure_schema

    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await ensure_schema(conn)
            row = await conn.fetchrow(
                "SELECT status FROM shop_operations "
                "WHERE op_id = $1 FOR UPDATE",
                op_id,
            )
            if row is None or row["status"] != "reserved":
                raise _ReservationConflict("op_not_reserved")
            return await itemres.reserve(
                conn, op_id=op_id, guild_id=guild_id,
                user_id=owner_id, item_id=item_id, kind=kind,
                payload=payload, iid=iid,
            )


async def sync_item_reservation_for_op(op_id: str) -> None:
    """Согласовать item_reservations с авторитетным статусом op.

    Идемпотентно и безопасно вызывать из любого места: читает
    актуальный статус shop_operations и переводит резервы
    терминальных операций (done→committed, failed/refunded→
    released, review→review). Pending-статусы резерв не трогают —
    предмет остаётся заблокированным до разрешения операции.
    """
    try:
        op = await purchase_ops_store.get(op_id)
    except Exception:  # noqa: BLE001
        logger.debug("reservation sync: op read failed %s", op_id)
        return
    if op is None:
        return
    target = {
        "done": "committed",
        "failed": "released",
        "refunded": "released",
        "review": "review",
    }.get(op.get("status"))
    if target is None:
        return
    try:
        from storage import item_reservations as itemres
        from storage.db import get_pool

        pool = await get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await itemres.set_status(
                    conn, op_id, target,
                    payload={"synced_from": op.get("status")},
                )
    except Exception:  # noqa: BLE001
        logger.debug("reservation sync failed op=%s", op_id,
                     exc_info=True)


async def item_op_pending(
    guild_id: int, user_id: int, item_id: str
) -> bool:
    """True — над предметом пользователя есть незавершённая операция."""
    try:
        ops = await pending_item_ops(guild_id, {user_id}, {item_id})
    except Exception:  # noqa: BLE001
        # Не можем доказать отсутствие конфликта — fail-closed.
        return True
    return bool(ops)


# ----------------------------------------------------------------- sell


async def _role_absent_state(
    guild: discord.Guild, user_id: int, role_id: int,
    *, attempt_remove: bool = True,
) -> str:
    """Фактическое состояние Discord-роли: 'absent'|'present'|'unknown'."""
    try:
        member = await guild.fetch_member(user_id)
    except discord.NotFound:
        return "absent"
    except Exception:  # noqa: BLE001
        return "unknown"
    role = guild.get_role(role_id)
    if role is None:
        return "absent"
    if not any(r.id == role_id for r in member.roles):
        return "absent"
    if not attempt_remove:
        return "present"
    try:
        from utils.role_manager import remove_role
        removed = await remove_role(guild, user_id, role_id)
    except Exception:  # noqa: BLE001
        removed = False
    try:
        member = await guild.fetch_member(user_id)
    except discord.NotFound:
        return "absent"
    except Exception:  # noqa: BLE001
        return "unknown"
    if not any(r.id == role_id for r in member.roles):
        return "absent"
    return "unknown" if removed else "present"


async def _ensure_role_removed(
    guild: discord.Guild, user_id: int, role_id: int
) -> bool:
    """True — роли точно нет; False — есть либо состояние неизвестно."""
    return (await _role_absent_state(guild, user_id, role_id)) == "absent"


async def _credit_sale_once(
    guild_id: int, user_id: int, amount: int, op_id: str
) -> int:
    """Идемпотентное начисление выручки (ключ sellop:{op_id}).

    PG-only: pre-probe ``grant_stats`` ДО любого начисления —
    JSON-fallback ``add_balance_once`` не является durable
    idempotency и не может авторизовать денежную операцию.
    При недоступности PG бросает исключение → op остаётся
    charged/reserved, долг сохраняется (fail-closed).
    """
    if amount <= 0:
        return 0
    key = f"sellop:{op_id}"
    prefix = f"sellopp:{op_id}"
    # Durable-ledger probe: бросает при JSON-режиме/сбое PG.
    await user_balance_store.grant_stats(guild_id, user_id, key, prefix)
    try:
        return await user_balance_store.add_balance_once(
            guild_id, user_id, amount, key
        )
    except Exception:
        # Ответ мог потеряться ПОСЛЕ commit гранта — probe тем
        # же ключом: грант зафиксирован → возвращаем факт,
        # иначе пробрасываем (fail-closed, долг остаётся).
        stats = await user_balance_store.grant_stats(
            guild_id, user_id, key, prefix
        )
        if int(stats.get("total") or 0) >= amount:
            logger.info(
                "sell credit committed despite lost response "
                "op=%s", op_id)
            return amount
        raise


async def _settle_sell_credit_locked(op: dict) -> int:
    """Досчитать долг начисления выручки sell-операции.

    ТРЕБУЕТ уже захваченный ``_user_lock(gid, uid)`` и свежее
    состояние op из authoritative store — все публичные входы
    (live, startup recovery, sweeper, debt sweep) обязаны
    получить lock и перечитать op перед вызовом.

    Authoritative outstanding = price − Σ ФАКТИЧЕСКИ committed
    грантов (``sellop:{op_id}`` база + ``sellopp:{op_id}:{n}``
    топ-апы) из match_coin_grants. Payload-счётчики
    (sell_credit_settled/attempts, credited) — только
    наблюдаемость, НЕ доказательство выплаты: именно их
    рассинхрон когда-то занижал долг.

    Топ-ап ключи выбираются по ФАКТИЧЕСКИ занятым суффиксам из
    grant-ledger — краш «между grant и debt marker» не приводит
    к повторному использованию ключа и двойной выплате.
    Лимит — за один проход; обязательство (refund_pending)
    живёт до полного погашения, write-off отсутствует.

    Возвращает оставшийся долг (>0 — начисление неполное).
    """
    gid, uid = int(op["guild_id"]), int(op["user_id"])
    op_id = op["op_id"]
    price = int(op.get("price") or 0)
    status = op.get("status")
    payload = op.get("payload") or {}
    if status in TERMINAL_STATUSES:
        return 0
    if status not in PENDING_STATUSES:
        return price
    if price <= 0:
        return 0
    # reserved без маркера ready — продажа не подтверждалась,
    # платить нельзя (и запись долга не нужна: recover_precheck
    # закроет операцию).
    if status == "reserved" and not payload.get("ready"):
        return price
    base_key = f"sellop:{op_id}"
    prefix = f"sellopp:{op_id}"
    try:
        # Pre-probe ledger ДО любого начисления: JSON-режим
        # add_balance_once не durable — без рабочего PG-ledger
        # финансовый settle обязан fail-closed (ноль грантов).
        stats0 = await user_balance_store.grant_stats(
            gid, uid, base_key, prefix
        )
    except Exception:  # noqa: BLE001
        logger.exception("settle_sell_credit: grant ledger failed")
        return price
    try:
        # Базовый грант: создаётся при отсутствии, возвращает
        # recorded amount при наличии — идемпотентно. Сумма —
        # НЕПОКРЫТЫЙ остаток от уже committed топ-апов: иначе
        # гипотетический sellopp без sellop переплатил бы цену.
        await user_balance_store.add_balance_once(
            gid, uid,
            max(0, price - int(stats0.get("total") or 0)),
            base_key,
        )
        stats = await user_balance_store.grant_stats(
            gid, uid, base_key, prefix
        )
    except Exception:  # noqa: BLE001
        # PG/ledger недоступен — fail-closed: уже выданные
        # идемпотентные гранты безопасны, обязательство живёт.
        logger.exception("settle_sell_credit: grant ledger failed")
        return price
    committed = int(stats.get("total") or 0)
    outstanding = max(0, price - committed)
    used = set(stats.get("suffixes") or set())
    attempts = int(payload.get("sell_credit_attempts") or 0)
    tries = 0
    while outstanding > 0 and tries < SETTLE_ATTEMPTS_PER_CALL:
        # Следующий свободный суффикс по ФАКТИЧЕСКОМУ ledger —
        # не по payload-счётчику (он мог потеряться при краше).
        n = 1
        while n in used:
            n += 1
        used.add(n)
        tries += 1
        attempts = max(attempts, n)
        prev_committed = committed
        try:
            await user_balance_store.add_balance_once(
                gid, uid, outstanding, f"{prefix}:{n}"
            )
            stats = await user_balance_store.grant_stats(
                gid, uid, base_key, prefix
            )
        except Exception:  # noqa: BLE001
            logger.exception("settle_sell_credit: top-up failed")
            break
        committed = int(stats.get("total") or 0)
        outstanding = max(0, price - committed)
        if committed == prev_committed:
            break  # баланс на cap — прогресса нет, пробуем позже
    # CAS: не перезаписываем терминальный/ушедший вперёд статус.
    # reserved → charged: settle вызывается только после маркера
    # ready, значит операция уже в фазе кредитования.
    new_status = status if status != "reserved" else "charged"
    ok = await purchase_ops_store.transition(
        op_id, PENDING_STATUSES, new_status,
        payload={
            "refund_pending": outstanding,
            "sell_credit_settled": committed,
            "sell_credit_attempts": attempts,
        },
    )
    if not ok:
        logger.warning(
            "settle_sell_credit: status write unconfirmed op=%s",
            op_id,
        )
    return outstanding


async def settle_sell_credit(op: dict) -> int:
    """Публичный вход settle: user lock + authoritative re-read.

    Вызывается из контекстов БЕЗ уже захваченного lock
    (внешние вызовы, тесты). Все внутренние recovery-пути
    используют ``_settle_sell_credit_locked`` под своим lock.
    """
    gid, uid = int(op["guild_id"]), int(op["user_id"])
    from services.shop_purchase_service import _user_lock
    async with await _user_lock(gid, uid):
        try:
            fresh = await purchase_ops_store.get(op["op_id"])
        except Exception:  # noqa: BLE001
            fresh = None
        if fresh is None:
            # Операция не читается — долг нельзя ни подтвердить,
            # ни списать: консервативно возвращаем полный price.
            return int(op.get("price") or 0)
        if fresh.get("kind") != "sell":
            return int(fresh.get("price") or 0)
        return await _settle_sell_credit_locked(fresh)


def _sell_result_pending(
    item: ShopItem, op_id: str, msg: str, *, unknown: bool = False
) -> SellResult:
    return SellResult(
        False, msg, item=item, sell_price=sell_price_for(item),
        op_id=op_id, pending=True, unknown=unknown,
        state="unknown" if unknown else "pending",
    )


async def sell_item(
    guild_id: int,
    user_id: int,
    item_id: str,
    guild: discord.Guild | None = None,
    expected_price: int | None = None,
) -> SellResult:
    """Продать предмет по единому durable-контуру (kind="sell").

    Вызывается и из legacy ``/economy sell``, и из инвентаря —
    результат и состояние идентичны. ``expected_price`` — цена,
    показанная пользователю при подтверждении: при расхождении с
    актуальной каталог требует нового подтверждения.

    ok=True — только после подтверждённой durable-мутации
    (предмет отсутствует) И подтверждённого статуса done.
    """
    from services.collection_policy import DENIED_MESSAGE, item_allowed
    from services.shop_purchase_service import _user_lock

    async with await _user_lock(guild_id, user_id):
        # Catalog freshness: предмет и все его параметры читаются
        # заново ВНУТРИ lock — состояние на момент клика, а не
        # на момент отрисовки карточки.
        item = shop_store.get_item(item_id)
        if item is None:
            return SellResult(False, "Предмет не найден в каталоге.")
        if not item_allowed(item):
            return SellResult(False, DENIED_MESSAGE, item=item)
        if not getattr(item, "is_sellable", True):
            return SellResult(
                False, "Этот предмет нельзя продать.", item=item
            )
        if item.item_type == "service":
            return SellResult(False, "Услуги не продаются.", item=item)

        sell_price = sell_price_for(item)
        if sell_price <= 0:
            return SellResult(False, "Цена продажи нулевая.", item=item)
        if (
            expected_price is not None
            and int(expected_price) != int(item.price)
        ):
            return SellResult(
                False,
                "Цена предмета изменилась — откройте карточку "
                "и подтвердите продажу заново.",
                item=item,
            )

        # Повторная проверка владения внутри блокировки.
        if not _owns(guild_id, user_id, item.id):
            return SellResult(
                False, "У вас нет этого предмета в инвентаре.",
                item=item,
            )

        # Резервация предмета: любая pending-операция над ним
        # (sell/gift/purchase, в т.ч. как компонент бандла)
        # блокирует конфликтующее действие.
        try:
            conflicts = await pending_item_ops(
                guild_id, {user_id}, {item.id},
                ops_store=purchase_ops_store,
            )
        except Exception:  # noqa: BLE001
            logger.exception("sell: pending ops check failed")
            return SellResult(
                False,
                "Не удалось проверить статус операций — "
                "попробуйте позже.",
                item=item,
            )
        if conflicts:
            return _sell_result_pending(
                item, None,
                "По этому предмету уже выполняется операция — "
                "дождитесь её завершения.",
            )

        cosmetic = next(
            c for c in inventory_store.get_player_inventory(
                guild_id, user_id
            ) if c.item_id == item.id
        )
        # Ownership generation: durable iid экземпляра — recovery
        # не сможет удалить повторно приобретённый предмет с тем
        # же item_id. Legacy-запись без iid размечается ДО
        # создания операции (иначе продажа ушла бы в review).
        item_iid = cosmetic.iid
        if not item_iid:
            item_iid = inventory_store.assign_iid(
                guild_id, user_id, item.id
            )
            if not item_iid:
                return SellResult(
                    False,
                    "Не удалось зафиксировать предмет — "
                    "повторите позже.",
                    item=item,
                )
        op_id = purchase_ops_store.new_op_id()
        await purchase_ops_store.create(
            op_id, guild_id, user_id, "sell", item.id, sell_price,
            payload={
                "item_name": item.name,
                "item_type": item.item_type,
                "role_id": item.role_id,
                "item_iid": item_iid,
                "cosmetic": cosmetic.to_dict(),
            },
        )

        # Durable item reservation (item_reservations —
        # authoritative exclusion с robbery/economy_ops): резерв
        # атомарен с проверкой op status='reserved'. Конфликт →
        # op failed, предмет не тронут, денег не двигалось.
        try:
            await _acquire_item_reservation(
                op_id, guild_id, user_id, item.id, "sell",
                payload={"item_iid": item_iid,
                         "cosmetic": cosmetic.to_dict()},
                iid=item_iid,
            )
        except _ReservationConflict:
            await purchase_ops_store.transition(
                op_id, ("reserved",), "failed",
                payload={"reason": "item_reserved"},
            )
            await sync_item_reservation_for_op(op_id)
            return _sell_result_pending(
                item, op_id,
                "По этому предмету уже выполняется операция — "
                "дождитесь её завершения.",
            )
        except Exception:  # noqa: BLE001
            logger.exception("sell: item reservation failed")
            await purchase_ops_store.transition(
                op_id, ("reserved",), "failed",
                payload={"reason": "reservation_unavailable"},
            )
            return _sell_result_pending(
                item, op_id,
                "Не удалось заблокировать предмет — попробуйте позже.",
            )

        # Headroom до MAX_BALANCE — быстрый отказ; фактический
        # shortfall при конкурентном изменении баланса всё равно
        # обрабатывается долгом sell_credit_pending ниже.
        try:
            balance = await user_balance_store.get_balance(
                guild_id, user_id
            )
        except Exception:  # noqa: BLE001
            balance = 0
        cap = _max_balance()
        if balance + sell_price > cap:
            await purchase_ops_store.transition(
                op_id, ("reserved",), "failed",
                payload={"reason": "balance_cap",
                         "balance": balance, "cap": cap},
            )
            await sync_item_reservation_for_op(op_id)
            return SellResult(
                False,
                f"На балансе нет места для выплаты "
                f"({sell_price:,} монет, лимит {cap:,}). "
                f"Сначала потратьте часть баланса.",
                item=item,
            )

        # Role-предметы: фиксируем/снимаем Discord-роль до ready.
        if (
            item.item_type == "role"
            and item.role_id
            and guild is not None
        ):
            rid = int(item.role_id)
            state = await _role_absent_state(
                guild, user_id, rid, attempt_remove=False,
            )
            if state == "present":
                if not await purchase_ops_store.merge_payload(
                    op_id, {"role_present_before": True}
                ):
                    return _sell_result_pending(
                        item, op_id,
                        "Не удалось зафиксировать состояние продажи — "
                        "операция будет проверена автоматически.",
                    )
                state = await _role_absent_state(guild, user_id, rid)
            if state == "present":
                await purchase_ops_store.transition(
                    op_id, ("reserved",), "failed",
                    payload={"reason": "role_removal_failed"},
                )
                await sync_item_reservation_for_op(op_id)
                return SellResult(
                    False,
                    "Не удалось снять Discord-роль — продажа отменена, "
                    "предмет и баланс не изменены.",
                    item=item, op_id=op_id,
                )
            if state == "unknown":
                await purchase_ops_store.transition(
                    op_id, ("reserved",), "unknown",
                    payload={"reason": "role_removal_unconfirmed"},
                )
                return _sell_result_pending(
                    item, op_id,
                    "Не удалось подтвердить снятие Discord-роли — "
                    "продажа будет проверена автоматически.",
                )

        # Durable маркер «продажа разрешена» — до него recovery
        # не начисляет и не удаляет.
        if not await purchase_ops_store.merge_payload(
            op_id, {"ready": True}
        ):
            return _sell_result_pending(
                item, op_id,
                "Не удалось подтвердить готовность продажи — "
                "операция будет проверена автоматически.",
            )

        # Начисление выручки: идемпотентный грант sellop:{op_id}.
        # Частичная выплата (MAX_BALANCE под конкурентной нагрузкой)
        # — неуспех, а обязательство: предмет НЕ удаляется,
        # долг фиксируется и досчитывается settle_sell_credit.
        try:
            credited = await _credit_sale_once(
                guild_id, user_id, sell_price, op_id
            )
        except Exception:  # noqa: BLE001
            return _sell_result_pending(
                item, op_id,
                "Ошибка начисления монет — продажа будет завершена "
                "автоматически.",
            )

        if credited < sell_price:
            # Фиксируем факт частичного кредита и долг.
            shortfall = sell_price - credited
            await purchase_ops_store.merge_payload(
                op_id, {
                    "credited": credited,
                    "sell_credit_settled": credited,
                    "refund_pending": shortfall,
                },
            )
            await purchase_ops_store.transition(
                op_id, ("reserved", "charged", "unknown"), "charged",
            )
            return _sell_result_pending(
                item, op_id,
                "Начислена только часть суммы (достигнут лимит "
                "баланса) — предмет сохранён, остаток будет "
                "доначислен автоматически.",
            )

        if not await purchase_ops_store.transition(
            op_id, ("reserved", "charged", "unknown"), "charged",
            payload={"credited": credited},
        ):
            return _sell_result_pending(
                item, op_id,
                "Статус продажи не подтверждён — операция будет "
                "проверена автоматически.",
                unknown=True,
            )

        # Удалить КОНКРЕТНЫЙ экземпляр (iid) и ПОДТВЕРДИТЬ
        # отсутствие. Tri-state outcome: not_committed — записи
        # доказанно не было, повтор безопасен; unknown — файл
        # перечитывается ниже, возврат/завершение только по факту.
        from storage.shop_store import WRITE_NOT_COMMITTED
        removed_confirmed = False
        try:
            outcome = inventory_store.remove_cosmetic(
                guild_id, user_id, item.id, iid=item_iid
            )
            if outcome == WRITE_NOT_COMMITTED:
                removed_confirmed = False
            else:
                # committed либо unknown — проверяем ФАКТ по
                # свежему чтению файла (get_player_inventory
                # подхватывает внешний mtime).
                if inventory_store.corrupt:
                    removed_confirmed = False
                else:
                    remaining = inventory_store.get_player_inventory(
                        guild_id, user_id
                    )
                    if inventory_store.corrupt:
                        removed_confirmed = False
                    else:
                        removed_confirmed = not any(
                            c.item_id == item.id and c.iid == item_iid
                            for c in remaining
                        )
        except Exception:  # noqa: BLE001
            pass
        if not removed_confirmed:
            # Мутация не подтверждена — op остаётся charged,
            # recovery доведёт удаление идемпотентно.
            return _sell_result_pending(
                item, op_id,
                "Предмет ещё не удалён из инвентаря — продажа "
                "будет завершена автоматически.",
            )

        # done — только после подтверждённого удаления; CAS из
        # charged/unknown: терминальный статус не перезаписывается.
        if not await purchase_ops_store.transition(
            op_id, ("charged", "unknown"), "done"
        ):
            return _sell_result_pending(
                item, op_id,
                "Завершение продажи не подтверждено — операция "
                "будет проверена автоматически.",
                unknown=True,
            )
        await sync_item_reservation_for_op(op_id)
        shop_ops_store.record(
            guild_id=guild_id, user_id=user_id, kind="sell",
            item_id=item.id, price=sell_price, status="done",
            op_id=op_id,
        )
        return SellResult(
            True,
            f"Продан предмет **{item.name}** за **{sell_price:,}** монет.",
            item=item, sell_price=sell_price, op_id=op_id,
            state="done",
        )


# ---------------------------------------------------------------- gift


async def gift_item(
    guild_id: int,
    sender_id: int,
    recipient_id: int,
    item_id: str,
    expected_price: int | None = None,
) -> GiftResult:
    """Передать предмет получателю за комиссию 10% (сгорает).

    Durable-операция kind="gift": charge(комиссия) → move_cosmetic
    (provenance origin_op="gift:{op_id}") → done. Recovery
    доказывает факт передачи по метке origin_op, а не по факту
    наличия item_id.
    """
    from services.collection_policy import DENIED_MESSAGE, item_allowed
    from services.shop_purchase_service import _user_lock

    if recipient_id == sender_id:
        return GiftResult(False, "Нельзя подарить предмет самому себе.")

    item = shop_store.get_item(item_id)
    if item is None:
        return GiftResult(False, "Предмет не найден в каталоге.")
    if not item_allowed(item):
        return GiftResult(False, DENIED_MESSAGE, item=item)
    if item.item_type == "role":
        return GiftResult(
            False, "Роли нельзя передавать как предметы.", item=item
        )
    if item.item_type == "service":
        return GiftResult(False, "Услуги не передаются.", item=item)

    # Блокировки обеих сторон в стабильном порядке user_id —
    # gift A→B и B→A не могут пересечься и deadlock'нуть.
    # Recovery использует ТОТ ЖЕ контракт.
    first, second = sorted([sender_id, recipient_id])
    async with await _user_lock(guild_id, first):
        async with await _user_lock(guild_id, second):
            return await _gift_item_locked(
                guild_id, sender_id, recipient_id, item,
                expected_price=expected_price,
            )


async def _gift_item_locked(
    guild_id: int,
    sender_id: int,
    recipient_id: int,
    item: ShopItem,
    expected_price: int | None = None,
) -> GiftResult:
    from services.collection_policy import DENIED_MESSAGE, item_allowed

    # Catalog freshness ВНУТРИ обеих блокировок.
    fresh = shop_store.get_item(item.id)
    if fresh is None:
        return GiftResult(False, "Предмет не найден в каталоге.")
    if not item_allowed(fresh):
        return GiftResult(False, DENIED_MESSAGE, item=fresh)
    if fresh.item_type in ("role", "service"):
        return GiftResult(
            False, "Этот тип предмета не передаётся.", item=fresh
        )
    if (
        expected_price is not None
        and int(expected_price) != int(fresh.price)
    ):
        return GiftResult(
            False,
            "Цена предмета изменилась — откройте карточку "
            "и подтвердите передачу заново.",
            item=fresh,
        )
    item = fresh

    if not await _has_played(guild_id, sender_id):
        return GiftResult(
            False,
            "Вы должны сыграть хотя бы 1 игру в турнире для /gift.",
            item=item,
        )
    if not await _has_played(guild_id, recipient_id):
        return GiftResult(
            False,
            "Получатель должен сыграть хотя бы 1 игру в турнире "
            "для получения подарка.",
            item=item,
        )

    # Повторная проверка владения, дубликата ПОЛУЧАТЕЛЯ и
    # резервации предмета внутри блокировок.
    if not _owns(guild_id, sender_id, item.id):
        return GiftResult(
            False, "У вас нет этого предмета.", item=item
        )
    if _owns(guild_id, recipient_id, item.id):
        return GiftResult(
            False,
            "У получателя уже есть этот предмет — передача отменена, "
            "комиссия не списана.",
            item=item,
        )
    try:
        conflicts = await pending_item_ops(
            guild_id, {sender_id, recipient_id}, {item.id},
            ops_store=purchase_ops_store,
        )
    except Exception:  # noqa: BLE001
        logger.exception("gift: pending ops check failed")
        return GiftResult(
            False,
            "Не удалось проверить статус операций — попробуйте позже.",
            item=item,
        )
    if conflicts:
        return GiftResult(
            False,
            "По этому предмету уже выполняется операция — "
            "дождитесь её завершения.",
            item=item, pending=True, state="pending",
        )

    # Ownership generation: iid ЭКЗЕМПЛЯРА отправителя — provenance
    # для recovery и защита от удаления повторно приобретённого
    # предмета. Legacy-запись без iid размечается durable до op.
    sender_cos = next(
        (
            c for c in inventory_store.get_player_inventory(
                guild_id, sender_id
            ) if c.item_id == item.id
        ),
        None,
    )
    item_iid = sender_cos.iid if sender_cos else ""
    if not item_iid:
        item_iid = inventory_store.assign_iid(
            guild_id, sender_id, item.id
        )
        if not item_iid:
            return GiftResult(
                False,
                "Не удалось зафиксировать предмет — повторите позже.",
                item=item,
            )

    fee = gift_fee_for(item)
    op_id = purchase_ops_store.new_op_id()
    await purchase_ops_store.create(
        op_id, guild_id, sender_id, "gift", item.id, fee,
        payload={
            "item_id": item.id,
            "item_iid": item_iid,
            "from_user": sender_id,
            "to_user": recipient_id,
            "to_guild": guild_id,
            "fee": fee,
        },
    )
    # Durable item reservation ДО списания комиссии: предмет
    # отправителя блокируется для robbery/sell/equip на время
    # gift-операции (item_reservations — authoritative exclusion).
    try:
        await _acquire_item_reservation(
            op_id, guild_id, sender_id, item.id, "gift",
            payload={"item_iid": item_iid,
                     "from_user": sender_id,
                     "to_user": recipient_id},
            iid=item_iid,
        )
    except _ReservationConflict:
        await purchase_ops_store.transition(
            op_id, ("reserved",), "failed",
            payload={"reason": "item_reserved"},
        )
        await sync_item_reservation_for_op(op_id)
        return GiftResult(
            False,
            "По этому предмету уже выполняется операция — "
            "дождитесь её завершения.",
            item=item, pending=True, state="pending",
        )
    except Exception:  # noqa: BLE001
        logger.exception("gift: item reservation failed")
        await purchase_ops_store.transition(
            op_id, ("reserved",), "failed",
            payload={"reason": "reservation_unavailable"},
        )
        return GiftResult(
            False,
            "Не удалось заблокировать предмет — попробуйте позже.",
            item=item, pending=True, state="pending",
        )
    charge = await purchase_ops_store.charge(
        op_id, guild_id, sender_id, fee
    )
    if charge == "insufficient":
        return GiftResult(
            False,
            f"Недостаточно монет для комиссии. Нужно: {fee:,}.",
            item=item,
        )
    if charge == "exists":
        return GiftResult(
            False, "Эта операция уже обработана.", item=item
        )
    if charge != "charged":
        # charge() уже перевёл op в failed (insufficient*) —
        # освобождаем резерв немедленно, предмет не блокируется.
        await sync_item_reservation_for_op(op_id)
        return GiftResult(False, "Ошибка базы данных.", item=item)

    # Перенос: обе стороны атомарно в пределах процесса, одним
    # durable write. Запись у получателя наследует ТОТ ЖЕ iid
    # (ownership generation) и несёт provenance origin_op=
    # "gift:{op_id}" — доказательство именно ЭТОЙ мутации.
    from storage.shop_store import (
        WRITE_COMMITTED, WRITE_NOT_COMMITTED, WRITE_UNKNOWN,
    )
    outcome = inventory_store.move_cosmetic(
        guild_id, sender_id, guild_id, recipient_id, item.id,
        origin_op=f"gift:{op_id}",
        iid=item_iid,
    )

    async def _refund_commission() -> int:
        """Возврат комиссии по giftref/giftrefp — locks обеих
        сторон уже захвачены, op перечитывается из store."""
        fresh = await purchase_ops_store.get(op_id)
        return await _settle_gift_refund_locked(
            fresh or {
                "op_id": op_id, "guild_id": guild_id,
                "user_id": sender_id, "kind": "gift",
                "item_id": item.id, "price": fee,
                "status": "charged",
                "payload": {"fee": fee, "from_user": sender_id,
                            "to_user": recipient_id,
                            "to_guild": guild_id},
            }
        )

    proven_committed = outcome == WRITE_COMMITTED
    proven_not_committed = outcome == WRITE_NOT_COMMITTED
    if outcome == WRITE_UNKNOWN:
        # Неоднозначный исход записи: os.replace мог выполниться.
        # Возврат ЗАПРЕЩЁН до доказательства — перечитываем
        # authoritative durable state под locks и проверяем
        # provenance/iid.
        provenance = f"gift:{op_id}"
        rec_tagged = _owns_origin(
            guild_id, recipient_id, item.id, provenance
        )
        rec_ours = _owns_iid(
            guild_id, recipient_id, item.id, item_iid
        )
        sender_has = _owns_iid(
            guild_id, sender_id, item.id, item_iid
        )
        if rec_tagged and rec_ours and not sender_has:
            # Запись доказанно закоммичена — идём по success-ветке.
            proven_committed = True
        elif sender_has and not rec_ours:
            # Доказано «не перенесено» — идём по refund-ветке.
            proven_not_committed = True
        else:
            # Факт не доказуем — op остаётся charged, recovery
            # разрешит по durable состоянию.
            return GiftResult(
                False,
                "Передача не подтверждена — операция будет "
                "завершена автоматически.",
                item=item, fee=fee, op_id=op_id,
                pending=True, state="pending",
            )

    if proven_not_committed and not proven_committed:
        # not_committed (или доказанный им эквивалент): переноса
        # не было — возврат комиссии идемпотентен.
        remaining = await _refund_commission()
        if remaining > 0:
            return GiftResult(
                False,
                "Передача не выполнена, возврат комиссии будет "
                "завершён автоматически.",
                item=item, op_id=op_id, pending=True, state="pending",
            )
        if not await purchase_ops_store.transition(
            op_id, ("charged", "unknown"), "failed",
            payload={"reason": "move_failed", "refund_done": True},
        ):
            return GiftResult(
                False,
                "Передача не выполнена; статус операции будет "
                "проверен автоматически.",
                item=item, op_id=op_id, pending=True, state="pending",
            )
        await sync_item_reservation_for_op(op_id)
        return GiftResult(
            False,
            "Не удалось передать предмет — комиссия возвращена.",
            item=item, op_id=op_id, state="failed",
        )

    # Фиксируем факт переноса в durable-операции.
    await purchase_ops_store.merge_payload(
        op_id, {"move_done": True}
    )

    # Подтверждение факта по provenance + ownership generation:
    # у получателя запись с origin_op="gift:{op_id}" И тем же
    # iid, у отправителя ЭТОГО экземпляра нет (повторно
    # приобретённый предмет с другим iid не считается).
    provenance = f"gift:{op_id}"
    confirmed = (
        _owns_origin(guild_id, recipient_id, item.id, provenance)
        and _owns_iid(guild_id, recipient_id, item.id, item_iid)
        and not _owns_iid(guild_id, sender_id, item.id, item_iid)
    )
    if not confirmed:
        # Мутация не подтверждена — op остаётся charged,
        # recovery разрешит по фактическому состоянию.
        return GiftResult(
            False,
            "Передача не подтверждена — операция будет завершена "
            "автоматически.",
            item=item, fee=fee, op_id=op_id,
            pending=True, state="pending",
        )
    if not await purchase_ops_store.transition(
        op_id, ("charged", "unknown"), "done"
    ):
        return GiftResult(
            False,
            "Завершение передачи не подтверждено — операция будет "
            "проверена автоматически.",
            item=item, fee=fee, op_id=op_id,
            pending=True, unknown=True, state="unknown",
        )
    await sync_item_reservation_for_op(op_id)
    shop_ops_store.record(
        guild_id=guild_id, user_id=sender_id, kind="gift",
        item_id=item.id, price=fee, status="done", op_id=op_id,
        detail=f"to:{recipient_id}",
    )
    return GiftResult(
        True,
        f"Предмет **{item.name}** передан. Комиссия: {fee:,} монет.",
        item=item, fee=fee, op_id=op_id, state="done",
    )


# ------------------------------------------------------- gift refund debt


def _gift_fee_of(op: dict) -> int:
    """Фактически списанная комиссия: только для charged/unknown.

    price — НЕ доказательство списания; доказательство — статус
    операции (charge() атомарен: reserved→charged в одной
    транзакции со списанием). Сумма — payload.fee операции.
    """
    payload = op.get("payload") or {}
    return int(payload.get("fee") or op.get("price") or 0)


async def _settle_gift_refund_locked(op: dict) -> int:
    """Досчитать долг возврата комиссии gift-операции.

    ТРЕБУЕТ уже захваченные locks ОБЕИХ сторон (stable order) и
    свежее op из authoritative store.

    Authoritative outstanding = fee − Σ ФАКТИЧЕСКИ committed
    грантов (``giftref:{op_id}`` база + ``giftrefp:{op_id}:{n}``
    топ-апы) из match_coin_grants — payload-счётчики не являются
    доказательством выплаты. shopref-ключи к gift-операциям не
    применяются — двойной возврат исключён по построению.

    Разрешено ТОЛЬКО для charged/unknown (charge подтверждён
    атомарно): reserved — деньги не списывались, возврат
    запрещён; терминальные — долг закрыт. Любой иной pending-
    статус не существует по контракту.

    Возвращает оставшийся долг. Лимит топ-апов — за один проход;
    обязательство живёт в refund_pending до полного погашения.
    """
    gid, uid = int(op["guild_id"]), int(op["user_id"])
    op_id = op["op_id"]
    status = op.get("status")
    payload = op.get("payload") or {}
    fee = _gift_fee_of(op)
    if status in TERMINAL_STATUSES:
        return 0
    if status not in ("charged", "unknown"):
        # reserved — charge не подтверждён → денег не списано →
        # возвращать нечего; долг не создаём и не гасим.
        return fee
    if fee <= 0:
        await purchase_ops_store.transition(
            op_id, PENDING_STATUSES,
            status,
            payload={"refund_pending": 0},
        )
        return 0
    base_key = f"giftref:{op_id}"
    prefix = f"giftrefp:{op_id}"
    try:
        # Pre-probe ledger ДО любого начисления — JSON-фолбэк
        # не является durable idempotency, fail-closed.
        stats0 = await user_balance_store.grant_stats(
            gid, uid, base_key, prefix
        )
    except Exception:  # noqa: BLE001
        logger.exception("settle_gift_refund: grant ledger failed")
        return fee
    try:
        # Базовый грант — только непокрытый остаток: committed
        # топ-апы без базы не должны приводить к переплате.
        await user_balance_store.add_balance_once(
            gid, uid,
            max(0, fee - int(stats0.get("total") or 0)),
            base_key,
        )
        stats = await user_balance_store.grant_stats(
            gid, uid, base_key, prefix
        )
    except Exception:  # noqa: BLE001
        # Ledger недоступен — fail-closed: уже выданные
        # идемпотентные гранты безопасны.
        logger.exception("settle_gift_refund: grant ledger failed")
        return fee
    committed = int(stats.get("total") or 0)
    outstanding = max(0, fee - committed)
    used = set(stats.get("suffixes") or set())
    attempts = int(payload.get("gift_refund_attempts") or 0)
    tries = 0
    while outstanding > 0 and tries < SETTLE_ATTEMPTS_PER_CALL:
        n = 1
        while n in used:
            n += 1
        used.add(n)
        tries += 1
        attempts = max(attempts, n)
        prev_committed = committed
        try:
            await user_balance_store.add_balance_once(
                gid, uid, outstanding, f"{prefix}:{n}"
            )
            stats = await user_balance_store.grant_stats(
                gid, uid, base_key, prefix
            )
        except Exception:  # noqa: BLE001
            logger.exception("settle_gift_refund: top-up failed")
            break
        committed = int(stats.get("total") or 0)
        outstanding = max(0, fee - committed)
        if committed == prev_committed:
            break  # cap — прогресса нет, пробуем позже
    ok = await purchase_ops_store.transition(
        op_id, ("charged", "unknown"), status,
        payload={
            "refund_pending": outstanding,
            "gift_refund_settled": committed,
            "gift_refund_attempts": attempts,
        },
    )
    if not ok:
        logger.warning(
            "settle_gift_refund: status write unconfirmed op=%s",
            op_id,
        )
    return outstanding


async def settle_gift_refund(op: dict) -> int:
    """Публичный вход settle: locks обеих сторон + re-read.

    Блокирует sender и recipient в стабильном порядке user_id —
    тот же контракт, что у live gift_item и recover_gift_op.
    Внутренние пути (уже под locks) используют
    ``_settle_gift_refund_locked``.
    """
    gid = int(op["guild_id"])
    uid = int(op["user_id"])
    payload = op.get("payload") or {}
    users = sorted({
        int(u)
        for u in (uid, payload.get("from_user"), payload.get("to_user"))
        if u
    })
    from services.shop_purchase_service import _user_lock
    locks = [await _user_lock(gid, u) for u in users]
    async with AsyncExitStack() as stack:
        for lock in locks:
            await stack.enter_async_context(lock)
        try:
            fresh = await purchase_ops_store.get(op["op_id"])
        except Exception:  # noqa: BLE001
            fresh = None
        if fresh is None or fresh.get("kind") != "gift":
            return _gift_fee_of(op)
        return await _settle_gift_refund_locked(fresh)


# ------------------------------------------------------------- recovery


async def _recover_gift_locked(op: dict) -> str:
    """Recovery gift-операции — вызывается под per-user locks
    обеих сторон и ПОСЛЕ перечитывания op из authoritative store.
    """
    gid = int(op["guild_id"])
    uid = int(op["user_id"])
    op_id = op["op_id"]
    status = op.get("status")
    payload = op.get("payload") or {}

    # P0.1: terminal-операции не обрабатываются повторно.
    if status in TERMINAL_STATUSES:
        return status
    if status not in PENDING_STATUSES:
        return str(status)

    # P0.1: reserved = charge() не подтверждён атомарно → деньги
    # НЕ списаны → refund запрещён. Закрываем операцию.
    if status == "reserved":
        ok = await purchase_ops_store.transition(
            op_id, ("reserved",), "failed",
            payload={"reason": "interrupted_before_charge"},
        )
        return "failed" if ok else "reserved"

    # Повреждённый/нечитаемый инвентарь — НЕ доказанное «пустое»
    # состояние: нельзя ни подтверждать передачу, ни доказывать
    # её отсутствие. Оставляем charged до восстановления файла.
    if inventory_store.corrupt:
        logger.error(
            "gift recovery: inventory corrupt op=%s — stays charged",
            op_id,
        )
        return "charged"

    # Только charged/unknown — charge подтверждён, fee реально
    # списана. Дальше — refund-долг или разрешение по факту.
    sender = int(payload.get("from_user") or uid)
    recipient = int(payload.get("to_user") or 0)
    to_guild = int(payload.get("to_guild") or gid)
    item_id = payload.get("item_id") or op.get("item_id")
    item_iid = payload.get("item_iid") or ""
    provenance = f"gift:{op_id}"

    # Ветка refund_done: идёт досчёт долга комиссии. Locks обеих
    # сторон уже захвачены recover_gift_op — locked-вариант.
    if payload.get("refund_done"):
        remaining = await _settle_gift_refund_locked(op)
        if remaining <= 0:
            await purchase_ops_store.transition(
                op_id, ("charged", "unknown"), "refunded",
                payload={"refund_done": True},
            )
            return "refunded"
        return "charged"

    # Фактическое состояние предмета. Provenance-метка доказывает
    # именно ЭТУ мутацию; iid отличает экземпляр от повторно
    # приобретённого с тем же item_id.
    rec_tagged = bool(
        recipient and _owns_origin(to_guild, recipient, item_id, provenance)
    )
    if item_iid:
        rec_any = _owns_iid(to_guild, recipient, item_id, item_iid)
        sender_has = _owns_iid(gid, sender, item_id, item_iid)
    else:
        # Legacy-операция без identity — item_id-уровень
        # (консервативная семантика прежнего контракта).
        rec_any = bool(
            recipient and _owns(to_guild, recipient, item_id)
        )
        sender_has = _owns(gid, sender, item_id)

    if rec_tagged and not sender_has:
        # Доказанная передача → done (комиссия сгорела — корректно).
        ok = await purchase_ops_store.transition(
            op_id, ("charged", "unknown"), "done",
        )
        return "done" if ok else "charged"

    if sender_has and not rec_any:
        # Доказано «не передано»: отправитель владеет ЭТИМ
        # экземпляром, у получателя его нет → возврат комиссии.
        remaining = await _settle_gift_refund_locked(op)
        if remaining > 0:
            # Оставляем charged с refund_pending — sweeper
            # досчитает giftrefp-топ-апами.
            return "charged"
        ok = await purchase_ops_store.transition(
            op_id, ("charged", "unknown"), "refunded",
            payload={"refund_done": True,
                     "reason": "not_transferred"},
        )
        return "refunded" if ok else "charged"

    # Неоднозначное состояние: предмет нигде, у обоих, у
    # получателя без provenance-метки, либо противоречивые
    # snapshot'ы. P1.1: manual review БЕЗ автоматического
    # refund/grant — факт исторической мутации недоказуем.
    from services.shop_purchase_service import _mark_review
    return await _mark_review(op, "gift_item_state_ambiguous")


async def recover_gift_op(op: dict) -> str:
    """Восстановить gift-операцию под ОБЩИМ locking contract.

    Блокирует обе стороны в стабильном порядке user_id (как live
    gift_item), после блокировки перечитывает op из
    authoritative store — устаревший snapshot из pending() не
    обрабатывается, терминальные статусы пропускаются.
    """
    gid = int(op["guild_id"])
    payload = op.get("payload") or {}
    sender = int(payload.get("from_user") or op["user_id"])
    recipient = int(payload.get("to_user") or 0)
    users = sorted({u for u in (sender, recipient) if u})

    from services.shop_purchase_service import _user_lock
    locks = [await _user_lock(gid, u) for u in users]
    async with AsyncExitStack() as stack:
        for lock in locks:
            await stack.enter_async_context(lock)
        # Перечитываем authoritative state ПОД блокировками:
        # live-операция могла завершиться, пока recovery ждал.
        fresh = await purchase_ops_store.get(op["op_id"])
        if fresh is None:
            return "missing"
        return await _recover_gift_locked(fresh)


async def settle_gift_refund_debt(op: dict) -> int:
    """Обёртка для settle_refund_debts: доля gift в общем sweep."""
    return await settle_gift_refund(op)
