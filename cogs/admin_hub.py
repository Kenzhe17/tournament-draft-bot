"""Административный хаб Discord — SESSION 19.

``/admin hub`` — ephemeral меню разделов (tier-зависимое).
``/admin hub publish <channel>`` — публичная карточка-вход
(без sensitive-данных) с persistent select ``ahub:pick``.

Публикация использует ui_bindings_store (kind="admin_hub") для
диагностики/дедупликации; сами callbacks работают через
persistent view и bindings не требуют.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from cogs.groups import admin_group, bind_commands
from services import admin_hub
from utils.permissions import is_admin
from views.admin_hub_view import (
    AdminHubPersistentView,
    build_ephemeral_menu,
    build_hub_card,
)

logger = logging.getLogger(__name__)


class AdminHubCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(admin_group, self, ["hub"])
        try:
            self.bot.add_view(AdminHubPersistentView())
        except Exception as exc:  # noqa: BLE001
            logger.warning("admin_hub persistent view register: %s", exc)

    @admin_group.command(
        name="hub",
        description="Панель администрирования (диагностика, read-only)",
    )
    @app_commands.describe(
        channel="Канал для публикации публичной карточки-входа "
                "(без параметра — ephemeral меню)",
    )
    @is_admin()
    async def hub(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ) -> None:
        if channel is None:
            await interaction.response.send_message(
                view=build_ephemeral_menu(), ephemeral=True)
            return

        # Публикация — admin-уровень (organizer не публикует).
        tier = admin_hub.resolve_tier(interaction.user, interaction.guild)
        if not admin_hub.tier_at_least(tier, admin_hub.TIER_ADMIN):
            await interaction.response.send_message(
                "Публикация панели доступна администраторам.",
                ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        result = await self._publish(interaction.guild, channel)
        await interaction.followup.send(result, ephemeral=True)

    async def _publish(
        self, guild: discord.Guild, channel: discord.TextChannel
    ) -> str:
        """Опубликовать/обновить публичную карточку-хаб.

        Протокол: snapshot binding+version → существующее сообщение
        правится на месте; иначе send → upsert с CAS. Конфликт
        версии → один retry со свежим snapshot.
        """
        from storage.ui_bindings_store import (
            BindingsConflictError,
            ui_bindings_store,
        )

        for _attempt in range(2):
            try:
                binding, version = await ui_bindings_store.snapshot(
                    guild.id, admin_hub.PANEL_KIND)
            except Exception as exc:  # noqa: BLE001
                logger.warning("admin_hub snapshot failed: %s", exc)
                return "bindings store недоступен — панель не изменена"

            if binding and binding.get("channel_id") \
                    and binding.get("message_id"):
                b_channel = guild.get_channel(int(binding["channel_id"]))
                if b_channel is None:
                    try:
                        b_channel = await guild.fetch_channel(
                            int(binding["channel_id"]))
                    except Exception:  # noqa: BLE001 — unknown
                        return ("канал привязки недоступен "
                                "(unknown) — повторите позже")
                msg = None
                if isinstance(b_channel, discord.TextChannel):
                    try:
                        msg = await b_channel.fetch_message(
                            int(binding["message_id"]))
                    except discord.NotFound:
                        msg = None
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("admin_hub fetch failed: %s", exc)
                        return "ошибка Discord API — повторите позже"
                if msg is not None:
                    try:
                        await msg.edit(view=build_hub_card())
                        return f"панель обновлена (#{msg.id})"
                    except discord.NotFound:
                        pass  # сообщение удалено → publish ниже
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("admin_hub edit failed: %s", exc)
                        return "ошибка Discord API — повторите позже"

            try:
                msg = await channel.send(
                    view=build_hub_card(),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("admin_hub send failed: %s", exc)
                return "не удалось отправить карточку — повторите позже"

            try:
                await ui_bindings_store.upsert(
                    guild.id, admin_hub.PANEL_KIND, channel.id, msg.id,
                    expected_version=version,
                )
                return f"панель опубликована (#{msg.id})"
            except BindingsConflictError:
                continue  # параллельный publish — retry со свежим snapshot
            except Exception as exc:  # noqa: BLE001
                logger.warning("admin_hub bind failed: %s", exc)
                return (f"карточка отправлена (#{msg.id}), но binding "
                        "не записан — повторите для восстановления")
        return "конфликт публикации — повторите позже"


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminHubCog(bot))
