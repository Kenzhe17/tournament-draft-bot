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
MAX_SETTLE_ATTEMPTS = 10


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
) -> list[dict]:
    """Незавершённые операции, затрагивающие указанные предметы.

    Конфликт = любая pending-операция kind in (sell, gift,
    purchase), где item_id (или компонент бандла в payload)
    совпадает и затронутый пользователь — sender (user_id) либо
    получатель подарка (payload.to_user).

    ``ops_store`` — store durable-операций ВЫЗЫВАЮЩЕГО контура:
    проверка обязана видеть тот же authoritative store, в который
    будет писаться операция (в тестах биндинги могут различаться).
    """
    users = {int(u) for u in user_ids}
    items = {str(i) for i in item_ids}
    store = ops_store or purchase_ops_store
    try:
        ops = await store.pending()
    except Exception:  # noqa: BLE001
        logger.exception("pending_item_ops: pending() failed")
        raise
    out = []
    for op in ops:
        if op.get("kind") not in ("sell", "gift", "purchase"):
            continue
        payload = op.get("payload") or {}
        touched_items = {op.get("item_id")} | set(
            payload.get("components") or []
        )
        if not (touched_items & items):
            continue
        touched_users = {op.get("user_id")} | {
            payload.get("to_user")
        }
        touched_users.discard(None)
        if touched_users & users:
            out.append(op)
    return out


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
    """Идемпотентное начисление выручки (ключ sellop:{op_id})."""
    if amount <= 0:
        return 0
    key = f"sellop:{op_id}"
    try:
        return await user_balance_store.add_balance_once(
            guild_id, user_id, amount, key
        )
    except Exception:
        return await user_balance_store.add_balance_once(
            guild_id, user_id, amount, key
        )


async def settle_sell_credit(op: dict) -> int:
    """Досчитать долг начисления выручки sell-операции (cap-aware).

    Базовый грант ``sellop:{op_id}`` идемпотентен: probe возвращает
    ФАКТИЧЕСКИ зафиксированную сумму (может быть меньше price из-за
    MAX_BALANCE). Остаток долга гасится топ-апами
    ``sellopp:{op_id}:{n}`` — каждый грант новый ключ, повторный
    вызов безопасен. Поля долга хранятся в ``refund_pending`` /
    ``sell_credit_settled`` / ``sell_credit_attempts`` payload —
    именно их видит ``with_refund_debt``/``settle_refund_debts``.

    Возвращает оставшийся долг (>0 — начисление неполное).
    """
    gid, uid = int(op["guild_id"]), int(op["user_id"])
    op_id = op["op_id"]
    price = int(op.get("price") or 0)
    payload = op.get("payload") or {}
    if price <= 0:
        return 0
    try:
        base = int(await user_balance_store.add_balance_once(
            gid, uid, price, f"sellop:{op_id}"
        ) or 0)
    except Exception:  # noqa: BLE001
        logger.exception("settle_sell_credit: base probe failed")
        return price
    settled = int(payload.get("sell_credit_settled") or 0)
    uncovered = max(0, price - base)
    pending = max(0, uncovered - settled)
    attempts = int(payload.get("sell_credit_attempts") or 0)
    while pending > 0 and attempts < MAX_SETTLE_ATTEMPTS:
        attempts += 1
        try:
            credited = int(await user_balance_store.add_balance_once(
                gid, uid, pending, f"sellopp:{op_id}:{attempts}"
            ) or 0)
        except Exception:  # noqa: BLE001
            logger.exception("settle_sell_credit: top-up failed")
            break
        pending -= credited
        settled += credited
        if credited <= 0:
            break  # баланс на cap — пробуем позже
    # CAS: не перезаписываем терминальный/ушедший вперёд статус.
    # reserved → charged: settle вызывается только после маркера
    # ready, значит операция уже в фазе кредитования.
    new_status = op.get("status") or "charged"
    if new_status == "reserved":
        new_status = "charged"
    await purchase_ops_store.transition(
        op_id, PENDING_STATUSES, new_status,
        payload={
            "refund_pending": pending,
            "sell_credit_settled": settled,
            "sell_credit_attempts": attempts,
        },
    )
    return pending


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
        op_id = purchase_ops_store.new_op_id()
        await purchase_ops_store.create(
            op_id, guild_id, user_id, "sell", item.id, sell_price,
            payload={
                "item_name": item.name,
                "item_type": item.item_type,
                "role_id": item.role_id,
                "cosmetic": cosmetic.to_dict(),
            },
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

        # Удалить предмет и ПОДТВЕРДИТЬ отсутствие (durable write).
        removed_confirmed = False
        try:
            inventory_store.remove_cosmetic(guild_id, user_id, item.id)
            remaining = inventory_store.get_player_inventory(
                guild_id, user_id
            )
            removed_confirmed = not any(
                c.item_id == item.id for c in remaining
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

    fee = gift_fee_for(item)
    op_id = purchase_ops_store.new_op_id()
    await purchase_ops_store.create(
        op_id, guild_id, sender_id, "gift", item.id, fee,
        payload={
            "item_id": item.id,
            "from_user": sender_id,
            "to_user": recipient_id,
            "to_guild": guild_id,
            "fee": fee,
        },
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
        return GiftResult(False, "Ошибка базы данных.", item=item)

    # Перенос: обе стороны атомарно в пределах процесса, одним
    # durable write. Запись у получателя несёт provenance
    # origin_op="gift:{op_id}" — доказательство именно ЭТОЙ
    # мутации для recovery.
    moved = inventory_store.move_cosmetic(
        guild_id, sender_id, guild_id, recipient_id, item.id,
        origin_op=f"gift:{op_id}",
    )
    if not moved:
        # Возврат комиссии идемпотентен (giftref/giftrefp ключи);
        # предмет не тронут.
        remaining = await settle_gift_refund(
            await purchase_ops_store.get(op_id) or {
                "op_id": op_id, "guild_id": guild_id,
                "user_id": sender_id, "kind": "gift",
                "item_id": item.id, "price": fee,
                "status": "charged",
                "payload": {"fee": fee, "from_user": sender_id,
                            "to_user": recipient_id,
                            "to_guild": guild_id},
            }
        )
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
        return GiftResult(
            False,
            "Не удалось передать предмет — комиссия возвращена.",
            item=item, op_id=op_id, state="failed",
        )

    # Фиксируем факт переноса в durable-операции.
    await purchase_ops_store.merge_payload(
        op_id, {"move_done": True}
    )

    # Подтверждение факта по provenance: у получателя запись с
    # origin_op="gift:{op_id}", у отправителя предмета нет.
    provenance = f"gift:{op_id}"
    confirmed = (
        _owns_origin(guild_id, recipient_id, item.id, provenance)
        and not _owns(guild_id, sender_id, item.id)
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


async def settle_gift_refund(op: dict) -> int:
    """Досчитать долг возврата комиссии gift-операции (cap-aware).

    Базовый грант ``giftref:{op_id}`` идемпотентен; топ-апы —
    ``giftrefp:{op_id}:{n}``. shopref-ключи к gift-операциям не
    применяются — двойной возврат исключён по построению.
    Долг хранится в ``refund_pending`` (виден with_refund_debt),
    прогресс — в ``gift_refund_settled``/``gift_refund_attempts``.

    Возвращает оставшийся долг. Вызывать ТОЛЬКО для операций с
    подтверждённым charge (status charged/unknown): для reserved
    возврат запрещён — деньги не списывались.
    """
    gid, uid = int(op["guild_id"]), int(op["user_id"])
    op_id = op["op_id"]
    payload = op.get("payload") or {}
    fee = _gift_fee_of(op)
    if fee <= 0:
        await purchase_ops_store.transition(
            op_id, PENDING_STATUSES,
            op.get("status") or "charged",
            payload={"refund_pending": 0},
        )
        return 0
    try:
        base = int(await user_balance_store.add_balance_once(
            gid, uid, fee, f"giftref:{op_id}"
        ) or 0)
    except Exception:  # noqa: BLE001
        logger.exception("settle_gift_refund: base probe failed")
        return fee
    settled = int(payload.get("gift_refund_settled") or 0)
    uncovered = max(0, fee - base)
    pending = max(0, uncovered - settled)
    attempts = int(payload.get("gift_refund_attempts") or 0)
    while pending > 0 and attempts < MAX_SETTLE_ATTEMPTS:
        attempts += 1
        try:
            credited = int(await user_balance_store.add_balance_once(
                gid, uid, pending, f"giftrefp:{op_id}:{attempts}"
            ) or 0)
        except Exception:  # noqa: BLE001
            logger.exception("settle_gift_refund: top-up failed")
            break
        pending -= credited
        settled += credited
        if credited <= 0:
            break
    await purchase_ops_store.transition(
        op_id, PENDING_STATUSES,
        op.get("status") or "charged",
        payload={
            "refund_pending": pending,
            "gift_refund_settled": settled,
            "gift_refund_attempts": attempts,
        },
    )
    return pending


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

    # Только charged/unknown — charge подтверждён, fee реально
    # списана. Дальше — refund-долг или разрешение по факту.
    sender = int(payload.get("from_user") or uid)
    recipient = int(payload.get("to_user") or 0)
    to_guild = int(payload.get("to_guild") or gid)
    item_id = payload.get("item_id") or op.get("item_id")
    provenance = f"gift:{op_id}"

    # Ветка refund_done: идёт досчёт долга комиссии.
    if payload.get("refund_done"):
        remaining = await settle_gift_refund(op)
        if remaining <= 0:
            await purchase_ops_store.transition(
                op_id, ("charged", "unknown"), "refunded",
                payload={"refund_done": True},
            )
            return "refunded"
        return "charged"

    # Фактическое состояние предмета. Provenance-метка доказывает
    # именно ЭТУ мутацию; простое наличие item_id — нет.
    rec_tagged = bool(
        recipient and _owns_origin(to_guild, recipient, item_id, provenance)
    )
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
        # Доказано «не передано»: отправитель владеет, у
        # получателя предмета нет вообще → возврат комиссии.
        remaining = await settle_gift_refund(op)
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
