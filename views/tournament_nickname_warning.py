"""Private confirmation. Existing join handler owns all mutations."""
from __future__ import annotations

import discord
from utils.tournament_names import MAX_NICK_LENGTH, short_nickname


def _safe(value: str) -> str:
    return discord.utils.escape_markdown(discord.utils.escape_mentions(str(value)))


class NicknameWarning(discord.ui.LayoutView):
    def __init__(self, interaction, join_button, tournament_id: str, raw_name: str):
        super().__init__(timeout=90)
        self.owner_id = interaction.user.id
        self.guild_id = interaction.guild_id
        self.channel_id = interaction.channel_id
        self.used = False
        self.join_button = join_button
        self.tournament_id = str(tournament_id)
        self.raw_name = raw_name
        container = discord.ui.Container(accent_color=0xE8B45A)
        container.add_item(discord.ui.TextDisplay(
            '### ◜ длинный никнейм\n'
            f'Твой никнейм длиннее {MAX_NICK_LENGTH} символов. '
            'В турнире он будет сокращён.'))
        container.add_item(discord.ui.TextDisplay(
            f'Твой ник : **{_safe(raw_name)}**\n'
            f'В турнире : **{_safe(short_nickname(raw_name))}**\n'
            '-# Никнейм в Discord не изменится.'))
        row = discord.ui.ActionRow()
        join = discord.ui.Button(label='Войти', style=discord.ButtonStyle.success)
        cancel = discord.ui.Button(label='Отмена', style=discord.ButtonStyle.secondary)
        join.callback = self.confirm
        cancel.callback = self.cancel
        row.add_item(join)
        row.add_item(cancel)
        container.add_item(row)
        self.add_item(container)

    async def interaction_check(self, interaction):
        ok = (interaction.user.id == self.owner_id
              and interaction.guild_id == self.guild_id
              and interaction.channel_id == self.channel_id)
        if not ok:
            await interaction.response.send_message('Это предупреждение не для тебя.', ephemeral=True)
        return ok

    async def confirm(self, interaction):
        if not await self.interaction_check(interaction):
            return
        if self.used:
            await interaction.response.send_message('Запрос уже обработан.', ephemeral=True)
            return
        self.used = True
        self.stop()
        await self.join_button._join(
            interaction, confirmed_id=self.tournament_id,
            confirmed_name=self.raw_name)

    async def cancel(self, interaction):
        if not await self.interaction_check(interaction):
            return
        if self.used:
            await interaction.response.send_message('Запрос уже обработан.', ephemeral=True)
            return
        self.used = True
        self.stop()
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(discord.ui.Container(discord.ui.TextDisplay('Вход отменён.')))
        await interaction.response.edit_message(view=view)


async def show_warning(interaction, join_button, tournament_id, raw_name):
    await interaction.response.send_message(
        view=NicknameWarning(interaction, join_button, str(tournament_id), raw_name),
        ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
