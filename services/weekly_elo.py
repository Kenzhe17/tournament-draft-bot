"""Weekly ELO: оркестрация начисления за результаты матчей.

Вызывается из views/matches_view.py после подтверждения победителя
(ConfirmFinalWinnerButton._confirm_impl → store.set). Данные уже
зафиксированы в tournament/match_history — здесь только ELO.

Гарантии:
- дедупликация — PRIMARY KEY (guild_id, match_id) в elo_match_events;
- ошибка применения → событие в elo_pending_events, обрабатывается
  на тиках daily-loop (cogs/banner.py), результат не теряется;
- после успешного начисления карточка ratings_elo обновляется
  немедленно (edit существующего сообщения); при сбое Discord
  карточку догоняет периодический рефреш.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


async def on_match_confirmed(
    guild_id: int, match_id: str,
    winner_ids: list[int], loser_ids: list[int],
    *, bot=None, guild=None,
) -> dict[str, Any]:
    """Начислить ELO за подтверждённый матч и обновить карточку.

    Никогда не бросает исключений наружу — результат матча уже
    подтверждён, ошибка ELO не должна ломать UI подтверждения.
    При сбое начисления событие уходит в очередь повторов.
    """
    from storage import weekly_elo_store as store
    from services.ratings_board import week_start_almaty

    # Период матча фиксируется в момент подтверждения — событие из
    # очереди повторов начислится в исходную неделю, даже если
    # обработается после границы.
    period = week_start_almaty()
    try:
        res = await store.apply_match_result(
            guild_id, match_id, winner_ids, loser_ids,
            period_start=period)
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "weekly elo apply failed guild=%s match=%s", guild_id,
            match_id)
        try:
            await store.enqueue_pending(
                guild_id, match_id, winner_ids, loser_ids,
                period_start=period)
            # Немедленная повторная попытка из очереди — закрывает
            # случайный транзиентный сбой без ожидания тика.
            await store.process_pending_elo(guild_id, bot=bot)
        except Exception:  # noqa: BLE001
            logger.exception(
                "weekly elo enqueue/retry failed guild=%s match=%s",
                guild_id, match_id)
        return {"applied": False, "error": str(exc)}

    if res.get("applied") and bot is not None and guild is not None:
        await store.refresh_elo_card(bot, guild)
    return res
