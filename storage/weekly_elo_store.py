"""Weekly ELO: недельный рейтинг за результаты матчей турниров (PG).

Три таблицы:

- weekly_elo(guild_id, period_start, user_id) — текущий недельный
  ELO игрока + последнее изменение (для строки рейтинга 🟢/🔴).
  Строки НЕ удаляются при недельной ротации — история сохраняется.
- elo_match_events(guild_id, match_id) — журнал обработанных
  матчей: PRIMARY KEY гарантирует, что один матч начисляет ELO
  ровно один раз, даже при параллельных/повторных вызовах.
- elo_pending_events — очередь повторной обработки: если применение
  ELO упало (БД/временная ошибка), событие сохраняется и
  обрабатывается на тиках daily-loop, результат не теряется.

Период — неделя Asia/Almaty (week_start_almaty), та же, что у
Voice/Message Activity.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from typing import Any

from storage.db import get_pool

logger = logging.getLogger(__name__)

_DDL_LOCK_KEY = 0x57454C4F31  # "WELO1"

# period_start по умолчанию для строк, созданных до появления
# колонки — sentinel «период неизвестен», восстанавливается
# из created_at при обработке.
_UNKNOWN_PERIOD = date(1970, 1, 1)
# После стольких неудачных попыток событие перестаёт блокировать
# недельную ротацию TOP-3 (остаётся в очереди и ретраится дальше —
# при позднем восстановлении начислится в свой период).
MAX_PENDING_ATTEMPTS = 30

# Максимальное изменение рейтинга за один матч. Расчётная дельта
# формулы ограничивается этим диапазоном, затем применяется
# нижняя граница elo >= 0 — в last_delta сохраняется фактическая
# дельта (new_elo - old_elo), а не расчётная.
MAX_ELO_DELTA = 20
MIN_ELO = 0
# Стартовый рейтинг нового игрока недели (и первого игрока
# нового периода): строка weekly_elo создаётся только после
# матча, поэтому база учитывается и в среднем, и в new_elo.
DEFAULT_ELO = 100

_DDL = """
CREATE TABLE IF NOT EXISTS weekly_elo (
    guild_id     BIGINT NOT NULL,
    period_start DATE   NOT NULL,
    user_id      BIGINT NOT NULL,
    elo          INTEGER NOT NULL DEFAULT 0,
    last_delta   INTEGER,
    last_result  TEXT,
    last_match_id TEXT,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, period_start, user_id)
);
CREATE TABLE IF NOT EXISTS elo_match_events (
    guild_id     BIGINT NOT NULL,
    match_id     TEXT   NOT NULL,
    period_start DATE   NOT NULL,
    winner_ids   JSONB  NOT NULL,
    loser_ids    JSONB  NOT NULL,
    applied_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (guild_id, match_id)
);
CREATE TABLE IF NOT EXISTS elo_pending_events (
    id           BIGSERIAL PRIMARY KEY,
    guild_id     BIGINT NOT NULL,
    match_id     TEXT   NOT NULL,
    period_start DATE   NOT NULL DEFAULT '1970-01-01',
    winner_ids   JSONB  NOT NULL,
    loser_ids    JSONB  NOT NULL,
    attempts     INTEGER NOT NULL DEFAULT 0,
    last_error   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (guild_id, match_id)
);
-- Период матча для событий, поставленных до появления колонки.
ALTER TABLE elo_pending_events
    ADD COLUMN IF NOT EXISTS period_start DATE NOT NULL
    DEFAULT '1970-01-01';
"""

_ready = False


async def _ensure() -> None:
    global _ready
    if _ready:
        return
    pool = await get_pool()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", _DDL_LOCK_KEY)
        await conn.execute(_DDL)
    _ready = True


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _win_delta(diff: float) -> int:
    """diff = player_elo - weekly_average. Ниже среднего — больше."""
    return round(20 * _clamp(1 - diff / 200, 0.5, 1.5))


# V4: поражение смягчено на 40% — LOSS_MULTIPLIER=0.60.
# При diff=0: победа +20, поражение −12.
LOSS_MULTIPLIER = 0.60


def _loss_delta(diff: float) -> int:
    return -round(
        20 * _clamp(1 + diff / 200, 0.5, 1.5) * LOSS_MULTIPLIER)


def _actual_delta(old_elo: int, calculated: int) -> tuple[int, int]:
    """(new_elo, actual_delta) с учётом ограничений V3.

    calculated уже ограничен ±MAX_ELO_DELTA; затем рейтинг не
    может уйти ниже MIN_ELO, поэтому фактическая дельта может
    быть меньше расчётной по модулю (вплоть до 0).
    """
    calculated = max(-MAX_ELO_DELTA, min(MAX_ELO_DELTA, calculated))
    new_elo = max(MIN_ELO, old_elo + calculated)
    return new_elo, new_elo - old_elo


async def apply_match_result(
    guild_id: int, match_id: str,
    winner_ids: list[int], loser_ids: list[int],
    *, period_start: date | None = None,
) -> dict[str, Any]:
    """Начислить ELO за один завершённый матч. Идемпотентно.

    Одна транзакция: claim матча в elo_match_events (PK — защита от
    повторного начисления) + пересчёт рейтингов всех участников.
    Среднее ELO — по уникальным игрокам, сыгравшим матч в этой
    неделе (текущие значения + участники этого матча с elo=0).

    period_start — период матча. Для событий из очереди повторов
    передаётся исходная неделя, чтобы результат воскресного матча
    не «переезжал» в новую неделю.

    Возвращает {"applied": bool, "deltas": {uid: delta},
    "period_start": date}.
    """
    from services.ratings_board import week_start_almaty

    await _ensure()
    period = period_start or week_start_almaty()
    winners = sorted({int(u) for u in winner_ids})
    losers = sorted(
        {int(u) for u in loser_ids} - set(winners))
    participants = winners + losers
    if not participants:
        return {"applied": False, "deltas": {},
                "period_start": period, "reason": "empty"}

    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            # Claim события: PK (guild_id, match_id). Повторный вызов
            # или параллельный дубль получит 0 строк — ELO не
            # начисляется дважды.
            claimed = await conn.fetchval(
                """INSERT INTO elo_match_events
                     (guild_id, match_id, period_start,
                      winner_ids, loser_ids)
                   VALUES ($1,$2,$3,$4::jsonb,$5::jsonb)
                   ON CONFLICT (guild_id, match_id) DO NOTHING
                   RETURNING match_id""",
                guild_id, match_id, period,
                json.dumps(winners), json.dumps(losers))
            if claimed is None:
                return {"applied": False, "deltas": {},
                        "period_start": period,
                        "reason": "duplicate"}

            # V4.1: база среднего — только участники этого матча
            # (лобби winners+losers), а не весь пул недели.
            # ELO берётся до применения результатов матча;
            # участник без строки считается с DEFAULT_ELO.
            rows = await conn.fetch(
                """SELECT user_id, elo FROM weekly_elo
                   WHERE guild_id=$1 AND period_start=$2
                     AND user_id = ANY($3::bigint[])""",
                guild_id, period, participants)
            elos = {int(r["user_id"]): int(r["elo"]) for r in rows}
            for uid in participants:
                # Новый игрок недели стартует с DEFAULT_ELO —
                # участвует в среднем и получает дельту от 100.
                elos.setdefault(uid, DEFAULT_ELO)
            avg = sum(elos.values()) / len(elos)

            deltas: dict[int, int] = {}
            new_elos: dict[int, int] = {}
            for uid in winners:
                new_elos[uid], deltas[uid] = _actual_delta(
                    elos[uid], _win_delta(elos[uid] - avg))
            for uid in losers:
                new_elos[uid], deltas[uid] = _actual_delta(
                    elos[uid], _loss_delta(elos[uid] - avg))

            # Upsert в детерминированном порядке user_id — снижает
            # риск deadlock между параллельными матчами.
            # delta здесь — фактическая (после clamp ±MAX_ELO_DELTA
            # и границы MIN_ELO), её же видит игрок в карточке.
            # INSERT пишет new_elo (включает базу DEFAULT_ELO для
            # новых игроков); UPDATE добавляет фактическую дельту
            # к текущему значению — текущие рейтинги не сбрасываются.
            for uid in sorted(deltas):
                delta = deltas[uid]
                result = "win" if uid in winners else "loss"
                await conn.execute(
                    """INSERT INTO weekly_elo
                         (guild_id, period_start, user_id, elo,
                          last_delta, last_result, last_match_id)
                       VALUES ($1,$2,$3,$8,$5,$6,$7)
                       ON CONFLICT (guild_id, period_start, user_id)
                       DO UPDATE SET
                           elo = weekly_elo.elo + $4,
                           last_delta = $5,
                           last_result = $6,
                           last_match_id = $7,
                           updated_at = now()""",
                    guild_id, period, uid, delta, delta, result,
                    match_id, new_elos[uid])
    logger.info(
        "weekly elo applied guild=%s match=%s players=%d avg=%.1f",
        guild_id, match_id, len(deltas), avg)
    return {"applied": True, "deltas": deltas,
            "period_start": period}


async def leaderboard(
    guild_id: int, start: date, *, limit: int, offset: int = 0
) -> tuple[list[dict[str, Any]], int]:
    """Страница недельного рейтинга ELO + total.

    Только игроки, сыгравшие хотя бы один матч на этой неделе.
    """
    await _ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT user_id, elo, last_delta, last_result
               FROM weekly_elo
               WHERE guild_id=$1 AND period_start=$2
               ORDER BY elo DESC, user_id ASC
               LIMIT $3 OFFSET $4""",
            guild_id, start, limit, offset)
        total = await conn.fetchval(
            """SELECT COUNT(*) FROM weekly_elo
               WHERE guild_id=$1 AND period_start=$2""",
            guild_id, start)
    return ([dict(r) for r in rows], int(total or 0))


async def weekly_rank(
    guild_id: int, start: date, user_id: int
) -> dict[str, Any] | None:
    """Позиция и данные пользователя в недельном ELO (или None)."""
    await _ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """WITH totals AS (
                   SELECT user_id, elo, last_delta, last_result,
                          last_match_id
                   FROM weekly_elo
                   WHERE guild_id=$1 AND period_start=$2
               )
               SELECT t.elo, t.last_delta, t.last_result,
                   t.last_match_id,
                   (SELECT COUNT(*) FROM totals x
                    WHERE x.elo > t.elo
                       OR (x.elo = t.elo AND x.user_id < t.user_id)
                   ) + 1 AS rank
               FROM totals t WHERE t.user_id=$3""",
            guild_id, start, user_id)
    return dict(row) if row else None


async def user_match_stats(
    guild_id: int, start: date, user_id: int
) -> dict[str, int]:
    """Счётчики матчей игрока за неделю: победы/поражения.

    Источник — elo_match_events: только матчи, реально
    начислившие ELO в этом периоде (включая обработанные из
    очереди повторов — у них period_start исходной недели).
    matches = wins + losses; внутри одного события игрок не
    может быть одновременно в winner_ids и loser_ids.
    """
    await _ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT
                 COUNT(*) FILTER (
                   WHERE winner_ids @> $3::jsonb) AS wins,
                 COUNT(*) FILTER (
                   WHERE loser_ids @> $3::jsonb) AS losses
               FROM elo_match_events
               WHERE guild_id=$1 AND period_start=$2""",
            guild_id, start, json.dumps([int(user_id)]))
    wins = int(row["wins"] or 0)
    losses = int(row["losses"] or 0)
    return {"wins": wins, "losses": losses,
            "matches": wins + losses}


async def details_map(
    guild_id: int, period_start: date, user_ids: list[int]
) -> dict[int, dict[str, Any]]:
    """user_id → {elo, last_delta, last_result} для отображения."""
    if not user_ids:
        return {}
    await _ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT user_id, elo, last_delta, last_result
               FROM weekly_elo
               WHERE guild_id=$1 AND period_start=$2
                 AND user_id = ANY($3::bigint[])""",
            guild_id, period_start, list(user_ids))
    return {int(r["user_id"]): dict(r) for r in rows}


async def top_n(
    guild_id: int, period_start: date, n: int
) -> list[tuple[int, int]]:
    """TOP-N по elo за указанный период — для weekly_rewards."""
    await _ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT user_id, elo AS total FROM weekly_elo
               WHERE guild_id=$1 AND period_start=$2
                 AND elo <> 0
               ORDER BY elo DESC, user_id ASC
               LIMIT $3""",
            guild_id, period_start, n)
    return [(int(r["user_id"]), int(r["total"])) for r in rows]


async def enqueue_pending(
    guild_id: int, match_id: str,
    winner_ids: list[int], loser_ids: list[int],
    *, period_start: date | None = None,
) -> None:
    """Поставить событие в очередь повторной обработки.

    Вызывается, когда apply_match_result упал — результат матча
    не теряется: процессор очереди повторит на тиках daily-loop.
    period_start фиксирует неделю матча — повторное начисление
    произойдёт в исходный период, даже если очередь обработается
    после недельной границы.
    """
    from services.ratings_board import week_start_almaty

    await _ensure()
    period = period_start or week_start_almaty()
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO elo_pending_events
                 (guild_id, match_id, period_start,
                  winner_ids, loser_ids)
               VALUES ($1,$2,$3,$4::jsonb,$5::jsonb)
               ON CONFLICT (guild_id, match_id) DO NOTHING""",
            guild_id, match_id, period,
            json.dumps(sorted({int(u) for u in winner_ids})),
            json.dumps(sorted({int(u) for u in loser_ids})))


async def has_pending_before(guild_id: int, period: date) -> bool:
    """Есть ли в очереди события матчей прошлых недель.

    Пока они не обработаны, TOP-3 предыдущей недели может быть
    неполным — ротация наград ELO должна подождать.
    """
    await _ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        n = await conn.fetchval(
            """SELECT COUNT(*) FROM elo_pending_events
               WHERE guild_id=$1 AND period_start < $2
                 AND attempts < $3""",
            guild_id, period, MAX_PENDING_ATTEMPTS)
    return bool(n)


async def process_pending_elo(guild_id: int, bot=None) -> int:
    """Обработать очередь elo_pending_events. Возвращает число
    завершённых событий (включая уже применённые дубли)."""
    await _ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT * FROM elo_pending_events
               WHERE guild_id=$1 ORDER BY id""",
            guild_id)
    done = 0
    guild = bot.get_guild(guild_id) if bot is not None else None
    for r in rows:
        mid = r["match_id"]
        try:
            winners_raw = r["winner_ids"]
            losers_raw = r["loser_ids"]
            if isinstance(winners_raw, str):
                winners_raw = json.loads(winners_raw)
            if isinstance(losers_raw, str):
                losers_raw = json.loads(losers_raw)
            winners = [int(x) for x in (winners_raw or [])]
            losers = [int(x) for x in (losers_raw or [])]
            # Legacy-строки без period_start (sentinel 1970-01-01):
            # неделя матча восстанавливается по created_at —
            # момент постановки в очередь ≈ подтверждение результата.
            period = r["period_start"]
            if period == _UNKNOWN_PERIOD:
                from services.ratings_board import week_start_almaty
                created = r["created_at"]
                period = (week_start_almaty(created)
                          if created is not None
                          else week_start_almaty())
            res = await apply_match_result(
                guild_id, mid, winners, losers,
                period_start=period)
        except Exception as exc:  # noqa: BLE001
            async with pool.acquire() as conn:
                await conn.execute(
                    """UPDATE elo_pending_events
                       SET attempts = attempts + 1,
                           last_error = $3
                       WHERE id=$1 AND guild_id=$2""",
                    r["id"], guild_id, str(exc)[:500])
            logger.warning(
                "weekly elo pending retry guild=%s match=%s: %s",
                guild_id, mid, exc)
            continue
        async with pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM elo_pending_events WHERE id=$1",
                r["id"])
        done += 1
        # Позднее событие прошлой недели могло примениться ПОСЛЕ
        # фиксации TOP-3 (событие доходило до MAX_PENDING_ATTEMPTS
        # и не блокировало ротацию) — снимок weekly_rewards
        # пересинхронизируем, иначе история разойдётся с weekly_elo.
        if res.get("applied") and res.get("period_start"):
            try:
                from services.ratings_board import week_start_almaty
                from storage.weekly_rewards_store import (
                    resync_elo_winners)
                if res["period_start"] < week_start_almaty():
                    await resync_elo_winners(guild_id)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "weekly elo winners resync failed guild=%s",
                    guild_id)
        if res.get("applied") and bot is not None and guild is not None:
            await refresh_elo_card(bot, guild)
    return done


# Разовая миграция V3: полный сброс Weekly ELO — все игроки
# начинают новый период со START_ELO (DEFAULT_ELO=100).
_RESET_MIGRATION = "reset_weekly_elo_v3_2026"


async def reset_all_elo() -> bool:
    """Полный сброс Weekly ELO для всех гильдий. Идемпотентно.

    Маркер в db_migrations: повторный запуск — no-op (даже если
    маркер потерян, DELETE-ы сами по себе безопасны). Одна
    транзакция: weekly_elo, elo_match_events и elo_pending_events
    очищаются полностью (матчи/победы/поражения/win rate/дельты
    обнуляются), из weekly_rewards удаляются только строки
    kind='elo' (история TOP-3). Голосовой и текстовый рейтинги,
    турниры, REP, профили и прочие данные не затрагиваются.

    Новые/вернувшиеся игроки стартуют с DEFAULT_ELO=100 при
    следующем матче (см. apply_match_result).

    Возвращает True, если сброс был применён.
    """
    await _ensure()
    from storage import weekly_rewards_store as _wrs
    await _wrs._ensure()
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """CREATE TABLE IF NOT EXISTS db_migrations (
                       migration_name TEXT PRIMARY KEY,
                       applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                   )""")
            done = await conn.fetchval(
                """SELECT EXISTS (
                       SELECT 1 FROM db_migrations
                       WHERE migration_name=$1)""",
                _RESET_MIGRATION)
            if done:
                return False
            await conn.execute("DELETE FROM weekly_elo")
            await conn.execute("DELETE FROM elo_match_events")
            await conn.execute("DELETE FROM elo_pending_events")
            await conn.execute(
                "DELETE FROM weekly_rewards WHERE kind='elo'")
            await conn.execute(
                """INSERT INTO db_migrations (migration_name)
                   VALUES ($1) ON CONFLICT DO NOTHING""",
                _RESET_MIGRATION)
    logger.warning(
        "weekly elo FULL RESET applied (migration %s): "
        "weekly_elo/elo_match_events/elo_pending_events cleared, "
        "weekly_rewards kind='elo' removed",
        _RESET_MIGRATION)
    return True


async def refresh_elo_card(bot, guild) -> str | None:
    """Немедленное обновление карточки ELO Activity (edit in-place).

    Возвращает статус publish_panel или None при ошибке — ошибка
    не должна ломать начисление ELO: карточку догонит периодический
    рефреш и/или повторная обработка очереди.
    """
    try:
        from services import d8_panels
        return await d8_panels.publish_panel(bot, guild, "ratings_elo")
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "elo card refresh failed guild=%s: %s", guild.id, exc)
        return None
