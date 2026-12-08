"""I9.6 — Booster Role Lifecycle cog.

Слушает on_member_update: при потере BOOSTER_ROLE_ID запускает
services.booster_role_lifecycle.reconcile_member — снятие ТОЛЬКО
управляемых бустерских цветовых ролей (discord.role_map ∩ группа
booster). Механизм выключен по умолчанию
(``RIZ3_BOOSTER_STRIP_ENABLED``); включение — только после
разрешения владельца.

При старте (если включён) — dry-run sweep по активным привязкам?
Нет: sweep выполняется только явной админ-командой
``/boosterstrip dry|apply`` — авто-мутаций при старте нет.
"""

from __future__ import annotations

import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from services import booster_role_lifecycle as lifecycle

logger = logging.getLogger(__name__)


class BoosterRolesCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._tasks: set[asyncio.Task] = set()

    def cog_unload(self) -> None:
        for t in self._tasks:
            t.cancel()

    @commands.Cog.listener()
    async def on_member_update(
        self,
        before: discord.Member,
        after: discord.Member,
    ) -> None:
        """Потеря BOOSTER_ROLE_ID → отложенная безопасная сверка."""
        if not lifecycle.enabled():
            return
        try:
            from config import BOOSTER_ROLE_ID
        except Exception:  # noqa: BLE001
            return
        before_ids = {r.id for r in before.roles}
        after_ids = {r.id for r in after.roles}
        if BOOSTER_ROLE_ID not in before_ids \
                or BOOSTER_ROLE_ID in after_ids:
            return
        # Реальный триггер — бустер-роль исчезла. Само снятие
        # бустер-цвета могло прийти тем же событием — reconcile
        # перепроверит состояние и будет идемпотентен.
        guild = after.guild
        task = asyncio.create_task(
            lifecycle.reconcile_member(
                guild, after, reason="member_update"))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @app_commands.command(
        name="boosterstrip",
        description="Dry-run/применение авто-снятия бустерских цветов",
    )
    @app_commands.describe(mode="dry — только отчёт, apply — снять роли")
    @app_commands.choices(mode=[
        app_commands.Choice(name="dry", value="dry"),
        app_commands.Choice(name="apply", value="apply"),
    ])
    @app_commands.default_permissions(administrator=True)
    async def boosterstrip(
        self, interaction: discord.Interaction, mode: str
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Только на сервере.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        dry = mode != "apply"
        try:
            report = await lifecycle.sweep_guild(
                interaction.guild, dry_run=dry)
        except Exception:  # noqa: BLE001
            logger.exception("booster sweep failed")
            report = {"error": "internal"}
        actionable = report.get("actionable", 0)
        await interaction.followup.send(
            f"Booster strip ({'dry-run' if dry else 'APPLY'}): "
            f"проверено {report.get('checked', 0)}, "
            f"требуют снятия {actionable}. "
            + ("Механизм " + ("включён" if lifecycle.enabled()
               else "ВЫКЛЮЧЕН (RIZ3_BOOSTER_STRIP_ENABLED)") + "."),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(BoosterRolesCog(bot))
