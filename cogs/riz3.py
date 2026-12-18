"""r!z3 minimal — утверждённый набор команд.

/create — создание турнира (выбор режима: рандом или драфт),
  делегирует существующей турнирной логике (TournamentCog).
/tournament delete|deleteall|log — управление и журнал турнира.
/randomizer — самостоятельная утилита случайного распределения.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal

import discord
from discord import app_commands
from discord.ext import commands

from config import replace_emojis
from storage.randomizer_store import randomizer_store
from utils.design import compose
from utils.permissions import is_org, is_channel_organizer_decorator
from views.randomizer_view import RandomizerView, card_text

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)


class Riz3Cog(commands.Cog):
    def __init__(self, bot: "TournamentBot"):
        self.bot = bot
        # Переиспользуем существующую турнирную логику, не регистрируя
        # её команды: вызываем методы напрямую с теми же проверками.
        from cogs.tournament import TournamentCog
        self._tc = TournamentCog(bot)

    async def _call_tc(self, name: str, *args, **kwargs):
        """Вызов метода TournamentCog в обход app_commands-обёртки.

        ``self._tc.<name>`` — это ``app_commands.Command``, а не
        bound-метод: прямой вызов давал TypeError «'Command' object
        is not callable» и ломал /create и /tournament *. Проверки
        прав продублированы декораторами Riz3Cog и внутри методов.
        """
        cmd = getattr(self._tc, name)
        callback = getattr(cmd, "callback", None)
        if callback is None:
            raise TypeError(f"TournamentCog.{name} is not a command")
        return await callback(self._tc, *args, **kwargs)

    # ---------------------------------------------------------- /create

    @app_commands.command(name="create", description="Создать турнир")
    @app_commands.describe(
        size="Размер турнира: 8, 16 или 32 игрока",
        mode="Режим формирования команд",
        notify="Уведомление в чат об открытии турнира")
    @app_commands.choices(mode=[
        app_commands.Choice(name="рандом", value="random"),
        app_commands.Choice(name="драфт", value="draft"),
    ], notify=[
        app_commands.Choice(name="да", value="yes"),
        app_commands.Choice(name="нет", value="no"),
    ])
    @is_org()
    async def create(
        self,
        interaction: discord.Interaction,
        mode: app_commands.Choice[str],
        size: str = "16",
        notify: app_commands.Choice[str] = None,
    ) -> None:
        await self._call_tc(
            "tournament_create", interaction, size, mode.value,
            notify is None or notify.value == "yes")

    # ------------------------------------------------------- /tournament

    tournament_group = app_commands.Group(
        name="tournament", description="Управление турнирами")

    @tournament_group.command(name="delete", description="Удалить активный турнир")
    @is_channel_organizer_decorator()
    async def tournament_delete(self, interaction: discord.Interaction) -> None:
        await self._call_tc("tournament_delete", interaction)

    @tournament_group.command(
        name="deleteall", description="Удалить все активные турниры (только владелец бота)")
    async def tournament_deleteall(self, interaction: discord.Interaction) -> None:
        await self._call_tc("tournament_deleteall", interaction)

    @tournament_group.command(name="log", description="Журнал действий турнира")
    async def tournament_log(self, interaction: discord.Interaction) -> None:
        await self._call_tc("tournament_log", interaction)

    @tournament_group.command(name="create", description="Создать новый турнир")
    @app_commands.describe(
        size="Размер турнира: 8, 16 или 32 игрока",
        formation="Режим: draft (драфт капитанами) или random (случайно)",
        notify="Уведомление в чат об открытии турнира")
    @app_commands.choices(formation=[
        app_commands.Choice(name="драфт", value="draft"),
        app_commands.Choice(name="рандом", value="random"),
    ], notify=[
        app_commands.Choice(name="да", value="yes"),
        app_commands.Choice(name="нет", value="no"),
    ])
    @is_org()
    async def tournament_create_cmd(
        self,
        interaction: discord.Interaction,
        size: str,
        formation: app_commands.Choice[str] = None,
        notify: app_commands.Choice[str] = None,
    ) -> None:
        await self._call_tc(
            "tournament_create", interaction, size,
            formation.value if formation else "draft",
            notify is None or notify.value == "yes")

    # -------------------------------------------------------- /randomizer

    @app_commands.command(
        name="randomizer",
        description="Случайное распределение участников по командам")
    @app_commands.describe(
        teams="Количество команд",
        players="Игроков в команде",
        name="Название рандомайзера",
    )
    @is_org()
    async def randomizer(
        self,
        interaction: discord.Interaction,
        teams: app_commands.Range[int, 2, 64],
        players: app_commands.Range[int, 1, 16],
        name: app_commands.Range[str, 1, 80],
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Только на сервере.", ephemeral=True)
            return
        if teams * players > 500:
            await interaction.response.send_message(
                "Слишком много участников (максимум 500).", ephemeral=True)
            return
        state = await randomizer_store.create(
            guild_id=interaction.guild_id,
            channel_id=interaction.channel_id,
            organizer_id=interaction.user.id,
            name=name.strip(),
            teams=teams,
            players=players,
        )
        view = RandomizerView(state)
        msg = await interaction.channel.send(
            view=compose(text=card_text(state, interaction.guild), view=view),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await randomizer_store.update(state["id"], message_id=msg.id)
        self.bot.add_view(view, message_id=msg.id)
        await interaction.response.send_message(
            replace_emojis("Randomizer опубликован."), ephemeral=True)

    # ---------------------------------------------------------- lifecycle

    async def cog_load(self) -> None:
        # Восстановление persistent views после рестарта.
        for st in await randomizer_store.list_open():
            try:
                self.bot.add_view(RandomizerView(st),
                                  message_id=int(st.get("message_id") or 0))
            except Exception:
                logger.warning("randomizer view restore failed %s",
                               st.get("id"))


async def setup(bot):
    await bot.add_cog(Riz3Cog(bot))
