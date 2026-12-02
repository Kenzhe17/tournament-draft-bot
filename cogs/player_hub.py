"""Player Hub («Игровой центр») — admin-команды публикации панели.

``/server player_hub publish|status|repair`` — управление постоянной
публичной карточкой в канале команд. Сама панель и весь dispatch —
в ``services/player_hub.py`` + ``views/player_hub.py``.

Все команды — ``is_admin()`` (как /info publish), ephemeral-ответы.
Реальные Discord-мутации выполняются только по явной команде
администратора; автоматической публикации при старте нет.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from cogs.groups import bind_commands, server_group
from services import player_hub
from services.response_renderer import (
    UiError,
    error_result,
    render_result,
    respond,
)
from utils.permissions import is_admin

logger = logging.getLogger(__name__)

# Вложенная группа внутри существующей /server — shared-файл
# cogs/groups.py не изменяется; команды регистрируются этой группой.
phub_group = app_commands.Group(
    name="player_hub",
    description="Панель «Игровой центр» (только для админов)",
)


def _result_text(result: dict) -> str:
    if result.get("ok"):
        action = result.get("action", "done")
        return (
            f"✅ {action}: сообщение `{result.get('message_id')}` "
            f"в канале `{result.get('channel_id')}`, "
            f"version {result.get('version', '—')}"
        )
    return f"❌ {result.get('error', 'unknown_error')}"


class PlayerHubCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        if phub_group.parent is None:
            try:
                server_group.add_command(phub_group)
            except Exception as exc:  # noqa: BLE001
                logger.warning("player_hub group attach failed: %s", exc)
        bind_commands(phub_group, self, ["publish", "status", "repair"])

    @phub_group.command(
        name="publish",
        description="Опубликовать/обновить карточку «Игровой центр»",
    )
    @app_commands.describe(
        channel="Канал для публикации (по умолчанию — привязанный/сохранённый)"
    )
    @is_admin()
    async def publish(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if guild is None:
            await respond(
                interaction,
                error_result(
                    UiError(
                        code="no_guild",
                        text="Команда работает только на сервере.",
                    )
                ),
            )
            return
        ch = await player_hub.resolve_panel_channel(interaction, channel)
        if ch is None:
            await respond(
                interaction,
                error_result(
                    UiError(
                        code="no_channel",
                        text=(
                            "Канал не найден. Укажи параметр channel или "
                            "задай discord.player_hub_channel_id."
                        ),
                    )
                ),
            )
            return
        result = await player_hub.publish_panel(self.bot, guild, ch)
        if result.get("ok"):
            await respond(
                interaction,
                render_result(
                    title="Игровой центр",
                    body=_result_text(result),
                    kind="success",
                    ephemeral=True,
                ),
            )
        else:
            await respond(
                interaction,
                error_result(
                    UiError(
                        code=str(result.get("error", "publish_failed")),
                        text=(
                            "Публикация не выполнена. Если флаг выключен — "
                            "включи feature.player_hub_enabled в настройках."
                            if result.get("error") == "flag_off"
                            else "Публикация не выполнена — смотри код ошибки."
                        ),
                    )
                ),
            )

    @phub_group.command(
        name="status",
        description="Статус карточки «Игровой центр» (binding + сообщение)",
    )
    @is_admin()
    async def status(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if guild is None:
            await respond(
                interaction,
                error_result(
                    UiError(code="no_guild", text="Только на сервере.")
                ),
            )
            return
        info = await player_hub.check_panel_message(self.bot, guild)
        if not info.get("bound"):
            body = "Панель не опубликована — используй `/server player_hub publish`."
        else:
            body = "\n".join(
                [
                    f"Канал: `<#{info.get('channel_id')}>`",
                    f"Сообщение: `{info.get('message_id')}`",
                    f"Версия: {info.get('version')}",
                    f"Статус сообщения: {info.get('message_status')}",
                ]
            )
        await respond(
            interaction,
            render_result(
                title="Игровой центр — статус",
                body=body,
                kind="info",
                ephemeral=True,
            ),
        )

    @phub_group.command(
        name="repair",
        description="Восстановить карточку «Игровой центр» по binding",
    )
    @is_admin()
    async def repair(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if guild is None:
            await respond(
                interaction,
                error_result(
                    UiError(code="no_guild", text="Только на сервере.")
                ),
            )
            return
        result = await player_hub.repair_panel(self.bot, guild)
        if result.get("ok"):
            await respond(
                interaction,
                render_result(
                    title="Игровой центр",
                    body=_result_text(result),
                    kind="success",
                    ephemeral=True,
                ),
            )
        else:
            await respond(
                interaction,
                error_result(
                    UiError(
                        code=str(result.get("error", "repair_failed")),
                        text="Восстановление не выполнено — смотри код ошибки.",
                    )
                ),
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PlayerHubCog(bot))
