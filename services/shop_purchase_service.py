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
from contextlib import AsyncExitStack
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
    # SESSION 21 financial UI contract: явное состояние результата.
    # "" — legacy/неустановлено (renderers трактуют как failed,
    # успех ТОЛЬКО при state=="confirmed"). Никогда не парсить
    # message для определения финансового статуса.
    state: str = ""      # confirmed|pending|refunded|failed|""
    op_id: str | None = None  # durable operation reference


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
) -> tuple[bool, str, str]:
    """Выдать один предмет. Возвращает (успех, деталь, outcome).

    outcome — tri-state записи инвентаря (WRITE_COMMITTED /
    WRITE_NOT_COMMITTED / WRITE_UNKNOWN / "" для role-only
    результата). ``ok=True`` — только при подтверждённой
    durable-мутации ИЛИ доказанном уже существующем предмете.

    Неопределённый исход (Discord-ответ потерян, запись unknown)
    возвращает ok=False с outcome=WRITE_UNKNOWN либо
    why="role_state_unknown" — вызывающий код ОБЯЗАН идти в
    reconciliation/recovery, а не в refund: выданное могло
    фактически произойти.
    """
    from services.collection_policy import item_allowed
    from storage.shop_store import (
        WRITE_COMMITTED, WRITE_NOT_COMMITTED, WRITE_UNKNOWN,
    )
    if not item_allowed(item):
        return False, "предмет недоступен", ""
    if item.item_type == "role":
        if not item.role_id or guild is None:
            return False, "нет role_id/guild", ""
        from utils.role_manager import apply_role
        success = await apply_role(guild, user_id, item.role_id)
        if not success:
            # apply_role=False неоднозначен: discord.HTTPException
            # мог прийти ПОСЛЕ фактического назначения. Проверяем
            # фактическое состояние роли — назначена → идём дальше
            # к записи инвентаря; неизвестно → uncertain.
            try:
                member = await guild.fetch_member(user_id)
                role = guild.get_role(int(item.role_id))
                if (
                    member is not None and role is not None
                    and any(r.id == role.id for r in member.roles)
                ):
                    success = True
            except Exception:  # noqa: BLE001
                return False, "role_state_unknown", WRITE_UNKNOWN
        if not success:
            return False, "не удалось назначить роль", ""
        res = inventory_store.add_cosmetic(PlayerCosmetic(
            guild_id=guild_id, user_id=user_id,
            item_id=item.id, equipped=True,
        ))
        if res == WRITE_COMMITTED:
            return True, "", WRITE_COMMITTED
        # Запись не подтверждена: проверяем факт — запись могла
        # уже существовать (повторная выдача) либо unknown-write
        # реально закоммитился.
        if any(
            c.item_id == item.id
            for c in inventory_store.get_player_inventory(
                guild_id, user_id
            )
        ):
            return True, "", WRITE_COMMITTED
        if res == WRITE_UNKNOWN:
            return False, "grant_uncertain", WRITE_UNKNOWN
        # not_committed: роль назначена, записи нет — это
        # восстанавливаемый исход (recovery довыдаст запись
        # идемпотентно), а НЕ случай для refund: удаление роли
        # best-effort могло бы не подтвердиться → роль + refund
        # одновременно. Возвращаем uncertain-семантику.
        return False, "grant_incomplete_retry", WRITE_UNKNOWN

    res = inventory_store.add_cosmetic(PlayerCosmetic(
        guild_id=guild_id, user_id=user_id,
        item_id=item.id, equipped=False,
    ))
    if res == WRITE_COMMITTED:
        return True, "", WRITE_COMMITTED
    if any(
        c.item_id == item.id
        for c in inventory_store.get_player_inventory(
            guild_id, user_id
        )
    ):
        return True, "", WRITE_COMMITTED
    if res == WRITE_UNKNOWN:
        return False, "grant_uncertain", WRITE_UNKNOWN
    return False, "inventory_write_failed", WRITE_NOT_COMMITTED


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
    CAS: только pending→refunded — ушедший вперёд статус
    (done/review) не перезаписывается.
    """
    await purchase_ops_store.transition(
        op_id, PENDING_STATUSES, "refunded",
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

        # Unified reservation contract: durable item_reservations
        # на КАЖДЫЙ компонент ДО charge/grant — атомарно с авторизацией
        # op (status='reserved' FOR UPDATE). Конфликт с активным
        # резервом sell/gift/robbery/case → op failed, денег нет.
        # SELECT-only pending_item_ops выше — лишь быстрый
        # pre-check; authoritative exclusion — здесь.
        from services.collection_service import (
            _ReservationConflict, _acquire_item_reservation,
            sync_item_reservation_for_op,
        )
        try:
            for comp in components:
                await _acquire_item_reservation(
                    op_id, guild_id, user_id, comp.id, "purchase",
                    payload={"component_of": item.id},
                    ops_store=purchase_ops_store,
                )
        except _ReservationConflict as exc:
            logger.info(
                "purchase reservation conflict op=%s: %s",
                op_id, exc)
            try:
                await purchase_ops_store.transition(
                    op_id, ("reserved",), "failed",
                    payload={"reason": "item_reserved"})
                await sync_item_reservation_for_op(op_id)
            except Exception:
                logger.exception(
                    "purchase: failed-op transition failed %s",
                    op_id)
            return PurchaseResult(
                False,
                "По этому предмету уже выполняется операция — "
                "дождитесь её завершения.",
                item=item,
            )
        except Exception:
            logger.exception(
                "purchase: reservation acquire failed op=%s",
                op_id)
            try:
                await purchase_ops_store.transition(
                    op_id, ("reserved",), "failed",
                    payload={"reason": "reservation_failed"})
                await sync_item_reservation_for_op(op_id)
            except Exception:
                logger.exception(
                    "purchase: failed-op transition failed %s",
                    op_id)
            return PurchaseResult(
                False,
                "Не удалось проверить статус операций — "
                "попробуйте позже.",
                item=item,
            )

        charge = await purchase_ops_store.charge(
            op_id, guild_id, user_id, price, rep_amount=rep_price
        )
        if charge != "charged":
            # charge() при insufficient* уже перевёл op в failed —
            # sync освобождает item_reservations немедленно,
            # предмет не остаётся заблокированным до sweeper'а.
            # Для exists/error/missing sync — безопасный no-op
            # либо release при failed-статусе.
            try:
                await sync_item_reservation_for_op(op_id)
            except Exception:
                logger.debug(
                    "purchase: reservation sync failed %s", op_id,
                    exc_info=True)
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
        # операцией и возвращаем деньги идемпотентно. Неопределённый
        # исход (unknown write, потерянный Discord-ответ, роль
        # назначена без подтверждённой записи) — БЕЗ refund/revoke:
        # op → unknown, recovery разрешит по фактическому состоянию.
        granted: list[str] = []
        try:
            for comp in components:
                ok, why, _wout = await _grant_item(
                    guild_id, user_id, comp, guild
                )
                if not ok:
                    if why in _GRANT_UNCERTAIN_WHY:
                        raise GrantUncertain(why or "grant uncertain")
                    raise RuntimeError(why or "grant failed")
                granted.append(comp.id)
        except GrantUncertain as exc:
            await purchase_ops_store.transition(
                op_id, ("charged", "unknown"), "unknown",
                payload={"grant_uncertain": str(exc)[:200]},
            )
            return PurchaseResult(
                True,
                "Выдача проверяется — операция завершится "
                "автоматически, повторно оплачивать не нужно.",
                item=item, rep_price=rep_price,
            )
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
            await sync_item_reservation_for_op(op_id)
            shop_ops_store.record(
                guild_id=guild_id, user_id=user_id, kind="purchase",
                item_id=item.id, price=price, status="refunded",
                detail=str(exc)[:200], op_id=op_id,
            )
            return PurchaseResult(
                True,
                _refund_message(res, f"Выдача не удалась ({exc})."),
                item=item, refunded=True, rep_price=rep_price,
                state="refunded", op_id=op_id,
            )

        confirmed = await purchase_ops_store.set_status_verified(
            op_id, "done",
            payload={"granted": granted},
        )
        if confirmed == "done":
            await sync_item_reservation_for_op(op_id)
            shop_ops_store.record(
                guild_id=guild_id, user_id=user_id, kind="purchase",
                item_id=item.id, price=price, status="done",
                detail=("bundle:" + ",".join(granted)) if len(granted) > 1 else "",
                op_id=op_id,
            )
            return PurchaseResult(
                True, "Покупка успешна.", item=item, granted=granted,
                rep_price=rep_price, state="confirmed", op_id=op_id,
            )
        # done не подтверждён (потерянный ответ/terminal-guard/PG
        # недоступен): гранты и списание уже закоммичены — НЕ
        # сообщаем успех и НЕ пишем done-журнал. Операция остаётся
        # в фактическом статусе, recovery доведёт её идемпотентно.
        # ok=False: pending — НЕ завершённая покупка.
        return PurchaseResult(
            False,
            "Выдача проверяется — операция завершится "
            "автоматически, повторно оплачивать не нужно.",
            item=item, granted=granted, rep_price=rep_price,
            state="pending", op_id=op_id,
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


async def _pending_case_op(
    guild_id: int, user_id: int, case_id: str
) -> tuple[str, str | None, str | None]:
    """Tri-state проверка незавершённой операции открытия кейса.

    Возвращает (state, op_id, op_status):
    - ``("none", None, None)`` — незавершённых операций нет;
    - ``("unresolved", op_id, status)`` — есть pending ИЛИ review
      операция (review ≠ pending: владение/награда не доказаны,
      автоматическое завершение не гарантировано);
    - ``("unavailable", None, None)`` — authoritative lookup
      недоступен (PG сконфигурирован, но запрос упал).

    ``unavailable`` ОБЯЗАН блокировать новую оплату: отсутствие
    доказательства «нет конфликта» ≠ отсутствие конфликта.
    JSON-fallback не используется как authority при настроенном
    PG — ``pending_for`` сам решает по ``_use_db``."""
    try:
        op = await purchase_ops_store.pending_for(
            int(guild_id), int(user_id), "case", str(case_id),
            include_review=True,
        )
    except Exception:
        logger.warning(
            "pending case op lookup unavailable guild=%s user=%s "
            "case=%s", guild_id, user_id, case_id, exc_info=True)
        return "unavailable", None, None
    if op is None:
        return "none", None, None
    return (
        "unresolved",
        str(op.get("op_id") or "") or None,
        str(op.get("status") or "") or None,
    )


async def open_case_safe(
    guild_id: int, user_id: int, case_id: str, guild: discord.Guild | None
) -> dict:
    """Открыть кейс: durable charge → open_case(precharged) → done.

    При краше между charge и завершением recover_pending
    вернёт монеты."""
    from storage.case_store import ItemGrantUncertain, case_store

    async with await _user_lock(guild_id, user_id):
        case = case_store.get_case(case_id)
        if case is None or not case.is_active:
            return {"type": "error", "value": "Кейс не найден"}
        # Cases 2.0: незавершённая операция открытия того же кейса
        # блокирует повторное открытие — иначе второй durable-op
        # списал бы монеты повторно. Недоступный lookup блокирует
        # оплату (fail closed): «не знаем» ≠ «конфликта нет».
        pstate, pop_id, pop_status = await _pending_case_op(
            guild_id, user_id, case_id)
        if pstate == "unavailable":
            return {
                "type": "error",
                "value": (
                    "Не удалось проверить статус операций — "
                    "попробуйте позже."
                ),
            }
        if pstate == "unresolved":
            review = pop_status == "review"
            return {
                "type": "pending",
                "value": (
                    "Операция этого кейса на ручной проверке — "
                    "автоматическое завершение не гарантировано."
                    if review else
                    "Открытие этого кейса уже выполняется — "
                    "дождитесь завершения операции."
                ),
                "op_id": pop_id,
                "op_status": pop_status,
                "review": review,
            }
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
            # Unified reservation contract: durable резерв
            # предметной награды ДО выдачи (primary path).
            # Конфликт/сбой → RewardPersistUncertain: op остаётся
            # charged, recovery доведёт выдачу или refund.
            if desc.get("kind") == "item" and desc.get("item_id"):
                try:
                    reserved = await _ensure_case_item_reservation(
                        {"op_id": op_id, "guild_id": guild_id,
                         "user_id": user_id},
                        str(desc["item_id"]),
                    )
                except Exception:
                    raise RewardPersistUncertain(op_id)
                if not reserved:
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
                "op_id": op_id,
            }
        except ItemGrantUncertain:
            # Запись предмета могла закоммититься: не сообщаем
            # успех и не возвращаем деньги — recovery по
            # case_reward проверит фактическое владение.
            return {
                "type": "pending",
                "value": (
                    "Операция открытия кейса сохраняется — "
                    "результат будет доставлен автоматически."
                ),
                "op_id": op_id,
            }
        except Exception as exc:
            res = await _refund_op(op_id, guild_id, user_id, case.price)
            from services.collection_service import (
                sync_item_reservation_for_op)
            await sync_item_reservation_for_op(op_id)
            return {
                "type": "error",
                "value": f"Ошибка: {exc}. " + _refund_message(res, ""),
            }
        if isinstance(result, dict) and result.get("type") == "error":
            res = await _refund_op(op_id, guild_id, user_id, case.price)
            from services.collection_service import (
                sync_item_reservation_for_op)
            await sync_item_reservation_for_op(op_id)
            result["value"] = (
                f"{result.get('value', 'Ошибка')}. "
                + _refund_message(res, "")
            )
            return result
        confirmed = await purchase_ops_store.set_status_verified(
            op_id, "done",
            payload={"result": str((result or {}).get("type", ""))},
        )
        if confirmed == "done":
            from services.collection_service import (
                sync_item_reservation_for_op)
            await sync_item_reservation_for_op(op_id)
            shop_ops_store.record(
                guild_id=guild_id, user_id=user_id, kind="case",
                item_id=case_id, price=case.price, status="done",
                detail=str((result or {}).get("type", "")),
            )
            if isinstance(result, dict):
                result["op_id"] = op_id
            return result or {"type": "error", "value": "Нет результата"}
        # done не подтверждён: награда кейса уже выдана durable-
        # путём — не сообщаем результат как финальный и не пишем
        # done-журнал; recovery завершит операцию по case_reward.
        return {
            "type": "pending",
            "value": (
                "Операция открытия кейса сохраняется — "
                "результат будет доставлен автоматически."
            ),
            "op_id": op_id,
        }


class RewardPersistUncertain(Exception):
    """Не удалось подтвердить запись case_reward в PostgreSQL.

    Награда не выдаётся, возврат не выполняется — операция
    остаётся charged и разрешается recover_pending по факту
    наличия case_reward в payload."""

    def __init__(self, op_id: str):
        super().__init__(f"case_reward persist unconfirmed op={op_id}")
        self.op_id = op_id


# Детали ошибок _grant_item, означающие НЕОПРЕДЕЛЁННЫЙ исход
# выдачи: часть цепочки (Discord-роль, inventory write) могла
# фактически выполниться — refund/revoke запрещены до
# reconciliation.
_GRANT_UNCERTAIN_WHY = frozenset({
    "role_state_unknown",
    "grant_incomplete_retry",
    "grant_uncertain",
})


class GrantUncertain(Exception):
    """Исход выдачи предмета НЕИЗВЕСТЕН.

    Выданное могло фактически произойти (unknown write, роль
    назначена при потерянном ответе) — автоматический refund
    или revoke создал бы рассинхрон «деньги + предмет».
    Операция переводится в unknown, recovery доводит
    идемпотентно по фактическому состоянию."""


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
            st = await purchase_ops_store.set_status_verified(
                op["op_id"], "done")
            # Счётчик recovery отражает только подтверждённый
            # терминальный статус — unconfirmed оставляет op
            # pending для следующего sweep.
            return st or "charged"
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
        # Довыдать недостающие компоненты (идемпотентно).
        # Неопределённый исход выдачи (unknown write, роль при
        # потерянном ответе) — НЕ revoke/refund: запись могла
        # закоммититься; op остаётся charged до следующего sweep.
        granted_now: list[str] = []
        try:
            for cid in missing:
                comp = shop_store.get_item(cid)
                if comp is None:
                    continue
                ok, why, _wout = await _grant_item(gid, uid, comp, guild)
                if ok:
                    granted_now.append(cid)
                elif why in _GRANT_UNCERTAIN_WHY:
                    return "charged"
        except Exception:
            logger.exception("recovery grant failed op=%s", op["op_id"])
            for cid in granted_now:
                try:
                    await _revoke_grant(gid, uid, cid, guild)
                except Exception:
                    pass
            res = await _refund_once(gid, uid, op["price"], op["op_id"])
            if _refund_incomplete(res):
                st = await purchase_ops_store.set_status_verified(
                    op["op_id"], "unknown",
                    payload={"refund_pending": op["price"], "rep_pending": res.get("rep_pending", 0)},
                )
                # «unknown» возвращаем только при подтверждении —
                # иначе op фактически charged, recovery повторит.
                return st or "charged"
            await _record_refund(op["op_id"], res)
            return "refunded"
        owned = owned_item_ids(gid, uid)
        still = [c for c in components if c not in owned]
        if still:
            # Не смогли выдать (напр. нет guild для роли) — charged, повторим позже
            return "charged"
        st = await purchase_ops_store.set_status_verified(
            op["op_id"], "done")
        return st or "charged"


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
        st = await purchase_ops_store.set_status_verified(
            op_id, "failed",
            payload={"reason": "prechecks_not_completed"},
        )
        return st or "reserved"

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
            st = await purchase_ops_store.set_status_verified(
                op_id, "failed",
                payload={"reason": "aborted_role_removed",
                         "role_restored": True},
            )
            return st or "reserved"
        st = await purchase_ops_store.set_status_verified(
            op_id, "unknown",
            payload={"reason": "role_restore_unconfirmed"},
        )
        return st or "reserved"

    # Роль на месте либо изначально отсутствовала — мутаций нет.
    st = await purchase_ops_store.set_status_verified(
        op_id, "failed",
        payload={"reason": "prechecks_not_completed",
                 "role_state": state},
    )
    return st or "reserved"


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
        # _user_lock уже захвачен — locked-вариант settle.
        from services.collection_service import (
            _settle_sell_credit_locked,
        )
        debt = await _settle_sell_credit_locked(op)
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

        # Удалить КОНКРЕТНЫЙ экземпляр предмета — только при
        # доказанной идентичности (iid из payload). Legacy-оп
        # без iid не может доказать, какой именно экземпляр
        # продан: автоматическое удаление любого предмета с тем
        # же item_id могло бы уничтожить повторно приобретённый —
        # консервативно manual review.
        item_id = op.get("item_id")
        if item_id:
            from storage.shop_store import (
                WRITE_NOT_COMMITTED,
            )
            if inventory_store.corrupt:
                # Нечитаемый инвентарь — НЕ «пустое доказанное
                # состояние»: удалять/завершать нельзя.
                logger.error(
                    "sell recovery: inventory corrupt op=%s — "
                    "stays charged", op_id)
                return "charged"
            payload_cos = payload.get("cosmetic") or {}
            item_iid = (
                payload.get("item_iid")
                or payload_cos.get("iid")
                or ""
            )
            if not item_iid:
                return await _mark_review(
                    op, "sell_item_identity_unknown"
                )
            try:
                cosmetics = inventory_store.get_player_inventory(gid, uid)
                ours = [
                    c for c in cosmetics
                    if c.item_id == item_id and c.iid == item_iid
                ]
                if ours:
                    outcome = inventory_store.remove_cosmetic(
                        gid, uid, item_id, iid=item_iid
                    )
                    if outcome == WRITE_NOT_COMMITTED:
                        # Запись доказанно не выполнена — повторим.
                        return "charged"
                # committed/unknown либо экземпляр уже отсутствует:
                # проверяем ФАКТ по свежему чтению (unknown-write
                # мог закоммититься — get_player_inventory
                # подхватывает изменившийся файл).
                if inventory_store.corrupt:
                    return "charged"
                cosmetics = inventory_store.get_player_inventory(gid, uid)
                if inventory_store.corrupt:
                    return "charged"
                if any(
                    c.item_id == item_id and c.iid == item_iid
                    for c in cosmetics
                ):
                    logger.error(
                        "sell recovery: item %s (iid=%s) still in "
                        "inventory op=%s — stays charged",
                        item_id, item_iid, op_id)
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


async def _ensure_case_item_reservation(
    op: dict, item_id: str
) -> bool:
    """Зарезервировать item_id кейс-награды в item_reservations.

    rid детерминирован (``{op_id}:reward:{item_id}``) — повторный
    вызов из primary path и recovery идемпотентен. True — резерв
    наш/создан; False — активный резерв ДРУГОЙ операции
    (конфликт → выдача отклоняется, op разрешится refund-веткой).
    """
    if not getattr(purchase_ops_store, "_use_db", True):
        return True
    from storage import item_reservations as itemres
    from storage.db import get_pool
    from storage.economy_ledger import ensure_schema

    op_id = op["op_id"]
    rid = f"{op_id}:reward:{item_id}"
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await ensure_schema(conn)
            existing = await itemres.get_by_rid(conn, rid)
            if existing is not None:
                return True
            try:
                # savepoint: UniqueViolation конфликта не роняет tx
                async with conn.transaction():
                    await itemres.reserve(
                        conn, op_id=op_id,
                        guild_id=int(op["guild_id"]),
                        user_id=int(op["user_id"]),
                        item_id=item_id, kind="case", rid=rid,
                        payload={"phase": "case_reward"})
            except Exception:
                return False
    return True


async def _complete_case_reward(op: dict, desc: dict) -> str:
    """Идемпотентно довести сохранённую награду кейса до конца.

    Возвращает WriteOutcome ("committed"/"not_committed"/
    "unknown"): unknown — запись могла закоммититься, вызывающий
    НЕ должен делать refund — op остаётся charged до retry.
    Гранты используют тот же ключ, что и исходная выдача —
    повторный вызов после потерянного ответа не дублирует
    начисление.
    """
    from storage.shop_store import WRITE_COMMITTED
    from storage.user_balance_store import user_balance_store

    gid, uid = op["guild_id"], op["user_id"]
    kind = desc.get("kind")
    if kind == "nothing":
        return WRITE_COMMITTED
    if kind == "coins":
        amount = int(desc.get("amount") or 0)
        if amount <= 0:
            return WRITE_COMMITTED
        # Полный ключ из desc (новые операции) либо сборка из
        # key_suffix (операции, сохранённые до введения gkey).
        grant_key = desc.get("gkey") or case_grant_key(
            op["op_id"], str(desc.get("key_suffix") or "")
        )
        await user_balance_store.add_balance_once(
            gid, uid, amount, grant_key
        )
        return WRITE_COMMITTED
    if kind == "item":
        item_id = desc.get("item_id")
        if not item_id:
            return "not_committed"
        if item_id in owned_item_ids(gid, uid):
            return WRITE_COMMITTED
        item = shop_store.get_item(item_id)
        if item is None:
            return "not_committed"
        from services.collection_policy import item_allowed
        if not item_allowed(item):
            # Награда выведена из каталога — выдача невозможна,
            # операция безопасно вернётся в refund.
            return "not_committed"
        # Unified reservation contract: durable резерв награды
        # ДО grant — блокирует параллельные sell/gift/robbery
        # по этому item_id до подтверждения выдачи.
        try:
            if not await _ensure_case_item_reservation(op, item_id):
                logger.warning(
                    "case reward reservation conflict op=%s item=%s",
                    op["op_id"], item_id)
                return "not_committed"
        except Exception:
            logger.exception(
                "case reward reservation failed op=%s", op["op_id"])
            return "unknown"
        from models.shop_item import PlayerCosmetic
        return inventory_store.add_cosmetic(PlayerCosmetic(
            guild_id=gid, user_id=uid, item_id=item_id, equipped=False,
        ))
    return "not_committed"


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
            outcome = await _complete_case_reward(op, reward)
        except Exception:
            # Неопределённый исход гранта (ответ PG мог потеряться
            # после COMMIT) — НЕ возвращаем деньги: остаёмся
            # charged, recovery повторит идемпотентную выдачу.
            logger.exception("case reward completion failed op=%s", op["op_id"])
            return "charged"
        if outcome == "committed":
            st = await purchase_ops_store.set_status_verified(
                op["op_id"], "done",
                payload={"result": "recovered_reward"},
            )
            if st == "done":
                from services.collection_service import (
                    sync_item_reservation_for_op)
                await sync_item_reservation_for_op(op["op_id"])
                return "done"
            # done не подтверждён — не считаем операцию завершённой.
            return st or "charged"
        if outcome == "unknown":
            # Запись могла закоммититься — refund НЕ безопасен:
            # остаёмся charged, следующий sweep проверит факт.
            return "charged"
        # kind не поддержан/награда невозможна — выдачи не было,
        # безопасный refund обеих валют.
    res = await _refund_once(gid, uid, op["price"], op["op_id"])
    if _refund_incomplete(res):
        st = await purchase_ops_store.set_status_verified(
            op["op_id"], "unknown",
            payload={"refund_pending": op["price"], "rep_pending": res.get("rep_pending", 0)},
        )
        return st or "charged"
    await _record_refund(op["op_id"], res)
    from services.collection_service import (
        sync_item_reservation_for_op)
    await sync_item_reservation_for_op(op["op_id"])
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
    авто-recovery, решение — за миграционным отчётом владельца.

    CAS-переход из pending-статусов: терминальную операцию
    (done/refunded/failed/review) stale review не перезаписывает;
    failed transition логируется и НЕ считается успехом.
    """
    ok = await purchase_ops_store.transition(
        op["op_id"], PENDING_STATUSES, "review",
        payload={"review_reason": reason},
    )
    if ok:
        logger.warning(
            "shop ops migration review: op=%s kind=%s reason=%s",
            op["op_id"], op["kind"], reason,
        )
        return "review"
    fresh = await purchase_ops_store.get(op["op_id"])
    actual = (fresh or {}).get("status")
    logger.warning(
        "shop ops review transition not applied: op=%s "
        "kind=%s actual=%s reason=%s",
        op["op_id"], op["kind"], actual, reason,
    )
    return str(actual or "missing")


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
        st = await purchase_ops_store.set_status_verified(
            op["op_id"], "done",
            payload={"result": "drained_removed_system"},
        )
        return st or "charged"
    res = await _refund_once(gid, uid, op["price"], op["op_id"])
    if _refund_incomplete(res):
        st = await purchase_ops_store.set_status_verified(
            op["op_id"], "unknown",
            payload={"refund_pending": op["price"],
                     "rep_pending": res.get("rep_pending", 0)},
        )
        return st or "charged"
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
                    gid = int(op["guild_id"])
                    uid = int(op["user_id"])
                    payload0 = op.get("payload") or {}
                    # Общий locking contract для ВСЕХ settlement-
                    # entrypoints: locks в стабильном порядке
                    # (gift — обе стороны), затем authoritative
                    # re-read — snapshot из with_refund_debt мог
                    # устареть, пока мы ждали lock.
                    users = {uid}
                    if kind == "gift":
                        users |= {
                            int(u) for u in (
                                payload0.get("from_user"),
                                payload0.get("to_user"),
                            ) if u
                        }
                    locks = [
                        await _user_lock(gid, u) for u in sorted(users)
                    ]
                    async with AsyncExitStack() as stack:
                        for lock in locks:
                            await stack.enter_async_context(lock)
                        fresh = await purchase_ops_store.get(
                            op["op_id"]
                        )
                        if fresh is None:
                            continue
                        if fresh.get("kind") != kind:
                            continue
                        if fresh.get("status") in (
                            "done", "failed", "review",
                        ):
                            # Stale debt snapshot: терминальная
                            # операция не получает начислений.
                            continue
                        if (
                            fresh.get("status") == "refunded"
                            and kind in ("sell", "gift")
                        ):
                            # У sell/gift "refunded" — терминал их
                            # контрактов; у generic-операций долг
                            # (rep_pending/refund_pending) ещё может
                            # быть непогашенным и досчитывается.
                            continue
                        if kind == "gift":
                            # giftref/giftrefp-контракт — shopref
                            # здесь был бы двойным возвратом.
                            from services.collection_service import (
                                _settle_gift_refund_locked,
                            )
                            remaining = await _settle_gift_refund_locked(
                                fresh
                            )
                        elif kind == "sell":
                            # refund_pending у sell = долг начисления
                            # выручки — sellop/sellopp-контракт.
                            from services.collection_service import (
                                _settle_sell_credit_locked,
                            )
                            remaining = await _settle_sell_credit_locked(
                                fresh
                            )
                        else:
                            remaining = (
                                await purchase_ops_store
                                .settle_pending_refund(fresh)
                            )
                        if (
                            remaining <= 0
                            and fresh.get("status") == "unknown"
                            and kind != "sell"
                        ):
                            # sell: долг — это недоплата ВЫРУЧКИ, а не
                            # возврат покупателю. После обнуления долга
                            # op должен вернуться в _recover_sell_op и
                            # дойти до done (удаление предмета), а не
                            # закрыться refunded с предметом в инвентаре.
                            # CAS: только unknown→refunded, без
                            # перезаписи ушедшего вперёд статуса.
                            await purchase_ops_store.transition(
                                op["op_id"], ("unknown",), "refunded",
                                payload={"refund_done": True},
                            )
                        settled += 1
                except Exception:
                    logger.exception(
                        "pending refund settle failed op=%s",
                        op.get("op_id"),
                    )
                finally:
                    # item_reservations синхронизируется с
                    # авторитетным статусом op после любого
                    # settlement-перехода.
                    try:
                        from services.collection_service import (
                            sync_item_reservation_for_op,
                        )
                        await sync_item_reservation_for_op(
                            op.get("op_id"))
                    except Exception:  # noqa: BLE001
                        pass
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
        finally:
            try:
                from services.collection_service import (
                    sync_item_reservation_for_op,
                )
                await sync_item_reservation_for_op(op.get("op_id"))
            except Exception:  # noqa: BLE001
                pass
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
                    st = await _recover_sell_op(op, bot)
                    if st in ("done", "refunded", "failed", "review"):
                        resolved += 1
                # charge() атомарен — reserved значит «денег
                # не списано» для purchase/case/pet/egg/wardrobe.
                elif await purchase_ops_store.set_status_verified(
                    op["op_id"], "failed",
                    payload={"reason": "interrupted_before_charge"},
                ) in ("failed", "done", "refunded", "review"):
                    # Счётчик отражает только подтверждённый
                    # терминальный исход — unconfirmed op остаётся
                    # reserved и будет обработан следующим sweep.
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
                # Generic refund-долг (purchase/case/…): тот же
                # locking contract — user lock + authoritative
                # re-read + CAS, без обработки устаревшего snapshot.
                gid_r = int(op["guild_id"])
                uid_r = int(op["user_id"])
                async with await _user_lock(gid_r, uid_r):
                    fresh = await purchase_ops_store.get(op["op_id"])
                    if (
                        fresh is not None
                        and fresh.get("status") == "unknown"
                    ):
                        remaining = (
                            await purchase_ops_store
                            .settle_pending_refund(fresh)
                        )
                        if remaining <= 0 and await (
                            purchase_ops_store.transition(
                                op["op_id"], ("unknown",), "refunded",
                                payload={"refund_done": True},
                            )
                        ):
                            resolved += 1
                continue
            if status == "charged":
                kind = op["kind"]
                outcome: str | None = None
                if kind == "purchase":
                    outcome = await _recover_purchase_op(op, bot)
                elif kind == "case":
                    outcome = await _recover_case_op(op)
                elif kind == "sell":
                    outcome = await _recover_sell_op(op, bot)
                elif kind == "gift":
                    # Collection 4.0: комиссия подарка списана
                    # durable-операцией; recovery сверяет
                    # фактическое расположение предмета.
                    from services.collection_service import (
                        recover_gift_op,
                    )
                    outcome = await recover_gift_op(op)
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
                        outcome = await _recover_removed_op(op)
                else:
                    # Неизвестный kind — не трогаем, оставляем
                    # charged для ручного разбора.
                    logger.warning(
                        "shop ops recovery: unknown kind=%s op=%s",
                        kind, op["op_id"],
                    )
                # Счётчик отражает только подтверждённый
                # терминальный исход — «charged»/«reserved»/
                # «unknown» и не подтверждённые статусы операция
                # остаётся pending для следующего sweep.
                if outcome in ("done", "refunded", "failed", "review"):
                    resolved += 1
        except Exception:
            logger.exception("shop ops recovery failed op=%s", op.get("op_id"))
        finally:
            # item_reservations следует за авторитетным статусом
            # op: recovery мог перевести op в терминальный статус —
            # резерв обязан быть committed/released/review
            # синхронно, иначе предмет блокируется навсегда.
            try:
                from services.collection_service import (
                    sync_item_reservation_for_op,
                )
                await sync_item_reservation_for_op(op.get("op_id"))
            except Exception:  # noqa: BLE001
                logger.debug(
                    "reservation sync failed op=%s",
                    op.get("op_id"), exc_info=True)
    # Досчитать pending-возвраты у ВСЕХ операций с задолженностью
    try:
        await settle_refund_debts()
    except Exception:
        logger.exception("pending refund sweep failed")
    return resolved