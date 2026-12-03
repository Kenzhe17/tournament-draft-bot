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
import logging
import random
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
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
# Cooldowns (in-memory, как раньше — single-process семантика)
# ---------------------------------------------------------------------------

class RobberyCooldowns:
    """{guild_id: {scope: {user_id: marker}}} — marker =
    fail_time + COOLDOWN.

    Проверка: активен, пока ``now - marker < COOLDOWN`` (фактически
    2×COOLDOWN от момента провала — сохранено из legacy).
    ``scope`` = "solo" | "group" — legacy держал РАЗДЕЛЬНЫЕ
    cooldown-словари для /rob и /robgroup; разделение сохранено.
    """

    def __init__(self) -> None:
        self._data: dict[int, dict[str, dict[int, datetime]]] = {}

    def _bucket(self, guild_id: int, scope: str) -> dict[int, datetime]:
        guild = self._data.setdefault(int(guild_id), {})
        return guild.setdefault(scope, {})

    def check(self, guild_id: int, user_id: int,
              scope: str = "solo",
              now: datetime | None = None) -> tuple[bool, int]:
        """(на кулдауне?, секунд до конца)."""
        now = now or datetime.now()
        marker = self._bucket(guild_id, scope).get(int(user_id))
        if marker is None:
            return False, 0
        remaining = COOLDOWN - (now - marker)
        if remaining <= timedelta(0):
            return False, 0
        return True, int(remaining.total_seconds())

    def remaining_until(self, guild_id: int, user_id: int,
                        scope: str = "solo",
                        now: datetime | None = None) -> int:
        """Unix-ts, когда кулдаун закончится (для <t:...:R>)."""
        now = now or datetime.now()
        marker = self._bucket(guild_id, scope).get(int(user_id))
        if marker is None:
            return 0
        until = marker + COOLDOWN
        if until <= now:
            return 0
        return int(until.timestamp())

    def mark(self, guild_id: int, user_id: int,
             scope: str = "solo",
             fail_time: datetime | None = None) -> None:
        fail_time = fail_time or datetime.now()
        self._bucket(guild_id, scope)[int(user_id)] = (
            fail_time + COOLDOWN)

    def clear(self) -> None:
        self._data.clear()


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

            # Cooldown участника (кроме владельца бота)
            if not is_owner:
                on_cd, _ = self.cooldowns.check(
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
    def _stealable_items(guild_id: int, victim_id: int,
                         balance_for_tiers: int) -> list[Any]:
        """Предметы жертвы, доступные грабителю по балансу."""
        from models.shop_item import CosmeticRarity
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
        out = []
        try:
            inventory = inventory_store.get_player_inventory(
                guild_id, victim_id)
        except Exception:
            return out
        for cosmetic in inventory:
            item = shop_store.get_item(cosmetic.item_id)
            if item is not None and item.rarity in available:
                out.append(item)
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
        """Авторитетный settlement на PG: исход + деньги + журнал
        + идемпотентность — одна транзакция."""
        from config import BOT_OWNER_ID
        from services.economy_ops import _cash_balance, _set_cash
        from storage.economy_ledger import (
            begin_op, ensure_schema, finish_op, get_op, record_tx)
        from storage.db import get_pool
        from storage.user_balance_store import _max_balance

        guild_id = session.guild_id
        victim_id = session.victim_id
        kind = session.kind

        # Cooldown-проверка всех участников до денег (in-memory,
        # единый процесс — как раньше). Владелец бота исключён.
        now = datetime.now()
        for member_id in roster:
            if member_id == BOT_OWNER_ID:
                continue
            on_cd, _ = self.cooldowns.check(
                guild_id, member_id, scope=kind, now=now)
            if on_cd:
                until = self.cooldowns.remaining_until(
                    guild_id, member_id, scope=kind, now=now)
                raise _CooldownHit(member_id, until)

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
                    return {**stored, "duplicate": True}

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
                            f"У участника <@{uid}> недостаточно средств! "
                            f"Нужно больше {min_bal}.")

                # Решение «кража предмета или монет» — как legacy:
                # предметный бросок ДО броска успеха, только при
                # наличии подходящих редкостей.
                steal_item = None
                stealable = self._stealable_items(
                    guild_id, victim_id, leader_balance)
                if stealable and rng.random() < ITEM_STEAL_CHANCE:
                    steal_item = rng.choice(stealable)

                if kind == "solo":
                    outcome = self._solo_outcome(
                        balances, victim_id, roster[0],
                        steal_item, rng)
                else:
                    outcome = self._group_outcome(
                        balances, victim_id, roster, steal_item, rng)

                # Применить денежные изменения (все суммы уже
                # вычислены на залоченных балансах).
                for uid, delta in outcome["deltas"].items():
                    if delta == 0:
                        continue
                    new_bal = balances[uid] + delta
                    if new_bal < 0:
                        raise RuntimeError(
                            f"robbery negative balance user={uid}")
                    cap = _max_balance()
                    if new_bal > cap and delta > 0:
                        # Кредит сверх cap — clamp, как add_balance.
                        new_bal = balances[uid] + min(
                            delta, max(0, cap - balances[uid]))
                    await _set_cash(conn, guild_id, uid, new_bal)
                    await record_tx(
                        conn,
                        op_id=session.session_id,
                        guild_id=guild_id, user_id=uid,
                        kind="robbery",
                        amount=delta if new_bal == balances[uid] + delta
                        else new_bal - balances[uid],
                        counterparty_id=(
                            victim_id if uid != victim_id else roster[0]),
                        meta={
                            "rob_kind": kind,
                            "victim_id": victim_id,
                            "success": outcome["success"],
                            "item": outcome.get("item_id"),
                        },
                    )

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
                    "success_chance": outcome["success_chance"],
                }
                await finish_op(
                    conn, session.session_id, status="done",
                    result=result)

        # Удаление предмета — после коммита денег (JSON-инвентарь
        # вне PG-tx; деньги уже зафиксированы).
        if outcome.get("item_id"):
            try:
                from storage.shop_store import inventory_store
                removed = inventory_store.remove_item(
                    guild_id, victim_id, outcome["item_id"])
                if not removed:
                    logger.warning(
                        "robbery item %s not found for victim %s",
                        outcome["item_id"], victim_id)
            except Exception:
                logger.exception(
                    "robbery item removal failed guild=%s victim=%s",
                    guild_id, victim_id)

        # Cooldown — только при провале (как legacy), для всех
        # участников group / грабителя solo.
        if not outcome["success"] and not outcome.get("empty"):
            for member_id in roster:
                if member_id == BOT_OWNER_ID:
                    continue
                self.cooldowns.mark(guild_id, member_id, scope=kind)

        return result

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


robbery_engine = RobberyEngine()
