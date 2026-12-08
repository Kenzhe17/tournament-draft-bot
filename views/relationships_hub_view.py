"""Private relationship chooser matching the approved weddings screen.

Proposal creation reuses the same validation and ProposalView as /marry.
The active-pairs action reuses the same PostgreSQL store and paginated view
as /браки. No marriage state is mutated by opening this chooser.
"""
from __future__ import annotations
import logging
import discord
logger = logging.getLogger(__name__)
NO_MENTIONS = discord.AllowedMentions.none()


class RelationshipsHubView(discord.ui.LayoutView):
    def __init__(self, *, guild_id: int, invoker_id: int):
        super().__init__(timeout=180.0)
        self.guild_id = guild_id
        self.invoker_id = invoker_id
        container = discord.ui.Container(accent_color=0x454545)
        container.add_item(discord.ui.TextDisplay(
            content="### ◜ отношения ・ свадьбы"))
        container.add_item(discord.ui.TextDisplay(
            content="Предложение, принятие и отображение отношений участников."))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(
            content="◜ **Предложение**\n-# Участник отправляет предложение другому участнику."))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(
            content="◜ **Подтверждение**\n-# Вторая сторона принимает или отклоняет предложение."))
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(
            content="◜ **Пара в профиле**\n-# Социальный статус отображается в соответствующем разделе."))
        row = discord.ui.ActionRow()
        propose = discord.ui.UserSelect(
            placeholder="Выбрать участника", min_values=1, max_values=1)
        propose.callback = self._on_propose
        row.add_item(propose)
        container.add_item(row)
        actions = discord.ui.ActionRow()
        pairs = discord.ui.Button(
            label="Посмотреть пары", style=discord.ButtonStyle.secondary)
        pairs.callback = self._on_pairs
        actions.add_item(pairs)
        container.add_item(actions)
        self.add_item(container)

    async def _check_owner(self, interaction: discord.Interaction) -> bool:
        if (interaction.user.id == self.invoker_id
                and interaction.guild is not None
                and interaction.guild.id == self.guild_id):
            return True
        await interaction.response.send_message(
            "Это меню открыто другим участником.", ephemeral=True,
            allowed_mentions=NO_MENTIONS)
        return False

    async def _on_propose(self, interaction: discord.Interaction) -> None:
        if not await self._check_owner(interaction):
            return
        values = list(getattr(self, "propose_select", ()).values) if hasattr(self, "propose_select") else []
        # discord.py resolves UserSelect values on the interaction data.
        resolved = (getattr(interaction, "data", {}) or {}).get("resolved", {})
        users = resolved.get("members", {}) or resolved.get("users", {})
        target_id = None
        if users:
            target_id = int(next(iter(users.keys())))
        if target_id is None and values:
            target_id = int(values[0].id)
        if target_id is None:
            await interaction.response.send_message(
                "Не удалось определить выбранного участника.",
                ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        target = interaction.guild.get_member(target_id)
        if target is None:
            try:
                target = await interaction.guild.fetch_member(target_id)
            except Exception:
                target = None
        if target is None:
            await interaction.response.send_message(
                "Участник больше не состоит на сервере.",
                ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        if target.id == interaction.user.id:
            await interaction.response.send_message(
                "Нельзя предложить отношения самому себе.",
                ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        if target.bot:
            await interaction.response.send_message(
                "Нельзя отправить предложение боту.",
                ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        from services.social.proposal import (
            _get_or_create_stats, build_proposal_view)
        from services.social.common import banner_file, BANNER_PROPOSAL
        own = await _get_or_create_stats(
            self.guild_id, interaction.user.id, interaction.user.display_name)
        other = await _get_or_create_stats(
            self.guild_id, target.id, target.display_name)
        if own.spouse_id:
            await interaction.response.send_message(
                "Вы уже состоите в браке. Сначала используйте /player divorce.",
                ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        if other.spouse_id:
            await interaction.response.send_message(
                f"{target.mention} уже состоит в браке.",
                ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        proposal = build_proposal_view(
            interaction.user, target, guild_id=self.guild_id)
        await interaction.response.send_message(
            view=proposal, file=banner_file(BANNER_PROPOSAL),
            allowed_mentions=NO_MENTIONS)

    async def _on_pairs(self, interaction: discord.Interaction) -> None:
        if not await self._check_owner(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            from storage.marriage_store import marriage_store
            from services.social.marriages import (
                build_marriages_view, marriages_file)
            entries = await marriage_store.list_active(self.guild_id)
            view = build_marriages_view(
                entries, invoker_id=self.invoker_id, guild_id=self.guild_id)
            await interaction.followup.send(
                view=view, file=marriages_file(), ephemeral=True,
                allowed_mentions=NO_MENTIONS)
        except Exception:
            logger.exception("relationships pairs list failed guild=%s", self.guild_id)
            await interaction.followup.send(
                "Не удалось загрузить список пар.", ephemeral=True,
                allowed_mentions=NO_MENTIONS)
