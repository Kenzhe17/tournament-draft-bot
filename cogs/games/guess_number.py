"""Guess Number game implementation - угадай число от 1 до 100."""

import asyncio
import io
import logging
import secrets
from typing import TYPE_CHECKING

import discord
from utils.design import compose, text_card
from discord import app_commands
from discord.ext import commands

from storage.user_balance_store import user_balance_store
from services import game_sessions, game_rules
from utils import g2_board
from utils.render_budget import render_image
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


async def _guess_board_file(gv: "GuessNumberView") -> discord.File | None:
    """G2.3 board PNG: только публичные границы/подсказка — секретное
    число никогда не передаётся в рендерер. Off-loop, bounded;
    None → текстовый fallback без картинки."""
    png = await render_image(
        g2_board.guess_hint,
        gv.min_range, gv.max_range,
        max(0, gv.max_attempts - gv.attempts),
        gv._last_hint or "start")
    if png is None:
        return None
    return discord.File(io.BytesIO(png), filename="guess_board.png")


async def _guess_card(embed, view, gv: "GuessNumberView"):
    """compose(embed, view) + опциональный board-attachment.

    Возвращает (LayoutView, attachments): attachments=[] явно снимает
    прежнюю картинку с карточки (не накапливаются устаревшие файлы).
    """
    f = await _guess_board_file(gv)
    if f is None:
        return compose(embed, view), []
    return (compose(embed, view,
                    top_media=f"attachment://{f.filename}"), [f])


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
        # rev.5: set when a COMMIT outcome is unknown AND the DB is
        # unreachable — blocks new actions until reconciliation.
        self._db_blocked = False
        self._pending_action_id = None
        # Actual credited amount from the last settlement (MAX_BALANCE
        # cap aware) — shown instead of the theoretical payout.
        self._last_credited = None
        # G3: версия правил зафиксирована при создании сессии;
        # last_hint — направление последней подсказки для G2.3 board.
        self.rules_version = game_rules.RULES_VERSION
        self._last_hint = None
        if state:
            # Восстановление после рестарта из durable state.
            self.attempts = int(state.get("attempts", 0))
            self.min_range = int(state.get("min_range", 1))
            self.max_range = int(state.get("max_range", 100))
            self.game_over = bool(state.get("game_over", False))
            self._gen = int(state.get("_gen", 0))
            self.rules_version = state.get(
                "rules_version", self.rules_version)
            self._last_hint = state.get("last_hint")

    def _persist_state(self) -> dict:
        return {
            "secret_number": self.secret_number,
            "min_range": self.min_range,
            "max_range": self.max_range,
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "game_over": self.game_over,
            "rules_version": self.rules_version,
            "last_hint": self._last_hint,
            "_gen": self._gen,
        }

    def _is_g3(self) -> bool:
        return game_rules.is_g3_version(self.rules_version)

    def _win_gross(self) -> int:
        """Теоретическая gross-выплата за угадывание (для UI)."""
        if self._is_g3():
            return game_rules.settlement("guess_number", self.bet, "win")
        return self.bet * 5 // 2

    def _multiplier_text(self) -> str:
        return "2.58x" if self._is_g3() else "2.5x"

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
                # Lifecycle-fenced settle: gen-check против stale View,
                # durable deadline проверяется под FOR UPDATE —
                # до deadline ставка не списывается. Pre-commit refund
                # не считается поражением в статистике.
                res = await game_sessions.lifecycle_settle(
                    self.session_id, kind="timeout",
                    expected_gen=self._gen,
                )
                if res.settled and not res.refunded:
                    from services.game_stats import record_game
                    await record_game(self.guild_id, "guess_number", self.bet, 0)
                logger.info(
                    f"GuessNumber timeout: session {self.session_id} "
                    f"settled={res.settled} refunded={res.refunded} "
                    f"err={res.error}")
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
                      f"• Множитель: **{self._multiplier_text()}** "
                      f"(при угадывании)",
                inline=False
            )
            embed.add_field(
                name=f"  Правила",
                value="Угадайте число от 1 до 100. У вас есть 5 попыток. Используйте бинарный поиск для максимального шанса! Отмена возможна только до первой попытки — затем это сдача (ставка проигрывается). Тайм-аут — поражение.",
                inline=False
            )

        elif state == "won":
            winnings = (self._last_credited
                        if self._last_credited is not None
                        else self._win_gross())
            embed.color = discord.Color.green()
            embed.add_field(
                name=f"  Результат",
                value=f" Вы угадали число **{self.secret_number}**!\n"
                      f"• Попыток: **{self.attempts}**\n"
                      f"• Выигрыш: **{winnings}** {get_emoji('money')} "
                      f"({self._multiplier_text()})",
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
                        if game_rules.is_g3_version(st.get("rules_version")):
                            w = game_rules.settlement(
                                "guess_number", bet, "win")
                        else:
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
                        ns["last_hint"] = "higher"
                        hint = f"Больше! ({guess} - {mx})"
                    else:
                        ns["max_range"] = guess - 1
                        ns["last_hint"] = "lower"
                        hint = f"Меньше! ({mn} - {guess})"
                    return {
                        "state": ns, "counts_attempt": True,
                        "action_result": {
                            "kind": "hint", "hint": hint,
                            "min_range": ns["min_range"],
                            "max_range": ns["max_range"],
                            "attempts": attempts + 1},
                        "terminal": None}

                if await _db_blocked_gate(interaction, gv):
                    return
                action_id = f"guess:{interaction.id}"
                try:
                    out = await game_sessions.apply_action(
                        gv.session_id,
                        action_id=action_id,
                        guild_id=gv.guild_id, user_id=gv.user_id,
                        compute=compute,
                        expected_gen=gv._gen,
                        expected_state_version=gv._state_version,
                    )
                except Exception as e:
                    # Unknown COMMIT outcome: проверяем, записалось ли
                    # действие на самом деле — без повторного RNG.
                    logger.error(f"GuessNumber apply_action failed: {e}")
                    out = await _reconcile_guess_action(
                        interaction, gv, action_id)
                    if out is None:
                        return
                if not out.ok:
                    if out.error == "version_conflict":
                        # Безопасная синхронизация с authoritative state
                        # вместо «обновите карточку».
                        if await _sync_view_from_db(gv):
                            cv, atts = await _guess_card(
                                gv.create_embed("playing"), gv, gv)
                            await interaction.edit_original_response(
                                view=cv, attachments=atts)
                        else:
                            await interaction.followup.send(
                                "Состояние игры изменилось. Игра будет восстановлена автоматически.",
                                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                        return
                    msg = {
                        "not_found": "Игра не найдена.",
                        "not_active": "Игра уже завершена.",
                        "expired": "Время на ход истекло.",
                        "stale_view": "Эта карточка устарела — игра продолжена в восстановленной карточке.",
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
                gv.rules_version = ns.get(
                    "rules_version", gv.rules_version)
                gv._last_hint = ns.get("last_hint", gv._last_hint)
                gv._sync_cancel_label()
                kind = (out.action_result or {}).get("kind")

                if kind == "won":
                    gv.game_over = True
                    credited = (out.terminal or {}).get("credited")
                    if credited is not None:
                        gv._last_credited = int(credited)
                    if not out.replayed:
                        from services.game_stats import record_game
                        await record_game(gv.guild_id, "guess_number", gv.bet,
                                          gv._last_credited
                                          if gv._last_credited is not None
                                          else gv._win_gross())
                    result_embed = gv.create_embed("won")
                    result_view = discord.ui.View(timeout=None)
                    result_view.add_item(GuessNumberPlayAgainButton(gv.bet, gv.user_id))
                    cv, atts = await _guess_card(result_embed, result_view, gv)
                    await interaction.edit_original_response(view=cv, attachments=atts)
                elif kind == "lost":
                    gv.game_over = True
                    if not out.replayed:
                        from services.game_stats import record_game
                        await record_game(gv.guild_id, "guess_number", gv.bet, 0)
                    result_embed = gv.create_embed("lost")
                    result_view = discord.ui.View(timeout=None)
                    result_view.add_item(GuessNumberPlayAgainButton(gv.bet, gv.user_id))
                    cv, atts = await _guess_card(result_embed, result_view, gv)
                    await interaction.edit_original_response(view=cv, attachments=atts)
                else:
                    hint = (out.action_result or {}).get("hint", "")
                    await interaction.followup.send(f"💡 {hint}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                    cv, atts = await _guess_card(gv.create_embed("playing"), gv, gv)
                    await interaction.edit_original_response(view=cv, attachments=atts)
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
            # Атомарный lifecycle settle: uncommitted -> refund,
            # committed -> surrender, gen-fencing против stale View.
            gv = self.game_view
            try:
                res = await game_sessions.lifecycle_settle(
                    gv.session_id, kind="cancel", expected_gen=gv._gen,
                )
            except Exception as e:
                res = None
                logger.error(f"GuessNumber cancel settle failed: {e}")
            if res is not None and res.settled:
                if res.refunded:
                    await interaction.response.edit_message( view=text_card("Игра отменена. Ставка возвращена."), allowed_mentions=discord.AllowedMentions.none())
                else:
                    from services.game_stats import record_game
                    await record_game(gv.guild_id, "guess_number", gv.bet, 0)
                    await interaction.response.edit_message( view=text_card("Вы сдались. Ставка проиграна."), allowed_mentions=discord.AllowedMentions.none())
                return
            err = res.error if res is not None else "error"
            if err == "not_active":
                msg = "Игра уже завершена."
            elif err == "stale_view":
                msg = "Эта карточка устарела — игра продолжена в восстановленной карточке."
            else:
                msg = "Ошибка обработки. Сессия будет восстановлена автоматически."
            await interaction.response.edit_message(
                view=text_card(msg), allowed_mentions=discord.AllowedMentions.none())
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

        # G3 admission для replay: историческая ставка вне новых
        # лимитов не может открыть новую сессию.
        if not game_rules.is_valid_bet("guess_number", self.bet):
            self._activated = False
            lo, hi = game_rules.bet_bounds("guess_number")
            await interaction.response.send_message(
                f"Ставка должна быть от {lo:,} до {hi:,} монет.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        # Сгенерировать новое число (CSPRNG)
        secret_number = secrets.randbelow(100) + 1

        start = await game_sessions.start_paid_session(
            guild_id=guild_id, user_id=user_id,
            game_id="guess_number", bet=self.bet,
            state={
                "secret_number": secret_number,
                "min_range": 1, "max_range": 100,
                "attempts": 0, "max_attempts": 5, "game_over": False,
                "rules_version": game_rules.RULES_VERSION,
                "last_hint": None, "_gen": 0,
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

        # Создание карточки — внутри защищённого блока: любая ошибка
        # (view/buttons/embed/compose/edit) после списания ставки
        # ведёт к идемпотентному refund_if_uncommitted.
        try:
            game_view = GuessNumberView(guild_id, user_id, self.bet,
                                        secret_number,
                                        session_id=start.session_id)
            game_view.add_item(GuessNumberGuessButton(game_view))
            game_view.add_item(GuessNumberCancelButton(game_view))
            game_view._sync_cancel_label()
            embed = game_view.create_embed("playing")
            cv, atts = await _guess_card(embed, game_view, game_view)
            await interaction.response.edit_message(view=cv, attachments=atts, allowed_mentions=discord.AllowedMentions.none())
        except Exception as e:
            # Карточка не создана/не обновилась — сессия не committed:
            # идемпотентный возврат.
            logger.error(f"GuessNumber replay card failed: {e}")
            try:
                await game_sessions.refund_if_uncommitted(start.session_id)
            except Exception as e2:
                logger.error(f"GuessNumber post-debit refund failed: {e2}")


async def _sync_view_from_db(game_view: "GuessNumberView") -> bool:
    """Синхронизировать view с authoritative DB state после
    version_conflict. _gen НЕ перезаписывается — stale View не
    воскрешается."""
    try:
        sess = await game_sessions.get_session(game_view.session_id)
    except Exception as e:
        logger.error(f"GuessNumber state sync failed: {e}")
        return False
    if not sess or sess.get("status") != "active" or not sess.get("state"):
        return False
    st = sess["state"]
    game_view.attempts = int(st.get("attempts", game_view.attempts))
    game_view.min_range = int(st.get("min_range", game_view.min_range))
    game_view.max_range = int(st.get("max_range", game_view.max_range))
    game_view.game_over = bool(st.get("game_over", game_view.game_over))
    game_view.rules_version = st.get(
        "rules_version", game_view.rules_version)
    game_view._last_hint = st.get("last_hint", game_view._last_hint)
    game_view._state_version = int(sess.get("state_version") or 0)
    game_view._sync_cancel_label()
    return True


async def _db_blocked_gate(interaction, game_view) -> bool:
    """Returns True => caller MUST stop (blocked OR reconciled — a
    new move is NEVER executed in the callback that performs
    reconciliation). Verifies the PENDING action_id outcome, checks
    generation freshness, restores authoritative state (sync failure
    keeps the block), then renders the stored result — terminal
    outcomes display as a finished game. No new RNG, no attempt."""
    if not getattr(game_view, "_db_blocked", False):
        return False
    pend = getattr(game_view, "_pending_action_id", None)
    try:
        stored = await game_sessions.peek_action(
            game_view.session_id, pend) if pend else None
        sess = await game_sessions.get_session(game_view.session_id)
    except Exception:
        await interaction.followup.send(
            "Технические неполадки. Действия временно недоступны — "
            "не повторяйте ход.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return True

    async def _unblock():
        game_view._db_blocked = False
        game_view._pending_action_id = None

    # Stored terminal outcome takes precedence over session status:
    # the pending action DID commit a result — restore and display it
    # even if the session already completed.
    term = (stored or {}).get("terminal")
    if term:
        tres = term.get("result")
        if term.get("credited") is not None:
            game_view._last_credited = int(term["credited"])
        game_view.game_over = True
        if sess and sess.get("state"):
            st = sess["state"]
            game_view.attempts = int(st.get("attempts", game_view.attempts))
            game_view.min_range = int(st.get("min_range", game_view.min_range))
            game_view.max_range = int(st.get("max_range", game_view.max_range))
            game_view.rules_version = st.get(
                "rules_version", game_view.rules_version)
            game_view._last_hint = st.get(
                "last_hint", game_view._last_hint)
        embed = game_view.create_embed("won" if tres == "won" else "lost")
        rv = discord.ui.View(timeout=None)
        rv.add_item(GuessNumberPlayAgainButton(
            game_view.bet, game_view.user_id))
        cv, atts = await _guess_card(embed, rv, game_view)
        try:
            await interaction.edit_original_response(view=cv, attachments=atts)
        except Exception as e:
            logger.error(f"GuessNumber reconcile terminal edit failed: {e}")
            await interaction.followup.send(
                "Технические неполадки при отображении результата.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return True  # stays blocked
        await _unblock()
        await interaction.followup.send(
            "Предыдущий ход восстановлен — результат зафиксирован.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return True

    if not sess or sess.get("status") != "active":
        await _unblock()
        game_view.game_over = True
        await interaction.followup.send(
            "Игра уже завершена.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return True
    st = sess.get("state") or {}
    if int(st.get("_gen", -1)) != int(game_view._gen):
        # Session was recovered meanwhile — this View is stale.
        await _unblock()
        game_view.game_over = True
        await interaction.followup.send(
            "Эта карточка устарела — игра продолжена в "
            "восстановленной карточке.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return True
    if not await _sync_view_from_db(game_view):
        # Sync failed — block stays; no new move allowed.
        await interaction.followup.send(
            "Технические неполадки. Действия временно недоступны — "
            "не повторяйте ход.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return True

    # Buttons must match the authoritative phase after reconciliation.
    cv, atts = await _guess_card(
        game_view.create_embed("playing"), game_view, game_view)
    try:
        await interaction.edit_original_response(view=cv, attachments=atts)
    except Exception as e:
        logger.error(f"GuessNumber reconcile sync edit failed: {e}")
        await interaction.followup.send(
            "Технические неполадки. Действия временно недоступны — "
            "не повторяйте ход.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return True  # block cleared only after card update succeeded
    await _unblock()
    await interaction.followup.send(
        "Состояние игры восстановлено. Повторите ход.",
        ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    return True


async def _reconcile_guess_action(interaction, game_view, action_id):
    """Unknown COMMIT outcome: перечитать сохранённое действие.
    - action row exists -> COMMIT был, возвращаем сохранённый outcome;
    - row absent       -> действие не применено, игрок может повторить;
    - DB недоступна    -> статус неизвестен, повтор ЗАПРЕЩЁН."""
    try:
        stored = await game_sessions.peek_action(
            game_view.session_id, action_id)
    except Exception as e:
        logger.error(f"GuessNumber reconcile failed: {e}")
        # COMMIT outcome unknown AND DB unreachable: block further
        # actions; the PENDING action_id must be reconciled before
        # any new move is allowed.
        game_view._db_blocked = True
        game_view._pending_action_id = action_id
        await interaction.followup.send(
            "Не удалось проверить статус хода. Не повторяйте действие — "
            "сессия будет восстановлена автоматически.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return None
    if stored is None:
        await interaction.followup.send(
            "Ход не был сохранён. Повторите попытку.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return None
    # Действие закоммичено — восстанавливаем outcome из БД.
    try:
        sess = await game_sessions.get_session(game_view.session_id)
    except Exception:
        sess = None
    st = (sess or {}).get("state") or {}
    game_view.attempts = int(st.get("attempts", game_view.attempts))
    game_view.min_range = int(st.get("min_range", game_view.min_range))
    game_view.max_range = int(st.get("max_range", game_view.max_range))
    game_view.game_over = bool(st.get("game_over", game_view.game_over))
    game_view.rules_version = st.get(
        "rules_version", game_view.rules_version)
    game_view._last_hint = st.get("last_hint", game_view._last_hint)
    game_view._state_version = int(
        (sess or {}).get("state_version") or stored.get("state_version") or 0)
    game_view._sync_cancel_label()
    return game_sessions.ActionOutcome(
        ok=True, replayed=True,
        state_version=game_view._state_version, state=st,
        action_result=stored.get("action_result"),
        terminal=stored.get("terminal"),
    )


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

    @games_group.command(name="guess_number", description="Угадай число от 1 до 100 (2.58x множитель)")
    @app_commands.describe(bet="Ставка в монетах (100-6,000)")
    async def guess_number(
        self,
        interaction: discord.Interaction,
        bet: int,
    ):
        """Запустить игру Угадай число."""
        guild_id = interaction.guild_id
        user_id = interaction.user.id

        # G3 admission: 100–6 000, целое число.
        if not game_rules.is_valid_bet("guess_number", bet):
            lo, hi = game_rules.bet_bounds("guess_number")
            await interaction.response.send_message(
                f"Ставка должна быть от {lo:,} до {hi:,} монет.",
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
                "attempts": 0, "max_attempts": 5, "game_over": False,
                "rules_version": game_rules.RULES_VERSION,
                "last_hint": None, "_gen": 0,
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

        # Создание карточки — внутри защищённого блока (см. replay):
        # ошибка view/buttons/embed/compose/send -> идемпотентный refund.
        try:
            game_view = GuessNumberView(guild_id, user_id, bet, secret_number,
                                        session_id=start.session_id)
            game_view.add_item(GuessNumberGuessButton(game_view))
            game_view.add_item(GuessNumberCancelButton(game_view))
            game_view._sync_cancel_label()
            embed = game_view.create_embed("playing")
            cv, atts = await _guess_card(embed, game_view, game_view)
            await interaction.response.send_message(view=cv, files=atts, allowed_mentions=discord.AllowedMentions.none())
            try:
                card = await interaction.original_response()
                await game_sessions.bind_message(
                    start.session_id, interaction.channel_id, card.id)
            except Exception as e:
                logger.error(f"GuessNumber bind_message failed: {e}")
        except Exception as e:
            # Карточка не создана/не ушла — сессия ещё не committed:
            # идемпотентный возврат.
            logger.error(f"GuessNumber card create/send failed: {e}")
            try:
                await game_sessions.refund_if_uncommitted(start.session_id)
            except Exception as e2:
                logger.error(f"GuessNumber post-debit refund failed: {e2}")


async def setup(bot: "TournamentBot"):
    """Setup the cog."""
    await bot.add_cog(GuessNumberCog(bot))
