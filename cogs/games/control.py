"""Owner-only runtime kill switch for paid minigames.

Commands (under /admin):
  games_status — show disabled games for this guild
  game_off <game> — disable new paid sessions (audited)
  game_on <game>  — re-enable

State lives in admin_config_values (key ``games.kill_switch``),
written through admin_config_store.set_value -> automatic
admin_config_history + admin_audit_log entries. Reads are
fail-closed in services.game_sessions.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from config import BOT_OWNER_ID
from cogs.groups import admin_group, bind_commands
from services import game_sessions

logger = logging.getLogger(__name__)

_GAME_CHOICES = [
    app_commands.Choice(name=g, value=g)
    for g in sorted(game_sessions.SESSION_GAMES)
]


class GameControlCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(admin_group, self, [
            "games_status", "game_off", "game_on", "game_abort",
            "games_stuck"])

    def _check_owner(self, interaction: discord.Interaction) -> bool:
        return (
            interaction.guild_id is not None
            and interaction.user.id == BOT_OWNER_ID
        )

    @admin_group.command(name="games_status", description="Статус отключения мини-игр (owner)")
    async def games_status(self, interaction: discord.Interaction):
        if not self._check_owner(interaction):
            await interaction.response.send_message(
                "Только владелец бота.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        guild_id = interaction.guild_id or 0
        disabled = await game_sessions.get_disabled_games(guild_id)
        if disabled is None:
            await interaction.response.send_message(
                "**Kill switch мини-игр**\nUNKNOWN — ошибка чтения конфигурации "
                "(fail-closed: новые платные сессии блокируются).",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        lines = [f"`{g}` — {'ОТКЛЮЧЕНА' if v else 'включена'}"
                 for g, v in sorted(disabled.items())]
        active = [g for g in sorted(game_sessions.SESSION_GAMES)
                  if not disabled.get(g)]
        text = "**Kill switch мини-игр**\n" + (
            "\n".join(lines) if lines else "Отключённых игр нет."
        ) + "\n\nАктивны: " + ", ".join(f"`{g}`" for g in active)
        await interaction.response.send_message(
            text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @admin_group.command(name="game_off", description="Отключить мини-игру без рестарта (owner)")
    @app_commands.describe(game="Игра")
    @app_commands.choices(game=_GAME_CHOICES)
    async def game_off(self, interaction: discord.Interaction, game: str):
        if not self._check_owner(interaction):
            await interaction.response.send_message(
                "Только владелец бота.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        guild_id = interaction.guild_id or 0
        try:
            await game_sessions.set_game_enabled(
                guild_id, game, False, actor_id=interaction.user.id)
        except Exception as e:
            logger.error(f"game_off failed: {e}")
            await interaction.response.send_message(
                "Не удалось обновить настройку (конфликт версий). Повторите.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        logger.warning("game_off %s by %s guild=%s", game, interaction.user.id, guild_id)
        await interaction.response.send_message(
            f"Игра `{game}` отключена: новые платные сессии блокируются. "
            "Активные сессии завершатся по своим правилам.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @admin_group.command(name="game_on", description="Включить мини-игру (owner)")
    @app_commands.describe(game="Игра")
    @app_commands.choices(game=_GAME_CHOICES)
    async def game_on(self, interaction: discord.Interaction, game: str):
        if not self._check_owner(interaction):
            await interaction.response.send_message(
                "Только владелец бота.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        guild_id = interaction.guild_id or 0
        try:
            await game_sessions.set_game_enabled(
                guild_id, game, True, actor_id=interaction.user.id)
        except Exception as e:
            logger.error(f"game_on failed: {e}")
            await interaction.response.send_message(
                "Не удалось обновить настройку (конфликт версий). Повторите.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        logger.warning("game_on %s by %s guild=%s", game, interaction.user.id, guild_id)
        await interaction.response.send_message(
            f"Игра `{game}` включена.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


    @admin_group.command(name="game_abort", description="Принудительно завершить зависшую игровую сессию тех-возвратом (owner)")
    @app_commands.describe(session_id="ID сессии из minigame_sessions")
    async def game_abort(self, interaction: discord.Interaction, session_id: str):
        if not self._check_owner(interaction):
            await interaction.response.send_message(
                "Только владелец бота.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        # Guild context: сессия должна принадлежать этой гильдии.
        try:
            sess = await game_sessions.get_session(session_id)
        except Exception as e:
            logger.error(f"game_abort lookup failed: {e}")
            sess = None
        if not sess or int(sess.get("guild_id") or 0) != int(
                interaction.guild_id or 0):
            await interaction.response.send_message(
                "Сессия не найдена в этой гильдии.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        try:
            credited = await game_sessions.technical_refund(
                session_id, reason="owner_abort",
                actor_id=interaction.user.id,
                expected_guild_id=interaction.guild_id)
        except Exception as e:
            logger.error(f"game_abort failed for {session_id}: {e}")
            await interaction.response.send_message(
                "Ошибка завершения сессии.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        if credited is None:
            await interaction.response.send_message(
                "Сессия не найдена или уже завершена.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        logger.warning(
            "game_abort %s by %s guild=%s credited=%s",
            session_id, interaction.user.id,
            interaction.guild_id, credited)
        await interaction.response.send_message(
            f"Сессия `{session_id}` завершена техническим возвратом: "
            f"возвращено **{credited}** монет.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @admin_group.command(name="games_stuck", description="Список сессий, ожидающих ручного разбора (owner)")
    async def games_stuck(self, interaction: discord.Interaction):
        if not self._check_owner(interaction):
            await interaction.response.send_message(
                "Только владелец бота.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        try:
            rows = await game_sessions.stuck_sessions(
                guild_id=interaction.guild_id or None)
        except Exception as e:
            logger.error(f"games_stuck failed: {e}")
            await interaction.response.send_message(
                "Ошибка чтения списка.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        if not rows:
            await interaction.response.send_message(
                "Зависших сессий нет.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        pager = _StuckPager(rows, interaction.guild_id)
        await interaction.response.send_message(
            pager._page_text(), view=pager, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())


class _StuckPager(discord.ui.View):
    """Pagination for /admin games_stuck — 10 rows per page,
    full copyable session_id on every row."""
    PER_PAGE = 10

    def __init__(self, rows: list, guild_id: int):
        super().__init__(timeout=300)
        self.rows = rows
        self.guild_id = guild_id
        self.page = 0
        self._max_page = max(
            0, (len(rows) + self.PER_PAGE - 1) // self.PER_PAGE - 1)
        self._sync_nav()

    def _sync_nav(self):
        for item in self.children:
            if getattr(item, "label", None) == "◀":
                item.disabled = self.page <= 0
            elif getattr(item, "label", None) == "▶":
                item.disabled = self.page >= self._max_page

    def _clamp(self):
        self.page = min(max(0, self.page), self._max_page)

    def _page_text(self) -> str:
        chunk = self.rows[self.page * self.PER_PAGE:
                          (self.page + 1) * self.PER_PAGE]
        lines = [
            f"`{r['session_id']}` {r['game_id']} "
            f"user={r['player1_id']} bet={r['player1_bet']} "
            f"committed={'yes' if r['committed_at'] else 'no'}"
            for r in chunk
        ]
        total = len(self.rows)
        pages = (total + self.PER_PAGE - 1) // self.PER_PAGE
        return (f"**Сессии manual_review** — стр. {self.page + 1}/"
                f"{pages} (всего {total}; "
                "разбор: `/admin game_abort <session_id>`):\n"
                + "\n".join(lines))

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
    async def prev(self, interaction: discord.Interaction, button):
        self.page = max(0, self.page - 1)
        self._clamp(); self._sync_nav()
        await interaction.response.edit_message(
            content=self._page_text(), view=self,
            allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
    async def nxt(self, interaction: discord.Interaction, button):
        self.page += 1
        self._clamp(); self._sync_nav()
        await interaction.response.edit_message(
            content=self._page_text(), view=self,
            allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: commands.Bot):
    await bot.add_cog(GameControlCog(bot))
