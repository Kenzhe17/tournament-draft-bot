
"""View для лидерборда с пагинацией."""

from __future__ import annotations

from config import replace_emojis, get_emoji

from typing import TYPE_CHECKING

import discord
from utils.design import compose

from storage.player_stats_store import player_stats_store
from utils.embeds import build_leaderboard_embed

if TYPE_CHECKING:
    from bot import TournamentBot


async def _total_pages_for(guild_id: int, leaderboard_type: str, per_page: int) -> int:
    """Количество страниц лидерборда для конкретной категории."""
    if leaderboard_type == "rep":
        from storage.reputation_store import reputation_store

        count = await reputation_store.get_rep_leaderboard_count(guild_id)
        return max(1, (count + per_page - 1) // per_page)
    return await player_stats_store.get_total_pages(guild_id, per_page)


class TopCategorySelect(discord.ui.Select):
    """Выпадающее меню для переключения категорий лидерборда."""

    def __init__(self, view: "UniversalLeaderboardView"):
        options = [
            discord.SelectOption(
                label="Топ по ELO",
                value="elo",
                description="Турнирный рейтинг и статистика побед"
            ),
            discord.SelectOption(
                label="Топ по Ультиматуму",
                value="ulti_elo",
                description="Рейтинг Ультиматума (Соло)"
            ),
            discord.SelectOption(
                label="Топ по Монетам",
                value="money",
                description="Самые богатые игроки сервера"
            ),
            discord.SelectOption(
                label="Топ по Уровню",
                value="level",
                description="Опыт аккаунта и прогресс"
            ),
            discord.SelectOption(
                label="Топ по Репутации",
                value="rep",
                description="Вклад в развитие сервера"
            )
        ]
        super().__init__(
            placeholder="Выберите категорию рейтинга...",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="leaderboard:select_category"
        )
        self.view_ref = view

    async def callback(self, interaction: discord.Interaction):
        view = self.view_ref
        if interaction.user.id != view.author_id:
            await interaction.response.send_message(
                replace_emojis("Вы не можете переключать чужие вкладки!"),
                ephemeral=True
            )
            return

        await interaction.response.defer()
        view.leaderboard_type = self.values[0]
        view.page = 1
        view._total_pages = await _total_pages_for(view.guild_id, view.leaderboard_type, view.per_page)

        embed = await build_leaderboard_embed(view.guild_id, view.page, view.leaderboard_type, view.user_id)
        view.refresh_buttons()

        await interaction.edit_original_response( view=compose(embed, view))


class LeaderboardHomeButton(discord.ui.Button):
    def __init__(self, guild_id: int, user_id: int):
        super().__init__(
            label="Общий рейтинг",
            style=discord.ButtonStyle.secondary,
        )
        self.guild_id = guild_id
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Эта таблица открыта другим участником.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        source = getattr(self.view, "source_view", None) or self.view
        source.leaderboard_type = "elo"
        source.page = 1
        source._total_pages = await _total_pages_for(
            source.guild_id, "elo", source.per_page)
        embed = await build_leaderboard_embed(
            source.guild_id, 1, "elo", source.user_id)
        source.refresh_buttons()
        await interaction.response.edit_message(
            view=compose(embed, source),
            allowed_mentions=discord.AllowedMentions.none(),
        )


class LeaderboardHistoryButton(discord.ui.Button):
    def __init__(self, guild_id: int, user_id: int):
        super().__init__(
            label="История ELO / SR",
            style=discord.ButtonStyle.secondary,
        )
        self.guild_id = guild_id
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "История доступна только участнику, который открыл таблицу.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        guild = interaction.guild or interaction.client.get_guild(self.guild_id)
        if guild is None or guild.id != self.guild_id:
            await interaction.response.send_message(
                "Сервер рейтинга недоступен.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        member = guild.get_member(self.user_id)
        if member is None:
            try:
                member = await guild.fetch_member(self.user_id)
            except Exception:
                member = None
        if member is None:
            await interaction.followup.send(
                "Участник больше не состоит на сервере.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        try:
            from views.rating_history_view import build_rating_history_view
            history_view = await build_rating_history_view(guild, member)
            await interaction.followup.send(
                view=history_view,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                "leaderboard history failed guild=%s user=%s",
                self.guild_id, self.user_id)
            await interaction.followup.send(
                "Не удалось загрузить историю рейтинга.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )



class LeaderboardProfileButton(discord.ui.Button):
    def __init__(self, guild_id: int, user_id: int):
        super().__init__(
            label="Профиль игрока",
            style=discord.ButtonStyle.secondary,
        )
        self.guild_id = guild_id
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Профиль доступен только участнику, который открыл таблицу.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        guild = interaction.guild or interaction.client.get_guild(self.guild_id)
        if guild is None or guild.id != self.guild_id:
            await interaction.response.send_message(
                "Сервер профиля недоступен.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        member = guild.get_member(self.user_id)
        if member is None:
            try:
                member = await guild.fetch_member(self.user_id)
            except Exception:
                member = None
        if member is None:
            await interaction.followup.send(
                "Участник больше не состоит на сервере.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        try:
            from views.profile_view import build_profile_layout
            profile = await build_profile_layout(guild, member)
            await interaction.followup.send(
                view=profile,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                "leaderboard profile failed guild=%s user=%s",
                self.guild_id, self.user_id)
            await interaction.followup.send(
                "Не удалось открыть профиль участника.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )


class UniversalLeaderboardView(discord.ui.View):
    """View с пагинацией и выпадающим меню для лидерборда."""

    def __init__(self, guild_id: int, user_id: int, leaderboard_type: str = "elo"):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.user_id = user_id
        self.author_id = user_id
        self.leaderboard_type = leaderboard_type
        self.page = 1
        self.per_page = 10
        self._total_pages = 0

    async def initialize(self) -> None:
        """Initialize total pages asynchronously."""
        self._total_pages = await _total_pages_for(self.guild_id, self.leaderboard_type, self.per_page)

        # The approved public leaderboard is ELO/SR only.
        # Legacy category views remain available through their own commands.
        if self.leaderboard_type != "elo":
            self.add_item(TopCategorySelect(self))

        # Add navigation buttons
        self.refresh_buttons()

    def refresh_buttons(self) -> None:
        """Обновляет состояние кнопок навигации."""
        # Remove existing navigation buttons
        for item in self.children[:]:
            if isinstance(item, discord.ui.Button):
                self.remove_item(item)

        # Previous button
        if self.page > 1:
            self.add_item(
                LeaderboardPageButton(
                    self.guild_id, self.page - 1, "Назад", discord.ButtonStyle.primary, self.leaderboard_type, self.user_id
                )
            )
        else:
            disabled_button = discord.ui.Button(
                label="Назад",
                style=discord.ButtonStyle.primary,
                disabled=True
            )
            self.add_item(disabled_button)

        # Next button
        if self.page < self._total_pages:
            self.add_item(
                LeaderboardPageButton(
                    self.guild_id, self.page + 1, "Вперёд", discord.ButtonStyle.primary, self.leaderboard_type, self.user_id
                )
            )
        else:
            disabled_button = discord.ui.Button(
                label="Вперёд",
                style=discord.ButtonStyle.primary,
                disabled=True
            )
            self.add_item(disabled_button)

        self.add_item(LeaderboardHomeButton(self.guild_id, self.user_id))
        self.add_item(LeaderboardHistoryButton(self.guild_id, self.user_id))
        self.add_item(LeaderboardProfileButton(self.guild_id, self.user_id))


class LeaderboardPageButton(discord.ui.Button):
    """Кнопка для перехода на страницу лидерборда."""

    def __init__(self, guild_id: int, page: int, label: str, style: discord.ButtonStyle, leaderboard_type: str = "elo", user_id: int = None):
        super().__init__(
            label=label,
            style=style,
            custom_id=f"leaderboard_page:{guild_id}:{page}:{leaderboard_type}",
        )
        self.guild_id = guild_id
        self.page = page
        self.leaderboard_type = leaderboard_type
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        # Кнопки переносятся в _ComposedLayoutView — состояние
        # (page, author_id, refresh_buttons) живёт на исходном View.
        source = getattr(view, "source_view", None)
        if source is not None:
            view = source

        author_id = getattr(view, "author_id", None)
        if author_id is not None and interaction.user.id != author_id:
            await interaction.response.send_message(
                replace_emojis("Вы не можете перелистывать чужие страницы!"),
                ephemeral=True
            )
            return

        view.page = self.page
        view.leaderboard_type = self.leaderboard_type
        view.refresh_buttons()

        embed = await build_leaderboard_embed(self.guild_id, self.page, self.leaderboard_type, self.user_id)

        await interaction.response.edit_message( view=compose(embed, view))


class LeaderboardView(discord.ui.View):
    """View с кнопками пагинации для лидерборда (deprecated, use UniversalLeaderboardView)."""

    def __init__(self, guild_id: int, page: int = 1, leaderboard_type: str = "elo"):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.page = page
        self.leaderboard_type = leaderboard_type
        self.per_page = 10
        self._total_pages = 0  # Will be set asynchronously

    async def initialize(self) -> None:
        """Initialize total pages asynchronously."""
        self._total_pages = await player_stats_store.get_total_pages(self.guild_id, self.per_page)

        # Always add navigation buttons
        # Previous button
        if self.page > 1:
            self.add_item(
                LeaderboardPageButton(
                    self.guild_id, self.page - 1, "Назад", discord.ButtonStyle.primary, self.leaderboard_type
                )
            )
        else:
            # Disabled button for first page
            disabled_button = discord.ui.Button(
                label="Назад",
                style=discord.ButtonStyle.primary,
                disabled=True
            )
            self.add_item(disabled_button)

        # Next button
        if self.page < self._total_pages:
            self.add_item(
                LeaderboardPageButton(
                    self.guild_id, self.page + 1, "Вперёд", discord.ButtonStyle.primary, self.leaderboard_type
                )
            )
        else:
            # Disabled button for last page
            disabled_button = discord.ui.Button(
                label="Вперёд",
                style=discord.ButtonStyle.primary,
                disabled=True
            )
            self.add_item(disabled_button)
