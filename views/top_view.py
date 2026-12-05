"""Hall of Fame 5.0 — лидерборд ``/top`` (LVL 5.0 redesign).

Две оси выбора: категория × период.

Категории (5, все — реально существующие метрики):

- ``elo``     — турнирный ELO (player_stats, по гильдии);
- ``level``   — уровень/XP (player_stats, по гильдии);
- ``coins``   — фактический wallet balance (user_balance,
  authoritative query — см. services/hall_of_fame/leaderboard.py);
- ``rep``     — репутация (player_stats.reputation, по гильдии);
- ``ult_elo`` — рейтинг Ультиматума Соло (ult_elo_ratings —
  таблица глобальная, как и в прежнем /top; см. data contract).

Периоды:

- ``all``  — «За всё время»: текущие значения метрик;
- ``week`` — «За неделю»: net-метрики за текущую неделю
  (Asia/Almaty, services/hall_of_fame/weekly.py). Покрытие
  помечается ``live`` — идущая неделя, не финализированный итог.

Визуал: ✧ hall of fame, топ-3 с podium-акцентами, компактные
строки дальше, «Моё место» — реальная позиция вызывавшего.
Навигация — только для автора сообщения.
"""

from __future__ import annotations

import logging
from typing import Any

import discord

from utils.design.formatters import muted, money, num
from utils.design.emojis import emoji_component, rz_em

logger = logging.getLogger(__name__)

PER_PAGE = 10

CATEGORIES: tuple[tuple[str, str], ...] = (
    ("elo", "ELO"),
    ("level", "Уровень"),
    ("coins", "Монеты"),
    ("rep", "Репутация"),
    ("ult_elo", "Ультиматум"),
)
CATEGORY_KEYS = frozenset(k for k, _ in CATEGORIES)
CATEGORY_LABELS = dict(CATEGORIES)

PERIODS: tuple[tuple[str, str], ...] = (
    ("all", "За всё время"),
    ("week", "За неделю"),
    ("winners", "Титулы недель"),
)
PERIOD_KEYS = frozenset(k for k, _ in PERIODS)
PERIOD_LABELS = dict(PERIODS)

# category -> weekly metric key (services/hall_of_fame/weekly.py)
_WEEKLY_CATEGORY = {
    "elo": "elo",
    "ult_elo": "ult_elo",
    "coins": "coins",
    "level": "xp",
    "rep": "rep",
}

_PODIUM = {1: "🥇", 2: "🥈", 3: "🥉"}


# ---------------------------------------------------------------------------
# All-time fetchers
# ---------------------------------------------------------------------------

async def _total_pages(guild_id: int, category: str) -> int:
    if category == "rep":
        from storage.reputation_store import reputation_store

        count = await reputation_store.get_rep_leaderboard_count(guild_id)
        return max(1, (count + PER_PAGE - 1) // PER_PAGE)
    if category == "coins":
        from services.hall_of_fame.leaderboard import balance_leaderboard

        _entries, total = await balance_leaderboard(
            guild_id, page=1, per_page=1
        )
        return max(1, (total + PER_PAGE - 1) // PER_PAGE)
    if category == "ult_elo":
        from ultimatum.elo import ult_elo_store

        count = await ult_elo_store.get_leaderboard_count("solo")
        return max(1, (count + PER_PAGE - 1) // PER_PAGE)
    from storage.player_stats_store import player_stats_store

    return await player_stats_store.get_total_pages(guild_id, PER_PAGE)


async def _fetch_all_time(
    guild_id: int, category: str, page: int,
    guild: discord.Guild | None = None,
) -> list[dict[str, Any]]:
    """Нормализованные строки: {user_id, name, value, sub, sort_key}."""
    if category == "rep":
        from storage.reputation_store import reputation_store

        rows = await reputation_store.get_rep_leaderboard(
            guild_id, page, per_page=PER_PAGE
        )
        return [
            {
                "user_id": int(r.get("user_id") or 0),
                "name": str(r.get("name") or "Игрок"),
                "value": f"{num(int(r.get('reputation') or 0))} REP",
                "sub": "репутация",
                "sort_key": int(r.get("reputation") or 0),
            }
            for r in rows
        ]

    if category == "ult_elo":
        from ultimatum.elo import ult_elo_store

        rows = await ult_elo_store.get_leaderboard(
            "solo", limit=PER_PAGE, offset=(page - 1) * PER_PAGE
        )
        out = []
        for r in rows:
            uid = int(r.get("discord_id") or 0)
            name = ""
            if guild is not None:
                member = guild.get_member(uid)
                if member is not None:
                    name = member.display_name
            out.append(
                {
                    "user_id": uid,
                    "name": name or f"ID {uid}",
                    "value": f"{num(int(r.get('elo') or 0))} ELO",
                    "sub": (
                        f"{int(r.get('rated_matches') or 0)} матчей · "
                        f"{int(r.get('wins') or 0)} побед"
                    ),
                    "sort_key": int(r.get("elo") or 0),
                }
            )
        return out

    if category == "coins":
        from services.hall_of_fame.leaderboard import balance_leaderboard

        entries, _total = await balance_leaderboard(
            guild_id, page=page, per_page=PER_PAGE
        )
        return [
            {
                "user_id": int(e["user_id"]),
                "name": e["name"] or "Игрок",
                "value": money(e["balance"]),
                "sub": "wallet balance",
                "sort_key": int(e["balance"]),
            }
            for e in entries
        ]

    from storage.player_stats_store import player_stats_store

    if category == "level":
        players = await player_stats_store.get_leaderboard_by_level(
            guild_id, page, per_page=PER_PAGE
        )
        return [
            {
                "user_id": int(p.user_id),
                "name": p.name or "Игрок",
                "value": f"Ур. {num(p.level)}",
                "sub": f"{num(p.xp)} XP",
                "sort_key": (int(p.level or 0), int(p.xp or 0)),
            }
            for p in players
        ]

    # elo (default)
    players = await player_stats_store.get_leaderboard(
        guild_id, page, per_page=PER_PAGE
    )
    return [
        {
            "user_id": int(p.user_id),
            "name": p.name or "Игрок",
            "value": f"{num(p.elo)} ELO",
            "sub": (
                f"{num(p.wins or 0)} побед · "
                f"{num(p.games or 0)} матчей"
            ),
            "sort_key": int(p.elo or 0),
        }
        for p in players
    ]


# ---------------------------------------------------------------------------
# Weekly fetchers
# ---------------------------------------------------------------------------

def _weekly_value(category: str, metric: int) -> str:
    if category in ("elo", "ult_elo"):
        sign = "+" if metric >= 0 else ""
        return f"{sign}{num(metric)} ELO"
    if category == "coins":
        return money(metric)
    if category == "level":
        return f"{num(metric)} XP"
    if category == "rep":
        sign = "+" if metric >= 0 else ""
        return f"{sign}{num(metric)} REP"
    return num(metric)


async def _weekly_total(guild_id: int, category: str) -> int:
    from services.hall_of_fame.weekly import (
        current_period_key, weekly_leaderboard,
    )

    board = await weekly_leaderboard(
        guild_id, _WEEKLY_CATEGORY[category], current_period_key(),
        limit=None,
    )
    return int(board["total"])


async def _fetch_week(
    guild_id: int, category: str, page: int,
    guild: discord.Guild | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Страница недельного рейтинга + флаг live-покрытия."""
    from services.hall_of_fame.weekly import (
        current_period_key, weekly_leaderboard,
    )

    board = await weekly_leaderboard(
        guild_id, _WEEKLY_CATEGORY[category], current_period_key(),
        limit=PER_PAGE,
    )
    offset = (page - 1) * PER_PAGE
    out = []
    for e in board["entries"]:
        uid = int(e["user_id"])
        name = str(e.get("name") or "")
        if not name and guild is not None:
            member = guild.get_member(uid)
            if member is not None:
                name = member.display_name
        out.append(
            {
                "user_id": uid,
                "name": name or f"ID {uid}",
                "value": _weekly_value(category, int(e["metric"])),
                "sub": "за неделю",
                "sort_key": int(e["metric"]),
                "rank": int(e["rank"]),
            }
        )
    # entries уже обрезаны limit=PER_PAGE — нужна страница offset;
    # weekly_leaderboard отдаёт только первые limit — для page>1
    # перезапрашиваем без limit и режем сами.
    if page > 1:
        full = await weekly_leaderboard(
            guild_id, _WEEKLY_CATEGORY[category],
            current_period_key(), limit=None,
        )
        rows = full["entries"][offset:offset + PER_PAGE]
        out = []
        for e in rows:
            uid = int(e["user_id"])
            name = str(e.get("name") or "")
            if not name and guild is not None:
                member = guild.get_member(uid)
                if member is not None:
                    name = member.display_name
            out.append(
                {
                    "user_id": uid,
                    "name": name or f"ID {uid}",
                    "value": _weekly_value(category, int(e["metric"])),
                    "sub": "за неделю",
                    "sort_key": int(e["metric"]),
                    "rank": int(e["rank"]),
                }
            )
    return out, board["coverage"] == "live"


async def _fetch_winners(
    guild_id: int, category: str, page: int,
    guild: discord.Guild | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Winner history: финализированные титулы категории
    (hof_weekly_results), новые периоды первыми."""
    from storage.hof_weekly_store import list_category_winners

    rows, _total = await list_category_winners(
        guild_id, _WEEKLY_CATEGORY[category],
        limit=PER_PAGE, offset=(page - 1) * PER_PAGE,
    )
    out = []
    for i, r in enumerate(rows):
        uid = int(r["winner_user_id"])
        name = str(r.get("winner_name") or "")
        if not name and guild is not None:
            member = guild.get_member(uid)
            if member is not None:
                name = member.display_name
        metric = int(r.get("metric_value") or 0)
        title = str(r.get("title") or "титул")
        out.append(
            {
                "user_id": uid,
                "name": name or f"ID {uid}",
                "value": _weekly_value(category, metric),
                "sub": f"{title} · неделя {r.get('period_key')}",
                "sort_key": metric,
                "rank": (page - 1) * PER_PAGE + i + 1,
            }
        )
    return out, False


async def _fetch_entries(
    guild_id: int, category: str, period: str, page: int,
    guild: discord.Guild | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """(entries, live_week_flag)."""
    if period == "week":
        return await _fetch_week(guild_id, category, page, guild)
    if period == "winners":
        return await _fetch_winners(guild_id, category, page, guild)
    return await _fetch_all_time(guild_id, category, page, guild), False


async def _total_pages(
    guild_id: int, category: str, period: str,
) -> int:
    if period == "week":
        from services.hall_of_fame.weekly import (
            current_period_key, weekly_leaderboard,
        )

        board = await weekly_leaderboard(
            guild_id, _WEEKLY_CATEGORY[category],
            current_period_key(), limit=None,
        )
        total = int(board["total"])
    elif period == "winners":
        from storage.hof_weekly_store import list_category_winners

        _rows, total = await list_category_winners(
            guild_id, _WEEKLY_CATEGORY[category], limit=1,
        )
    else:
        total = await _category_count(guild_id, category)
    return max(1, (total + PER_PAGE - 1) // PER_PAGE)


async def _category_count(guild_id: int, category: str) -> int:
    """Полное число участников категории (для total_pages)."""
    if category == "rep":
        from storage.reputation_store import reputation_store

        return await reputation_store.get_rep_leaderboard_count(guild_id)
    if category == "coins":
        from services.hall_of_fame.leaderboard import balance_leaderboard

        _e, total = await balance_leaderboard(
            guild_id, page=1, per_page=1
        )
        return int(total)
    if category == "ult_elo":
        from ultimatum.elo import ult_elo_store

        return await ult_elo_store.get_leaderboard_count("solo")
    from storage.player_stats_store import player_stats_store

    players = await player_stats_store.get_all(guild_id)
    return len([p for p in players if p.games > 0 and p.user_id > 0])


# ---------------------------------------------------------------------------
# Own position
# ---------------------------------------------------------------------------

async def _own_position(
    guild_id: int, category: str, period: str, user_id: int,
    guild: discord.Guild | None = None,
) -> dict[str, Any] | None:
    """Реальная позиция вызывавшего + метрика + ближайший конкурент."""
    try:
        if period == "week":
            from services.hall_of_fame.weekly import (
                current_period_key, user_weekly_rank,
            )

            e = await user_weekly_rank(
                guild_id, _WEEKLY_CATEGORY[category],
                current_period_key(), user_id,
            )
            if e is None:
                return None
            return {
                "rank": e["rank"],
                "value": _weekly_value(category, e["metric"]),
                "metric": e["metric"],
            }
        # winners — не рейтинг, а история титулов: показываем
        # количество побед пользователя в категории.
        if period == "winners":
            from storage.hof_weekly_store import user_hof_win_counts

            counts = await user_hof_win_counts(guild_id, user_id)
            cnt = int(counts.get(_WEEKLY_CATEGORY[category], 0) or 0)
            if cnt <= 0:
                return None
            return {
                "wins": cnt,
                "rank": 0,
                "value": f"{cnt} титул(ов) недели",
                "metric": cnt,
            }
        # all-time
        if category == "coins":
            from services.hall_of_fame.leaderboard import balance_rank

            r = await balance_rank(guild_id, user_id)
            if r is None:
                return None
            return {
                "rank": r["rank"],
                "value": money(r["metric"]),
                "metric": r["metric"],
            }
        if category == "ult_elo":
            from services.hall_of_fame.leaderboard import ult_rank

            r = await ult_rank(user_id)
            if r is None:
                return None
            return {
                "rank": r["rank"],
                "value": f"{num(r['metric'])} ELO",
                "metric": r["metric"],
            }
        from storage.player_stats_store import player_stats_store

        if category == "rep":
            rank = await player_stats_store.get_player_rep_rank(
                guild_id, user_id
            )
            if rank is None:
                return None
            stats = await player_stats_store.get(guild_id, user_id)
            metric = int(getattr(stats, "reputation", 0) or 0) if stats else 0
            return {
                "rank": rank,
                "value": f"{num(metric)} REP",
                "metric": metric,
            }
        if category == "level":
            rank = await player_stats_store.get_player_rank_by_level(
                guild_id, user_id
            )
            stats = await player_stats_store.get(guild_id, user_id)
            if rank is None or stats is None:
                return None
            return {
                "rank": rank,
                "value": f"Ур. {num(stats.level)} · {num(stats.xp)} XP",
                "metric": (int(stats.level or 0), int(stats.xp or 0)),
            }
        # elo
        rank = await player_stats_store.get_player_rank(guild_id, user_id)
        stats = await player_stats_store.get(guild_id, user_id)
        if rank is None or stats is None:
            return None
        return {
            "rank": rank,
            "value": f"{num(stats.elo)} ELO",
            "metric": int(stats.elo or 0),
        }
    except Exception:
        logger.debug("hof own position failed", exc_info=True)
        return None


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------

def _rank_badge(rank: int) -> str:
    if rank in _PODIUM:
        return _PODIUM[rank]
    return f"`{rank:>2}.`"


class TopView(discord.ui.LayoutView):
    """Hall of Fame: категория + период + страница."""

    def __init__(
        self,
        *,
        guild_id: int,
        invoker_id: int,
        category: str = "elo",
        period: str = "all",
        page: int = 1,
        entries: list[dict[str, Any]] | None = None,
        total_pages: int = 1,
        live_week: bool = False,
        own: dict[str, Any] | None = None,
        guild: discord.Guild | None = None,
    ) -> None:
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.invoker_id = invoker_id
        self.category = (
            category if category in CATEGORY_KEYS else "elo"
        )
        self.period = period if period in PERIOD_KEYS else "all"
        self.page = max(1, int(page or 1))
        self._entries = entries or []
        self._total_pages = max(1, int(total_pages or 1))
        self._live_week = live_week
        self._own = own
        self._guild = guild
        self._render()

    # ------------------------------------------------------------- auth

    def _check_author(self, interaction: discord.Interaction) -> bool:
        return int(interaction.user.id) == int(self.invoker_id)

    async def _deny(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            "Вы не можете перелистывать чужие страницы!",
            ephemeral=True,
        )

    # ------------------------------------------------------------- render

    def _render(self) -> None:
        self.clear_items()
        container = discord.ui.Container()

        cat_label = CATEGORY_LABELS.get(self.category, "")
        period_label = PERIOD_LABELS.get(self.period, "")
        lines = [
            f"## {rz_em('podium_gold')} hall of fame",
            f"**{cat_label}** · {period_label}",
            "",
        ]
        if self._live_week:
            lines.append(
                muted("неделя идёт — рейтинг живой, "
                      "итоги фиксируются в понедельник")
            )
            lines.append("")

        if not self._entries:
            lines.append(
                "Пока нет данных. Сыграйте хотя бы один турнир!"
            )
        else:
            offset = (self.page - 1) * PER_PAGE
            for i, e in enumerate(self._entries):
                rank = int(e.get("rank") or (offset + i + 1))
                marker = " ▸" if e["user_id"] == self.invoker_id else ""
                lines.append(
                    f"{_rank_badge(rank)} **{e['name']}**{marker} — "
                    f"**{e['value']}** · _{e['sub']}_"
                )
            lines.append("")
            lines.append(
                muted(
                    f"Страница {self.page}/{self._total_pages} · "
                    f"показано {len(self._entries)}"
                )
            )

        # Моё место / мои титулы
        if self._own is not None and self._own.get("wins"):
            lines.append("")
            lines.append(
                f"{rz_em('profile')} **Твои титулы:** "
                f"**{self._own['wins']}**"
            )
        elif self._own is not None:
            lines.append("")
            lines.append(
                f"{rz_em('profile')} **Твоё место:** "
                f"`#{self._own['rank']}` — **{self._own['value']}**"
            )
        elif self.period != "winners":
            lines.append("")
            lines.append(
                muted("Тебя пока нет в этом рейтинге — "
                      "сыграй матч или заработай монеты.")
            )

        container.add_item(discord.ui.TextDisplay(content="\n".join(lines)))
        container.add_item(discord.ui.Separator())

        # Строка пагинации
        page_row = discord.ui.ActionRow()
        prev_btn = discord.ui.Button(
            label="Назад",
            style=discord.ButtonStyle.secondary,
            custom_id=(
                f"top:{self.guild_id}:{self.invoker_id}:"
                f"{self.category}:{self.period}:{self.page - 1}"
            ),
            disabled=self.page <= 1,
            emoji="◀",
        )
        prev_btn.callback = self._on_page
        next_btn = discord.ui.Button(
            label="Вперёд",
            style=discord.ButtonStyle.secondary,
            custom_id=(
                f"top:{self.guild_id}:{self.invoker_id}:"
                f"{self.category}:{self.period}:{self.page + 1}"
            ),
            disabled=self.page >= self._total_pages,
            emoji="▶",
        )
        next_btn.callback = self._on_page
        page_row.add_item(prev_btn)
        page_row.add_item(next_btn)
        container.add_item(page_row)

        # Строка выбора: категория × период (10 комбинаций)
        cat_row = discord.ui.ActionRow()
        pick_options = [
            discord.SelectOption(
                label=f"{cat_label} · {per_label}",
                value=f"{cat_key}:{per_key}",
                default=(
                    cat_key == self.category and per_key == self.period
                ),
                emoji=emoji_component(
                    "podium_gold" if per_key == "all" else "weekly"
                ),
            )
            for cat_key, cat_label in CATEGORIES
            for per_key, per_label in PERIODS
        ]
        select = discord.ui.Select(
            placeholder="Категория и период…",
            custom_id=f"top:{self.guild_id}:{self.invoker_id}:pick",
            options=pick_options,
        )
        select.callback = self._on_pick
        cat_row.add_item(select)
        container.add_item(cat_row)

        self.add_item(container)

    # ------------------------------------------------------------- callbacks

    async def _reload(self, interaction: discord.Interaction) -> None:
        try:
            entries, live = await _fetch_entries(
                self.guild_id, self.category, self.period, self.page,
                self._guild or interaction.guild,
            )
            total = await _total_pages(
                self.guild_id, self.category, self.period
            )
            self._entries = entries
            self._live_week = live
            self._total_pages = total
            self.page = max(1, min(self.page, total))
            self._own = await _own_position(
                self.guild_id, self.category, self.period,
                self.invoker_id, self._guild or interaction.guild,
            )
        except Exception:
            logger.debug("top_view: reload failed", exc_info=True)
            self._entries = []
            self._total_pages = 1
            self._own = None
        self._render()

    async def _on_pick(self, interaction: discord.Interaction) -> None:
        if not self._check_author(interaction):
            await self._deny(interaction)
            return
        values = interaction.data.get("values", [])
        cat, _, per = (values[0] if values else "elo:all").partition(":")
        self.category = cat if cat in CATEGORY_KEYS else "elo"
        self.period = per if per in PERIOD_KEYS else "all"
        self.page = 1
        await interaction.response.defer()
        await self._reload(interaction)
        await interaction.edit_original_response(view=self)

    async def _on_page(self, interaction: discord.Interaction) -> None:
        if not self._check_author(interaction):
            await self._deny(interaction)
            return
        cid = str(interaction.data.get("custom_id") or "")
        try:
            page = int(cid.rsplit(":", 1)[-1])
        except (ValueError, IndexError):
            page = self.page
        self.page = max(1, page)
        await interaction.response.defer()
        await self._reload(interaction)
        await interaction.edit_original_response(view=self)


async def build_top_view(
    guild_id: int,
    invoker_id: int,
    *,
    category: str = "elo",
    period: str = "all",
    page: int = 1,
    guild: discord.Guild | None = None,
) -> TopView:
    """Собрать Hall of Fame: данные + view."""
    category = category if category in CATEGORY_KEYS else "elo"
    period = period if period in PERIOD_KEYS else "all"
    entries, live = await _fetch_entries(
        guild_id, category, period, page, guild
    )
    total = await _total_pages(guild_id, category, period)
    page = max(1, min(page, total))
    if page != 1:
        entries, live = await _fetch_entries(
            guild_id, category, period, page, guild
        )
    own = await _own_position(guild_id, category, period, invoker_id, guild)
    return TopView(
        guild_id=guild_id,
        invoker_id=invoker_id,
        category=category,
        period=period,
        page=page,
        entries=entries,
        total_pages=total,
        live_week=live,
        own=own,
        guild=guild,
    )
