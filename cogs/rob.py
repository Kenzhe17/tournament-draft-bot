"""Модуль ограбления - /rob и /robgroup команды (Crime 3.0).

Legacy entrypoints поверх единого ``services.robbery.robbery_engine``:
- ``/rob @user`` — одиночное ограбление (solo-сессия engine);
- ``/robgroup @user`` — групповое ограбление (group-лобби engine).

Вся финансовая логика, идемпотентность, cooldown и журнал — в
engine + economy_ops (PG-транзакции). Здесь только UI и проверки
ввода, сохранённые из legacy.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from utils.design import compose, text_card
from discord import app_commands
from discord.ext import commands

from services.robbery import (
    GROUP_LOBBY_SECONDS, GROUP_MAX_MEMBERS, _CooldownHit,
    robbery_engine)
from storage.user_balance_store import user_balance_store
from config import get_emoji, BOT_OWNER_ID

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)


async def _cooldown_message(guild_id: int, user_id: int,
                            scope: str) -> str | None:
    """Текст кулдауна или None (владелец бота — без кулдауна)."""
    if user_id == BOT_OWNER_ID:
        return None
    on_cd, _ = await robbery_engine.cooldowns.check(
        guild_id, user_id, scope)
    if not on_cd:
        return None
    until = await robbery_engine.cooldowns.remaining_until(
        guild_id, user_id, scope)
    return f"Кулдаун! Попробуйте <t:{until}:R>."


def _robbery_lobby_embed(session) -> discord.Embed:
    """Embed группового лобби из состояния сессии."""
    chance = robbery_engine.success_chance(
        "group", session.member_count)
    elapsed = time.time() - session.created_at
    remaining = max(0, int(GROUP_LOBBY_SECONDS - elapsed))
    minutes, secs = divmod(remaining, 60)
    time_str = f"{minutes:02d}:{secs:02d}"

    members_list = ", ".join(
        f"<@{uid}>" for uid in session.members[:GROUP_MAX_MEMBERS])
    if len(session.members) > GROUP_MAX_MEMBERS:
        members_list += f" (+{len(session.members) - GROUP_MAX_MEMBERS})"

    return discord.Embed(
        title="**ГРУППОВОЕ ОГРАБЛЕНИЕ** | `/robgroup`",
        description=(
            f" **Цель:** <@{session.victim_id}>\n"
            f" **Лидер:** <@{session.leader_id}>\n"
            f" **Шанс:** `{int(chance * 100)}%` | **Сбор:** `{time_str}`\n"
            f" **Банда ({len(session.members)}/{GROUP_MAX_MEMBERS}):** "
            f"{members_list}\n\n"
        ),
        color=0x2B2D31,
    )


def _group_result_embed(session, result: dict) -> discord.Embed:
    members = result.get("members") or session.members
    party = "\n".join(f" <@{mid}>" for mid in members)
    if result.get("empty"):
        return discord.Embed(
            title="**ГРУППОВОЕ ОГРАБЛЕНИЕ НЕУДАЧНО** | `/robgroup`",
            description=(
                f" **Цель:** <@{session.victim_id}>\n"
                f" **Результат:** У жертвы 0 {get_emoji('money')}\n"
                f" **Банда ({len(members)}):**\n{party}\n"),
            color=0xE74C3C)
    if result.get("success"):
        if result.get("item_id"):
            amount_line = (
                f" **Предмет:** {result.get('item_name')}\n"
                f" **Доля каждого:** `{result.get('share', 0)}` "
                f"{get_emoji('money')}\n")
        else:
            amount_line = (
                f" **Украдено:** `{result.get('stolen', 0)}` "
                f"{get_emoji('money')}\n"
                f" **Доля каждого:** `{result.get('share', 0)}` "
                f"{get_emoji('money')}\n")
        return discord.Embed(
            title="**ГРУППОВОЕ ОГРАБЛЕНИЕ УСПЕХ** | `/robgroup`",
            description=(
                f" **Цель:** <@{session.victim_id}>\n"
                f"{amount_line}"
                f" **Банда ({len(members)}):**\n{party}"),
            color=0x2ECC71)
    return discord.Embed(
        title="**ГРУППОВОЕ ОГРАБЛЕНИЕ ПРОВАЛ** | `/robgroup`",
        description=(
            f" **Цель:** <@{session.victim_id}>\n"
            f" **Штраф:** `{result.get('penalty', 0)}` "
            f"{get_emoji('money')}\n"
            f" **Тюрьма:** 2ч 0мин\n"
            f" **Банда ({len(members)}):**\n{party}\n"),
        color=0xE74C3C)


class RobGroupLobbyView(discord.ui.View):
    """Лобби группового ограбления поверх robbery_engine-сессии."""

    def __init__(self, session):
        super().__init__(timeout=GROUP_LOBBY_SECONDS)
        self.session = session

        join_btn = discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Вступить в банду",
            custom_id="robgroup_join")
        join_btn.callback = self._join
        start_btn = discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label="Начать штурм",
            custom_id="robgroup_start")
        start_btn.callback = self._start
        cancel_btn = discord.ui.Button(
            style=discord.ButtonStyle.danger,
            label="Отмена",
            custom_id="robgroup_cancel")
        cancel_btn.callback = self._cancel
        self.add_item(join_btn)
        self.add_item(start_btn)
        self.add_item(cancel_btn)

    async def on_timeout(self) -> None:
        session = self.session
        if session.status == "lobby":
            session.status = "expired"
            robbery_engine.drop(session.session_id)
            msg = getattr(self, "message", None) or getattr(
                self, "_bound_message", None)
            if msg is not None:
                try:
                    await msg.edit(
                        view=text_card("Время на сбор истекло! "
                                       "Лобби отменено."))
                except Exception:
                    pass

    async def _refresh(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            view=compose(_robbery_lobby_embed(self.session), self))

    async def _join(self, interaction: discord.Interaction) -> None:
        session = self.session
        user_id = interaction.user.id
        is_owner = user_id == BOT_OWNER_ID

        user_balance = await user_balance_store.get_balance(
            session.guild_id, user_id)
        leader_balance = await user_balance_store.get_balance(
            session.guild_id, session.leader_id)

        reason = await robbery_engine.join_group(
            session, user_id,
            user_balance=user_balance,
            leader_balance=leader_balance,
            is_owner=is_owner)
        if reason == "cooldown":
            msg = await _cooldown_message(
                session.guild_id, user_id, "group")
            await interaction.response.send_message(
                view=text_card(msg or "Кулдаун!"), ephemeral=True)
            return
        if reason is not None:
            await interaction.response.send_message(
                view=text_card(reason), ephemeral=True)
            return
        await self._refresh(interaction)

    async def _start(self, interaction: discord.Interaction) -> None:
        session = self.session
        if session.status != "lobby":
            # Штурм уже выполнен/отменён/истёк — повторный клик
            # не должен редактировать сообщение или трогать баланс.
            await interaction.response.defer()
            return
        if interaction.user.id != session.leader_id:
            await interaction.response.send_message(
                "Только лидер может начать штурм!", ephemeral=True)
            return
        try:
            result = await robbery_engine.execute(
                session, actor_id=interaction.user.id,
                is_owner=(interaction.user.id == BOT_OWNER_ID))
        except _CooldownHit as e:
            await interaction.response.send_message(
                view=text_card(
                    f"Кулдаун для участника <@{e.user_id}>! "
                    f"Попробуйте <t:{e.until_ts}:R>."),
                ephemeral=True)
            return
        except Exception:
            logger.exception("robgroup execute failed sid=%s",
                             session.session_id)
            await interaction.response.send_message(
                "Ограбление не выполнено. Попробуйте ещё раз.",
                ephemeral=True)
            return
        if not result.get("ok"):
            await interaction.response.send_message(
                view=text_card(result.get("error",
                                          "Ограбление недоступно.")),
                ephemeral=True)
            return
        session.status = "done"
        robbery_engine.drop(session.session_id)
        await interaction.response.edit_message(
            embed=_group_result_embed(session, result), view=None)

    async def _cancel(self, interaction: discord.Interaction) -> None:
        session = self.session
        if interaction.user.id != session.leader_id:
            await interaction.response.send_message(
                "Только лидер может отменить лобби!", ephemeral=True)
            return
        session.status = "cancelled"
        robbery_engine.drop(session.session_id)
        await interaction.response.edit_message(
            view=text_card("Лобби отменено."))


from cogs.groups import crime_group, bind_commands


class RobCog(commands.Cog):
    """Ког с командами ограбления."""

    def __init__(self, bot: "TournamentBot"):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(crime_group, self, ["rob", "robgroup"])
        # Recovery: довести item-leg операций, прерванных крашем
        # между commit денег и подтверждением изъятия предмета.
        try:
            from services.robbery import recover_pending_robberies
            await recover_pending_robberies()
        except Exception:
            logger.exception("robbery recovery scan failed")

    @crime_group.command(name="rob", description="Ограбить другого пользователя")
    @app_commands.describe(user="Пользователь, которого хотите ограбить")
    @app_commands.default_permissions()
    async def rob(self, interaction: discord.Interaction, user: discord.User) -> None:
        """Одиночное ограбление — solo-сессия единого engine."""
        cd = await _cooldown_message(interaction.guild_id,
                                     interaction.user.id, "solo")
        if cd:
            await interaction.response.send_message(
                view=text_card(cd), ephemeral=True)
            return

        if user.id == interaction.user.id:
            await interaction.response.send_message(
                "Нельзя ограбить самого себя!", ephemeral=True)
            return
        if user.bot:
            await interaction.response.send_message(
                "Нельзя ограбить бота!", ephemeral=True)
            return

        from views.economy_view import RobberyCardView, _robbery_embed

        session = robbery_engine.create_solo(
            interaction.guild_id, interaction.user.id, user.id,
            user.display_name)
        view = RobberyCardView(session)
        back_button = discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Главное меню",
            custom_id="games_menu_back")
        view.add_item(back_button)

        embed = _robbery_embed(session, "Взлом замка...")
        try:
            await interaction.response.send_message(
                embed=embed, view=view)
        except (discord.NotFound, discord.DiscordServerError):
            pass

    @crime_group.command(name="robgroup", description="Ограбить другого пользователя группой")
    @app_commands.describe(user="Пользователь, которого хотите ограбить")
    @app_commands.default_permissions()
    async def robgroup(self, interaction: discord.Interaction, user: discord.User) -> None:
        """Групповое ограбление — group-лобби единого engine."""
        cd = await _cooldown_message(interaction.guild_id,
                                     interaction.user.id, "group")
        if cd:
            await interaction.response.send_message(
                view=text_card(cd), ephemeral=True)
            return

        if user.id == interaction.user.id:
            await interaction.response.send_message(
                "Нельзя ограбить самого себя!", ephemeral=True)
            return
        if user.bot:
            await interaction.response.send_message(
                "Нельзя ограбить бота!", ephemeral=True)
            return

        session = robbery_engine.create_group(
            interaction.guild_id, interaction.user.id, user.id,
            user.display_name)
        view = RobGroupLobbyView(session)
        embed = _robbery_lobby_embed(session)
        await interaction.response.send_message(
            view=compose(embed, view))

        original_response = await interaction.original_response()
        session.message_id = original_response.id
        view._bound_message = original_response
        robbery_engine.lobbies_by_message[original_response.id] = \
            session.session_id


async def setup(bot: TournamentBot) -> None:
    """Загрузить ког."""
    await bot.add_cog(RobCog(bot))
    logger.info("Rob cog loaded")
