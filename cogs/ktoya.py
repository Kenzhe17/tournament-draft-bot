"""Cog: /ктоя — случайная фраза «Кто я?» (Components V2).

400 фраз из content/ktoya (storage.ktoya_catalog), кулдаун 3ч
на пользователя в рамках сервера (storage.ktoya_store,
PostgreSQL). Публикация — правка @original публичного defer;
упоминание пользователя без уведомления (allowed_mentions=none).
"""

from __future__ import annotations

import logging
import random
from datetime import timezone as _tz

import discord
from discord import app_commands
from discord.ext import commands

from utils.design.layouts import DesignView

logger = logging.getLogger(__name__)


def _ktoya_card(mention: str, phrase: str) -> DesignView:
    """Один Container: заголовок «Кто я? · @Имя», отступ,
    фраза — главный визуальный акцент. Без embed/кнопок/футера.
    """
    container = discord.ui.Container()
    container.add_item(discord.ui.TextDisplay(
        content=f"> ### Кто я? · {mention}"))
    container.add_item(discord.ui.Separator(
        spacing=discord.SeparatorSpacing.small))
    container.add_item(discord.ui.TextDisplay(content=phrase))
    return DesignView(container=container, timeout=None)


async def _private_notice(interaction: discord.Interaction,
                          text: str) -> None:
    """Удалить thinking-заглушку и ответить ephemeral."""
    try:
        await interaction.delete_original_response()
    except Exception:
        logger.warning("ktoya: thinking-заглушка не удалена",
                       exc_info=True)
        return
    try:
        await interaction.followup.send(
            content=text, ephemeral=True)
    except Exception:
        logger.exception("ktoya: приватное уведомление не отправлено")


class KtoyaCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="ктоя", description="Узнать кто ты на самом деле")
    async def ktoya(self, interaction: discord.Interaction) -> None:
        guild_id = interaction.guild_id
        user_id = interaction.user.id
        channel = interaction.channel

        if guild_id is None or channel is None:
            await interaction.response.send_message(
                "⚠️ /ктоя работает только на сервере "
                "в текстовом канале.",
                ephemeral=True)
            return

        # Публичный ACK: «user used /ктоя» + thinking. Карточка —
        # правка этого же @original (атрибуция команды сохраняется).
        await interaction.response.defer(thinking=True)

        from storage import ktoya_store
        from storage.ktoya_catalog import pick

        try:
            claim = await ktoya_store.claim(guild_id, user_id)
        except Exception:
            logger.exception("ktoya claim failed guild=%s user=%s",
                             guild_id, user_id)
            await _private_notice(
                interaction,
                "⚠️ Не получилось узнать кто ты. Попробуй позже.")
            return

        if "cooldown_until" in claim:
            until = claim["cooldown_until"]
            if until.tzinfo is None:
                until = until.replace(tzinfo=_tz.utc)
            await _private_notice(
                interaction,
                "• Кулдаун ещё активен!\n"
                f"Следующий ответ: <t:{int(until.timestamp())}:R>")
            return

        phrase = pick(random)
        view = _ktoya_card(interaction.user.mention, phrase)
        try:
            await interaction.edit_original_response(
                view=view,
                allowed_mentions=discord.AllowedMentions.none())
        except discord.RateLimited:
            # 429: запрос не ушёл — публикации точно не было.
            refunded = False
            try:
                refunded = await ktoya_store.refund_claim(
                    guild_id, user_id, claim["claimed_at"])
            except Exception:
                logger.exception("ktoya refund failed")
            logger.warning(
                "ktoya publish rate_limited guild=%s user=%s "
                "refunded=%s", guild_id, user_id, refunded)
            await _private_notice(
                interaction,
                "⚠️ Discord временно ограничил отправку. "
                + ("Кулдаун возвращён — попробуй ещё раз."
                   if refunded else
                   "Кулдаун уже пошёл — повторно через 3 часа."))
            return
        except discord.HTTPException as exc:
            status = getattr(exc, "status", 0) or 0
            refunded = False
            if 0 < status < 500:
                try:
                    refunded = await ktoya_store.refund_claim(
                        guild_id, user_id, claim["claimed_at"])
                except Exception:
                    logger.exception("ktoya refund failed")
            logger.warning(
                "ktoya publish failed guild=%s user=%s status=%s "
                "refunded=%s", guild_id, user_id, status, refunded)
            await _private_notice(
                interaction,
                "⚠️ Не удалось опубликовать ответ. "
                + ("Кулдаун возвращён — попробуй ещё раз."
                   if refunded else
                   "Кулдаун уже пошёл — повторно через 3 часа."))
            return
        except Exception:
            logger.exception(
                "ktoya publish uncertain guild=%s user=%s",
                guild_id, user_id)
            await _private_notice(
                interaction,
                "⚠️ Публикация ответа не подтверждена "
                "(сетевая ошибка). Кулдаун уже пошёл — "
                "повторно через 3 часа.")
            return


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(KtoyaCog(bot))
