"""Social Experience 5.0 — админ-команды постоянных панелей.

SESSION 21 (финальная спецификация): #профиль ×3
(profile/economy/social), #магазин ×2 (shop/collection),
#роли (role self-assign). Info Hub и Squad Hub — отдельные
протоколы (info_panel / squad_hub), здесь не дублируются.

Публикация — ТОЛЬКО через services/social_panels.sync_panel →
PanelPublisher (ui_bindings CAS, kind per panel). Устаревший
world_panel не публикуется; ``retire`` снимает его binding
запись (live-удаление сообщения — за владельцем).
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from cogs.groups import admin_group, bind_commands
from utils.permissions import is_admin

logger = logging.getLogger(__name__)

_PANEL_CHOICES = [
    app_commands.Choice(name="profile (#профиль)", value="profile"),
    app_commands.Choice(name="economy (#профиль)", value="economy"),
    app_commands.Choice(name="social (#профиль)", value="social"),
    app_commands.Choice(name="shop (#магазин)", value="shop"),
    app_commands.Choice(name="collection (#магазин)", value="collection"),
    app_commands.Choice(name="role (#роли)", value="role"),
    app_commands.Choice(name="all", value="all"),
]


class SocialPanelsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(admin_group, self, ["socialpanels"])
        try:
            from services.social_panels import (
                DYNAMIC_ITEMS, PERSISTENT_VIEWS)
            for view_cls in PERSISTENT_VIEWS:
                self.bot.add_view(view_cls())
            self.bot.add_dynamic_items(*DYNAMIC_ITEMS)
        except Exception as exc:  # noqa: BLE001
            logger.warning("social panels view register: %s", exc)

    @admin_group.command(
        name="socialpanels",
        description="Панели #профиль/#магазин/#роли: "
                    "publish|update|status|retire",
    )
    @app_commands.describe(
        action="publish — создать/привязать, update — обновить "
               "существующую, status — состояние bindings, "
               "retire — снять привязку устаревшей панели",
        panel="profile|economy|social|shop|collection|role|all",
    )
    @app_commands.choices(
        action=[
            app_commands.Choice(name="publish", value="publish"),
            app_commands.Choice(name="update", value="update"),
            app_commands.Choice(name="status", value="status"),
            app_commands.Choice(name="retire", value="retire"),
        ],
        panel=_PANEL_CHOICES + [
            app_commands.Choice(name="world (legacy)", value="world"),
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
            for spec in sp.legacy_specs():
                pub = sp._publisher(spec)
                binding = await pub.published_binding(
                    int(interaction.guild_id))
                mark = "LEGACY" if binding else "legacy"
                lines.append(
                    f"**{spec.key}** ({spec.kind}) [{mark}]: "
                    + (f"#{binding.get('channel_id')}/"
                       f"{binding.get('message_id')}"
                       if binding else "—"))
            await interaction.followup.send(
                "\n".join(lines) or "Нет панелей.", ephemeral=True)
            return

        if action == "retire":
            keys = ([panel] if panel != "all"
                    else [s.key for s in sp.legacy_specs()])
            results = []
            for k in keys:
                try:
                    results.append(await sp.retire_legacy_binding(
                        int(interaction.guild_id), k))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("socialpanels retire %s failed: %s",
                                   k, exc)
                    results.append(f"legacy[{k}]: ошибка — {exc}")
            await interaction.followup.send(
                "\n".join(results) or "Нечего снимать.", ephemeral=True)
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
