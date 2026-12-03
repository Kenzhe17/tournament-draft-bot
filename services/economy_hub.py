"""Economy Hub 3.0 — сборка данных личного экономического хаба.

Показывает: наличные, банк, spendable REP (из авторитетного
rep_balance_store), статус daily-награды. REP и монеты не
смешиваются — разные строки, разные единицы.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EconomyHubData:
    guild_id: int
    user_id: int
    cash: int
    bank: int
    rep_spendable: int
    rep_earned: int
    rep_spent: int
    daily_can_claim: bool
    daily_reward: int
    daily_streak: int
    daily_next_ts: int
    daily_next_streak: int
    has_profile: bool = True


async def get_hub_data(guild_id: int, user_id: int) -> EconomyHubData:
    from storage.daily_bonus import daily_status
    from storage.player_stats_store import player_stats_store
    from storage.rep_balance_store import rep_balance_store
    from storage.user_balance_store import user_balance_store
    from storage.user_bank_store import user_bank_store

    guild_id = int(guild_id)
    user_id = int(user_id)

    stats, cash, bank, rep_info, daily = await _gather(
        guild_id, user_id)

    return EconomyHubData(
        guild_id=guild_id,
        user_id=user_id,
        cash=cash,
        bank=bank,
        rep_spendable=int(rep_info.get("balance", 0)),
        rep_earned=int(rep_info.get("earned_total", 0)),
        rep_spent=int(rep_info.get("spent_total", 0)),
        daily_can_claim=daily.can_claim,
        daily_reward=daily.reward,
        daily_streak=daily.streak,
        daily_next_ts=daily.next_available_ts,
        daily_next_streak=daily.next_streak,
        has_profile=stats is not None,
    )


async def _gather(guild_id: int, user_id: int):
    """Параллельное чтение независимых источников."""
    import asyncio

    from storage.daily_bonus import daily_status
    from storage.player_stats_store import player_stats_store
    from storage.rep_balance_store import rep_balance_store
    from storage.user_balance_store import user_balance_store
    from storage.user_bank_store import user_bank_store

    stats, cash, bank, rep_info, daily = await asyncio.gather(
        player_stats_store.get(guild_id, user_id),
        user_balance_store.get_balance(guild_id, user_id),
        user_bank_store.get_bank_balance(guild_id, user_id),
        rep_balance_store.get_info(guild_id, user_id),
        daily_status(guild_id, user_id),
        return_exceptions=False,
    )
    return stats, cash, bank, rep_info, daily
