"""Hall of Fame 5.0 — weekly periods, metrics and finalization.

Период: неделя понедельник 00:00 → следующий понедельник 00:00
по ``Asia/Almaty`` (настройка задокументирована в
HALL_OF_FAME_SPEC.md; ``WEEKLY_TIMEZONE`` — единственная точка
конфигурации).

Метрики недели (все — из committed-записей, без новых
authoritative-источников):

- ``elo``      — SUM(match_history.elo_change) за период.
                 Отрицательные изменения учитываются; админские
                 правки рейтинга не пишут match_history.
- ``ult_elo``  — SUM(ult_elo_history.elo_change), format='solo'.
                 Таблица глобальная (без guild_id) — см. документацию.
- ``coins``    — composite: economy_transactions (kind IN
                 ('daily','robbery'), amount>0) +
                 match_coin_grants (granted_at в периоде,
                 исключая refund-префиксы shopref:/nickref:) +
                 hof_coin_events (forward-tracking: нетто-выигрыш
                 ставок/blackjack). Transfers, bank, refunds,
                 admin grants и wagering turnover не считаются.
- ``xp``       — SUM(player_xp_grants.amount) за период.
- ``rep``      — SUM(reputation_transactions.amount) за период,
                 source != 'ADMIN_ADJUSTMENT' (итого заработанная
                 репутация; spendable-баланс не используется).

Финализация: ``finalize_period`` идемпотентна (PK результата),
winner требует metric_value > 0 — «все по нулям» не даёт титула.
Tie policy: единственный победитель — ORDER BY metric DESC,
user_id ASC (детерминированно).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

WEEKLY_TIMEZONE = ZoneInfo("Asia/Almaty")

# category -> (title, badge_key, emoji_key)
WEEKLY_CATEGORIES: tuple[tuple[str, str, str, str], ...] = (
    ("elo", "player of the week", "hof_elo", "podium_gold"),
    ("ult_elo", "ultimatum star", "hof_ultimatum", "podium_silver"),
    ("coins", "fortune keeper", "hof_economy", "podium_gold"),
    ("rep", "community favorite", "hof_rep", "podium_silver"),
    ("xp", "most dedicated", "hof_xp", "podium_bronze"),
)
CATEGORY_KEYS = frozenset(c for c, *_ in WEEKLY_CATEGORIES)

# Источники economy_transactions, считающиеся заработком.
_ECON_EARNING_KINDS = ("daily", "robbery")
# Префиксы match_coin_grants, которые являются refund/compensation,
# а не заработком.
_GRANT_EXCLUDE_PREFIXES = ("shopref:", "nickref:")

PERIOD_KEY_FMT = "%Y-%m-%d"


def _period_bounds(period_key: str) -> tuple[datetime, datetime]:
    """(start_utc, end_utc) для period_key 'YYYY-MM-DD' (понедельник)."""
    start_local = datetime.strptime(period_key, PERIOD_KEY_FMT).replace(
        tzinfo=WEEKLY_TIMEZONE
    )
    end_local = start_local + timedelta(days=7)
    return (
        start_local.astimezone(timezone.utc),
        end_local.astimezone(timezone.utc),
    )


def period_key_for(dt: datetime) -> str:
    """period_key недели, содержащей момент ``dt``."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(WEEKLY_TIMEZONE)
    monday = local.date() - timedelta(days=local.weekday())
    return monday.strftime(PERIOD_KEY_FMT)


def current_period_key(now: datetime | None = None) -> str:
    return period_key_for(now or datetime.now(timezone.utc))


def previous_period_key(period_key: str | None = None) -> str:
    key = period_key or current_period_key()
    start_local = datetime.strptime(key, PERIOD_KEY_FMT).replace(
        tzinfo=WEEKLY_TIMEZONE
    )
    prev = start_local - timedelta(days=7)
    return prev.strftime(PERIOD_KEY_FMT)


async def _table_exists(conn, name: str) -> bool:
    return bool(await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
        "WHERE table_schema='public' AND table_name=$1)", name))


# ---------------------------------------------------------------------------
# Метрики
# ---------------------------------------------------------------------------

async def _weekly_elo(guild_id: int, start, end) -> list[dict[str, Any]]:
    """Net ELO growth за период (match_history.elo_change)."""
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        if not await _table_exists(conn, "match_history"):
            return []
        rows = await conn.fetch(
            """
            SELECT user_id, SUM(elo_change) AS metric, MAX(name) AS name
            FROM (
                SELECT mh.user_id, mh.elo_change,
                       COALESCE(ps.name, '') AS name
                FROM match_history mh
                LEFT JOIN player_stats ps
                  ON ps.guild_id = mh.guild_id AND ps.user_id = mh.user_id
                WHERE mh.guild_id = $1
                  AND mh.date >= $2 AND mh.date < $3
                  AND mh.user_id > 0
            ) t
            GROUP BY user_id
            """,
            int(guild_id), start.replace(tzinfo=None), end.replace(tzinfo=None),
        )
    # match_history.date — naive TIMESTAMP (UTC).
    return [
        {"user_id": int(r["user_id"]), "metric": int(r["metric"] or 0),
         "name": str(r["name"] or "")}
        for r in rows
    ]


async def _weekly_ult_elo(start, end) -> list[dict[str, Any]]:
    """Net Solo ELO growth за период (ult_elo_history).

    Таблица глобальная — guild-изоляция невозможна на уровне
    хранения; см. HALL_OF_FAME_DATA_CONTRACT.md.
    """
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        if not await _table_exists(conn, "ult_elo_history"):
            return []
        rows = await conn.fetch(
            """
            SELECT player_id AS user_id, SUM(elo_change) AS metric
            FROM ult_elo_history
            WHERE format = 'solo'
              AND created_at >= $1 AND created_at < $2
              AND player_id > 0
            GROUP BY player_id
            """,
            start, end,
        )
    return [
        {"user_id": int(r["user_id"]), "metric": int(r["metric"] or 0),
         "name": ""}
        for r in rows
    ]


async def _weekly_coins(guild_id: int, start, end) -> list[dict[str, Any]]:
    """Легитимно заработанные монеты за период (composite)."""
    from storage.db import get_pool

    totals: dict[int, int] = {}
    names: dict[int, str] = {}

    def _add(uid: int, amount: int) -> None:
        if uid > 0 and amount > 0:
            totals[uid] = totals.get(uid, 0) + int(amount)

    pool = await get_pool()
    async with pool.acquire() as conn:
        # 1) economy_transactions: daily + robbery (earnings kinds).
        if await _table_exists(conn, "economy_transactions"):
            rows = await conn.fetch(
                """
                SELECT user_id, SUM(amount) AS total
                FROM economy_transactions
                WHERE guild_id = $1 AND amount > 0
                  AND kind = ANY($2)
                  AND created_at >= $3 AND created_at < $4
                GROUP BY user_id
                """,
                int(guild_id), list(_ECON_EARNING_KINDS), start, end,
            )
            for r in rows:
                _add(int(r["user_id"]), int(r["total"] or 0))

        # 2) match_coin_grants — committed idempotent grants.
        #    Исключаем ЯВНО классифицированные не-заработки:
        #    shopref:/nickref: — возвраты покупок/ников;
        #    robitem: — компенсация дубликата предмета ограбления;
        #    %:comp — компенсации ивентов. Списки пополняются по
        #    мере классификации источников; неизвестные префиксы
        #    считаются earning (grant table — только зачисления,
        #    списаний там нет).
        if await _table_exists(conn, "match_coin_grants"):
            rows = await conn.fetch(
                """
                SELECT user_id, SUM(amount) AS total
                FROM match_coin_grants
                WHERE guild_id = $1 AND amount > 0
                  AND granted_at >= $2 AND granted_at < $3
                  AND NOT (match_id LIKE 'shopref:%'
                           OR match_id LIKE 'nickref:%'
                           OR match_id LIKE 'robitem:%'
                           OR match_id LIKE '%:comp')
                GROUP BY user_id
                """,
                int(guild_id), start, end,
            )
            for r in rows:
                _add(int(r["user_id"]), int(r["total"] or 0))

        # 3) hof_coin_events — forward-tracking (bet/blackjack net).
        from storage.hof_weekly_store import ensure_schema as _hof_ddl

        await _hof_ddl(conn)
        rows = await conn.fetch(
            """
            SELECT user_id, SUM(amount) AS total
            FROM hof_coin_events
            WHERE guild_id = $1 AND amount > 0
              AND created_at >= $2 AND created_at < $3
            GROUP BY user_id
            """,
            int(guild_id), start, end,
        )
        for r in rows:
            _add(int(r["user_id"]), int(r["total"] or 0))

        # display names
        if await _table_exists(conn, "player_stats"):
            for r in await conn.fetch(
                "SELECT user_id, name FROM player_stats WHERE guild_id=$1",
                int(guild_id),
            ):
                names[int(r["user_id"])] = str(r["name"] or "")

    return [
        {"user_id": uid, "metric": totals[uid],
         "name": names.get(uid, "")}
        for uid in sorted(totals)
    ]


async def _weekly_xp(guild_id: int, start, end) -> list[dict[str, Any]]:
    """XP gained за период (player_xp_grants — committed grants)."""
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        if not await _table_exists(conn, "player_xp_grants"):
            return []
        rows = await conn.fetch(
            """
            SELECT user_id, SUM(amount) AS metric
            FROM player_xp_grants
            WHERE guild_id = $1 AND amount > 0
              AND created_at >= $2 AND created_at < $3
              AND user_id > 0
            GROUP BY user_id
            """,
            int(guild_id), start, end,
        )
    return [
        {"user_id": int(r["user_id"]), "metric": int(r["metric"] or 0),
         "name": ""}
        for r in rows
    ]


async def _weekly_rep(guild_id: int, start, end) -> list[dict[str, Any]]:
    """REP earned за период (без ADMIN_ADJUSTMENT)."""
    from storage.db import get_pool

    pool = await get_pool()
    async with pool.acquire() as conn:
        if not await _table_exists(conn, "reputation_transactions"):
            return []
        rows = await conn.fetch(
            """
            SELECT user_id, SUM(amount) AS metric,
                   MAX(name) AS name
            FROM (
                SELECT rt.user_id, rt.amount,
                       COALESCE(ps.name, '') AS name
                FROM reputation_transactions rt
                LEFT JOIN player_stats ps
                  ON ps.guild_id = rt.guild_id
                 AND ps.user_id = rt.user_id
                WHERE rt.guild_id = $1
                  AND rt.source <> 'ADMIN_ADJUSTMENT'
                  AND rt.created_at >= $2 AND rt.created_at < $3
                  AND rt.user_id > 0
            ) t
            GROUP BY user_id
            """,
            int(guild_id), start, end,
        )
    return [
        {"user_id": int(r["user_id"]), "metric": int(r["metric"] or 0),
         "name": str(r["name"] or "")}
        for r in rows
    ]


_METRIC_FETCHERS = {
    "elo": _weekly_elo,
    "ult_elo": _weekly_ult_elo,
    "coins": _weekly_coins,
    "xp": _weekly_xp,
    "rep": _weekly_rep,
}


def _rank_entries(
    entries: list[dict[str, Any]], *, limit: int | None = None
) -> list[dict[str, Any]]:
    """Сортировка metric DESC, user_id ASC + ранги (детерминированно)."""
    ordered = sorted(
        entries,
        key=lambda e: (-int(e["metric"]), int(e["user_id"])),
    )
    out = []
    for i, e in enumerate(ordered, 1):
        out.append({
            "rank": i,
            "user_id": int(e["user_id"]),
            "name": str(e.get("name") or ""),
            "metric": int(e["metric"]),
        })
        if limit is not None and i >= limit:
            break
    return out


async def weekly_leaderboard(
    guild_id: int,
    category: str,
    period_key: str,
    *,
    limit: int | None = 10,
) -> dict[str, Any]:
    """Рейтинг категории за период.

    Возвращает {"entries": [...], "total": N, "period_key": ...,
    "coverage": "full"|"partial"}. Пустой список — нет данных,
    НЕ «все по нулям» (метрика=0 записи включаются в рейтинг,
    но winner требует >0).
    """
    if category not in _METRIC_FETCHERS:
        raise ValueError(f"unknown weekly category: {category}")
    start, end = _period_bounds(period_key)
    from storage import db as _db
    if not _db.DATABASE_URL:
        return {
            "entries": [], "total": 0, "period_key": period_key,
            "start": start, "end": end, "coverage": "unavailable",
        }
    fetcher = _METRIC_FETCHERS[category]
    if category == "ult_elo":
        raw = await fetcher(start, end)
    else:
        raw = await fetcher(int(guild_id), start, end)
    ranked = _rank_entries(raw, limit=None)
    total = len(ranked)
    entries = ranked[:limit] if limit else ranked
    # coverage: период ещё не закрыт — live-метрики частичные.
    now = datetime.now(timezone.utc)
    coverage = "full" if now >= end else "live"
    return {
        "entries": entries,
        "total": total,
        "period_key": period_key,
        "start": start,
        "end": end,
        "coverage": coverage,
    }


async def user_weekly_rank(
    guild_id: int,
    category: str,
    period_key: str,
    user_id: int,
) -> dict[str, Any] | None:
    """Позиция пользователя в недельном рейтинге (None — нет метрики)."""
    board = await weekly_leaderboard(
        guild_id, category, period_key, limit=None
    )
    for e in board["entries"]:
        if e["user_id"] == int(user_id):
            return e
    return None


# ---------------------------------------------------------------------------
# Финализация
# ---------------------------------------------------------------------------

async def _winner_for_category(
    guild_id: int, category: str, period_key: str
) -> dict[str, Any] | None:
    """Победитель категории: metric > 0, детерминированный tie-break."""
    board = await weekly_leaderboard(
        guild_id, category, period_key, limit=None
    )
    for e in board["entries"]:
        if e["metric"] > 0:
            return e
    return None


async def finalize_period(
    guild_id: int,
    period_key: str,
    *,
    resolve_name=None,
) -> dict[str, Any]:
    """Финализировать все 5 категорий периода (идемпотентно).

    Для каждой категории: вычислить победителя → записать
    hof_weekly_results (PK — один результат) + hof_weekly_wins
    (badge/history). Возвращает сводку {category: status}.
    """
    from storage.hof_weekly_store import (
        get_weekly_result,
        record_weekly_win,
        upsert_weekly_result,
    )

    summary: dict[str, Any] = {}
    for category, title, badge_key, _emoji in WEEKLY_CATEGORIES:
        existing = await get_weekly_result(guild_id, period_key, category)
        if existing is not None:
            summary[category] = "already_finalized"
            continue
        winner = await _winner_for_category(guild_id, category, period_key)
        if winner is None:
            # Нет положительной метрики — фиксируем «нет победителя»
            # результатом, чтобы период не переоткрывался.
            await upsert_weekly_result(
                guild_id, period_key, category,
                winner_user_id=None, winner_name="",
                metric_value=0, title=title, badge_key=badge_key,
            )
            summary[category] = "no_winner"
            continue
        name = winner.get("name") or ""
        if not name and resolve_name is not None:
            try:
                name = await resolve_name(int(winner["user_id"])) or ""
            except Exception:
                name = ""
        created = await upsert_weekly_result(
            guild_id, period_key, category,
            winner_user_id=int(winner["user_id"]),
            winner_name=name,
            metric_value=int(winner["metric"]),
            title=title, badge_key=badge_key,
        )
        if not created:
            summary[category] = "already_finalized"
            continue
        await record_weekly_win(
            guild_id, int(winner["user_id"]), category, period_key,
            title=title, badge_key=badge_key,
            metric_value=int(winner["metric"]),
        )
        summary[category] = "finalized"
    return summary


# ---------------------------------------------------------------------------
# Prestige delivery (roles) — отдельно от расчёта
# ---------------------------------------------------------------------------

def _role_setting_key(category: str) -> str:
    return f"hof.roles.{category}"


async def configured_role_id(
    guild_id: int, category: str
) -> int | None:
    """Настроенный HoF role ID для категории (None — не настроен)."""
    from services.settings_service import settings_service

    try:
        raw = await settings_service.get(
            int(guild_id), _role_setting_key(category)
        )
    except Exception:
        raw = None
    try:
        rid = int(raw) if raw else 0
    except (TypeError, ValueError):
        rid = 0
    return rid if rid > 0 else None


async def deliver_prestige(
    guild, period_key: str, *, bot=None
) -> dict[str, Any]:
    """Выдать временные prestige-роли победителям периода.

    - Роль берётся ТОЛЬКО из настроенного ``hof.roles.<category>``
      (нет настройки → role_state='unconfigured', расчёт не трогаем).
    - Ротация: роль той же категории у победителей ДРУГИХ
      периодов снимается (только явно выданные HoF-роли).
    - Ошибки Discord не разрушают авторитетный результат:
      role_state='failed' + delivery evidence, результат стоит.
    - Член, покинувший guild, → role_state='member_left'.
    """
    from storage.hof_weekly_store import (
        finalized_winners_for_rotation,
        get_weekly_result,
        list_period_results,
        update_result_delivery,
    )

    guild_id = int(guild.id)
    report: dict[str, Any] = {}
    results = await list_period_results(guild_id, period_key)
    for res in results:
        category = str(res["category"])
        winner_id = res.get("winner_user_id")
        if winner_id is None:
            report[category] = "no_winner"
            continue
        # Уже доставлено — не дёргаем Discord API повторно.
        # 'failed'/'pending'/'member_left'/'role_missing' — retry.
        if str(res.get("role_state") or "") == "delivered":
            report[category] = "delivered"
            continue
        role_id = await configured_role_id(guild_id, category)
        if role_id is None:
            # Если роль уже была выдана ранее для этого результата —
            # role_id хранится в записи; иначе unconfigured.
            stored_role = res.get("role_id")
            if stored_role:
                role_id = int(stored_role)
            else:
                await update_result_delivery(
                    guild_id, period_key, category,
                    role_state="unconfigured",
                    delivery_patch={"note": "role not configured"},
                )
                report[category] = "unconfigured"
                continue
        member = guild.get_member(int(winner_id))
        if member is None:
            try:
                member = await guild.fetch_member(int(winner_id))
            except Exception:
                member = None
        if member is None:
            await update_result_delivery(
                guild_id, period_key, category,
                role_state="member_left",
            )
            report[category] = "member_left"
            continue
        role = guild.get_role(role_id)
        if role is None:
            await update_result_delivery(
                guild_id, period_key, category,
                role_state="role_missing",
            )
            report[category] = "role_missing"
            continue
        # Prestige-роль не должна нести привилегированных
        # permissions (S21 P0.7): HoF — почёт, не доступ.
        # Misconfigured роль → role_state='unsafe_role',
        # результат не трогаем.
        _dangerous = (
            "administrator", "manage_guild", "manage_roles",
            "manage_channels", "manage_webhooks", "ban_members",
            "kick_members", "mention_everyone", "moderate_members",
        )
        if role.managed or any(
            getattr(role.permissions, p, False)
            for p in _dangerous
        ):
            await update_result_delivery(
                guild_id, period_key, category,
                role_state="unsafe_role",
            )
            report[category] = "unsafe_role"
            continue
        try:
            # Ротация: снять ту же роль у победителей прошлых периодов.
            old = await finalized_winners_for_rotation(
                guild_id, category, exclude_period=period_key
            )
            for prev in old:
                if int(prev.get("role_id") or 0) != int(role_id):
                    continue
                prev_uid = prev.get("winner_user_id")
                if prev_uid is None or int(prev_uid) == int(winner_id):
                    continue
                prev_member = guild.get_member(int(prev_uid))
                if prev_member is None:
                    continue
                if role in prev_member.roles:
                    await prev_member.remove_roles(
                        role, reason="hof weekly prestige rotation"
                    )
            if role not in member.roles:
                await member.add_roles(
                    role, reason=f"hof weekly winner {period_key}"
                )
            await update_result_delivery(
                guild_id, period_key, category,
                role_state="delivered",
                role_id=int(role_id),
                delivery_patch={"role_delivered_at":
                                 datetime.now(timezone.utc).isoformat()},
            )
            report[category] = "delivered"
        except Exception as exc:
            logger.warning(
                "hof prestige delivery failed guild=%s period=%s "
                "cat=%s: %s", guild_id, period_key, category, exc
            )
            await update_result_delivery(
                guild_id, period_key, category,
                role_state="failed",
                delivery_patch={"error": str(exc)[:200]},
            )
            report[category] = "failed"
    return report
