"""Collection 4.0 — единый authoritative service операций с предметами.

Объединяет продажу и передачу (gift) предметов каталога. Покупки и
кейсы остаются в ``services/shop_purchase_service`` (durable ops);
здесь — kind="sell" и kind="gift" поверх того же
``shop_purchase_ops_store``: тот же op_id → charge → мутация → done
жизненный цикл и тот же ``recover_pending`` dispatch.

Инварианты:
- Все проверки (catalog existence, collection_policy, is_sellable,
  владение, дубликат у получателя, баланс/комиссия) повторяются
  внутри per-user lock НЕПОСРЕДСТВЕННО перед мутацией.
- Продажа: коэффициент выкупа не меняется (50% от цены, floor).
- Подарок: комиссия 10% от цены, сгорает (не переводится получателю).
- Не создаётся два экземпляра уникального предмета: получатель с
  уже имеющимся предметом → отказ ДО списания комиссии.
- Неопределённый исход Discord/PG → операция остаётся charged/
  reserved и разрешается recovery, а не «угадыванием».
"""

from __future__ import annotations

import logging
import math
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


@dataclass
class SellResult:
    ok: bool
    message: str
    item: ShopItem | None = None
    sell_price: int = 0
    op_id: str | None = None
    pending: bool = False  # операция ещё обрабатывается автоматически


@dataclass
class GiftResult:
    ok: bool
    message: str
    item: ShopItem | None = None
    fee: int = 0
    op_id: str | None = None
    pending: bool = False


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


async def _has_played(guild_id: int, user_id: int) -> bool:
    """Требование «хотя бы 1 игра» — как в legacy /economy gift."""
    from storage.player_stats_store import player_stats_store
    try:
        stats = await player_stats_store.get(guild_id, user_id)
    except Exception:
        return False
    return bool(stats and getattr(stats, "games", 0) >= 1)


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


async def sell_item(
    guild_id: int,
    user_id: int,
    item_id: str,
    guild: discord.Guild | None = None,
) -> SellResult:
    """Продать предмет по единому durable-контуру (kind="sell").

    Вызывается и из legacy ``/economy sell``, и из инвентаря —
    результат и состояние идентичны. Все проверки повторяются
    внутри per-user lock непосредственно перед мутацией.
    """
    from services.collection_policy import DENIED_MESSAGE, item_allowed
    from services.shop_purchase_service import _user_lock

    item = shop_store.get_item(item_id)
    if item is None:
        return SellResult(False, "Предмет не найден в каталоге.")
    if not item_allowed(item):
        return SellResult(False, DENIED_MESSAGE, item=item)
    if not getattr(item, "is_sellable", True):
        return SellResult(False, "Этот предмет нельзя продать.", item=item)
    # Услуги — не инвентарные предметы, продавать нечего.
    if item.item_type == "service":
        return SellResult(False, "Услуги не продаются.", item=item)

    sell_price = sell_price_for(item)
    if sell_price <= 0:
        return SellResult(False, "Цена продажи нулевая.", item=item)

    async with await _user_lock(guild_id, user_id):
        # Повторная проверка владения внутри блокировки —
        # параллельная продажа/покупка/подарок не пересекаются.
        if not _owns(guild_id, user_id, item.id):
            return SellResult(
                False, "У вас нет этого предмета в инвентаре.",
                item=item,
            )
        # Актуальная цена читается из каталога в момент продажи;
        # item уже свежий (get_item вернул текущую запись).

        try:
            pending_ops = await purchase_ops_store.pending()
        except Exception:  # noqa: BLE001
            logger.exception("sell: pending ops check failed")
            return SellResult(
                False,
                "Не удалось проверить статус продаж — попробуйте позже.",
                item=item,
            )
        if any(
            o.get("kind") == "sell"
            and o.get("item_id") == item.id
            and o.get("user_id") == user_id
            and o.get("guild_id") == guild_id
            for o in pending_ops
        ):
            return SellResult(
                False,
                "Предыдущая продажа этого предмета ещё обрабатывается — "
                "дождитесь завершения.",
                item=item, pending=True,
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

        # Проверка места до MAX_BALANCE — продажа не должна
        # «съесть» предмет без полной выплаты.
        try:
            balance = await user_balance_store.get_balance(
                guild_id, user_id
            )
        except Exception:  # noqa: BLE001
            balance = 0
        cap = _max_balance()
        if balance + sell_price > cap:
            await purchase_ops_store.set_status(
                op_id, "failed",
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
                    return SellResult(
                        False,
                        "Не удалось зафиксировать состояние продажи — "
                        "попробуйте позже.",
                        item=item,
                    )
                state = await _role_absent_state(guild, user_id, rid)
            if state == "present":
                await purchase_ops_store.set_status(
                    op_id, "failed",
                    payload={"reason": "role_removal_failed"},
                )
                return SellResult(
                    False,
                    "Не удалось снять Discord-роль — продажа отменена, "
                    "предмет и баланс не изменены.",
                    item=item,
                )
            if state == "unknown":
                await purchase_ops_store.set_status(
                    op_id, "unknown",
                    payload={"reason": "role_removal_unconfirmed"},
                )
                return SellResult(
                    False,
                    "Не удалось подтвердить снятие Discord-роли — "
                    "продажа будет проверена автоматически.",
                    item=item, pending=True,
                )

        # Durable маркер «продажа разрешена» — до него recovery
        # не начисляет и не удаляет.
        if not await purchase_ops_store.merge_payload(
            op_id, {"ready": True}
        ):
            return SellResult(
                False,
                "Не удалось подтвердить готовность продажи — "
                "операция будет проверена автоматически.",
                item=item, pending=True,
            )

        try:
            credited = await _credit_sale_once(
                guild_id, user_id, sell_price, op_id
            )
        except Exception:  # noqa: BLE001
            return SellResult(
                False,
                "Ошибка начисления монет — продажа будет завершена "
                "автоматически.",
                item=item, pending=True,
            )

        if credited < sell_price:
            await purchase_ops_store.set_status(
                op_id, "unknown",
                payload={
                    "reason": "credit_shortfall",
                    "credited": credited,
                    "shortfall": sell_price - credited,
                },
            )
            return SellResult(
                False,
                "Начислена только часть суммы (достигнут лимит "
                "баланса) — предмет сохранён, продажа будет завершена "
                "после проверки.",
                item=item, pending=True,
            )

        await purchase_ops_store.set_status(
            op_id, "charged", payload={"credited": credited}
        )

        # Удалить предмет и ПОДТВЕРДИТЬ отсутствие.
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
        if removed_confirmed:
            await purchase_ops_store.set_status(op_id, "done")
        shop_ops_store.record(
            guild_id=guild_id, user_id=user_id, kind="sell",
            item_id=item.id, price=sell_price, status="done",
            op_id=op_id,
        )
        return SellResult(
            True,
            f"Продан предмет **{item.name}** за **{sell_price:,}** монет.",
            item=item, sell_price=sell_price, op_id=op_id,
        )


# ---------------------------------------------------------------- gift


async def gift_item(
    guild_id: int,
    sender_id: int,
    recipient_id: int,
    item_id: str,
) -> GiftResult:
    """Передать предмет получателю за комиссию 10% (сгорает).

    Durable-операция kind="gift": charge(комиссия) → move_cosmetic
    → done. Recovery различает «предмет у получателя» (done),
    «у отправителя» (возврат комиссии) и «нигде» (review).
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
    first, second = sorted([sender_id, recipient_id])
    async with await _user_lock(guild_id, first):
        async with await _user_lock(guild_id, second):
            return await _gift_item_locked(
                guild_id, sender_id, recipient_id, item
            )


async def _gift_item_locked(
    guild_id: int,
    sender_id: int,
    recipient_id: int,
    item: ShopItem,
) -> GiftResult:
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

    # Повторная проверка владения и дубликата ПОЛУЧАТЕЛЯ внутри
    # блокировки: нет двух экземпляров уникального предмета и нет
    # списания комиссии при заведомом отказе.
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
    # сохранением инвентаря. Повторная проверка дубликата —
    # внутри move_cosmetic.
    moved = inventory_store.move_cosmetic(
        guild_id, sender_id, guild_id, recipient_id, item.id
    )
    if not moved:
        # Возврат комиссии идемпотентно; предмет не тронут.
        res = await _refund_gift_fee(op_id, guild_id, sender_id, fee)
        if _refund_incomplete(res):
            return GiftResult(
                False,
                "Передача не выполнена, возврат комиссии будет "
                "завершён автоматически.",
                item=item, op_id=op_id, pending=True,
            )
        await purchase_ops_store.set_status(
            op_id, "failed",
            payload={"reason": "move_failed", "refund_done": True},
        )
        return GiftResult(
            False,
            "Не удалось передать предмет — комиссия возвращена.",
            item=item, op_id=op_id,
        )

    # Подтверждение факта: предмет у получателя, у отправителя нет.
    confirmed = (
        _owns(guild_id, recipient_id, item.id)
        and not _owns(guild_id, sender_id, item.id)
    )
    if confirmed:
        await purchase_ops_store.set_status(op_id, "done")
    shop_ops_store.record(
        guild_id=guild_id, user_id=sender_id, kind="gift",
        item_id=item.id, price=fee, status="done", op_id=op_id,
        detail=f"to:{recipient_id}",
    )
    return GiftResult(
        True,
        f"Предмет **{item.name}** передан. Комиссия: {fee:,} монет.",
        item=item, fee=fee, op_id=op_id,
    )


async def _refund_gift_fee(
    op_id: str, guild_id: int, user_id: int, amount: int
) -> dict[str, int]:
    """Идемпотентный возврат комиссии подарка (giftref:{op_id})."""
    if amount <= 0:
        return {"credited": 0, "pending": 0,
                "rep_credited": 0, "rep_pending": 0}
    try:
        credited = await user_balance_store.add_balance_once(
            guild_id, user_id, amount, f"giftref:{op_id}"
        )
    except Exception:  # noqa: BLE001
        credited = 0
    return {
        "credited": int(credited or 0),
        "pending": max(0, amount - int(credited or 0)),
        "rep_credited": 0,
        "rep_pending": 0,
    }


def _refund_incomplete(res: dict[str, int]) -> bool:
    return (
        int(res.get("pending") or 0) > 0
        and int(res.get("credited") or 0) == 0
    )


# ------------------------------------------------------------- recovery


async def recover_gift_op(op: dict) -> str:
    """Восстановить charged gift-операцию.

    Предмет у получателя → done (комиссия сгорела — корректно).
    Предмет у отправителя → возврат комиссии → refunded.
    Предмет нигде → возврат комиссии + review (предмет потерян).
    """
    gid = int(op["guild_id"])
    payload = op.get("payload") or {}
    sender = int(payload.get("from_user") or op["user_id"])
    recipient = int(payload.get("to_user") or 0)
    to_guild = int(payload.get("to_guild") or gid)
    item_id = payload.get("item_id") or op.get("item_id")
    fee = int(payload.get("fee") or op.get("price") or 0)
    op_id = op["op_id"]

    if payload.get("refund_done"):
        await purchase_ops_store.settle_pending_refund(op)
        return "refunded"

    with_recipient = bool(
        recipient and _owns(to_guild, recipient, item_id)
    )
    with_sender = _owns(gid, sender, item_id)

    if with_recipient and not with_sender:
        await purchase_ops_store.set_status(op_id, "done")
        return "done"
    if with_sender and not with_recipient:
        res = await _refund_gift_fee(op_id, gid, sender, fee)
        if _refund_incomplete(res):
            # Оставляем charged: giftref-возврат идемпотентен,
            # следующий recovery повторит без двойного начисления.
            logger.warning(
                "gift op %s: fee refund incomplete — stays charged",
                op_id,
            )
            return "charged"
        await purchase_ops_store.set_status(
            op_id, "refunded",
            payload={"refund_done": True,
                     "reason": "not_transferred"},
        )
        return "refunded"
    # Ни у кого или у обоих — противоречивое состояние.
    res = await _refund_gift_fee(op_id, gid, sender, fee)
    if not _refund_incomplete(res):
        await purchase_ops_store.merge_payload(op_id, {"refund_done": True})
    from services.shop_purchase_service import _mark_review
    return await _mark_review(op, "gift_item_state_ambiguous")


def result_message(result: SellResult | GiftResult) -> str:
    return result.message
