"""Guess Number game implementation - угадай число от 1 до 100."""

import asyncio
import logging
import secrets
from typing import TYPE_CHECKING

import discord
from utils.design import compose, text_card
from discord import app_commands
from discord.ext import commands

from storage.user_balance_store import user_balance_store
from services import game_sessions
from utils.embeds import replace_emojis
from config import get_emoji

if TYPE_CHECKING:
    from main import TournamentBot

logger = logging.getLogger(__name__)


def get_user_lock(guild_id: int, user_id: int) -> asyncio.Lock:
    """Get or create a lock for user operations."""
    if not hasattr(get_user_lock, "_locks"):
        get_user_lock._locks = {}
    key = (guild_id, user_id)
    if key not in get_user_lock._locks:
        get_user_lock._locks[key] = asyncio.Lock()
    return get_user_lock._locks[key]


class GuessNumberView(discord.ui.View):
    """View для игры Угадай число."""

    def __init__(self, guild_id: int, user_id: int, bet: int, secret_number: int,
                 session_id: str = None, state: dict = None):
        super().__init__(timeout=180)
        self.guild_id = guild_id
        self.user_id = user_id
        self.bet = bet
        self.secret_number = secret_number
        self.session_id = session_id
        self.attempts = 0
        self.max_attempts = 5
        self.game_over = False
        self.min_range = 1
        self.max_range = 100
        # Fencing: _gen bumps on every recovery resume — a stale View
        # is rejected by apply_action. _state_version is the last
        # confirmed DB version (None => no CAS pin yet).
        self._gen = 0
        self._state_version = None
        if state:
            # Восстановление после рестарта из durable state.
            self.attempts = int(state.get("attempts", 0))
            self.min_range = int(state.get("min_range", 1))
            self.max_range = int(state.get("max_range", 100))
            self.game_over = bool(state.get("game_over", False))
            self._gen = int(state.get("_gen", 0))

    def _persist_state(self) -> dict:
        return {
            "secret_number": self.secret_number,
            "min_range": self.min_range,
            "max_range": self.max_range,
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "game_over": self.game_over,
            "_gen": self._gen,
        }

    def _sync_cancel_label(self) -> None:
        """После первого значимого действия «Отмена» становится «Сдаться»."""
        for item in self.children:
            if isinstance(item, GuessNumberCancelButton):
                item.label = "Сдаться" if self.attempts > 0 else "Отмена"

    async def on_timeout(self) -> None:
        """Тайм-аут = поражение (ставка не возвращается)."""
        if self.game_over:
            return
        self.game_over = True  # до settle — защита от двойного расчёта
        if self.session_id:
            try:
                # До первого действия (uncommitted) — идемпотентный
                # возврат; после commitment — тайм-аут = поражение.
                refunded = await game_sessions.refund_if_uncommitted(
                    self.session_id)
                settled = None
                if refunded is None:
                    settled = await game_sessions.finish_session(
                        self.session_id, result="timeout", reason="timeout"
                    )
                if refunded is not None or settled is not None:
                    from services.game_stats import record_game
                    await record_game(self.guild_id, "guess_number", self.bet, 0)
                logger.info(f"GuessNumber timeout: session {self.session_id} settled")
            except Exception as e:
                logger.error(f"GuessNumber on_timeout settle failed: {e}")
            return
        # Legacy-режим без durable-сессии: сохранить старое поведение.
        try:
            lock = get_user_lock(self.guild_id, self.user_id)
            async with lock:
                await user_balance_store.add_balance(self.guild_id, self.user_id, self.bet)
            logger.info(f"GuessNumber timeout: refunded {self.bet} to {self.user_id}")
        except Exception as e:
            logger.error(f"GuessNumber on_timeout refund failed: {e}")

    def create_embed(self, state: str = "playing", result: str = None) -> discord.Embed:
        """Создать embed для разных состояний игры."""
        embed = discord.Embed(
            title=f"**УГАДАЙ ЧИСЛО | /guess_number**",
            color=discord.Color.from_rgb(69, 69, 69)
        )

        if state == "playing":
            embed.add_field(
                name=f"  Информация",
                value=f"• Ставка: **{self.bet}** {get_emoji('money')}\n"
                      f"• Диапазон: **{self.min_range} - {self.max_range}**\n"
                      f"• Попытки: **{self.attempts}/{self.max_attempts}**\n"
                      f"• Множитель: **2.5x** (при угадывании)",
                inline=False
            )
            embed.add_field(
                name=f"  Правила",
                value="Угадайте число от 1 до 100. У вас есть 5 попыток. Используйте бинарный поиск для максимального шанса! Отмена возможна только до первой попытки — затем это сдача (ставка проигрывается). Тайм-аут — поражение.",
                inline=False
            )

        elif state == "won":
            winnings = self.bet * 5 // 2
            embed.color = discord.Color.green()
            embed.add_field(
                name=f"  Результат",
                value=f" Вы угадали число **{self.secret_number}**!\n"
                      f"• Попыток: **{self.attempts}**\n"
                      f"• Выигрыш: **{winnings}** {get_emoji('money')} (2.5x)",
                inline=False
            )

        elif state == "lost":
            embed.color = discord.Color.red()
            embed.add_field(
                name=f"  Результат",
                value=f" Вы не угадали число **{self.secret_number}**.\n"
                      f"• Попыток: **{self.attempts}**\n"
                      f"• Проигрыш: **{self.bet}** {get_emoji('money')}.",
                inline=False
            )

        return embed


class GuessNumberInput(discord.ui.Modal):
    """Modal для ввода числа."""

    def __init__(self, game_view: GuessNumberView):
        super().__init__(title="Угадай число")
        self.game_view = game_view

        self.number_input = discord.ui.TextInput(
            label="Введите число",
            placeholder=f"От {game_view.min_range} до {game_view.max_range}",
            required=True,
            max_length=3
        )
        self.add_item(self.number_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.game_view.user_id:
            await interaction.response.send_message("Это не ваша игра.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        if self.game_view.game_over:
            await interaction.response.send_message("Игра уже завершена.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        if getattr(self.game_view, "_resolving", False):
            await interaction.response.send_message("Дождитесь результата предыдущего хода.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        self.game_view._resolving = True

        try:
            # Defer interaction
            await interaction.response.defer()

            # Получить число
            try:
                guess = int(self.number_input.value)
            except ValueError:
                await interaction.followup.send("Введите корректное число.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                return

            # Проверить диапазон
            if guess < self.game_view.min_range or guess > self.game_view.max_range:
                await interaction.followup.send(
                    f"Число должно быть от {self.game_view.min_range} до {self.game_view.max_range}.",
                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                return

            # Transactional game action (P0.1): результат вычисляется
            # из AUTHORITATIVE DB state внутри одной PG-транзакции;
            # Discord-ответы — только после COMMIT. Повтор того же
            # action_id возвращает сохранённый исход без нового RNG.
            if self.game_view.session_id:
                gv = self.game_view

                def compute(st, sess):
                    if st.get("game_over"):
                        raise game_sessions.ActionReject("game_over")
                    mn = int(st.get("min_range", 1))
                    mx = int(st.get("max_range", 100))
                    if guess < mn or guess > mx:
                        raise game_sessions.ActionReject("out_of_range")
                    secret = int(st["secret_number"])
                    attempts = int(st.get("attempts", 0))
                    max_att = int(st.get("max_attempts", 5))
                    bet = int(sess["player1_bet"])
                    ns = dict(st)
                    ns["attempts"] = attempts + 1
                    if guess == secret:
                        ns["game_over"] = True
                        w = bet * 5 // 2
                        return {
                            "state": ns, "counts_attempt": True,
                            "action_result": {
                                "kind": "won", "guess": guess,
                                "attempts": attempts + 1, "winnings": w},
                            "terminal": {"result": "won", "reason": "win",
                                         "credit_amount": w}}
                    if attempts + 1 >= max_att:
                        ns["game_over"] = True
                        return {
                            "state": ns, "counts_attempt": True,
                            "action_result": {
                                "kind": "lost", "guess": guess,
                                "attempts": attempts + 1},
                            "terminal": {"result": "lost",
                                         "reason": "attempts_exhausted",
                                         "credit_amount": 0}}
                    if guess < secret:
                        ns["min_range"] = guess + 1
                        hint = f"Больше! ({guess} - {mx})"
                    else:
                        ns["max_range"] = guess - 1
                        hint = f"Меньше! ({mn} - {guess})"
                    return {
                        "state": ns, "counts_attempt": True,
                        "action_result": {
                            "kind": "hint", "hint": hint,
                            "min_range": ns["min_range"],
                            "max_range": ns["max_range"],
                            "attempts": attempts + 1},
                        "terminal": None}

                try:
                    out = await game_sessions.apply_action(
                        gv.session_id,
                        action_id=f"guess:{interaction.id}",
                        guild_id=gv.guild_id, user_id=gv.user_id,
                        compute=compute,
                        expected_gen=gv._gen,
                        expected_state_version=gv._state_version,
                    )
                except Exception as e:
                    logger.error(f"GuessNumber apply_action failed: {e}")
                    await interaction.followup.send(
                        "Ошибка сохранения игры. Попробуйте ещё раз.",
                        ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                    return
                if not out.ok:
                    msg = {
                        "not_found": "Игра не найдена.",
                        "not_active": "Игра уже завершена.",
                        "expired": "Время на ход истекло.",
                        "stale_view": "Эта карточка устарела — игра продолжена в восстановленной карточке.",
                        "version_conflict": "Состояние игры изменилось. Обновите карточку.",
                        "forbidden": "Это не ваша игра.",
                        "game_over": "Игра уже завершена.",
                        "out_of_range": f"Число должно быть от {gv.min_range} до {gv.max_range}.",
                    }.get(out.error, "Не удалось выполнить ход.")
                    await interaction.followup.send(msg, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                    if out.error in ("not_active", "expired", "stale_view"):
                        gv.game_over = True
                    return

                # COMMIT подтверждён — синхронизируем локальный state.
                gv._state_version = out.state_version
                ns = out.state or {}
                gv.attempts = int(ns.get("attempts", gv.attempts))
                gv.min_range = int(ns.get("min_range", gv.min_range))
                gv.max_range = int(ns.get("max_range", gv.max_range))
                gv.game_over = bool(ns.get("game_over", gv.game_over))
                gv._sync_cancel_label()
                kind = (out.action_result or {}).get("kind")

                if kind == "won":
                    gv.game_over = True
                    from services.game_stats import record_game
                    await record_game(gv.guild_id, "guess_number", gv.bet, gv.bet * 5 // 2)
                    result_embed = gv.create_embed("won")
                    result_view = discord.ui.View(timeout=None)
                    result_view.add_item(GuessNumberPlayAgainButton(gv.bet, gv.user_id))
                    await interaction.edit_original_response( view=compose(result_embed, result_view))
                elif kind == "lost":
                    gv.game_over = True
                    from services.game_stats import record_game
                    await record_game(gv.guild_id, "guess_number", gv.bet, 0)
                    result_embed = gv.create_embed("lost")
                    result_view = discord.ui.View(timeout=None)
                    result_view.add_item(GuessNumberPlayAgainButton(gv.bet, gv.user_id))
                    await interaction.edit_original_response( view=compose(result_embed, result_view))
                else:
                    hint = (out.action_result or {}).get("hint", "")
                    await interaction.followup.send(f"💡 {hint}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                    updated_embed = gv.create_embed("playing")
                    await interaction.edit_original_response( view=compose(updated_embed, gv))
                return

            # Legacy in-memory path (без durable-сессии).
            self.game_view.attempts += 1
            self.game_view._sync_cancel_label()
            if guess == self.game_view.secret_number:
                self.game_view.game_over = True
                winnings = self.game_view.bet * 5 // 2
                lock = get_user_lock(self.game_view.guild_id, self.game_view.user_id)
                async with lock:
                    await user_balance_store.add_balance(
                        self.game_view.guild_id,
                        self.game_view.user_id,
                        winnings
                    )
                from services.game_stats import record_game
                await record_game(self.game_view.guild_id, "guess_number", self.game_view.bet, winnings)
                result_embed = self.game_view.create_embed("won")
                result_view = discord.ui.View(timeout=None)
                result_view.add_item(GuessNumberPlayAgainButton(self.game_view.bet, self.game_view.user_id))
                await interaction.edit_original_response( view=compose(result_embed, result_view))
            elif self.game_view.attempts >= self.game_view.max_attempts:
                self.game_view.game_over = True
                from services.game_stats import record_game
                await record_game(self.game_view.guild_id, "guess_number", self.game_view.bet, 0)
                result_embed = self.game_view.create_embed("lost")
                result_view = discord.ui.View(timeout=None)
                result_view.add_item(GuessNumberPlayAgainButton(self.game_view.bet, self.game_view.user_id))
                await interaction.edit_original_response( view=compose(result_embed, result_view))
            else:
                if guess < self.game_view.secret_number:
                    hint = f"Больше! ({guess} - {self.game_view.max_range})"
                    self.game_view.min_range = guess + 1
                else:
                    hint = f"Меньше! ({self.game_view.min_range} - {guess})"
                    self.game_view.max_range = guess - 1
                await interaction.followup.send(f"💡 {hint}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                updated_embed = self.game_view.create_embed("playing")
                await interaction.edit_original_response( view=compose(updated_embed, self.game_view))
        finally:
            self.game_view._resolving = False


class GuessNumberGuessButton(discord.ui.Button):
    """Кнопка для ввода числа."""

    def __init__(self, game_view: GuessNumberView):
        super().__init__(style=discord.ButtonStyle.primary, label="Угадать")
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.game_view.user_id:
            await interaction.response.send_message("Это не ваша игра.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        if self.game_view.game_over:
            await interaction.response.send_message("Игра уже завершена.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        # Показать modal
        modal = GuessNumberInput(self.game_view)
        await interaction.response.send_modal(modal)


class GuessNumberCancelButton(discord.ui.Button):
    """Кнопка отмены игры."""

    def __init__(self, game_view: GuessNumberView):
        super().__init__(style=discord.ButtonStyle.danger, label="Отмена")
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.game_view.user_id:
            await interaction.response.send_message("Это не ваша игра.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        if self.game_view.game_over or getattr(self.game_view, "_resolving", False):
            await interaction.response.send_message("Игра уже завершена.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        self.game_view.game_over = True  # до расчёта — защита от гонки с on_timeout/guess

        if self.game_view.session_id:
            # До первого действия — полный возврат; после — сдача = поражение.
            # Ошибка БД при refund НЕ превращается в сдачу (P0.4).
            refund_error = False
            try:
                refunded = await game_sessions.refund_if_uncommitted(
                    self.game_view.session_id
                )
            except Exception as e:
                refunded = None
                refund_error = True
                logger.error(f"GuessNumber cancel refund failed: {e}")
            if refunded is not None:
                await interaction.response.edit_message( view=text_card("Игра отменена. Ставка возвращена."), allowed_mentions=discord.AllowedMentions.none())
                return
            if refund_error:
                await interaction.response.edit_message(
                    view=text_card("Ошибка обработки. Сессия будет восстановлена автоматически."),
                    allowed_mentions=discord.AllowedMentions.none())
                return
            try:
                settled = await game_sessions.finish_session(
                    self.game_view.session_id, result="surrendered", reason="surrender",
                )
            except Exception as e:
                settled = None
                logger.error(f"GuessNumber surrender settle failed: {e}")
            if settled is not None:
                from services.game_stats import record_game
                await record_game(self.game_view.guild_id, "guess_number", self.game_view.bet, 0)
                await interaction.response.edit_message( view=text_card("Вы сдались. Ставка проиграна."), allowed_mentions=discord.AllowedMentions.none())
            else:
                await interaction.response.edit_message(
                    view=text_card("Ошибка завершения игры. Сессия будет восстановлена автоматически."),
                    allowed_mentions=discord.AllowedMentions.none())
            return

        # Legacy-режим без durable-сессии.
        lock = get_user_lock(self.game_view.guild_id, self.game_view.user_id)
        async with lock:
            await user_balance_store.add_balance(
                self.game_view.guild_id,
                self.game_view.user_id,
                self.game_view.bet
            )
        await interaction.response.edit_message( view=text_card("Игра отменена. Ставка возвращена."), allowed_mentions=discord.AllowedMentions.none())


class GuessNumberPlayAgainButton(discord.ui.Button):
    """Кнопка сыграть снова."""

    def __init__(self, bet: int, user_id: int):
        super().__init__(style=discord.ButtonStyle.primary, label="Сыграть снова")
        self.bet = bet
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Это не ваша игра.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        # Защита от повторного нажатия (двойное списание ставки)
        if getattr(self, "_activated", False):
            await interaction.response.send_message("Игра уже запущена.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        self._activated = True

        guild_id = interaction.guild_id
        user_id = interaction.user.id

        # Сгенерировать новое число (CSPRNG)
        secret_number = secrets.randbelow(100) + 1

        start = await game_sessions.start_paid_session(
            guild_id=guild_id, user_id=user_id,
            game_id="guess_number", bet=self.bet,
            state={
                "secret_number": secret_number,
                "min_range": 1, "max_range": 100,
                "attempts": 0, "max_attempts": 5, "game_over": False, "_gen": 0,
            },
            channel_id=interaction.channel_id,
            message_id=getattr(interaction.message, "id", None),
        )
        if not start.ok:
            self._activated = False
            if start.error == "insufficient":
                balance = await user_balance_store.get_balance(guild_id, user_id)
                msg = f"Недостаточно монет. У вас: {balance}"
            elif start.error == "disabled":
                msg = "Игра временно отключена."
            elif start.error == "already_active":
                msg = "У вас уже есть активная игра. Завершите её."
            else:
                msg = "Не удалось начать игру. Попробуйте позже."
            await interaction.response.send_message(msg, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        # Создать новую игру
        game_view = GuessNumberView(guild_id, user_id, self.bet, secret_number,
                                    session_id=start.session_id)

        # Добавить кнопки
        game_view.add_item(GuessNumberGuessButton(game_view))
        game_view.add_item(GuessNumberCancelButton(game_view))
        game_view._sync_cancel_label()

        embed = game_view.create_embed("playing")
        try:
            await interaction.response.edit_message( view=compose(embed, game_view), allowed_mentions=discord.AllowedMentions.none())
        except Exception as e:
            # Карточка не обновилась — сессия не committed: идемпотентный возврат.
            logger.error(f"GuessNumber replay edit failed: {e}")
            try:
                await game_sessions.refund_if_uncommitted(start.session_id)
            except Exception as e2:
                logger.error(f"GuessNumber post-debit refund failed: {e2}")


from cogs.groups import games_group, bind_commands


class GuessNumberCog(commands.Cog):
    """Guess Number game cog."""

    def __init__(self, bot: "TournamentBot"):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(games_group, self, ["guess_number"])
        try:
            await game_sessions.ensure_schema()
        except Exception as e:
            logger.error(f"game_sessions schema init failed: {e}")

    @games_group.command(name="guess_number", description="Угадай число от 1 до 100 (2.5x множитель)")
    @app_commands.describe(bet="Ставка в монетах (10-10,000)")
    async def guess_number(
        self,
        interaction: discord.Interaction,
        bet: int,
    ):
        """Запустить игру Угадай число."""
        guild_id = interaction.guild_id
        user_id = interaction.user.id

        # Проверить ставку
        if bet < 10 or bet > 10000:
            await interaction.response.send_message(
                "Ставка должна быть от 10 до 10,000 монет.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        # Сгенерировать секретное число (CSPRNG)
        secret_number = secrets.randbelow(100) + 1

        start = await game_sessions.start_paid_session(
            guild_id=guild_id, user_id=user_id,
            game_id="guess_number", bet=bet,
            state={
                "secret_number": secret_number,
                "min_range": 1, "max_range": 100,
                "attempts": 0, "max_attempts": 5, "game_over": False, "_gen": 0,
            },
            channel_id=interaction.channel_id,
        )
        if not start.ok:
            if start.error == "insufficient":
                balance = await user_balance_store.get_balance(guild_id, user_id)
                msg = f"Недостаточно монет. У вас: {balance}"
            elif start.error == "disabled":
                msg = "Игра временно отключена."
            elif start.error == "already_active":
                msg = "У вас уже есть активная игра. Завершите её."
            else:
                msg = "Не удалось начать игру. Попробуйте позже."
            await interaction.response.send_message(msg, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        # Создать игру
        game_view = GuessNumberView(guild_id, user_id, bet, secret_number,
                                    session_id=start.session_id)

        # Добавить кнопки
        game_view.add_item(GuessNumberGuessButton(game_view))
        game_view.add_item(GuessNumberCancelButton(game_view))
        game_view._sync_cancel_label()

        embed = game_view.create_embed("playing")
        try:
            await interaction.response.send_message( view=compose(embed, game_view), allowed_mentions=discord.AllowedMentions.none())
            try:
                card = await interaction.original_response()
                await game_sessions.bind_message(
                    start.session_id, interaction.channel_id, card.id)
            except Exception as e:
                logger.error(f"GuessNumber bind_message failed: {e}")
        except Exception as e:
            # Карточка не ушла — сессия ещё не committed: идемпотентный возврат.
            logger.error(f"GuessNumber card send failed: {e}")
            try:
                await game_sessions.refund_if_uncommitted(start.session_id)
            except Exception as e2:
                logger.error(f"GuessNumber post-debit refund failed: {e2}")


async def setup(bot: "TournamentBot"):
    """Setup the cog."""
    await bot.add_cog(GuessNumberCog(bot))
