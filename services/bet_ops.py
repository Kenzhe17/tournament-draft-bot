"""Betting 3.0 hardening — атомарное размещение ставки (Session 14).

``place_bet_atomic`` выполняет ВСЮ финансовую часть в одной
PostgreSQL-транзакции:

    advisory lock(match_id)          — сериализация vs settlement
    market deadline (DB clock)       — запрет после закрытия окна
    bet_settlements check            — запрет после расчёта рынка
    existing phase bet check         — «1 ставка за этап»
    economy_ops begin_op             — durable op_id идемпотентность
    user_balance FOR UPDATE + decay  — повторная проверка средств
    match_odds FOR UPDATE + shift    — динамические коэффициенты
    INSERT bets (match_type)         — сама ставка
    UPDATE user_balance              — списание
    economy_transactions             — журнал
    economy_ops finish done          — фиксация результата

Отдельно (autocommit, до tx): ленивый UNIQUE-индекс
``bets_phase_uniq`` — DB-level защита от повторной ставки за этап
даже при обходе op_id. При наличии legacy-дубликатов индекс не
создаётся (op_id PK остаётся основной защитой).

JSON-fallback отсутствует: без PG операция отклоняется — финансовая
операция не может «наполовину» пройти через файл.
"""

from __future__ import annotations

import logging
from typing import Any

from storage.economy_ledger import (
    begin_op, ensure_schema, finish_op, get_op, record_tx)

logger = logging.getLogger(__name__)

# DB-level защита «1 ставка за этап»: создаётся один раз на процесс
# (autocommit, вне денежной tx). При legacy-дубликатах (та же
# фаза, разные match_id) индекс не встанет — op_id PK всё равно
# сериализует placement, поэтому сбой не фатален.
PHASE_INDEX_DDL = """
CREATE UNIQUE INDEX IF NOT EXISTS bets_phase_uniq
    ON bets (guild_id, user_id, tournament_id, match_type)
    WHERE match_type <> ''
"""

# Durable market lifecycle: закрытие/отмена рынка фиксируется
# в PG и проверяется place_bet_atomic внутри защищённой tx —
# in-memory tournament/betting_open не авторитетны.
# B8: флаг кэшируется по DATABASE_URL, а не глобально — разные
# pgserver-кластеры (per-file fixtures) не должны наследовать
# «таблица уже создана» от чужой БД. Без DATABASE_URL DDL
# выполняется всегда (идемпотентный CREATE IF NOT EXISTS).
_MARKET_STATE_DONE_URL: str | None = None
_PHASE_INDEX_DONE_URL: str | None = None
MARKET_STATE_DDL = """
CREATE TABLE IF NOT EXISTS bet_market_state (
    market_key TEXT PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    state TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


async def _ensure_market_state_table(conn) -> None:
    global _MARKET_STATE_DONE_URL
    from storage.db import DATABASE_URL
    url = DATABASE_URL or ""
    if url and _MARKET_STATE_DONE_URL == url:
        return
    await conn.execute(MARKET_STATE_DDL)
    _MARKET_STATE_DONE_URL = url or None

ODDS_EPSILON = 0.001


class BetPlaceError(ValueError):
    """Ожидаемая ошибка размещения ставки (понятная пользователю)."""


class BetOddsChanged(Exception):
    """Коэффициент изменился между preview и commit — нужно
    повторное подтверждение с актуальными условиями."""

    def __init__(self, actual_odds: float):
        super().__init__("odds changed")
        self.actual_odds = actual_odds


class BetDuplicate(Exception):
    """Та же ставка уже размещена (повторный confirm / retry).

    ``result`` — фактически сохранённый результат первой операции.
    """

    def __init__(self, result: dict[str, Any]):
        super().__init__("duplicate bet op")
        self.result = result


def bet_op_id(guild_id: int, user_id: int, tournament_id: str,
              match_type: str) -> str:
    """Durable op_id: детерминирован по (guild,user,tournament,phase).

    «1 ставка за этап» обеспечивается на уровне PK economy_ops —
    вторая попытка в той же фазе вернёт сохранённый результат,
    а не создаст вторую ставку.
    """
    return (f"bet_{int(guild_id)}_{int(user_id)}_"
            f"{tournament_id}_{match_type}")


async def _ensure_phase_index(conn) -> None:
    # B8: кэш по DATABASE_URL — другой кластер не наследует
    # «index уже пробовали». Без URL — выполняем всегда
    # (идемпотентно, ошибка не фатальна).
    global _PHASE_INDEX_DONE_URL
    from storage.db import DATABASE_URL
    url = DATABASE_URL or ""
    if url and _PHASE_INDEX_DONE_URL == url:
        return
    try:
        await conn.execute(PHASE_INDEX_DDL)
    except Exception:
        # Legacy-дубликаты в bets не дают построить unique index —
        # это не блокирует placement: op_id PK + in-tx проверки
        # остаются DB-level защитой.
        logger.warning(
            "bets_phase_uniq index not created (legacy duplicates?)",
            exc_info=True)
    _PHASE_INDEX_DONE_URL = url or None


async def place_bet_atomic(
    *,
    guild_id: int,
    user_id: int,
    user_name: str,
    tournament_id: str,
    match_id: str,
    match_type: str,
    team_name: str,
    team_a_name: str,
    team_b_name: str,
    team_index: int,
    amount: int,
    market_open_until: float,
    expected_odds: float | None = None,
) -> dict[str, Any]:
    """Атомарно разместить ставку. Возвращает dict результата.

    ``market_open_until`` — epoch-дедлайн betting-окна из
    АВТОРИТЕТНОГО свежего tournament (betting_phase_start_time +
    betting_duration). None запрещён — без authoritative market
    state операция отклоняется (fail-closed).

    ``expected_odds`` — коэффициент, показанный пользователю на
    confirm-карточке. Если фактический на момент commit отличается
    больше чем на ODDS_EPSILON — BetOddsChanged (карточка должна
    быть перерисована с актуальными условиями).
    """
    from services.economy_ops import _cash_balance, _set_cash
    from storage.bet_store import (
        ODDS_CEIL, ODDS_FLOOR, apply_bet_shift)
    from storage.db import get_pool

    if amount <= 0:
        raise BetPlaceError("Сумма ставки должна быть больше нуля.")
    if market_open_until is None:
        raise BetPlaceError(
            "Не удалось проверить состояние рынка. Попробуй позже.")
    if team_name != team_a_name and team_name != team_b_name:
        raise BetPlaceError("Некорректная сторона ставки.")

    op_id = bet_op_id(guild_id, user_id, tournament_id, match_type)
    settlement_key = f"{tournament_id}:{match_id}"

    pool = await get_pool()
    async with pool.acquire() as conn:
        # DDL autocommit до tx (см. economy_ops.bank_move).
        await ensure_schema(conn)
        await _ensure_phase_index(conn)
        await _ensure_market_state_table(conn)
        async with conn.transaction():
            # Tournament-level lock ПЕРВЫМ: сериализует placement
            # против закрытия/удаления рынка целого турнира
            # (set_market_state берёт тот же lock). Порядок
            # tournament → match единый, deadlock-free.
            await conn.execute(
                "SELECT pg_advisory_xact_lock("
                "hashtextextended($1, 0))",
                f"t:{tournament_id}",
            )
            # Сериализация против settlement того же match_id.
            await conn.execute(
                "SELECT pg_advisory_xact_lock("
                "hashtextextended($1, 0))",
                match_id,
            )

            fresh = await begin_op(
                conn, op_id, guild_id=guild_id, kind="bet_place",
                actor_id=user_id,
                payload={
                    "tournament_id": tournament_id,
                    "match_id": match_id,
                    "match_type": match_type,
                    "team_name": team_name,
                    "amount": amount,
                },
            )
            if not fresh:
                existing = await get_op(conn, op_id)
                stored = (existing or {}).get("result") or {}
                if existing and existing["status"] == "done":
                    raise BetDuplicate(stored)
                raise BetPlaceError(
                    "Операция ставки в недопустимом состоянии.")

            # --- market lifecycle checks (внутри lock) ---
            # clock_timestamp(), не now(): now() = transaction-start,
            # а мы могли ждать advisory lock дольше deadline —
            # требуется ФАКТИЧЕСКОЕ время после получения lock.
            open_now = await conn.fetchval(
                "SELECT ($1::float8 > "
                "extract(epoch from clock_timestamp()))",
                float(market_open_until),
            )
            if not open_now:
                raise BetPlaceError("Ставки закрыты.")

            settled = await conn.fetchval(
                "SELECT 1 FROM bet_settlements WHERE settlement_key = $1",
                settlement_key,
            )
            if settled:
                raise BetPlaceError("Рынок уже рассчитан.")

            # Durable lifecycle: закрытый/отменённый рынок (tournament
            # или match scope) отклоняет placement даже если
            # in-memory состояние устарело.
            market_closed = await conn.fetchval(
                """
                SELECT 1 FROM bet_market_state
                WHERE market_key IN ($1, $2) AND state = 'closed'
                LIMIT 1
                """,
                tournament_id, settlement_key,
            )
            if market_closed:
                raise BetPlaceError("Ставки закрыты.")

            phase_like = f"{tournament_id}_{match_type}_%"
            existing_bet = await conn.fetchval(
                """
                SELECT 1 FROM bets
                WHERE guild_id = $1 AND user_id = $2
                  AND tournament_id = $3
                  AND (match_type = $4 OR match_id LIKE $5)
                LIMIT 1
                """,
                guild_id, user_id, tournament_id, match_type,
                phase_like,
            )
            if existing_bet:
                raise BetPlaceError(
                    "Можно ставить только 1 раз за этап!")

            # --- funds (авторитетная повторная проверка) ---
            balance = await _cash_balance(conn, guild_id, user_id)
            if amount > balance:
                raise BetPlaceError(
                    "Недостаточно средств. "
                    f"Ваш баланс: {balance}.")

            # --- odds: FOR UPDATE + детерминированный shift ---
            is_team_a = team_name == team_a_name
            odds_row = await conn.fetchrow(
                """
                SELECT team_a_odds, team_b_odds,
                       team_a_buffer, team_b_buffer,
                       team_a_name, team_b_name
                FROM match_odds WHERE match_id = $1 FOR UPDATE
                """,
                match_id,
            )
            if odds_row is None:
                # Авторитетный рынок обязан существовать
                # (initialize_match_odds_db при создании матча).
                # Отсутствующая строка = устаревший confirm или
                # неинициализированный рынок — НЕ создаём её
                # автоматически: fail-closed.
                raise BetPlaceError(
                    "Рынок не найден — ставки недоступны.")
            else:
                odds_a = float(odds_row["team_a_odds"])
                odds_b = float(odds_row["team_b_odds"])
                buf_a = int(odds_row["team_a_buffer"])
                buf_b = int(odds_row["team_b_buffer"])
                db_a_name = odds_row["team_a_name"] or team_a_name
                db_b_name = odds_row["team_b_name"] or team_b_name
                # Стороны рынка обязаны совпадать с авторитетным
                # PG-состоянием — stale confirm с чужими/перепутанными
                # именами не должен выбрать сторону по display-name.
                # Пустая строка = legacy-строка без имён, не сверяем.
                if (
                    odds_row["team_a_name"]
                    and team_a_name != odds_row["team_a_name"]
                ) or (
                    odds_row["team_b_name"]
                    and team_b_name != odds_row["team_b_name"]
                ):
                    raise BetPlaceError(
                        "Состав рынка изменился — обновите карточку.")

            actual_odds = (
                odds_a if is_team_a else odds_b)
            actual_odds = max(ODDS_FLOOR, min(ODDS_CEIL, actual_odds))

            if expected_odds is not None and abs(
                    actual_odds - float(expected_odds)
            ) > ODDS_EPSILON:
                raise BetOddsChanged(actual_odds)

            new_a, new_b, new_ab, new_bb = apply_bet_shift(
                odds_a, odds_b, buf_a, buf_b, is_team_a, amount)
            await conn.execute(
                """
                UPDATE match_odds
                SET team_a_odds = $1, team_b_odds = $2,
                    team_a_buffer = $3, team_b_buffer = $4,
                    team_a_name = $5, team_b_name = $6
                WHERE match_id = $7
                """,
                new_a, new_b, new_ab, new_bb,
                db_a_name, db_b_name, match_id,
            )

            # --- ставка ---
            inserted = await conn.fetchval(
                """
                INSERT INTO bets
                    (guild_id, user_id, user_name, tournament_id,
                     match_id, team_name, team_index, amount, odds,
                     match_type)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                ON CONFLICT (guild_id, user_id, tournament_id, match_id)
                DO NOTHING
                RETURNING match_id
                """,
                guild_id, user_id, user_name, tournament_id,
                match_id, team_name, team_index, amount,
                actual_odds, match_type,
            )
            if inserted is None:
                raise BetPlaceError(
                    "Ставка на этот матч уже существует.")

            # --- списание ---
            await _set_cash(
                conn, guild_id, user_id, balance - amount)

            potential = int(amount * actual_odds)
            await record_tx(
                conn, op_id=op_id, guild_id=guild_id,
                user_id=user_id, kind="bet_place", amount=-amount,
                meta={
                    "match_id": match_id,
                    "match_type": match_type,
                    "team_name": team_name,
                    "odds": actual_odds,
                    "potential_payout": potential,
                },
            )

            result = {
                "op_id": op_id,
                "match_id": match_id,
                "match_type": match_type,
                "team_name": team_name,
                "amount": amount,
                "odds": actual_odds,
                "potential_payout": potential,
                "new_odds": {
                    "team_a_odds": new_a, "team_b_odds": new_b,
                    "team_a_buffer": new_ab, "team_b_buffer": new_bb,
                },
            }
            await finish_op(
                conn, op_id, status="done", result=result)
            return result


async def set_market_state(
    *,
    guild_id: int,
    tournament_id: str,
    state: str,
    reason: str = "",
) -> None:
    """Зафиксировать durable-состояние рынка всего турнира.

    ``state='closed'`` — ставки отклоняются place_bet_atomic до
    явного переоткрытия ('open' удаляет маркер). Сериализовано
    с placement общим advisory lock ``t:{tournament_id}`` —
    закрытие не может вклиниться в уже начатую транзакцию ставки
    и наоборот. Идемпотентно.
    """
    from storage.db import get_pool

    if state not in ("closed", "open"):
        raise ValueError(f"bad market state: {state}")
    pool = await get_pool()
    async with pool.acquire() as conn:
        await _ensure_market_state_table(conn)
        async with conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock("
                "hashtextextended($1, 0))",
                f"t:{tournament_id}",
            )
            if state == "open":
                await conn.execute(
                    "DELETE FROM bet_market_state "
                    "WHERE market_key = $1",
                    tournament_id,
                )
            else:
                await conn.execute(
                    """
                    INSERT INTO bet_market_state
                        (market_key, guild_id, state, reason)
                    VALUES ($1, $2, 'closed', $3)
                    ON CONFLICT (market_key) DO UPDATE
                    SET state = 'closed', reason = $3,
                        updated_at = now()
                    """,
                    tournament_id, int(guild_id), reason[:200],
                )
