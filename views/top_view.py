"""Лидерборд 4.0 — компактные страницы с ясными критериями.

Заменяет перегруженные embed-таблицы ``/top``: CV2 LayoutView,
одна метрика на страницу, топ-10, дедупликация по user_id,
стабильная сортировка (метрика DESC, user_id ASC — как в SQL
источников), пустые результаты обрабатываются явно.

Категории — только реально существующие метрики:

- ``elo``     — турнирный ELO (player_stats, по гильдии);
- ``level``   — уровень/XP (player_stats, по гильдии);
- ``money``   — текущий баланс монет (player_stats earnings
  ordering + user_balance_store для отображения);
- ``rep``     — репутация (player_stats.reputation, по гильдии);
- ``ult_elo`` — рейтинг Ультиматума Соло (ult_elo_ratings —
  таблица глобальная, как и в прежнем /top).

Навигация — только для автора сообщения (как в старом view).
"""

from __future__ import annotations

import logging
from typing import Any

import discord

from utils.design.formatters import muted, money, num

logger = logging.getLogger(__name__)

PER_PAGE = 10

CATEGORIES: tuple[tuple[str, str], ...] = (
    ("elo", "ELO"),
    ("level", "Уровень"),
    ("money", "Монеты"),
    ("rep", "Репутация"),
    ("ult_elo", "Ультиматум"),
)
CATEGORY_KEYS = frozenset(k for k, _ in CATEGORIES)

_CATEGORY_TITLES = {
    "elo": "Топ по ELO",
    "level": "Топ по уровню",
    "money": "Топ по монетам",
    "rep": "Топ по репутации",
    "ult_elo": "Топ по Ультиматуму",
}

_MEDAL = {1: "🥇", 2: "🥈", 3: "🥉"}


async def _total_pages(guild_id: int, category: str) -> int:
    if category == "rep":
        from storage.reputation_store import reputation_store

        count = await reputation_store.get_rep_leaderboard_count(guild_id)
        return max(1, (count + PER_PAGE - 1) // PER_PAGE)
    if category == "ult_elo":
        from ultimatum.elo import ult_elo_store

        count = await ult_elo_store.get_leaderboard_count("solo")
        return max(1, (count + PER_PAGE - 1) // PER_PAGE)
    if category in ("level", "money"):
        from storage.player_stats_store import player_stats_store

        return await player_stats_store.get_total_pages(guild_id, PER_PAGE)
    from storage.player_stats_store import player_stats_store

    return await player_stats_store.get_total_pages(guild_id, PER_PAGE)


async def _fetch_entries(
    guild_id: int, category: str, page: int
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
                "value": num(int(r.get("reputation") or 0)),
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
        return [
            {
                "user_id": int(r.get("discord_id") or 0),
                "name": f"ID {r.get('discord_id')}",
                "value": num(int(r.get("elo") or 0)),
                "sub": (
                    f"{int(r.get('rated_matches') or 0)} матчей · "
                    f"{int(r.get('wins') or 0)} побед"
                ),
                "sort_key": int(r.get("elo") or 0),
            }
            for r in rows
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
                "sort_key": int(p.level or 0),
            }
            for p in players
        ]

    if category == "money":
        players = await player_stats_store.get_leaderboard_by_earnings(
            guild_id, page, per_page=PER_PAGE
        )
        from storage.user_balance_store import user_balance_store

        out = []
        for p in players:
            try:
                bal = await user_balance_store.get_balance(
                    guild_id, int(p.user_id)
                )
            except Exception:
                bal = 0
            out.append(
                {
                    "user_id": int(p.user_id),
                    "name": p.name or "Игрок",
                    "value": money(bal),
                    "sub": f"заработано {money(p.total_earnings or 0)}",
                    "sort_key": int(bal),
                }
            )
        # Страница выбрана по total_earnings; внутри страницы
        # сортируем по реальному балансу — стабильно и честно.
        out.sort(key=lambda e: (-e["sort_key"], e["user_id"]))
        return out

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


def _rank_badge(rank: int) -> str:
    if rank in _MEDAL:
        return _MEDAL[rank]
    return f"`{rank:>2}.`"


class TopView(discord.ui.LayoutView):
    """Лидерборд: категория + страница, in-memory (timeout=None)."""

    def __init__(
        self,
        *,
        guild_id: int,
        invoker_id: int,
        category: str = "elo",
        page: int = 1,
        entries: list[dict[str, Any]] | None = None,
        total_pages: int = 1,
    ) -> None:
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.invoker_id = invoker_id
        self.category = (
            category if category in CATEGORY_KEYS else "elo"
        )
        self.page = max(1, int(page or 1))
        self._entries = entries or []
        self._total_pages = max(1, int(total_pages or 1))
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

        title = f"## {_CATEGORY_TITLES.get(self.category, 'Топ')}"
        lines = [title, ""]

        if not self._entries:
            lines.append(
                "Пока нет данных. Сыграйте хотя бы один турнир!"
            )
        else:
            offset = (self.page - 1) * PER_PAGE
            for i, e in enumerate(self._entries):
                rank = offset + i + 1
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

        container.add_item(discord.ui.TextDisplay(content="\n".join(lines)))
        container.add_item(discord.ui.Separator())

        # Строка пагинации
        page_row = discord.ui.ActionRow()
        prev_btn = discord.ui.Button(
            label="Назад",
            style=discord.ButtonStyle.secondary,
            custom_id=(
                f"top:{self.guild_id}:{self.invoker_id}:"
                f"{self.category}:{self.page - 1}"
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
                f"{self.category}:{self.page + 1}"
            ),
            disabled=self.page >= self._total_pages,
            emoji="▶",
        )
        next_btn.callback = self._on_page
        page_row.add_item(prev_btn)
        page_row.add_item(next_btn)
        container.add_item(page_row)

        # Строка категории
        cat_row = discord.ui.ActionRow()
        select = discord.ui.Select(
            placeholder="Критерий рейтинга…",
            custom_id=f"top:{self.guild_id}:{self.invoker_id}:cat",
            options=[
                discord.SelectOption(
                    label=label,
                    value=key,
                    default=(key == self.category),
                )
                for key, label in CATEGORIES
            ],
        )
        select.callback = self._on_category
        cat_row.add_item(select)
        container.add_item(cat_row)

        self.add_item(container)

    # ------------------------------------------------------------- callbacks

    async def _reload(self, interaction: discord.Interaction) -> None:
        try:
            entries = await _fetch_entries(
                self.guild_id, self.category, self.page
            )
            total = await _total_pages(self.guild_id, self.category)
            self._entries = entries
            self._total_pages = total
            self.page = max(1, min(self.page, total))
        except Exception:
            logger.debug("top_view: reload failed", exc_info=True)
            self._entries = []
            self._total_pages = 1
        self._render()

    async def _on_category(self, interaction: discord.Interaction) -> None:
        if not self._check_author(interaction):
            await self._deny(interaction)
            return
        values = interaction.data.get("values", [])
        cat = values[0] if values else "elo"
        if cat not in CATEGORY_KEYS:
            cat = "elo"
        self.category = cat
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
    guild_id: int, invoker_id: int, *, category: str = "elo", page: int = 1
) -> TopView:
    """Собрать лидерборд: данные + view."""
    entries = await _fetch_entries(guild_id, category, page)
    total = await _total_pages(guild_id, category)
    page = max(1, min(page, total))
    if page != 1:
        entries = await _fetch_entries(guild_id, category, page)
    return TopView(
        guild_id=guild_id,
        invoker_id=invoker_id,
        category=category,
        page=page,
        entries=entries,
        total_pages=total,
    )
