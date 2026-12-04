"""Модуль банковского сейфа - /bank команды."""

import logging
from typing import TYPE_CHECKING

import discord
from utils.design import compose
from discord import app_commands
from discord.ext import commands

from services import economy_ops
from services.economy_ops import EconomyError
from storage.user_balance_store import user_balance_store
from storage.user_bank_store import user_bank_store
from storage.player_stats_store import player_stats_store
from config import replace_emojis, get_emoji

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)


def get_bank_limit(level: int) -> int:
    """Рассчитать лимит сейфа по уровню."""
    return 3000 + ((level - 1) // 10) * 2000


def get_next_bank_limit(level: int) -> int:
    """Рассчитать лимит следующего уровня."""
    next_level = ((level - 1) // 10 + 1) * 10 + 1
    return get_bank_limit(next_level)


from cogs.groups import economy_group, bind_commands


class BankCog(commands.Cog):
    """Ког с командами банка."""

    def __init__(self, bot: "TournamentBot"):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(economy_group, self, ["bank"])

    @economy_group.command(name="bank", description="Управление банковским сейфом")
    @app_commands.describe(action="Действие: status, deposit, withdraw")
    @app_commands.describe(amount="Сумма (или 'all' для всех средств)")
    async def bank(
        self,
        interaction: discord.Interaction,
        action: str | None = None,
        amount: str | None = None
    ) -> None:
        """Команда банка.

        Без аргументов — карточка Bank 3.0 (кошелёк/сейф + кнопки
        «Внести»/«Снять» через modal). Legacy-действия status,
        deposit, withdraw сохранены.
        """
        if action is None:
            from views.economy_view import _bank_card
            try:
                await interaction.response.send_message(
                    view=await _bank_card(
                        interaction.guild_id, interaction.user.id),
                    ephemeral=True)
            except Exception:
                logger.exception("bank card failed")
                await interaction.response.send_message(
                    "Не удалось загрузить сейф. Попробуйте ещё раз.",
                    ephemeral=True)
            return

        action = action.lower()

        if action == "status":
            await self.show_status(interaction)
        elif action == "deposit":
            await self.deposit(interaction, amount)
        elif action == "withdraw":
            await self.withdraw(interaction, amount)
        else:
            await interaction.response.send_message(
                f"Неверное действие! Используйте: status, deposit, withdraw",
                ephemeral=True
            )

    async def _level_and_limit(self, interaction: discord.Interaction):
        """(level, bank_limit) или None — профиль не найден."""
        stats = await player_stats_store.get(
            interaction.guild_id, interaction.user.id)
        if not stats:
            return None, None
        return stats.level, get_bank_limit(stats.level)

    @staticmethod
    def _parse_amount(raw: str | None) -> int | None | str:
        """'all' → None, число → int, ошибка → str сообщения."""
        if raw and raw.lower() == "all":
            return None
        if not raw:
            return "Укажите сумму или 'all'!"
        try:
            value = int(raw)
        except ValueError:
            return "Неверная сумма!"
        if value <= 0:
            return "Сумма должна быть больше нуля!"
        return value

    async def show_status(self, interaction: discord.Interaction) -> None:
        """Показать статус сейфа."""
        user_id = interaction.user.id
        guild_id = interaction.guild_id

        # Получить статистику игрока для уровня
        stats = await player_stats_store.get(guild_id, user_id)
        if not stats:
            await interaction.response.send_message(
                f"Профиль не найден!",
                ephemeral=True
            )
            return

        level = stats.level
        cash = await user_balance_store.get_balance(guild_id, user_id)
        bank = await user_bank_store.get_bank_balance(guild_id, user_id)

        # Рассчитать лимиты
        bank_limit = get_bank_limit(level)
        next_limit = get_next_bank_limit(level)
        next_level_tier = ((level - 1) // 10 + 1) * 10 + 1

        # Диапазон уровней
        level_tier = ((level - 1) // 10) * 10 + 1
        level_tier_end = level_tier + 9

        # Процент заполнения
        fill_percent = (bank / bank_limit * 100) if bank_limit > 0 else 0

        # Build embed
        embed = discord.Embed(
            title=f"**БАНКОВСКИЙ СЕЙФ | /bank**",
            color=3447003  # Синий
        )
        embed.set_thumbnail(url="https://cdn.discordapp.com/embed/avatars/0.png")

        embed.add_field(
            name=f"  Уровень и Сейф",
            value=f"• Ваш ранг: **Уровень {level}** *(Диапазон {level_tier}–{level_tier_end} ур.)*\n• Лимит сейфа: **{bank_limit:,}** {get_emoji('money')}\n• Следующий уровень сейфа: **{next_limit:,}** {get_emoji('money')} *(на {next_level_tier} ур.)*",
            inline=False
        )

        embed.add_field(
            name=f"  Состояние счетов",
            value=f"• Наличные: **{cash:,}** {get_emoji('money')} *(уязвимы для /rob)*\n• В сейфе: **{bank:,} / {bank_limit:,}** {get_emoji('money')} ({fill_percent:.0f}%)\n• Защита сейфа: **100% Абсолютная**",
            inline=False
        )

        await interaction.response.send_message( view=compose(embed), ephemeral=True)

    async def deposit(self, interaction: discord.Interaction, amount: str) -> None:
        """Пополнить сейф — одна атомарная транзакция (Economy 3.0)."""
        user_id = interaction.user.id
        guild_id = interaction.guild_id

        level, bank_limit = await self._level_and_limit(interaction)
        if level is None:
            await interaction.response.send_message(
                "Профиль не найден!", ephemeral=True)
            return

        parsed = self._parse_amount(amount)
        if isinstance(parsed, str):
            await interaction.response.send_message(parsed, ephemeral=True)
            return

        try:
            result = await economy_ops.bank_move(
                guild_id, user_id, "deposit", parsed,
                bank_limit=bank_limit)
        except EconomyError as e:
            await interaction.response.send_message(str(e), ephemeral=True)
            return
        except Exception:
            logger.exception(
                "bank deposit failed guild=%s user=%s", guild_id, user_id)
            await interaction.response.send_message(
                "Операция не выполнена. Попробуйте ещё раз.",
                ephemeral=True)
            return

        await interaction.response.send_message(
            f"**Сейф пополнен!** Вы внесли **{result.moved:,}** {get_emoji('money')}.\n"
            f"• Комиссия банка (5%): **{result.fee:,}** {get_emoji('money')}\n"
            f"• Зачислено в сейф: **{result.moved - result.fee:,}** {get_emoji('money')}\n"
            f"• Теперь в сейфе: **{result.bank:,} / {result.bank_limit:,}** {get_emoji('money')}.",
            ephemeral=True
        )

    async def withdraw(self, interaction: discord.Interaction, amount: str) -> None:
        """Снять со сейфа — одна атомарная транзакция (Economy 3.0)."""
        user_id = interaction.user.id
        guild_id = interaction.guild_id

        level, bank_limit = await self._level_and_limit(interaction)
        if level is None:
            await interaction.response.send_message(
                "Профиль не найден!", ephemeral=True)
            return

        parsed = self._parse_amount(amount)
        if isinstance(parsed, str):
            await interaction.response.send_message(parsed, ephemeral=True)
            return

        try:
            result = await economy_ops.bank_move(
                guild_id, user_id, "withdraw", parsed,
                bank_limit=bank_limit)
        except EconomyError as e:
            await interaction.response.send_message(str(e), ephemeral=True)
            return
        except Exception:
            logger.exception(
                "bank withdraw failed guild=%s user=%s", guild_id, user_id)
            await interaction.response.send_message(
                "Операция не выполнена. Попробуйте ещё раз.",
                ephemeral=True)
            return

        await interaction.response.send_message(
            f"**Вывод выполнен!** Вы перевели **{result.moved:,}** {get_emoji('money')} из сейфа в наличные.\n"
            f"• На руках: **{result.cash:,}** {get_emoji('money')} *(уязвимы)*\n"
            f"• В сейфе осталось: **{result.bank:,}** {get_emoji('money')}.",
            ephemeral=True
        )


async def setup(bot: commands.Bot) -> None:
    """Загрузить ког."""
    await bot.add_cog(BankCog(bot))
