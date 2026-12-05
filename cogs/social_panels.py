"""Social Experience 5.0 — админ-команды постоянных панелей.

SESSION 21 §12: #мой-мир (world_panel), #магазин (shop_panel),
#роли (role_panel). Публикация — ТОЛЬКО через
services/social_panels.sync_panel → PanelPublisher
(ui_bindings CAS, kind per panel). Команда admin-уровня.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from cogs.groups import admin_group, bind_commands
from utils.permissions import is_admin

logger = logging.getLogger(__name__)


class SocialPanelsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(admin_group, self, ["socialpanels"])
        try:
            from services.social_panels import PERSISTENT_VIEWS
            for view_cls in PERSISTENT_VIEWS:
                self.bot.add_view(view_cls())
        except Exception as exc:  # noqa: BLE001
            logger.warning("social panels view register: %s", exc)

    @admin_group.command(
        name="socialpanels",
        description="Панели #мой-мир/#магазин/#роли: publish|update|status",
    )
    @app_commands.describe(
        action="publish — создать/привязать, update — обновить "
               "существующую, status — состояние bindings",
        panel="world|shop|role|all (по умолчанию all)",
    )
    @app_commands.choices(
        action=[
            app_commands.Choice(name="publish", value="publish"),
            app_commands.Choice(name="update", value="update"),
            app_commands.Choice(name="status", value="status"),
        ],
        panel=[
            app_commands.Choice(name="world (#мой-мир)", value="world"),
            app_commands.Choice(name="shop (#магазин)", value="shop"),
            app_commands.Choice(name="role (#роли)", value="role"),
            app_commands.Choice(name="all", value="all"),
        ],
    )
    @is_admin()
    async def socialpanels(
        self,
        interaction: discord.Interaction,
        action: str,
        panel: str = "all",
    ) -> None:
        from services import social_panels as sp

        await interaction.response.defer(ephemeral=True)

        if action == "status":
            lines = []
            for spec in sp.all_specs():
                pub = sp._publisher(spec)
                binding = await pub.published_binding(
                    int(interaction.guild_id))
                if binding:
                    lines.append(
                        f"**{spec.key}** ({spec.kind}): "
                        f"#{binding.get('channel_id')}/"
                        f"{binding.get('message_id')}")
                else:
                    lines.append(f"**{spec.key}** ({spec.kind}): —")
            await interaction.followup.send(
                "\n".join(lines) or "Нет панелей.", ephemeral=True)
            return

        keys = ([panel] if panel != "all"
                else [s.key for s in sp.all_specs()])
        specs = [sp.panel_spec(k) for k in keys]
        specs = [s for s in specs if s is not None]
        guild = interaction.guild
        results = []
        for spec in specs:
            try:
                if action == "update":
                    res = await sp.sync_panel(
                        guild, spec, force=True, bot=self.bot)
                else:
                    res = await sp.sync_panel(
                        guild, spec, bot=self.bot)
                results.append(res)
            except Exception as exc:  # noqa: BLE001
                logger.warning("socialpanels %s failed: %s",
                               spec.key, exc)
                results.append(f"panel[{spec.key}]: ошибка — {exc}")
        await interaction.followup.send(
            "\n".join(results), ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SocialPanelsCog(bot))
