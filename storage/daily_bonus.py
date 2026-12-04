"""Атомарное начисление ежедневного бонуса (/daily).

P0 (Experience 4.0): начисление монет и запись ``bonus_cooldowns``
выполняются в ОДНОЙ транзакции PostgreSQL на одном соединении:

- ``pg_advisory_xact_lock`` на (guild, user) сериализует конкурентные
  claim'ы МЕЖДУ процессами — per-user asyncio.Lock процесса больше
  не является единственной защитой от double-credit;
- начисление идёт через те же примитивы, что и
  ``UserBalanceStore.add_balance`` (ensure_row → FOR UPDATE →
  decay → cap → UPDATE) на ТОМ ЖЕ соединении — rollback любой части
  отменяет и кредит, и кулдаун вместе;
- подтверждённая транзакция не зависит от последующей публикации
  ответа Discord: commit уже случился, ошибка отправки карточки
  не может «отменить» награду или спровоцировать повторное
  начисление (cooldown-строка записана в той же транзакции);
- при неизвестном исходе повторная попытка безопасна: либо
  cooldown уже записан (ответ «кулдаун»), либо транзакция
  откатилась целиком (награды не было).

Формулы сохранены без изменений: награда = min(100 + (streak-1)*10,
500); серия +1 при заявке «вчера», иначе 1; кулдаун 12 часов.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

logger = logging.getLogger(__name__)

COOLDOWN_HOURS = 12
_BASE_REWARD = 100
_STREAK_STEP = 10
_MAX_REWARD = 500


@dataclass(frozen=True)
class DailyClaim:
    """Результат атомарной попытки получить ежедневную награду."""

    granted: bool
    reward: int = 0
    # Фактически зачисленная сумма: min(reward, max_balance - balance).
    # При достижении cap баланса может быть меньше номинальной
    # награды — UI обязан показывать credited, не reward.
    credited: int = 0
    streak: int = 0
    balance: int = 0
    # Unix-timestamp, когда можно повторить (для <t:R>).
    next_available_ts: int = 0
    # Секунды до следующей награды (кулдаун-ветка).
    cooldown_remaining: int = 0


async def claim_daily_bonus(guild_id: int, user_id: int, *,
                            now: datetime | None = None) -> DailyClaim:
    """Атомарно проверить кулдаун, начислить награду и записать
    серию. Никогда не делает «полустейта»: либо всё, либо ничего.

    Raises:
        Exception: при сбое PostgreSQL транзакция откатывается —
        ни кредит, ни cooldown не сохраняются.
    """
    from storage.db import get_pool
    from storage.user_balance_store import (
        UserBalanceStore, _max_balance)

    guild_id = int(guild_id)
    user_id = int(user_id)
    now = now or datetime.now()
    today: date = now.date()

    pool = await get_pool()
    async with pool.acquire() as conn:
        # DDL журнала в autocommit до tx — как economy_ops.
        from storage.economy_ledger import ensure_schema
        await ensure_schema(conn)
        async with conn.transaction():
            # Сериализация claim'ов одного пользователя МЕЖДУ
            # процессами/репликами: advisory xact-lock живёт до
            # конца транзакции.
            await conn.execute(
                "SELECT pg_advisory_xact_lock("
                "hashtextextended($1, 0))",
                f"daily-bonus:{guild_id}:{user_id}")

            record = await conn.fetchrow(
                "SELECT last_claim, last_streak_date, streak "
                "FROM bonus_cooldowns "
                "WHERE guild_id = $1 AND user_id = $2 "
                "FOR UPDATE",
                guild_id, user_id)

            if record and record["last_claim"]:
                last_claim = record["last_claim"]
                time_passed = now - last_claim
                if time_passed < timedelta(hours=COOLDOWN_HOURS):
                    remaining = int(
                        (timedelta(hours=COOLDOWN_HOURS)
                         - time_passed).total_seconds())
                    return DailyClaim(
                        granted=False,
                        next_available_ts=int(
                            (last_claim
                             + timedelta(hours=COOLDOWN_HOURS)
                             ).timestamp()),
                        cooldown_remaining=max(remaining, 0))

            # Серия — те же правила, что были в команде.
            streak = 1
            if record and record["last_streak_date"]:
                last_streak_date = record["last_streak_date"]
                last_claim_date = record["last_claim"].date()
                if (today - last_streak_date).days == 1:
                    streak = (record["streak"] or 0) + 1
                elif last_claim_date == today:
                    streak = record["streak"] or 1
                else:
                    streak = 1

            reward = min(
                _BASE_REWARD + (streak - 1) * _STREAK_STEP,
                _MAX_REWARD)

            # Кредит баланса — на ТОМ ЖЕ conn/transaction, что и
            # cooldown: ensure → FOR UPDATE → decay → cap → UPDATE.
            await UserBalanceStore._ensure_row(conn, guild_id,
                                               user_id)
            row = await conn.fetchrow(
                "SELECT balance FROM user_balance "
                "WHERE guild_id = $1 AND user_id = $2 FOR UPDATE",
                guild_id, user_id)
            balance = await UserBalanceStore._apply_decay(
                conn, guild_id, user_id, row["balance"])
            add = min(reward, max(0, _max_balance() - balance))
            new_balance = balance + add
            await conn.execute(
                "UPDATE user_balance SET balance = $1 "
                "WHERE guild_id = $2 AND user_id = $3",
                new_balance, guild_id, user_id)

            await conn.execute(
                """
                INSERT INTO bonus_cooldowns
                    (guild_id, user_id, last_claim,
                     last_streak_date, streak)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (guild_id, user_id)
                DO UPDATE SET last_claim = $3,
                              last_streak_date = $4,
                              streak = $5
                """,
                guild_id, user_id, now, today, streak)

            # Журнал Economy 3.0 — в той же транзакции: кредит и
            # запись истории неразделимы. Сбой журнала откатывает
            # и начисление (fail-closed, без «частичного» состояния).
            from storage.economy_ledger import (
                ensure_schema, record_tx)
            await ensure_schema(conn)
            await record_tx(
                conn,
                op_id=f"daily:{guild_id}:{user_id}:"
                      f"{int(now.timestamp())}",
                guild_id=guild_id, user_id=user_id,
                kind="daily", amount=add,
                meta={"reward": reward, "streak": streak,
                      "credited": add})

            return DailyClaim(
                granted=True,
                reward=reward,
                credited=add,
                streak=streak,
                balance=new_balance,
                next_available_ts=int(
                    (now + timedelta(hours=COOLDOWN_HOURS)
                     ).timestamp()))


@dataclass(frozen=True)
class DailyStatus:
    """Read-only статус ежедневной награды для Economy Hub.

    Ничего не изменяет — никаких записей cooldown/баланса.
    """

    can_claim: bool
    # Награда, которую пользователь получил бы при claim сейчас
    # (серия посчитана по тем же правилам, что и claim_daily_bonus).
    reward: int
    streak: int          # текущая серия (без +1 за завтрашний claim)
    next_streak: int     # серия, которая будет записана при claim
    balance: int         # текущий баланс наличных
    next_available_ts: int
    cooldown_remaining: int


async def daily_status(
    guild_id: int,
    user_id: int,
    *,
    now: datetime | None = None,
) -> DailyStatus:
    """Статус награды без побочных эффектов (для карточки хаба)."""
    from storage.db import get_pool
    from storage.user_balance_store import user_balance_store

    guild_id = int(guild_id)
    user_id = int(user_id)
    now = now or datetime.now()
    today: date = now.date()

    pool = await get_pool()
    async with pool.acquire() as conn:
        record = await conn.fetchrow(
            "SELECT last_claim, last_streak_date, streak "
            "FROM bonus_cooldowns "
            "WHERE guild_id = $1 AND user_id = $2",
            guild_id, user_id)

    balance = await user_balance_store.get_balance(guild_id, user_id)

    streak = int(record["streak"] or 0) if record else 0
    last_streak_date = (
        record["last_streak_date"] if record else None)
    last_claim = record["last_claim"] if record else None

    # Серия, которая будет записана при ближайшем claim —
    # та же логика, что в claim_daily_bonus.
    next_streak = 1
    if record and last_streak_date:
        if (today - last_streak_date).days == 1:
            next_streak = streak + 1
        elif last_claim and last_claim.date() == today:
            next_streak = streak or 1
        else:
            next_streak = 1

    reward = min(
        _BASE_REWARD + (next_streak - 1) * _STREAK_STEP,
        _MAX_REWARD)

    if record and last_claim:
        elapsed = now - last_claim
        if elapsed < timedelta(hours=COOLDOWN_HOURS):
            remaining = int(
                (timedelta(hours=COOLDOWN_HOURS)
                 - elapsed).total_seconds())
            return DailyStatus(
                can_claim=False,
                reward=reward,
                streak=streak,
                next_streak=next_streak,
                balance=balance,
                next_available_ts=int(
                    (last_claim
                     + timedelta(hours=COOLDOWN_HOURS)
                     ).timestamp()),
                cooldown_remaining=max(remaining, 0))

    return DailyStatus(
        can_claim=True,
        reward=reward,
        streak=streak,
        next_streak=next_streak,
        balance=balance,
        next_available_ts=int(
            (now + timedelta(hours=COOLDOWN_HOURS)).timestamp()),
        cooldown_remaining=0)
