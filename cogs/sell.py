import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from config import get_emoji
from utils.design import compose

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)


# ==========================================
# Вспомогательные функции работы с магазином
# ==========================================

async def add_balance(guild_id: int, user_id: int, amount: int) -> None:
    """Зачисление монет пользователю."""
    if amount <= 0:
        return
    from storage.user_balance_store import user_balance_store
    await user_balance_store.add_balance(guild_id, user_id, amount)


# Recovery в shop_purchase_service разрешает sell-операции через
# эти helpers — они живут в collection_service (единый контур
# продажи), здесь остаются алиасы для обратной совместимости.
from services.collection_service import (  # noqa: E402
    _credit_sale_once,
    _ensure_role_removed,
    _role_absent_state,
)


async def get_shop_item(item_id: str):
    """Получение информации о предмете из каталога (тег / значок)."""
    from storage.shop_store import shop_store
    return shop_store.get_item(item_id)


async def has_user_item(guild_id: int, user_id: int, item_id: str) -> bool:
    """Проверка наличия предмета у пользователя."""
    from storage.shop_store import inventory_store
    inventory = inventory_store.get_player_inventory(guild_id, user_id)
    return any(cosmetic.item_id == item_id for cosmetic in inventory)


async def remove_user_item(guild_id: int, user_id: int, item_id: str) -> None:
    """Удаление уникального предмета из инвентаря пользователя."""
    from storage.shop_store import inventory_store
    inventory_store.remove_cosmetic(guild_id, user_id, item_id)


# ==========================================
# Cog модуль продажи предмета
# ==========================================

from cogs.groups import economy_group, bind_commands


class SellCog(commands.Cog):
    def __init__(self, bot: "TournamentBot"):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(economy_group, self, ["sell"])

    @economy_group.command(name="sell", description="Продать значок или тег за 50% от стоимости")
    @app_commands.describe(
        item_id="ID или название продаваемого предмета (значка/тега)"
    )
    async def sell_item(self, interaction: discord.Interaction, item_id: str):
        await interaction.response.defer()

        guild_id = interaction.guild_id if interaction.guild else 0

        # Единый authoritative service: legacy /economy sell и
        # инвентарь используют один и тот же durable-контур.
        from services.collection_service import sell_item as _sell

        result = await _sell(
            guild_id, interaction.user.id, item_id.lower(),
            interaction.guild,
        )

        if result.ok:
            embed = discord.Embed(
                title="**ПРОДАЖА ПРЕДМЕТА**",
                description=(
                    f" **Пользователь:** {interaction.user.mention}\n\n"
                    f" **Продан предмет:** `{result.item.name if result.item else item_id}`\n"
                    f" **Выручка (50%):** **`{result.sell_price:,}`** {get_emoji('money')}\n\n"
                    f" *Монеты зачислены на ваш баланс.*"
                ),
                color=0x2ECC71
            )
            embed.set_thumbnail(url=interaction.user.display_avatar.url)
            await interaction.followup.send( view=compose(embed))
            return

        await interaction.followup.send(result.message, ephemeral=True)


async def setup(bot: "TournamentBot"):
    await bot.add_cog(SellCog(bot))
