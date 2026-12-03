"""Единый сервис покупки товаров магазина (SHOP 2.0).

Централизует: поиск товара → проверки → атомарное списание →
выдача → журнал. Per-user asyncio.Lock сериализует покупки
одного пользователя (двойной клик/повторная отправка не может
списать дважды: проверка владения повторяется внутри блокировки,
а subtract_balance атомарен на уровне PG).

Для Discord-действий (роли) результат не входит в PG-транзакцию:
при подтверждённой ошибке выдачи — один идемпотентный возврат
через add_balance_once с ключом shopref:{op_id}.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import discord

logger = logging.getLogger(__name__)

from models.shop_item import PlayerCosmetic, ShopItem
from storage.shop_ops_store import shop_ops_store
from storage.rep_balance_store import (
    rep_balance_store,
    rep_price_for_amount,
    rep_price_for_item,
)
from storage.shop_purchase_ops_store import (
    PENDING_STATUSES,
    purchase_ops_store,
)
from storage.shop_store import inventory_store, shop_store

if TYPE_CHECKING:
    pass


@dataclass
class PurchaseResult:
    ok: bool
    message: str
    item: ShopItem | None = None
    granted: list[str] = field(default_factory=list)  # выданные item_id
    refunded: bool = False
    insufficient: bool = False
    rep_price: int = 0  # REP-стоимость операции


# Per-user locks: "{guild}:{user}" -> asyncio.Lock
_user_locks: dict[str, asyncio.Lock] = {}
_locks_guard = asyncio.Lock()


async def _user_lock(guild_id: int, user_id: int) -> asyncio.Lock:
    key = f"{guild_id}:{user_id}"
    async with _locks_guard:
        lock = _user_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _user_locks[key] = lock
        return lock


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def item_available_now(item: ShopItem) -> bool:
    """Активен ли товар сейчас (is_active + сезонное окно)."""
    if not item.is_active:
        return False
    now = datetime.now(timezone.utc)
    start = _parse_dt(item.available_from)
    end = _parse_dt(item.available_until)
    # naive ISO трактуем как UTC
    if start is not None and start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end is not None and end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    if start is not None and now < start:
        return False
    if end is not None and now > end:
        return False
    return True


def owned_item_ids(guild_id: int, user_id: int) -> set[str]:
    return {
        c.item_id
        for c in inventory_store.get_player_inventory(guild_id, user_id)
    }


async def _check_level(guild_id: int, user_id: int, item: ShopItem) -> bool:
    if item.required_level <= 0:
        return True
    from storage.player_stats_store import player_stats_store
    stats = await player_stats_store.get(guild_id, user_id)
    return bool(stats and stats.level >= item.required_level)


async def _grant_item(
    guild_id: int,
    user_id: int,
    item: ShopItem,
    guild: discord.Guild | None,
) -> tuple[bool, str]:
    """Выдать один предмет. Возвращает (успех, деталь ошибки)."""
    from services.collection_policy import item_allowed
    if not item_allowed(item):
        return False, "предмет недоступен"
    if item.item_type == "role":
        if not item.role_id or guild is None:
            return False, "нет role_id/guild"
        from utils.role_manager import apply_role
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except Exception:
                member = None
        success = await apply_role(guild, user_id, item.role_id)
        if not success:
            return False, "не удалось назначить роль"
        inventory_store.add_cosmetic(PlayerCosmetic(
            guild_id=guild_id, user_id=user_id,
            item_id=item.id, equipped=True,
        ))
        return True, ""

    ok = inventory_store.add_cosmetic(PlayerCosmetic(
        guild_id=guild_id, user_id=user_id,
        item_id=item.id, equipped=False,
    ))
    return ok, "" if ok else "уже есть"


async def _refund_once(
    guild_id: int, user_id: int, amount: int, op_id: str
) -> dict[str, int]:
    """Строго идемпотентный возврат через durable-операцию.

    Никакого fallback на обычный add_balance: если
    add_balance_once реально выполнился, но ответ потерялся,
    повторный вызов с тем же ключом shopref:{op_id} вернёт
    зафиксированную сумму БЕЗ повторного начисления.
    Недоплата из-за MAX_BALANCE уходит в refund_pending
    и досчитывается recover_pending().
    """
    if amount <= 0:
        return {"credited": 0, "pending": 0}
    try:
        res = await purchase_ops_store.refund(
            op_id, guild_id, user_id, amount
        )
    except Exception:
        res = {"credited": 0, "pending": amount}
    return res


async def _record_refund(
    op_id: str, res: dict[str, int]
) -> None:
    """Зафиксировать результат возврата в durable-операции.

    refund_done=True — маркер для recovery: операция перешла в
    refund-ветку, повторная выдача запрещена даже если set_status
    частично не дошёл (payload мёржится атомарно с статусом).
    """
    await purchase_ops_store.set_status(
        op_id, "refunded",
        payload={
            "refund_base": res.get("credited", 0),
            "refund_pending": res.get("pending", 0),
            "rep_pending": res.get("rep_pending", 0),
            "refund_done": True,
        },
    )


def _refund_incomplete(res: dict[str, int]) -> bool:
    """Возврат не завершён: есть долг и ничего не зачислено."""
    coin_stuck = res.get("pending", 0) > 0 and res.get("credited", 0) == 0
    rep_stuck = (
        res.get("rep_pending", 0) > 0
        and res.get("rep_credited", 0) == 0
    )
    return coin_stuck or rep_stuck


def _refund_pending(res: dict[str, int]) -> bool:
    """Возврат начат, но осталась непогашенная задолженность."""
    return (
        int(res.get("pending") or 0) > 0
        or int(res.get("rep_pending") or 0) > 0
    )


def _refund_message(res: dict[str, int], prefix: str) -> str:
    """Сообщение о возврате в одном из трёх состояний."""
    head = f"{prefix} " if prefix else ""
    if _refund_pending(res):
        return (
            f"{head}Возврат части средств ожидает "
            "автоматического восстановления — повторно оплачивать "
            "не нужно."
        )
    return f"{head}Монеты и REP полностью возвращены."


async def _revoke_grant(
    guild_id: int,
    user_id: int,
    item_id: str,
    guild: discord.Guild | None,
) -> None:
    """Компенсация: откатить выдачу, выполненную этой операцией.

    Вызывается только для предметов, которые операция реально
    добавила (они проверены как отсутствовавшие до покупки) —
    чужие/прежние предметы не затрагиваются.
    """
    item = shop_store.get_item(item_id)
    # Discord-роль для не-цветных role-предметов
    if (
        item is not None
        and item.item_type == "role"
        and item.role_id
        and guild is not None
    ):
        try:
            from utils.role_manager import remove_role
            await remove_role(guild, user_id, item.role_id)
        except Exception:
            pass
    inventory_store.remove_cosmetic(guild_id, user_id, item_id)


async def purchase(
    guild_id: int,
    user_id: int,
    item_id: str,
    guild: discord.Guild | None = None,
    expected_price: int | None = None,
) -> PurchaseResult:
    """Купить товар (или набор) через durable-операцию.

    reserved → charge (атомарно с балансом) → grant → done.
    Краш на любом шаге восстанавливается recover_pending():
    charged-операция довыдаётся или возвращается.

    ``expected_price`` — цена, показанная при подтверждении:
    расхождение с актуальной требует нового подтверждения.
    """
    async with await _user_lock(guild_id, user_id):
        item = shop_store.get_item(item_id)
        if item is None:
            return PurchaseResult(False, "Товар не найден.")
        from services.collection_policy import DENIED_MESSAGE, item_allowed
        if not item_allowed(item):
            return PurchaseResult(False, DENIED_MESSAGE, item=item)
        if item.item_type == "service":
            return PurchaseResult(
                False, "Услуга покупается через свой сценарий.", item=item
            )
        if not item_available_now(item):
            return PurchaseResult(False, "Товар недоступен.", item=item)
        if (
            expected_price is not None
            and int(expected_price) != int(item.price)
        ):
            return PurchaseResult(
                False,
                "Цена товара изменилась — откройте карточку "
                "и подтвердите покупку заново.",
                item=item,
            )
        if not await _check_level(guild_id, user_id, item):
            return PurchaseResult(
                False,
                f"Требуется уровень {item.required_level}.",
                item=item,
            )

        # Разворачиваем набор на недостающие компоненты
        components: list[ShopItem] = []
        if item.bundle:
            owned = owned_item_ids(guild_id, user_id)
            missing_ids = [cid for cid in item.bundle if cid not in owned]
            if not missing_ids:
                return PurchaseResult(
                    False, "Все компоненты набора уже у вас.", item=item
                )
            for cid in missing_ids:
                comp = shop_store.get_item(cid)
                if comp is None or not item_allowed(comp):
                    return PurchaseResult(
                        False, "Набор повреждён: компонент недоступен.",
                        item=item,
                    )
                components.append(comp)
        else:
            owned = owned_item_ids(guild_id, user_id)
            if item_id in owned:
                return PurchaseResult(
                    False, "У вас уже есть этот товар.", item=item
                )
            components = [item]

        # Резервация предметов: pending sell/gift/purchase над
        # любым компонентом блокирует покупку — иначе recovery
        # завершённой продажи мог бы удалить свежевыданный предмет.
        from services.collection_service import pending_item_ops
        try:
            conflicts = await pending_item_ops(
                guild_id, {user_id},
                {c.id for c in components} | {item.id},
                ops_store=purchase_ops_store,
            )
        except Exception:  # noqa: BLE001
            logger.exception("purchase: pending ops check failed")
            return PurchaseResult(
                False,
                "Не удалось проверить статус операций — "
                "попробуйте позже.",
                item=item,
            )
        if conflicts:
            return PurchaseResult(
                False,
                "По этому предмету уже выполняется операция — "
                "дождитесь её завершения.",
                item=item,
            )

        price = item.price
        rep_price = rep_price_for_item(item)
        op_id = purchase_ops_store.new_op_id()
        await purchase_ops_store.create(
            op_id, guild_id, user_id, "purchase", item.id, price,
            payload={
                "components": [c.id for c in components],
                "bundle": bool(item.bundle),
            },
            rep_amount=rep_price,
        )

        charge = await purchase_ops_store.charge(
            op_id, guild_id, user_id, price, rep_amount=rep_price
        )
        if charge == "insufficient":
            return PurchaseResult(
                False,
                f"Недостаточно монет. Нужно: {price}.",
                item=item, insufficient=True, rep_price=rep_price,
            )
        if charge == "insufficient_rep":
            rep_bal = await rep_balance_store.get_balance(
                guild_id, user_id
            )
            return PurchaseResult(
                False,
                f"Недостаточно REP. Нужно: {rep_price}, "
                f"доступно: {rep_bal}.",
                item=item, insufficient=True, rep_price=rep_price,
            )
        if charge == "exists":
            return PurchaseResult(
                False, "Эта покупка уже обработана.", item=item,
                rep_price=rep_price,
            )
        if charge != "charged":
            return PurchaseResult(
                False, "Ошибка базы данных при списании.", item=item,
                rep_price=rep_price,
            )

        # Выдача. При ошибке — компенсируем ТОЛЬКО выданное этой
        # операцией и возвращаем деньги идемпотентно.
        granted: list[str] = []
        try:
            for comp in components:
                ok, why = await _grant_item(
                    guild_id, user_id, comp, guild
                )
                if not ok:
                    raise RuntimeError(why or "grant failed")
                granted.append(comp.id)
        except Exception as exc:
            for comp_id in granted:
                try:
                    await _revoke_grant(guild_id, user_id, comp_id, guild)
                except Exception:
                    logger.exception("revoke grant failed: %s", comp_id)
            res = await _refund_once(guild_id, user_id, price, op_id)
            if _refund_incomplete(res):
                await purchase_ops_store.set_status(
                    op_id, "unknown",
                    payload={"refund_pending": price, "rep_pending": res.get("rep_pending", 0)},
                )
            else:
                await _record_refund(op_id, res)
            shop_ops_store.record(
                guild_id=guild_id, user_id=user_id, kind="purchase",
                item_id=item.id, price=price, status="refunded",
                detail=str(exc)[:200], op_id=op_id,
            )
            return PurchaseResult(
                True,
                _refund_message(res, f"Выдача не удалась ({exc})."),
                item=item, refunded=True, rep_price=rep_price,
            )

        await purchase_ops_store.set_status(
            op_id, "done",
            payload={"granted": granted},
        )
        shop_ops_store.record(
            guild_id=guild_id, user_id=user_id, kind="purchase",
            item_id=item.id, price=price, status="done",
            detail=("bundle:" + ",".join(granted)) if len(granted) > 1 else "",
            op_id=op_id,
        )
        return PurchaseResult(
            True, "Покупка успешна.", item=item, granted=granted,
            rep_price=rep_price,
        )


async def _begin_op(
    kind: str, guild_id: int, user_id: int, item_id: str,
    price: int, payload: dict | None = None,
    rep_amount: int = 0,
) -> tuple[str, str]:
    """Создать durable-операцию и атомарно списать (монеты+REP).

    Возвращает (op_id, charge_result)."""
    op_id = purchase_ops_store.new_op_id()
    await purchase_ops_store.create(
        op_id, guild_id, user_id, kind, item_id, price,
        payload=payload or {}, rep_amount=rep_amount,
    )
    charge = await purchase_ops_store.charge(
        op_id, guild_id, user_id, price, rep_amount=rep_amount
    )
    return op_id, charge


async def _fail_charge(charge: str, price: int, rep_amount: int = 0,
                       guild_id: int = 0, user_id: int = 0):
    if charge == "insufficient":
        return False, f"Недостаточно монет. Нужно: {price}.", None
    if charge == "insufficient_rep":
        rep_bal = 0
        if guild_id and user_id:
            try:
                rep_bal = await rep_balance_store.get_balance(
                    guild_id, user_id
                )
            except Exception:
                rep_bal = 0
        return (
            False,
            f"Недостаточно REP. Нужно: {rep_amount}, доступно: {rep_bal}.",
            None,
        )
    if charge == "exists":
        return False, "Эта операция уже обработана.", None
    return False, "Ошибка базы данных.", None


async def _refund_op(
    op_id: str, guild_id: int, user_id: int, price: int
) -> dict[str, int]:
    res = await _refund_once(guild_id, user_id, price, op_id)
    if _refund_incomplete(res):
        await purchase_ops_store.set_status(
            op_id, "unknown",
            payload={
                "refund_pending": price,
                "rep_pending": res.get("rep_pending", 0),
            },
        )
    else:
        await _record_refund(op_id, res)
    return res


async def open_case_safe(
    guild_id: int, user_id: int, case_id: str, guild: discord.Guild | None
) -> dict:
    """Открыть кейс: durable charge → open_case(precharged) → done.

    При краше между charge и завершением recover_pending
    вернёт монеты."""
    from storage.case_store import case_store

    async with await _user_lock(guild_id, user_id):
        case = case_store.get_case(case_id)
        if case is None or not case.is_active:
            return {"type": "error", "value": "Кейс не найден"}
        rep_price = rep_price_for_amount(case.price)
        op_id, charge = await _begin_op(
            "case", guild_id, user_id, case_id, case.price,
            payload={"case_id": case_id}, rep_amount=rep_price,
        )
        if charge != "charged":
            if charge == "insufficient":
                return {"type": "error", "value": "Недостаточно монет"}
            if charge == "insufficient_rep":
                rep_bal = await rep_balance_store.get_balance(
                    guild_id, user_id
                )
                return {
                    "type": "error",
                    "value": (
                        f"Недостаточно REP. Нужно: {rep_price}, "
                        f"доступно: {rep_bal}."
                    ),
                }
            if charge == "exists":
                return {"type": "error", "value": "Операция уже обработана"}
            return {"type": "error", "value": "Ошибка базы данных"}
        async def _persist_reward(desc: dict) -> None:
            """Строго записать награду кейса в op ДО выдачи.

            merge_payload подтверждает запись в PG (с перепроверкой
            при потерянном ответе). При невозможности подтверждения
            бросает RewardPersistUncertain — награда НЕ выдаётся,
            операция остаётся charged: recovery разрешит её по
            факту наличия case_reward (довыдача ИЛИ refund,
            но не оба сразу)."""
            ok = await purchase_ops_store.merge_payload(
                op_id, {"case_reward": desc}
            )
            if not ok:
                raise RewardPersistUncertain(op_id)

        try:
            result = await case_store.open_case(
                guild_id, user_id, case_id, guild, precharged=True,
                grant_key=f"caseop:{op_id}",
                on_pending_reward=_persist_reward,
            )
        except RewardPersistUncertain:
            # Неопределённый исход записи награды: НЕ возвращаем
            # деньги и НЕ выдаём — recovery разрешит по case_reward.
            return {
                "type": "pending",
                "value": (
                    "Операция открытия кейса сохраняется — "
                    "результат будет доставлен автоматически."
                ),
            }
        except Exception as exc:
            res = await _refund_op(op_id, guild_id, user_id, case.price)
            return {
                "type": "error",
                "value": f"Ошибка: {exc}. " + _refund_message(res, ""),
            }
        if isinstance(result, dict) and result.get("type") == "error":
            res = await _refund_op(op_id, guild_id, user_id, case.price)
            result["value"] = (
                f"{result.get('value', 'Ошибка')}. "
                + _refund_message(res, "")
            )
            return result
        await purchase_ops_store.set_status(
            op_id, "done",
            payload={"result": str((result or {}).get("type", ""))},
        )
        shop_ops_store.record(
            guild_id=guild_id, user_id=user_id, kind="case",
            item_id=case_id, price=case.price, status="done",
            detail=str((result or {}).get("type", "")),
        )
        return result or {"type": "error", "value": "Нет результата"}


class RewardPersistUncertain(Exception):
    """Не удалось подтвердить запись case_reward в PostgreSQL.

    Награда не выдаётся, возврат не выполняется — операция
    остаётся charged и разрешается recover_pending по факту
    наличия case_reward в payload."""

    def __init__(self, op_id: str):
        super().__init__(f"case_reward persist unconfirmed op={op_id}")
        self.op_id = op_id


async def _recover_purchase_op(op: dict, bot) -> str:
    """Восстановить одну charged-операцию покупки. → статус."""
    gid, uid = int(op["guild_id"]), int(op["user_id"])
    guild = bot.get_guild(gid) if bot is not None else None

    async with await _user_lock(gid, uid):
        # Authoritative re-read ПОД блокировкой: live purchase
        # мог завершиться, пока recovery ждал lock — устаревший
        # snapshot не должен довыдавать/возвращать повторно.
        fresh = await purchase_ops_store.get(op["op_id"])
        if fresh is None:
            return "missing"
        if fresh.get("status") in ("done", "refunded", "failed", "review"):
            return fresh["status"]
        if fresh.get("status") not in PENDING_STATUSES:
            return str(fresh.get("status"))
        op = fresh
        payload = op.get("payload") or {}
        # Операция уже ушла в refund-ветку — никогда не выдавать повторно.
        if payload.get("refund_done"):
            await purchase_ops_store.settle_pending_refund(op)
            return "refunded"
        components = payload.get("components") or [op["item_id"]]
        owned = owned_item_ids(gid, uid)
        missing = [c for c in components if c not in owned]
        if not missing:
            await purchase_ops_store.set_status(op["op_id"], "done")
            return "done"
        # SESSION 10 safety gate: charged purchase для предметов
        # удалённых категорий (frames/colors) и бандлов с удалёнными
        # компонентами нельзя до-выдать «частично»: policy-denied
        # компонент не выдаётся _grant_item → операция навсегда
        # остаётся charged, а auto-refund полной цены при частичной
        # выдаче был бы необоснованным. Выводим в явный review —
        # решение за миграционным отчётом владельца.
        from services.collection_policy import item_allowed
        denied: list[str] = []
        unknown_comps: list[str] = []
        for cid in missing:
            comp = shop_store.get_item(cid)
            if comp is None:
                unknown_comps.append(cid)
            elif not item_allowed(comp):
                denied.append(cid)
        if denied:
            return await _mark_review(
                op, "removed_component:" + ",".join(denied[:5])
            )
        if unknown_comps:
            return await _mark_review(
                op, "component_not_in_catalog:" + ",".join(unknown_comps[:5])
            )
        # Довыдать недостающие компоненты (идемпотентно)
        granted_now: list[str] = []
        try:
            for cid in missing:
                comp = shop_store.get_item(cid)
                if comp is None:
                    continue
                ok, _ = await _grant_item(gid, uid, comp, guild)
                if ok:
                    granted_now.append(cid)
        except Exception:
            logger.exception("recovery grant failed op=%s", op["op_id"])
            for cid in granted_now:
                try:
                    await _revoke_grant(gid, uid, cid, guild)
                except Exception:
                    pass
            res = await _refund_once(gid, uid, op["price"], op["op_id"])
            if _refund_incomplete(res):
                await purchase_ops_store.set_status(
                    op["op_id"], "unknown",
                    payload={"refund_pending": op["price"], "rep_pending": res.get("rep_pending", 0)},
                )
                return "unknown"
            await _record_refund(op["op_id"], res)
            return "refunded"
        owned = owned_item_ids(gid, uid)
        still = [c for c in components if c not in owned]
        if still:
            # Не смогли выдать (напр. нет guild для роли) — charged, повторим позже
            return "charged"
        await purchase_ops_store.set_status(op["op_id"], "done")
        return "done"


async def _restore_sell_role(guild, user_id: int, role_id: int) -> bool:
    """Вернуть Discord-роль после прерванной продажи.

    True — роль подтверждённо на месте (уже была либо успешно
    возвращена и проверена повторным fetch). False — исход
    неизвестен, op остаётся на ручное разрешение.
    """
    try:
        import discord
        role = guild.get_role(role_id)
        if role is None:
            return True  # роль удалена с сервера — возвращать нечего
        try:
            member = await guild.fetch_member(user_id)
        except discord.NotFound:
            return True  # пользователя нет на сервере — роль отсутствует
        if any(r.id == role_id for r in member.roles):
            return True
        await member.add_roles(role)
        member = await guild.fetch_member(user_id)
        return any(r.id == role_id for r in member.roles)
    except Exception:  # noqa: BLE001
        logger.exception("sell recovery: role restore failed")
        return False


async def _recover_sell_precheck(op: dict, bot=None) -> str:
    """Продажа прервана ДО маркера ready — preliminary checks.

    ready не выставлен → начисление и удаление предмета НЕ
    разрешены: это прерванная подготовка, а не подтверждённая
    продажа. Различаем фактическое состояние Discord-роли,
    чтобы не оставить противоречие «роль снята, предмет цел,
    денег нет», и не начислить/не удалить ничего.
    """
    gid, uid = op["guild_id"], op["user_id"]
    op_id = op["op_id"]
    payload = op.get("payload") or {}

    role_id = payload.get("role_id")
    if payload.get("item_type") != "role" or not role_id:
        # Не role-предмет: мутаций до ready не бывает.
        await purchase_ops_store.set_status(
            op_id, "failed",
            payload={"reason": "prechecks_not_completed"},
        )
        return "failed"

    guild = bot.get_guild(gid) if bot is not None else None
    if guild is None:
        # Discord недоступен — оставляем на повторную проверку.
        return "reserved"

    try:
        from cogs.sell import _role_absent_state
        state = await _role_absent_state(
            guild, uid, int(role_id), attempt_remove=False
        )
    except Exception:  # noqa: BLE001
        logger.exception("sell precheck: role state failed op=%s", op_id)
        return "reserved"

    if state == "unknown":
        # Исход Discord API не подтверждён — не решаем за
        # пользователя, повторим при следующем recovery.
        return "reserved"

    if payload.get("role_present_before") and state == "absent":
        # Снятие роли выполнялось, но продажа прервана до ready:
        # возвращаем роль best-effort — предмет и деньги не тронуты.
        if await _restore_sell_role(guild, uid, int(role_id)):
            await purchase_ops_store.set_status(
                op_id, "failed",
                payload={"reason": "aborted_role_removed",
                         "role_restored": True},
            )
            return "failed"
        await purchase_ops_store.set_status(
            op_id, "unknown",
            payload={"reason": "role_restore_unconfirmed"},
        )
        return "unknown"

    # Роль на месте либо изначально отсутствовала — мутаций нет.
    await purchase_ops_store.set_status(
        op_id, "failed",
        payload={"reason": "prechecks_not_completed",
                 "role_state": state},
    )
    return "failed"


async def _recover_sell_op(op: dict, bot=None) -> str:
    """Восстановить sell-операцию (продажа предмета за монеты).

    Общий locking contract с live sell_item: ``_user_lock(gid, uid)``,
    после блокировки op перечитывается из authoritative store —
    устаревший snapshot и терминальные статусы не обрабатываются.

    Порядок live-потока: op(reserved) → preliminary checks
    (баланс-headroom, снятие роли) → durable маркер ready →
    credit (sellop:{op_id}) → marker charged{credited} →
    remove item → verify absence → done.

    Без маркера ready операция — прерванная ПОДГОТОВКА: ни
    начисления, ни удаления. С маркером ready — подтверждённая
    продажа, recovery идемпотентно доводит любой прерванный шаг.
    Частичная выплата (MAX_BALANCE) — обязательство
    refund_pending, досчитывается settle_sell_credit
    (sellopp:{op_id}:{n} топ-апы), предмет не удаляется до
    ПОЛНОГО кредита.
    """
    gid, uid = int(op["guild_id"]), int(op["user_id"])
    op_id = op["op_id"]

    async with await _user_lock(gid, uid):
        # Authoritative re-read ПОД блокировкой: live sell мог
        # завершиться, пока recovery ждал lock.
        fresh = await purchase_ops_store.get(op_id)
        if fresh is None:
            return "missing"
        status = fresh.get("status")
        if status in ("done", "refunded", "failed", "review"):
            return status
        if status not in PENDING_STATUSES:
            return str(status)
        op = fresh
        payload = op.get("payload") or {}
        price = int(op.get("price") or 0)

        if not payload.get("ready") and status != "charged":
            return await _recover_sell_precheck(op, bot)

        # Продажа подтверждена (ready/charged): сначала досчитать
        # возможный долг частичной выплаты, затем — только при
        # ПОЛНОМ кредите — снимать роль и удалять предмет.
        from services.collection_service import settle_sell_credit
        debt = await settle_sell_credit(op)
        if debt > 0:
            logger.warning(
                "sell op %s: credit debt %s/%s remains — stays charged",
                op_id, debt, price,
            )
            return "charged"

        # credited должен быть подтверждён ПОЛНОЙ суммой: частичная
        # выплата (MAX_BALANCE) — не «кредитовано», иначе предмет
        # удалился бы без полной оплаты.
        if payload.get("credited") != price:
            # settle_sell_credit уже гарантировал долг=0 → полный
            # кредит подтверждён; фиксируем итоговый маркер.
            await purchase_ops_store.transition(
                op_id, ("reserved", "charged", "unknown"), "charged",
                payload={"credited": price},
            )

        # Для role-предметов: ФАКТИЧЕСКОЕ отсутствие Discord-роли —
        # обязательное условие done. Проверяем через Discord API,
        # при наличии роли пробуем снять и перепроверяем.
        # 'absent' → можно завершать; 'present'/'unknown' → op
        # остаётся charged и будет повторён следующим recovery.
        # Начисление монет при этом НЕ повторяется (грант
        # sellop:{op_id} идемпотентен), предмет НЕ удаляется.
        role_id = payload.get("role_id")
        if role_id:
            if bot is None:
                # Нет Discord-клиента — состояние роли проверить
                # невозможно, done ставить нельзя.
                logger.warning(
                    "sell recovery: no bot for role check op=%s", op_id)
                return "charged"
            guild = bot.get_guild(gid)
            if guild is None:
                logger.warning(
                    "sell recovery: guild %s unavailable op=%s",
                    gid, op_id)
                return "charged"
            try:
                from cogs.sell import _role_absent_state
                role_state = await _role_absent_state(
                    guild, uid, int(role_id)
                )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "sell recovery: role check failed op=%s", op_id)
                return "charged"
            if role_state != "absent":
                logger.warning(
                    "sell recovery: role %s state=%s op=%s — "
                    "stays charged", role_id, role_state, op_id)
                return "charged"

        # Удалить предмет, если он ещё в инвентаре — и ПОДТВЕРДИТЬ
        # фактическое отсутствие перед done: без подтверждения op
        # остаётся charged и будет повторён следующим sweep'ом.
        item_id = op.get("item_id")
        if item_id:
            try:
                cosmetics = inventory_store.get_player_inventory(gid, uid)
                if any(c.item_id == item_id for c in cosmetics):
                    inventory_store.remove_cosmetic(gid, uid, item_id)
                cosmetics = inventory_store.get_player_inventory(gid, uid)
                if any(c.item_id == item_id for c in cosmetics):
                    logger.error(
                        "sell recovery: item %s still in inventory "
                        "op=%s — stays charged", item_id, op_id)
                    return "charged"
            except Exception:  # noqa: BLE001
                logger.exception("sell recovery: remove item failed %s", op_id)
                return "charged"

        ok = await purchase_ops_store.transition(
            op_id, ("charged", "unknown", "reserved"), "done"
        )
        return "done" if ok else "charged"


def case_grant_key(op_id: str, suffix: str = "") -> str:
    """Единая генерация идемпотентного ключа гранта кейса.

    Первичная выдача (case_store.open_case, grant_key=f"caseop:{op_id}")
    и recovery (_complete_case_reward) обязаны использовать
    ОДИНАКОВЫЙ ключ: caseop:{op_id}[:suffix]."""
    return f"caseop:{op_id}{suffix}"


async def _complete_case_reward(op: dict, desc: dict) -> bool:
    """Идемпотентно довести сохранённую награду кейса до конца.

    Возвращает True при успехе. Гранты используют тот же ключ,
    что и исходная выдача — повторный вызов после потерянного
    ответа не дублирует начисление.
    """
    from storage.user_balance_store import user_balance_store

    gid, uid = op["guild_id"], op["user_id"]
    kind = desc.get("kind")
    if kind == "nothing":
        return True
    if kind == "coins":
        amount = int(desc.get("amount") or 0)
        if amount <= 0:
            return True
        # Полный ключ из desc (новые операции) либо сборка из
        # key_suffix (операции, сохранённые до введения gkey).
        grant_key = desc.get("gkey") or case_grant_key(
            op["op_id"], str(desc.get("key_suffix") or "")
        )
        await user_balance_store.add_balance_once(
            gid, uid, amount, grant_key
        )
        return True
    if kind == "item":
        item_id = desc.get("item_id")
        if not item_id:
            return False
        if item_id in owned_item_ids(gid, uid):
            return True
        item = shop_store.get_item(item_id)
        if item is None:
            return False
        from services.collection_policy import item_allowed
        if not item_allowed(item):
            # Награда выведена из каталога — выдача невозможна,
            # операция безопасно вернётся в refund.
            return False
        from models.shop_item import PlayerCosmetic
        return inventory_store.add_cosmetic(PlayerCosmetic(
            guild_id=gid, user_id=uid, item_id=item_id, equipped=False,
        ))
    return False


async def _recover_case_op(op: dict) -> str:
    """Восстановить case-операцию.

    Если награда была зафиксирована в payload (case_reward записан
    ДО выдачи) — доводим её до конца идемпотентно. Иначе награда
    не выдавалась — безопасный refund обеих валют.

    Общий locking contract: ``_user_lock(gid, uid)`` + перечитывание
    op из authoritative store под блокировкой.
    """
    gid, uid = int(op["guild_id"]), int(op["user_id"])
    async with await _user_lock(gid, uid):
        fresh = await purchase_ops_store.get(op["op_id"])
        if fresh is None:
            return "missing"
        if fresh.get("status") in ("done", "refunded", "failed", "review"):
            return fresh["status"]
        if fresh.get("status") not in PENDING_STATUSES:
            return str(fresh.get("status"))
        op = fresh
        payload = op.get("payload") or {}
        return await _recover_case_op_inner(op)


async def _recover_case_op_inner(op: dict) -> str:
    gid, uid = int(op["guild_id"]), int(op["user_id"])
    payload = op.get("payload") or {}
    if payload.get("refund_done"):
        await purchase_ops_store.settle_pending_refund(op)
        return "refunded"
    reward = payload.get("case_reward")
    if isinstance(reward, dict) and reward.get("kind"):
        try:
            ok = await _complete_case_reward(op, reward)
        except Exception:
            # Неопределённый исход гранта (ответ PG мог потеряться
            # после COMMIT) — НЕ возвращаем деньги: остаёмся
            # charged, recovery повторит идемпотентную выдачу.
            logger.exception("case reward completion failed op=%s", op["op_id"])
            return "charged"
        if ok:
            await purchase_ops_store.set_status(
                op["op_id"], "done",
                payload={"result": "recovered_reward"},
            )
            return "done"
        # kind не поддержан/награда невозможна — выдачи не было,
        # безопасный refund обеих валют.
    res = await _refund_once(gid, uid, op["price"], op["op_id"])
    if _refund_incomplete(res):
        await purchase_ops_store.set_status(
            op["op_id"], "unknown",
            payload={"refund_pending": op["price"], "rep_pending": res.get("rep_pending", 0)},
        )
        return "unknown"
    await _record_refund(op["op_id"], res)
    return "refunded"


# ------------------------------------------- removed-system op drain
#
# Виды операций удалённых систем (pet/egg/wardrobe), оставшиеся в
# shop_purchase_ops после SESSION 10. Модули pet_store/wardrobe_store
# удалены, поэтому проверка владения — read-only по PG-таблице pets
# и JSON-файлу data/wardrobes.json. Никаких записей в пользовательские
# данные: только чтение для классификации charged-операции.

_REMOVED_OP_KINDS = frozenset({"pet", "egg", "wardrobe"})


async def _pet_grant_confirmed(
    uid: int, pet_type: str | None, since_epoch: float
) -> bool | None:
    """True — питомок, соответствующий ЭТОЙ покупке, есть в pets.

    Доказательство исполнения: владелец + pet_type (если известен
    из payload/item_id) + created_at не раньше операции. Любой
    питомец владельца НЕ считается доказательством — питомец мог
    быть куплен раньше или позже. None — БД недоступна (transient,
    операция остаётся charged для retry)."""
    try:
        from storage.db import get_pool
        pool = await get_pool()
        if pet_type:
            row = await pool.fetchrow(
                "SELECT 1 FROM pets WHERE (owner_1_id = $1 OR owner_2_id = $1) "
                "AND pet_type = $2 AND created_at >= to_timestamp($3) LIMIT 1",
                uid, pet_type, float(since_epoch),
            )
        else:
            # pet_type неизвестен (старые операции) — допускаем
            # любого питомца, созданного после операции.
            row = await pool.fetchrow(
                "SELECT 1 FROM pets WHERE (owner_1_id = $1 OR owner_2_id = $1) "
                "AND created_at >= to_timestamp($2) LIMIT 1",
                uid, float(since_epoch),
            )
        return row is not None
    except Exception:
        logger.exception("removed-op drain: pets lookup failed")
        return None


def _wardrobe_item_owned(
    gid: int, uid: int, item_id: int | None
) -> bool | None:
    """Read-only проверка data/wardrobes.json.

    None — файл отсутствует/нечитаем: это НЕ доказательство
    отсутствия выдачи (файл мог быть перемещён/повреждён) —
    операция уходит в review, а не в refund."""
    if item_id is None:
        return False
    try:
        import json
        from config import DATA_DIR
        path = DATA_DIR / "wardrobes.json"
        if not path.exists():
            logger.warning(
                "removed-op drain: wardrobes.json absent — "
                "cannot prove grant absence"
            )
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        wardrobe = data.get(f"{gid}:{uid}", {})
        return str(item_id) in wardrobe
    except Exception:
        logger.exception("removed-op drain: wardrobes.json unreadable")
        return None


async def _mark_review(op: dict, reason: str) -> str:
    """Явное состояние migration review: операция выведена из
    авто-recovery, решение — за миграционным отчётом владельца."""
    await purchase_ops_store.set_status(
        op["op_id"], "review",
        payload={"review_reason": reason},
    )
    logger.warning(
        "shop ops migration review: op=%s kind=%s reason=%s",
        op["op_id"], op["kind"], reason,
    )
    return "review"


async def _recover_removed_op(op: dict) -> str:
    """Drain-совместимый recovery для операций удалённых систем.

    pet: грант подтверждается питомцем с совпадающим pet_type,
    владельцем и created_at >= операции. egg: 'nothing' — легитимный
    done; иначе любой питомец, созданный после операции.
    wardrobe: item_id в wardrobes.json.
    Подтверждённая выдача → done (деньги НЕ возвращаются повторно).
    Опровергнутая → идемпотентный refund. Неопределённая → review.
    """
    gid, uid = int(op["guild_id"]), int(op["user_id"])
    async with await _user_lock(gid, uid):
        fresh = await purchase_ops_store.get(op["op_id"])
        if fresh is None:
            return "missing"
        if fresh.get("status") in ("done", "refunded", "failed", "review"):
            return fresh["status"]
        if fresh.get("status") not in PENDING_STATUSES:
            return str(fresh.get("status"))
        op = fresh
        payload = op.get("payload") or {}
        if payload.get("refund_done"):
            await purchase_ops_store.settle_pending_refund(op)
            return "refunded"
        return await _recover_removed_op_inner(op)


async def _recover_removed_op_inner(op: dict) -> str:
    gid, uid = int(op["guild_id"]), int(op["user_id"])
    payload = op.get("payload") or {}

    kind = op["kind"]
    since = float(op.get("created_at") or 0)
    granted: bool | None = None
    review_reason: str | None = None
    if kind == "pet":
        pet_type = payload.get("pet_type") or op["item_id"] or None
        granted = await _pet_grant_confirmed(uid, pet_type, since)
    elif kind == "egg":
        if payload.get("egg_result") == "nothing":
            granted = True  # легитимный исход «ничего не выпало»
        else:
            granted = await _pet_grant_confirmed(uid, None, since)
    elif kind == "wardrobe":
        try:
            ff_item = int(payload.get("ff_item") or op["item_id"])
        except (TypeError, ValueError):
            ff_item = None
        granted = _wardrobe_item_owned(gid, uid, ff_item)
        if granted is None:
            review_reason = "wardrobe_evidence_unavailable"

    if granted is None:
        if review_reason:
            return await _mark_review(op, review_reason)
        # Транзиентный сбой (PG недоступна) — оставляем charged
        # для следующего прохода recovery.
        return "charged"
    if granted:
        await purchase_ops_store.set_status(
            op["op_id"], "done",
            payload={"result": "drained_removed_system"},
        )
        return "done"
    res = await _refund_once(gid, uid, op["price"], op["op_id"])
    if _refund_incomplete(res):
        await purchase_ops_store.set_status(
            op["op_id"], "unknown",
            payload={"refund_pending": op["price"],
                     "rep_pending": res.get("rep_pending", 0)},
        )
        return "unknown"
    await _record_refund(op["op_id"], res)
    return "refunded"


# ------------------------------------------------------------- sweeper

_sweep_lock = asyncio.Lock()


async def settle_refund_debts(page_size: int = 200) -> int:
    """Обработать ВСЕ операции с refund-задолженностью (монеты+REP).

    Курсорная пагинация: обработанные операции исчезают из выборки,
    курсор по (created_at, op_id) не даёт пропустить записи.
    Когда settle подтверждает нулевую задолженность, операция
    'unknown' переводится в 'refunded' + refund_done — завершённые
    возвраты больше не крутятся в recovery.

    Защищена asyncio.Lock — параллельный запуск sweep'ей
    (recover_pending + periodic loop) исключён.
    Возвращает число обработанных операций.
    """
    if _sweep_lock.locked():
        return 0
    from services.migration_gate import (
        is_migration_op_kind,
        migration_ops_enabled,
    )

    gate_on = await migration_ops_enabled()
    async with _sweep_lock:
        settled = 0
        after = None
        while True:
            page = await purchase_ops_store.with_refund_debt(
                limit=page_size, after=after
            )
            if not page:
                break
            for op in page:
                try:
                    if not gate_on and is_migration_op_kind(op.get("kind")):
                        # Migration gate OFF: minigame_refund-долги
                        # не досчитываются — обязательство сохраняется
                        # до явного разрешения владельца.
                        continue
                    kind = op.get("kind")
                    if kind == "gift":
                        # giftref/giftrefp-контракт — shopref
                        # здесь был бы двойным возвратом.
                        from services.collection_service import (
                            settle_gift_refund,
                        )
                        remaining = await settle_gift_refund(op)
                    elif kind == "sell":
                        # refund_pending у sell = долг начисления
                        # выручки — sellop/sellopp-контракт.
                        from services.collection_service import (
                            settle_sell_credit,
                        )
                        remaining = await settle_sell_credit(op)
                    else:
                        remaining = await purchase_ops_store.settle_pending_refund(op)
                    if (
                        remaining <= 0
                        and op.get("status") == "unknown"
                        and kind != "sell"
                    ):
                        # sell: долг — это недоплата ВЫРУЧКИ, а не
                        # возврат покупателю. После обнуления долга
                        # op должен вернуться в _recover_sell_op и
                        # дойти до done (удаление предмета), а не
                        # закрыться refunded с предметом в инвентаре.
                        await purchase_ops_store.set_status(
                            op["op_id"], "refunded",
                            payload={"refund_done": True},
                        )
                    settled += 1
                except Exception:
                    logger.exception(
                        "pending refund settle failed op=%s",
                        op.get("op_id"),
                    )
            last = page[-1]
            after = (last.get("created_at", 0), last.get("op_id", ""))
            if len(page) < page_size:
                break
        return settled


async def recover_sell_pending(bot=None) -> int:
    """Периодический recovery ТОЛЬКО sell-операций (sweeper).

    reserved sell-op без маркера ready может ждать повторной
    проверки Discord-роли — recover_pending вызывается лишь на
    старте, поэтому sweeper обрабатывает sell отдельно, не
    трогая чужие in-flight операции других типов.
    Идемпотентно: повторный запуск безопасен.
    """
    ops = await purchase_ops_store.pending()
    resolved = 0
    for op in ops:
        kind = op.get("kind")
        if kind not in ("sell", "gift"):
            continue
        try:
            if kind == "gift":
                from services.collection_service import (
                    recover_gift_op,
                )
                await recover_gift_op(op)
            else:
                await _recover_sell_op(op, bot)
            resolved += 1
        except Exception:  # noqa: BLE001
            logger.exception(
                "sell/gift op recovery failed op=%s", op.get("op_id")
            )
    return resolved


async def recover_pending(bot=None) -> int:
    """Восстановить незавершённые durable-операции после рестарта.

    Вызывается из bot.on_ready. Возвращает число обработанных.
    """
    from services.migration_gate import (
        is_migration_op_kind,
        migration_ops_enabled,
    )

    gate_on = await migration_ops_enabled()
    ops = await purchase_ops_store.pending()
    resolved = 0
    for op in ops:
        try:
            status = op["status"]
            kind = op["kind"]
            if status == "reserved":
                if kind == "sell":
                    # У sell «зарезервировано» ≠ «ничего не произошло»:
                    # кредит мог закоммититься, а set_status(charged)
                    # потеряться. failed закрыл бы операцию с
                    # потерянным предметом и оставшимися монетами.
                    # _recover_sell_op идемпотентно определяет факт.
                    await _recover_sell_op(op, bot)
                else:
                    # charge() атомарен — reserved значит «денег
                    # не списано» для purchase/case/pet/egg/wardrobe.
                    await purchase_ops_store.set_status(
                        op["op_id"], "failed",
                        payload={"reason": "interrupted_before_charge"},
                    )
                resolved += 1
                continue
            if status == "unknown":
                if kind == "gift":
                    # У gift возврат комиссии идёт по ключу
                    # giftref:{op_id} — стандартный settle через
                    # shopref:{op_id} зачислил бы второй раз.
                    # recover_gift_op идемпотентно разрешает по
                    # фактическому расположению предмета.
                    from services.collection_service import (
                        recover_gift_op,
                    )
                    await recover_gift_op(op)
                    resolved += 1
                    continue
                if kind == "sell":
                    # У sell нет refund-задолженностей: стандартный
                    # settle→refunded закрыл бы op при предмете
                    # в инвентаре и частичном кредите. Идём в
                    # выделенный recovery — он различает
                    # confirmed/not_credited/partial/unknown.
                    await _recover_sell_op(op, bot)
                    resolved += 1
                    continue
                if kind == "nickname":
                    # Свой контур восстановления — не трогаем.
                    continue
                if is_migration_op_kind(kind) and not gate_on:
                    # Migration gate OFF: операции вида
                    # minigame_refund не сеттлятся автоматически —
                    # обязательство сохраняется до явного разрешения.
                    continue
                # settle вернёт 0 когда обе задолженности погашены;
                # тогда unknown → refunded (см. settle_refund_debts).
                remaining = await purchase_ops_store.settle_pending_refund(op)
                if remaining <= 0:
                    await purchase_ops_store.set_status(
                        op["op_id"], "refunded",
                        payload={"refund_done": True},
                    )
                    resolved += 1
                continue
            if status == "charged":
                kind = op["kind"]
                if kind == "purchase":
                    await _recover_purchase_op(op, bot)
                elif kind == "case":
                    await _recover_case_op(op)
                elif kind == "sell":
                    await _recover_sell_op(op, bot)
                elif kind == "gift":
                    # Collection 4.0: комиссия подарка списана
                    # durable-операцией; recovery сверяет
                    # фактическое расположение предмета.
                    from services.collection_service import (
                        recover_gift_op,
                    )
                    await recover_gift_op(op)
                elif kind == "nickname":
                    # Свой контур восстановления (nickname_ops_store
                    # + фактический ник в Discord) — generic
                    # recovery не трогает, иначе возможен refund
                    # при уже применённой смене ника.
                    pass
                elif kind in _REMOVED_OP_KINDS:
                    # Drain удалённых систем: read-only проверка
                    # факта выдачи, затем done/refund.
                    # P0 migration gate: при выключенном флаге
                    # операция остаётся charged — обязательство
                    # сохранено для миграционного отчёта.
                    if gate_on:
                        await _recover_removed_op(op)
                else:
                    # Неизвестный kind — не трогаем, оставляем
                    # charged для ручного разбора.
                    logger.warning(
                        "shop ops recovery: unknown kind=%s op=%s",
                        kind, op["op_id"],
                    )
                resolved += 1
        except Exception:
            logger.exception("shop ops recovery failed op=%s", op.get("op_id"))
    # Досчитать pending-возвраты у ВСЕХ операций с задолженностью
    try:
        await settle_refund_debts()
    except Exception:
        logger.exception("pending refund sweep failed")
    return resolved