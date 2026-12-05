"""Crime 3.0 — единый движок ограблений (Session 14).

Объединяет бывшие /rob (solo) и /robgroup (group) на уровне одного
robbery engine: два сценария — ``solo`` и ``group`` — проходят через
одну и ту же функцию settlement.

Сохранённые правила (без изменений):
- solo: шанс успеха 50%; минимум баланса грабителя > 100;
  кража 10–50% наличных жертвы, capped балансом грабителя;
  провал — штраф 10–50% от баланса жертвы, capped 70% баланса
  грабителя, уходит жертве; при успехе возможна кража предмета
  (50% шанс, если есть подходящие редкости; продажа за 30%);
  cooldown только при провале.
- group: лобби 120 сек, 2–6 участников, вход ≥30% баланса лидера;
  шанс = min(50 + 6%×(n−1), 90)%; групповой кап = средний баланс;
  доля делится поровну (floor); провал — круговая порука по тем же
  формулам; cooldown всем участникам при провале.
- Банковские средства (user_bank) ограблению недоступны — только
  наличные user_balance, как и раньше.
- Кулдаун: маркер = fail_time + COOLDOWN; активен пока
  now − marker < COOLDOWN. Сохранена фактическая длительность
  существовавшего кода (marker-семантика не менялась).

Усиления поверх legacy:
- состав банды фиксируется при старте штурма (frozen roster);
- исход и settlement считаются на авторитетном PG-состоянии
  (FOR UPDATE всех вовлечённых балансов в стабильном порядке);
- одна robbery session исполняется не более одного раза:
  ``economy_ops`` (kind='robbery', op_id=session_id) — durable
  idempotency anchor; повторный execute возвращает сохранённый
  результат без повторного списания.
- все движения монет и строки журнала — в одной транзакции.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger(__name__)

# --- константы правил (значения сохранены из legacy-кода) ---
COOLDOWN = timedelta(hours=2)
SOLO_MIN_BALANCE = 100          # нужно > 100 (строго)
GROUP_MIN_BALANCE = 100         # нужно > 100 (строго)
GROUP_MAX_MEMBERS = 6
GROUP_MIN_MEMBERS = 2
GROUP_LOBBY_SECONDS = 120
GROUP_ENTRY_BALANCE_PCT = 0.3   # вход ≥ 30% баланса лидера
GROUP_CHANCE_BASE = 50          # %
GROUP_CHANCE_STEP = 6           # % за участника после первого
GROUP_CHANCE_CAP = 90           # %
LOOT_PCT_MIN, LOOT_PCT_MAX = 0.1, 0.5
FAIL_PENALTY_CAP_PCT = 0.7      # доля от группового капа / баланса грабителя
ITEM_STEAL_CHANCE = 0.5
ITEM_SALE_RATE = 0.3
ITEM_RARITY_TIERS = (            # (min_balance, rarity_value)
    (200, "basic"),
    (500, "premium"),
    (1000, "elite"),
    (2000, "special"),
)


# ---------------------------------------------------------------------------
# Cooldowns — durable (PG robbery_cooldowns), сериализованные
# ---------------------------------------------------------------------------

_COOLDOWN_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _cd_now(now: datetime | None = None) -> datetime:
    """Aware UTC «сейчас». Naive-вход трактуется как UTC —
    cooldown-маркеры в PG (timestamptz) всегда aware."""
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


class RobberyCooldowns:
    """{(guild_id, user_id, scope): marker} — marker =
    fail_time + COOLDOWN, хранится в PG (``robbery_cooldowns``).

    Проверка: активен, пока ``now < marker + COOLDOWN`` (фактически
    2×COOLDOWN от момента провала — сохранено из legacy).
    ``scope`` = "solo" | "group" — legacy держал РАЗДЕЛЬНЫЕ
    cooldown-словари для /rob и /robgroup; разделение сохранено.

    Методы async: authoritative check+set выполняются внутри
    settlement-транзакции (см. ``_settle``) под row lock —
    сериализовано между конкурентными сессиями и переживает
    рестарт. In-memory ``_mem`` — только fallback для UX-precheck
    при недоступности PG; settlement от него не зависит.
    """

    def __init__(self) -> None:
        self._mem: dict[tuple[int, int, str], datetime] = {}

    async def _marker(self, guild_id: int, user_id: int,
                      scope: str) -> datetime | None:
        """Актуальный marker: PG → mem-fallback при сбое."""
        try:
            from storage.db import get_pool
            from storage.economy_ledger import ensure_schema
            pool = await get_pool()
            async with pool.acquire() as conn:
                await ensure_schema(conn)
                row = await conn.fetchrow(
                    "SELECT marker FROM robbery_cooldowns "
                    "WHERE guild_id = $1 AND user_id = $2 AND scope = $3",
                    int(guild_id), int(user_id), scope)
                if row is not None:
                    return row["marker"]
                return None
        except Exception:
            logger.debug("robbery cooldown PG read failed",
                         exc_info=True)
        return self._mem.get((int(guild_id), int(user_id), scope))

    async def check(self, guild_id: int, user_id: int,
                    scope: str = "solo",
                    now: datetime | None = None) -> tuple[bool, int]:
        """(на кулдауне?, секунд до конца)."""
        now = _cd_now(now)
        marker = await self._marker(guild_id, user_id, scope)
        if marker is None:
            return False, 0
        until = marker + COOLDOWN
        if until <= now:
            return False, 0
        return True, int((until - now).total_seconds())

    async def remaining_until(self, guild_id: int, user_id: int,
                              scope: str = "solo",
                              now: datetime | None = None) -> int:
        """Unix-ts, когда кулдаун закончится (для <t:...:R>)."""
        now = _cd_now(now)
        marker = await self._marker(guild_id, user_id, scope)
        if marker is None:
            return 0
        until = marker + COOLDOWN
        if until <= now:
            return 0
        return int(until.timestamp())

    async def mark(self, guild_id: int, user_id: int,
                   scope: str = "solo",
                   fail_time: datetime | None = None) -> None:
        """Поставить cooldown (UX/fallback; settlement ставит
        durable-маркер внутри своей tx)."""
        fail_time = _cd_now(fail_time)
        marker = fail_time + COOLDOWN
        self._mem[(int(guild_id), int(user_id), scope)] = marker
        try:
            from storage.db import get_pool
            from storage.economy_ledger import ensure_schema
            pool = await get_pool()
            async with pool.acquire() as conn:
                await ensure_schema(conn)
                await conn.execute(
                    """
                    INSERT INTO robbery_cooldowns
                        (guild_id, user_id, scope, marker, updated_at)
                    VALUES ($1, $2, $3, $4, now())
                    ON CONFLICT (guild_id, user_id, scope)
                    DO UPDATE SET marker = $4, updated_at = now()
                    """,
                    int(guild_id), int(user_id), scope, marker)
        except Exception:
            logger.debug("robbery cooldown PG write failed",
                         exc_info=True)

    async def clear(self) -> None:
        """Очистить (тесты): PG-строки и mem."""
        self._mem.clear()
        try:
            from storage.db import get_pool
            from storage.economy_ledger import ensure_schema
            pool = await get_pool()
            async with pool.acquire() as conn:
                await ensure_schema(conn)
                await conn.execute("DELETE FROM robbery_cooldowns")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Сессии
# ---------------------------------------------------------------------------

@dataclass
class RobberySession:
    session_id: str
    guild_id: int
    kind: str                     # "solo" | "group"
    leader_id: int                # инициатор (для solo == robber)
    victim_id: int
    victim_name: str = ""
    members: list[int] = field(default_factory=list)
    status: str = "lobby"         # lobby|settling|done|cancelled|expired
    created_at: float = field(default_factory=time.time)
    join_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock, repr=False)
    result: dict[str, Any] | None = None
    message_id: int = 0

    @property
    def member_count(self) -> int:
        return len(self.members)

    def is_expired(self, now: float | None = None) -> bool:
        now = now or time.time()
        if self.kind == "solo":
            return False  # solo-карточка не имела таймаута и раньше
        return (now - self.created_at) > GROUP_LOBBY_SECONDS + 30


class RobberyEngine:
    """Единый engine: создание сессий, roster, outcome, settlement."""

    def __init__(self) -> None:
        self.cooldowns = RobberyCooldowns()
        self.sessions: dict[str, RobberySession] = {}
        # Обратный индекс для views/legacy-реестра лобби.
        self.lobbies_by_message: dict[int, str] = {}

    # ---------------------------------------------------------- создание

    def create_solo(self, guild_id: int, robber_id: int,
                    victim_id: int, victim_name: str = "") -> RobberySession:
        sid = f"rob1:{uuid.uuid4().hex[:20]}"
        s = RobberySession(
            session_id=sid, guild_id=int(guild_id), kind="solo",
            leader_id=int(robber_id), victim_id=int(victim_id),
            victim_name=victim_name, members=[int(robber_id)],
            status="lobby")
        self.sessions[sid] = s
        return s

    def create_group(self, guild_id: int, leader_id: int,
                     victim_id: int, victim_name: str = ""
                     ) -> RobberySession:
        sid = f"robg:{uuid.uuid4().hex[:20]}"
        s = RobberySession(
            session_id=sid, guild_id=int(guild_id), kind="group",
            leader_id=int(leader_id), victim_id=int(victim_id),
            victim_name=victim_name, members=[int(leader_id)],
            status="lobby")
        self.sessions[sid] = s
        return s

    def get(self, session_id: str) -> RobberySession | None:
        return self.sessions.get(session_id)

    def drop(self, session_id: str) -> None:
        s = self.sessions.pop(session_id, None)
        if s is not None:
            self.lobbies_by_message.pop(s.message_id, None)

    # ---------------------------------------------------------- group roster

    async def join_group(self, session: RobberySession,
                         user_id: int,
                         *,
                         user_balance: int,
                         leader_balance: int,
                         now: datetime | None = None,
                         is_owner: bool = False) -> str | None:
        """Вступить в банду. Возвращает None при успехе, иначе текст
        причины отказа (для ephemeral-ответа)."""
        now = now or datetime.now()
        async with session.join_lock:
            if session.status != "lobby":
                return "Лобби уже завершено!"
            if session.is_expired():
                session.status = "expired"
                return "Время на сбор истекло!"
            if int(user_id) in session.members:
                return "Вы уже в банде!"
            if int(user_id) == session.victim_id:
                return "Нельзя участвовать в ограблении самого себя!"
            if session.member_count >= GROUP_MAX_MEMBERS:
                return "Банда полна (максимум 6 участников)!"

            # Cooldown участника (кроме владельца бота) — durable
            # PG-precheck; authoritative проверка повторяется внутри
            # settlement-транзакции.
            if not is_owner:
                on_cd, _ = await self.cooldowns.check(
                    session.guild_id, user_id,
                    scope=session.kind, now=now)
                if on_cd:
                    return "cooldown"

            required = int(leader_balance * GROUP_ENTRY_BALANCE_PCT)
            if user_balance < required:
                return (
                    f"Недостаточно средств! Требуется минимум "
                    f"{required} (30% от баланса лидера).")

            session.members.append(int(user_id))
            return None

    # ---------------------------------------------------------- outcome

    @staticmethod
    def success_chance(kind: str, member_count: int) -> float:
        if kind == "group":
            pct = min(
                GROUP_CHANCE_BASE
                + GROUP_CHANCE_STEP * (member_count - 1),
                GROUP_CHANCE_CAP)
            return pct / 100.0
        return 0.5

    @staticmethod
    async def _reserved_item_ids(guild_id: int, victim_id: int
                                 ) -> set[str]:
        """item_id с активной durable-резервацией (robbery/sell/...)
        — такой предмет нельзя выбирать для кражи."""
        try:
            from storage.db import get_pool
            pool = await get_pool()
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT item_id FROM item_reservations "
                    "WHERE guild_id = $1 AND user_id = $2 "
                    "AND status IN ('reserved', 'review')",
                    int(guild_id), int(victim_id))
                reserved = {r["item_id"] for r in rows}
                # In-flight продажи SESSION 15 (shop_operations):
                # предмет уже списан в финансовый контур sell —
                # кража параллельно дала бы двойное отчуждение.
                try:
                    srows = await conn.fetch(
                        "SELECT item_id FROM shop_operations "
                        "WHERE guild_id = $1 AND user_id = $2 "
                        "AND kind = 'sell' "
                        "AND status IN ('reserved', 'charged', 'unknown')",
                        int(guild_id), int(victim_id))
                    reserved.update(r["item_id"] for r in srows)
                except Exception:
                    # Таблица shop_operations может отсутствовать на
                    # старых БД до её ensure_schema — не блокируем
                    # кражу из-за read-only проверки чужого контура.
                    logger.debug("shop_operations read failed",
                                 exc_info=True)
                return reserved
        except Exception:
            # PG недоступен → settlement всё равно упадёт в tx;
            # здесь консервативно считаем, что резервов нет.
            return set()

    @staticmethod
    async def _stealable_items(guild_id: int, victim_id: int,
                               balance_for_tiers: int
                               ) -> list[tuple[Any, Any]]:
        """(item, cosmetic) жертвы, доступные грабителю.

        Фильтры (P0.4):
        - rarity-порог по балансу грабителя — как legacy;
        - ``collection_policy.item_allowed`` — retired/удалённые
          категории (pets, wardrobe, frames, colors, bundles с
          ними) не крадутся и не монетизируются;
        - только ``item_type == 'cosmetic'`` (icon/tag): у role/
          service/case предметов есть Discord grants и эффекты,
          которые JSON-удаление инвентаря не отзывает — их кража
          давала бы монеты без изъятия реального benefit;
        - ``is_active`` — скрытые/retired товары не участвуют;
        - предмет с активной item_reservation исключается.
        """
        from models.shop_item import CosmeticRarity
        from services.collection_policy import item_allowed
        from storage.shop_store import inventory_store, shop_store

        rarity_by_tier = {
            "basic": CosmeticRarity.BASIC,
            "premium": CosmeticRarity.PREMIUM,
            "elite": CosmeticRarity.ELITE,
            "special": CosmeticRarity.SPECIAL,
        }
        available = {
            rarity_by_tier[name]
            for min_bal, name in ITEM_RARITY_TIERS
            if balance_for_tiers >= min_bal
        }
        reserved = await RobberyEngine._reserved_item_ids(
            guild_id, victim_id)
        out = []
        try:
            inventory = inventory_store.get_player_inventory(
                guild_id, victim_id)
        except Exception:
            return out
        for cosmetic in inventory:
            if cosmetic.item_id in reserved:
                continue
            item = shop_store.get_item(cosmetic.item_id)
            if item is None or not item_allowed(item):
                continue
            if getattr(item, "item_type", "") != "cosmetic":
                continue
            if not getattr(item, "is_active", True):
                continue
            if item.rarity in available:
                out.append((item, cosmetic))
        return out

    # ---------------------------------------------------------- settlement

    async def execute(
        self,
        session: RobberySession,
        *,
        actor_id: int,
        is_owner: bool = False,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Зафиксировать состав и исполнить ограбление.

        Идемпотентно: повторный вызов по завершённой сессии вернёт
        session.result без повторного списания. Для group — только
        лидер, минимум 2 участника. Cooldown проверяется для всех
        участников до фиксации состава.
        """
        rng = rng or random
        now = datetime.now()

        if session.status == "done" and session.result is not None:
            return session.result
        if session.status in ("settling", "cancelled", "expired"):
            return {"ok": False, "error": "Сессия уже завершена."}

        # Только инициатор запускает штурм
        if int(actor_id) != session.leader_id:
            return {"ok": False, "error": "Только лидер может начать штурм!"}

        if session.kind == "group":
            if session.member_count < GROUP_MIN_MEMBERS:
                return {
                    "ok": False,
                    "error": "Нужно минимум 2 участника для штурма!"}
            if session.is_expired():
                session.status = "expired"
                return {"ok": False, "error": "Время на сбор истекло!"}

        # Фиксация состава: статус settling блокирует join/leave.
        session.status = "settling"
        roster = list(session.members)

        try:
            result = await self._settle(
                session, roster=roster, rng=rng)
        except _AbortRobbery as e:
            session.status = "cancelled"
            return {"ok": False, "error": str(e)}
        except Exception:
            # Не оставлять сессию в settling навсегда при сбое —
            # но и не повторять автоматически: участники видят
            # сообщение об ошибке, сессия помечается cancelled.
            session.status = "cancelled"
            raise

        session.status = "done"
        session.result = result
        return result

    async def _settle(self, session: RobberySession, *,
                      roster: list[int],
                      rng: random.Random) -> dict[str, Any]:
        """Авторитетный settlement: деньги + журнал + cooldown +
        item reservation — атомарная PG-транзакция; подтверждение
        изъятия предмета — отдельный durable шаг после commit.

        Порядок (контракт P0.3, согласован с SESSION 15 sell-flow):
        1. tx: cooldown check+lock → balance locks → outcome →
           item_reservation('reserved') → deltas → журнал →
           cooldown mark (fail) → op 'item_pending'|'done'.
        2. post-commit: JSON remove_cosmetic + verify → tx:
           reservation 'committed' → op 'done' (+item_removed).
           Неуспех → reservation/op 'review' (manual review).
        """
        from config import BOT_OWNER_ID
        from services.economy_ops import _cash_balance, _set_cash
        from storage import item_reservations as itemres
        from storage.economy_ledger import (
            begin_op, ensure_schema, finish_op, get_op, record_tx)
        from storage.db import get_pool
        from storage.user_balance_store import _max_balance

        guild_id = session.guild_id
        victim_id = session.victim_id
        kind = session.kind

        pool = await get_pool()
        async with pool.acquire() as conn:
            # DDL в autocommit до tx — см. economy_ops.bank_move.
            await ensure_schema(conn)
            async with conn.transaction():
                fresh = await begin_op(
                    conn, session.session_id, guild_id=guild_id,
                    kind="robbery",
                    actor_id=session.leader_id,
                    payload={
                        "rob_kind": kind,
                        "victim_id": victim_id,
                        "members": roster,
                    },
                )
                if not fresh:
                    existing = await get_op(conn, session.session_id)
                    stored = (existing or {}).get("result") or {}
                    status = (existing or {}).get("status")
                    if status == "item_pending":
                        # Краш между commit денег и подтверждением
                        # предмета — довести item-leg идемпотентно.
                        await self._complete_item_leg(session, stored)
                        return {**stored, "duplicate": True,
                                "recovered": True}
                    return {**stored, "duplicate": True}

                # --- durable cooldown: check+lock всех участников ---
                # INSERT epoch ON CONFLICT создаёт/блокирует строку
                # (speculative wait на uncommitted insert), затем
                # SELECT FOR UPDATE — сериализация между сессиями.
                now = _cd_now()
                epoch = _COOLDOWN_EPOCH
                for uid in sorted(set(roster)):
                    if uid == BOT_OWNER_ID:
                        continue
                    await conn.execute(
                        """
                        INSERT INTO robbery_cooldowns
                            (guild_id, user_id, scope, marker)
                        VALUES ($1, $2, $3, $4)
                        ON CONFLICT (guild_id, user_id, scope)
                        DO NOTHING
                        """,
                        guild_id, uid, kind, epoch)
                    row = await conn.fetchrow(
                        "SELECT marker FROM robbery_cooldowns "
                        "WHERE guild_id = $1 AND user_id = $2 "
                        "AND scope = $3 FOR UPDATE",
                        guild_id, uid, kind)
                    marker = row["marker"] if row else None
                    if marker is None:
                        continue
                    until = marker + COOLDOWN
                    if until > now:
                        raise _CooldownHit(
                            uid, int(until.timestamp()))

                # Lock всех user_balance в стабильном порядке user_id.
                involved = sorted({victim_id, *roster})
                balances: dict[int, int] = {}
                for uid in involved:
                    balances[uid] = await _cash_balance(
                        conn, guild_id, uid)

                leader_balance = balances.get(session.leader_id, 0)

                # Порог участия > MIN_BALANCE для каждого члена банды —
                # как legacy: штурм отменяется целиком, если у кого-то
                # баланс просел ниже порога после вступления.
                min_bal = (SOLO_MIN_BALANCE if kind == "solo"
                           else GROUP_MIN_BALANCE)
                for uid in roster:
                    if balances.get(uid, 0) <= min_bal:
                        raise _AbortRobbery(
                            f"Участник <@{uid}>: недостаточно средств! "
                            f"Нужно больше {min_bal}.")

                # Решение «кража предмета или монет» — как legacy:
                # предметный бросок ДО броска успеха, только при
                # наличии подходящих редкостей. Кандидаты уже
                # отфильтрованы policy/reservation; финальный резерв
                # — внутри tx под savepoint (гонка → следующий
                # кандидат, не отмена штурма).
                steal_pair = None
                stealable = await self._stealable_items(
                    guild_id, victim_id, leader_balance)
                if stealable and rng.random() < ITEM_STEAL_CHANCE:
                    candidates = list(stealable)
                    while candidates and steal_pair is None:
                        idx = rng.randrange(len(candidates))
                        item, cosmetic = candidates.pop(idx)
                        item_op_id = f"{session.session_id}:item"
                        try:
                            async with conn.transaction():
                                await itemres.reserve(
                                    conn,
                                    op_id=item_op_id,
                                    guild_id=guild_id,
                                    user_id=victim_id,
                                    item_id=item.id,
                                    kind="robbery",
                                    iid=getattr(cosmetic, "iid", None)
                                    or None,
                                    payload={
                                        "session_id":
                                            session.session_id,
                                        "rob_kind": kind,
                                        "leader_id":
                                            session.leader_id,
                                        "cosmetic": (
                                            cosmetic.to_dict()
                                            if hasattr(
                                                cosmetic, "to_dict")
                                            else {}),
                                    })
                            steal_pair = (item, cosmetic)
                        except Exception as exc:
                            # UniqueViolation (другой op держит
                            # резерв) или иной сбой INSERT — savepoint
                            # откачен, пробуем следующего кандидата.
                            logger.debug(
                                "robbery item reserve conflict "
                                "item=%s: %s", item.id, exc)
                steal_item = steal_pair[0] if steal_pair else None

                if kind == "solo":
                    outcome = self._solo_outcome(
                        balances, victim_id, roster[0],
                        steal_item, rng)
                else:
                    outcome = self._group_outcome(
                        balances, victim_id, roster, steal_item, rng)

                # Escrow: item-derived payout НЕ зачисляется в
                # money-tx — spendable монеты появляются только
                # после подтверждённого durable удаления предмета
                # (_complete_item_leg → _settle_item_reward,
                # идемпотентные grant-ключи robitem:{sid}:{uid}).
                # Обязательство фиксируется в result.item_reward
                # ДО мутации инвентаря — recovery не переролливает.
                item_reward = None
                if steal_pair is not None:
                    sale = int(outcome.get("stolen") or 0)
                    if kind == "solo":
                        payouts = (
                            {roster[0]: sale} if sale > 0 else {})
                    else:
                        share = int(outcome.get("share") or 0)
                        payouts = (
                            {m: share for m in roster}
                            if share > 0 else {})
                    for uid, amt in payouts.items():
                        outcome["deltas"][uid] = (
                            outcome["deltas"].get(uid, 0) - amt)
                        if outcome["deltas"][uid] == 0:
                            del outcome["deltas"][uid]
                    item_reward = {
                        "sale": sale,
                        "payouts": {
                            str(uid): amt
                            for uid, amt in payouts.items()
                        },
                        "settled": False,
                    }

                # Применить денежные изменения; журнал — по
                # ФАКТИЧЕСКИМ дельтам после cap-клампа.
                actual_deltas: dict[str, int] = {}
                cap = _max_balance()
                for uid, delta in outcome["deltas"].items():
                    if delta == 0:
                        continue
                    new_bal = balances[uid] + delta
                    if new_bal < 0:
                        raise RuntimeError(
                            f"robbery negative balance user={uid}")
                    if new_bal > cap and delta > 0:
                        # Кредит сверх cap — clamp, как add_balance.
                        new_bal = balances[uid] + min(
                            delta, max(0, cap - balances[uid]))
                    actual = new_bal - balances[uid]
                    await _set_cash(conn, guild_id, uid, new_bal)
                    await record_tx(
                        conn,
                        op_id=session.session_id,
                        guild_id=guild_id, user_id=uid,
                        kind="robbery",
                        amount=actual,
                        counterparty_id=(
                            victim_id if uid != victim_id
                            else roster[0]),
                        meta={
                            "rob_kind": kind,
                            "victim_id": victim_id,
                            "success": outcome["success"],
                            "item": outcome.get("item_id"),
                        },
                    )
                    actual_deltas[str(uid)] = actual

                # Cooldown при провале — durable, в той же tx
                # (сериализовано row-lock'ами выше). Владелец
                # исключён, семантика «только при провале» сохранена.
                if not outcome["success"] and not outcome.get("empty"):
                    fail_time = _cd_now()
                    marker = fail_time + COOLDOWN
                    for member_id in sorted(set(roster)):
                        if member_id == BOT_OWNER_ID:
                            continue
                        await conn.execute(
                            """
                            INSERT INTO robbery_cooldowns
                                (guild_id, user_id, scope, marker,
                                 updated_at)
                            VALUES ($1, $2, $3, $4, now())
                            ON CONFLICT (guild_id, user_id, scope)
                            DO UPDATE SET marker = $4,
                                          updated_at = now()
                            """,
                            guild_id, member_id, kind, marker)
                        # mem-fallback для UX-precheck.
                        self.cooldowns._mem[
                            (guild_id, member_id, kind)] = marker

                result = {
                    "ok": True,
                    "kind": kind,
                    "success": outcome["success"],
                    "empty": outcome.get("empty", False),
                    "victim_id": victim_id,
                    "members": roster,
                    "stolen": outcome.get("stolen", 0),
                    "penalty": outcome.get("penalty", 0),
                    "share": outcome.get("share", 0),
                    "item_id": outcome.get("item_id"),
                    "item_name": outcome.get("item_name"),
                    "item_price": outcome.get("item_price"),
                    "item_reward": item_reward,
                    "success_chance": outcome["success_chance"],
                    "deltas": actual_deltas,
                }
                await finish_op(
                    conn, session.session_id,
                    status="item_pending" if steal_pair else "done",
                    result=result)

        # Post-commit: подтверждение изъятия предмета (JSON вне tx).
        if steal_pair is not None:
            await self._complete_item_leg(session, result)

        return result

    async def _complete_item_leg(
            self, session: RobberySession,
            result: dict[str, Any]) -> None:
        """Подтвердить durable-мутацию предмета после commit денег.

        JSON-инвентарь (InventoryStore, SESSION 15) не транзакционен:
        удаляем → проверяем отсутствие → reservation 'committed' +
        op 'done'. Невозможность подтвердить → 'review' (manual
        review): предмет остаётся зарезервированным, деньги уже
        зафиксированы — неоднозначное состояние не «додумывается».
        """
        from storage import item_reservations as itemres
        from storage.db import get_pool
        from storage.shop_store import (
            WRITE_COMMITTED, WRITE_NOT_COMMITTED, WRITE_UNKNOWN,
            inventory_store,
        )

        guild_id = session.guild_id
        victim_id = session.victim_id
        item_id = result.get("item_id")
        item_op_id = f"{session.session_id}:item"
        if not item_id:
            return

        pool = await get_pool()

        # --- Authoritative re-read: reservation (не result-snapshot).
        # iid — ownership generation экземпляра; без него удалять
        # «по item_id» запрещено (можно снести повторно
        # приобретённый предмет).
        iid: str | None = None
        res_status: str | None = None
        res_identity_ok = False
        try:
            async with pool.acquire() as conn:
                res = await itemres.get(conn, item_op_id)
            if res:
                res_status = res.get("status")
                cosmetic = (res.get("payload") or {}).get("cosmetic") or {}
                iid = cosmetic.get("iid") or None
                # E: резерв обязан принадлежать ИМЕННО этой
                # операции — guild/victim/item совпадают. Чужой
                # или подменённый резерв не авторизует ни
                # удаление, ни выплату.
                res_identity_ok = (
                    int(res.get("guild_id") or 0) == int(guild_id)
                    and int(res.get("user_id") or 0)
                    == int(victim_id)
                    and str(res.get("item_id") or "")
                    == str(item_id))
        except Exception:
            logger.exception(
                "robbery item-leg: reservation read failed op=%s",
                session.session_id)
            res_status = None

        if res_status == "committed" and res_identity_ok:
            # Item-leg уже подтверждён — осталось только закрыть op,
            # если он ещё item_pending (идемпотентно).
            patch = {"item_removed": True}
        elif res_status == "review":
            # Неоднозначное состояние — manual review, автоматический
            # retry ЗАПРЕЩЁН (контракт резервов).
            logger.error(
                "robbery item %s reservation already in review "
                "guild=%s victim=%s op=%s", item_id, guild_id,
                victim_id, session.session_id)
            return
        elif res_status == "reserved" and res_identity_ok:
            # --- Inventory mutation по доказанной паре (item_id,iid).
            # Corrupt-инвентарь ≠ «пустой»: состояние неизвестно →
            # review, никаких выводов «предмета нет».
            if not iid:
                # Нет ownership generation — нельзя доказать, что
                # удаляем именно зарезервированный экземпляр
                # (повторное приобретение с тем же item_id).
                # Не мутируем инвентарь → review.
                removed = False
                write_state = "no_iid"
            elif getattr(inventory_store, "corrupt", False):
                removed = False
                write_state = "corrupt"
            else:
                try:
                    outcome = inventory_store.remove_cosmetic(
                        guild_id, victim_id, item_id, iid=iid)
                except Exception:
                    logger.exception(
                        "robbery item-leg: remove_cosmetic raised")
                    outcome = WRITE_UNKNOWN
                if outcome == WRITE_COMMITTED:
                    write_state = "committed"
                elif outcome == WRITE_NOT_COMMITTED:
                    write_state = "not_committed"
                else:
                    write_state = "unknown"

                # Верификация по ФАКТИЧЕСКОМУ durable состоянию:
                # экземпляр (item_id,iid) отсутствует → изъятие
                # подтверждено; другой iid с тем же item_id —
                # повторное приобретение, не наш предмет.
                try:
                    remaining = inventory_store.get_player_inventory(
                        guild_id, victim_id)
                    still_ours = any(
                        c.item_id == item_id
                        and (iid is None or getattr(c, "iid", None) == iid)
                        for c in remaining
                    )
                except Exception:
                    logger.exception(
                        "robbery item-leg: inventory re-read failed")
                    still_ours = True  # fail-closed
                removed = not still_ours

            if write_state == "unknown" and removed:
                # Запись неоднозначна, но файл проверенно не содержит
                # наш экземпляр — изъятие доказано durable-состоянием.
                write_state = "verified_absent"
            elif write_state == "unknown":
                removed = False

            # F2: set_status возвращает число реально затронутых
            # строк. CAS/терминальный guard может отклонить переход
            # (напр. reservation уже released/foreign). n==0 при
            # removed → committed НЕ доказан: резерв нельзя считать
            # подтверждённым, escrow не оплачивается — review.
            async with pool.acquire() as conn:
                async with conn.transaction():
                    reservation_rows = await itemres.set_status(
                        conn, item_op_id,
                        "committed" if removed else "review",
                        payload={
                            "confirmed_at": _cd_now().isoformat(),
                            "write_state": write_state,
                            "iid": iid,
                        })
                    if removed and reservation_rows == 0:
                        # CAS/терминальный guard отклонил переход
                        # (напр. released/foreign) — committed НЕ
                        # доказан: escrow не оплачивается.
                        removed = False
                        patch = {"item_removed": False,
                                 "item_review": True}
                        logger.error(
                            "robbery item %s reservation transition "
                            "rejected guild=%s op=%s — review, no "
                            "escrow payout", item_id, guild_id,
                            session.session_id)
                    else:
                        patch = {"item_removed": bool(removed)}
                        if not removed:
                            patch["item_review"] = True
                    await conn.execute(
                        """
                        UPDATE economy_ops_v2
                        SET result = result || $2::jsonb
                        WHERE op_id = $1 AND status = 'item_pending'
                        """,
                        session.session_id,
                        json.dumps(patch, ensure_ascii=False))
            result.update(patch)
            if not removed:
                logger.error(
                    "robbery item %s removal unconfirmed guild=%s "
                    "victim=%s op=%s (iid=%s, write=%s) — manual "
                    "review required",
                    item_id, guild_id, victim_id,
                    session.session_id, iid, write_state)
                return
        else:
            # E: released / foreign / unknown / отсутствующий
            # резерв НЕ авторизует ни изъятие, ни escrow-выплату.
            # Фиксируем review в op result — op остаётся
            # item_pending для manual review.
            logger.error(
                "robbery item %s reservation not actionable "
                "(status=%s identity_ok=%s) guild=%s op=%s — "
                "review, no mutation, no escrow",
                item_id, res_status, res_identity_ok, guild_id,
                session.session_id)
            patch = {"item_removed": False, "item_review": True}
            try:
                async with pool.acquire() as conn:
                    async with conn.transaction():
                        await conn.execute(
                            """
                            UPDATE economy_ops_v2
                            SET result = result || $2::jsonb
                            WHERE op_id = $1
                              AND status = 'item_pending'
                            """,
                            session.session_id,
                            json.dumps(patch, ensure_ascii=False))
            except Exception:
                logger.exception(
                    "robbery item-leg: review patch failed op=%s",
                    session.session_id)
            result.update(patch)
            return

        # Item-leg подтверждён (reservation committed) —
        # escrowed item_reward теперь можно выплатить.
        # Идемпотентно: grant-ключи robitem:{sid}:{uid} в
        # match_coin_grants — повторный прогон не дублирует.
        if not await self._settle_item_reward(session, result):
            # Выплата не подтверждена — op остаётся item_pending,
            # recovery/sweeper повторит (reservation уже committed,
            # удаление не повторяется).
            return

        # Всё подтверждено — закрыть op до done. item_reward
        # пишется целиком: credits (фактические начисления) и
        # settled — durable evidence для UI/recovery (R6).
        close_patch = {"item_removed": True,
                       "item_reward_settled": True,
                       "item_reward": result.get("item_reward")}
        async with pool.acquire() as conn:
            async with conn.transaction():
                # E: терминальный переход подтверждается
                # affected-row'ом — UPDATE только из item_pending.
                # 0 строк → op уже в ином состоянии (done/review/
                # чужой worker): перечитываем фактический статус,
                # done НЕ заявляем по памяти.
                closed = await conn.fetchrow(
                    """
                    UPDATE economy_ops_v2
                    SET status = 'done',
                        result = result || $2::jsonb
                    WHERE op_id = $1 AND status = 'item_pending'
                    RETURNING op_id
                    """,
                    session.session_id,
                    json.dumps(close_patch, ensure_ascii=False))
                if closed is None:
                    actual = await conn.fetchval(
                        "SELECT status FROM economy_ops_v2 "
                        "WHERE op_id = $1", session.session_id)
                    logger.warning(
                        "robbery item-leg close rejected: op=%s "
                        "actual=%s — not reporting done",
                        session.session_id, actual)
                    if actual == "done":
                        # Идемпотентный повтор: op уже done —
                        # patch для UI консистентен.
                        result.update(close_patch)
                    return
        result.update(close_patch)

    async def _settle_item_reward(
            self, session: RobberySession,
            result: dict[str, Any]) -> bool:
        """Выплатить escrowed item_reward ПОСЛЕ подтверждённого
        изъятия предмета. Идемпотентно по grant-ключам
        ``robitem:{session_id}:{uid}`` (match_coin_grants —
        durable, cap-clamped, PG-only fail-closed).

        Возвращает True — все обязательства подтверждены
        (включая вырожденный случай пустых payouts). False —
        хотя бы один грант не подтверждён: op остаётся
        item_pending, повторный вызов безопасен.
        """
        reward = (result or {}).get("item_reward") or {}
        if reward.get("settled"):
            return True
        payouts = reward.get("payouts") or {}
        if not payouts:
            return True
        from storage.user_balance_store import (
            user_balance_store)

        # §6: recovery обязан использовать durable PG grant path.
        # add_balance_once имеет не-durable JSON fallback — для
        # финансового recovery это недопустимо: fail-closed, op
        # остаётся item_pending до восстановления PG.
        if not getattr(user_balance_store, "_use_db", False):
            logger.error(
                "robbery item_reward requires durable PG grant "
                "path — op %s stays pending", session.session_id)
            return False

        guild_id = session.guild_id
        all_ok = True
        # R6: add_balance_once возвращает ФАКТИЧЕСКИ зачисленную
        # сумму (cap-clamp + идемпотентный повтор возвращает ту же
        # committed-строку гранта). Фиксируем actual per recipient —
        # теоретические payouts остаются в reward["payouts"],
        # фактические — в reward["credits"]; UI показывает actual.
        credits: dict[str, int] = {}
        for uid_s, amount in payouts.items():
            try:
                uid = int(uid_s)
                amount = int(amount)
            except (TypeError, ValueError):
                logger.error(
                    "robbery item_reward bad payout op=%s: %r=%r",
                    session.session_id, uid_s, amount)
                all_ok = False
                continue
            if amount <= 0:
                credits[uid_s] = 0
                continue
            try:
                actual = await user_balance_store.add_balance_once(
                    guild_id, uid, amount,
                    f"robitem:{session.session_id}:{uid}")
                credits[uid_s] = int(actual or 0)
            except Exception:
                logger.exception(
                    "robbery item_reward grant failed op=%s "
                    "user=%s amount=%s",
                    session.session_id, uid, amount)
                all_ok = False
        if credits:
            reward["credits"] = credits
        if all_ok:
            result["item_reward"] = {**reward, "settled": True}
        return all_ok

    # ---------------------------------------------------------- outcome math

    def _solo_outcome(self, balances, victim_id, robber_id,
                      steal_item, rng) -> dict[str, Any]:
        victim_cash = balances[victim_id]
        robber_cash = balances[robber_id]
        chance = self.success_chance("solo", 1)
        success = rng.random() < chance

        deltas: dict[int, int] = {}
        out = {
            "success": success, "success_chance": chance,
            "deltas": deltas, "stolen": 0, "penalty": 0,
            "share": 0,
        }

        if success:
            if steal_item is not None:
                sale = int(steal_item.price * ITEM_SALE_RATE)
                deltas[robber_id] = deltas.get(robber_id, 0) + sale
                out.update(
                    item_id=steal_item.id, item_name=steal_item.name,
                    item_price=steal_item.price, stolen=sale)
            else:
                if victim_cash == 0:
                    out["empty"] = True
                    out["success"] = False
                    return out
                pct = rng.uniform(LOOT_PCT_MIN, LOOT_PCT_MAX)
                potential = int(victim_cash * pct)
                stolen = min(potential, robber_cash)
                deltas[victim_id] = -stolen
                deltas[robber_id] = deltas.get(robber_id, 0) + stolen
                out["stolen"] = stolen
        else:
            # Провал: штраф 0 при пустой жертве — но cooldown
            # ставится в любом случае (как legacy).
            pct = rng.uniform(LOOT_PCT_MIN, LOOT_PCT_MAX)
            potential = int(victim_cash * pct)
            penalty = min(
                potential, int(robber_cash * FAIL_PENALTY_CAP_PCT))
            deltas[robber_id] = -penalty
            deltas[victim_id] = deltas.get(victim_id, 0) + penalty
            out["penalty"] = penalty
        return out

    def _group_outcome(self, balances, victim_id, roster,
                       steal_item, rng) -> dict[str, Any]:
        victim_cash = balances[victim_id]
        n = len(roster)
        chance = self.success_chance("group", n)
        success = rng.random() < chance
        group_cap = sum(balances[m] for m in roster) // n
        share = 0
        stolen = 0
        penalty_collected = 0
        deltas: dict[int, int] = {}

        out = {
            "success": success, "success_chance": chance,
            "deltas": deltas, "stolen": 0, "penalty": 0,
            "share": 0,
        }

        if success:
            if steal_item is not None:
                sale = int(steal_item.price * ITEM_SALE_RATE)
                share = sale // n
                for m in roster:
                    deltas[m] = deltas.get(m, 0) + share
                out.update(
                    item_id=steal_item.id, item_name=steal_item.name,
                    item_price=steal_item.price, stolen=sale,
                    share=share)
            else:
                if victim_cash == 0:
                    out["empty"] = True
                    out["success"] = False
                    return out
                pct = rng.uniform(LOOT_PCT_MIN, LOOT_PCT_MAX)
                potential = int(victim_cash * pct)
                loot = min(potential, group_cap)
                share = loot // n
                deltas[victim_id] = -loot
                for m in roster:
                    deltas[m] = deltas.get(m, 0) + share
                out.update(stolen=loot, share=share)
        else:
            # Провал: penalty может быть 0 (пустая жертва) —
            # cooldown ставится в любом случае (как legacy).
            pct = rng.uniform(LOOT_PCT_MIN, LOOT_PCT_MAX)
            potential = int(victim_cash * pct)
            total_penalty = min(
                potential, int(group_cap * FAIL_PENALTY_CAP_PCT))
            base_share = total_penalty // n
            collected = 0
            remaining_balances = {m: balances[m] for m in roster}
            # Порядок как legacy: базовая доля — в порядке ростера,
            # дефицит — случайным выбором среди платёжеспособных.
            for m in roster:
                pay = min(base_share, remaining_balances[m])
                deltas[m] = deltas.get(m, 0) - pay
                remaining_balances[m] -= pay
                collected += pay
            deficit = total_penalty - collected
            while deficit > 0:
                solvent = [m for m in roster
                           if remaining_balances[m] > 0]
                if not solvent:
                    break
                chosen = rng.choice(solvent)
                pay = min(deficit, remaining_balances[chosen])
                deltas[chosen] = deltas.get(chosen, 0) - pay
                remaining_balances[chosen] -= pay
                collected += pay
                deficit -= pay
            deltas[victim_id] = deltas.get(victim_id, 0) + collected
            out["penalty"] = collected
        return out


class _CooldownHit(Exception):
    def __init__(self, user_id: int, until_ts: int):
        super().__init__(f"cooldown user={user_id}")
        self.user_id = user_id
        self.until_ts = until_ts


class _AbortRobbery(Exception):
    """Штурм отменён проверкой до движения денег (precheck)."""


async def recover_pending_robberies(limit: int = 50) -> int:
    """Recovery: довести item-leg операций, застрявших в
    ``economy_ops.status='item_pending'`` (краш между commit
    денег и подтверждением изъятия предмета).

    Для каждой op пересоздаётся минимальная сессия и вызывается
    ``_complete_item_leg`` — идемпотентно: JSON-проверка
    «предмет отсутствует» + reservation 'committed' либо
    'review' (manual review). Возвращает число обработанных op.
    """
    from storage.db import get_pool
    from storage.economy_ledger import ensure_schema

    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        rows = await conn.fetch(
            """
            SELECT op_id, guild_id, payload, result
            FROM economy_ops_v2
            WHERE status = 'item_pending' AND kind = 'robbery'
            ORDER BY created_at
            LIMIT $1
            """,
            int(limit),
        )

    def _dec(v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except (ValueError, TypeError):
                return {}
        return v or {}

    done = 0
    for row in rows:
        payload = _dec(row["payload"])
        result = _dec(row["result"])
        if not result.get("item_id"):
            # Нет предмета — можно закрыть op как done.
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(
                        "UPDATE economy_ops_v2 SET status='done' "
                        "WHERE op_id=$1 AND status='item_pending'",
                        row["op_id"])
            done += 1
            continue
        session = RobberySession(
            session_id=row["op_id"],
            guild_id=row["guild_id"],
            kind=payload.get("rob_kind", "solo"),
            leader_id=int(payload.get("leader_id") or 0),
            victim_id=int(payload.get("victim_id") or 0),
            members=list(payload.get("members") or []),
        )
        try:
            await robbery_engine._complete_item_leg(session, result)
            done += 1
        except Exception:
            logger.exception(
                "robbery recovery failed op=%s", row["op_id"])
    if done:
        logger.info("robbery recovery: %d item_pending ops processed",
                    done)
    return done


robbery_engine = RobberyEngine()
