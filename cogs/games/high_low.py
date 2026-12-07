"""High-Low game implementation - угадай выше или ниже."""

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


async def _hl_board_file(gv: "HighLowView") -> discord.File | None:
    """G2.3 board PNG: только подтверждённое публичное число.
    В фазе awaiting_start число скрыто — board не рисуется.
    Off-loop, bounded; None → текстовый fallback."""
    if gv.phase != "playing" and not gv.game_over:
        return None
    png = await render_image(g2_board.high_low, gv.current_number)
    if png is None:
        return None
    return discord.File(io.BytesIO(png), filename="highlow_board.png")


async def _hl_card(embed, view, gv: "HighLowView"):
    """compose(embed, view) + опциональный board-attachment;
    attachments=[] явно снимает прежнюю картинку."""
    f = await _hl_board_file(gv)
    if f is None:
        return compose(embed, view), []
    return (compose(embed, view,
                    top_media=f"attachment://{f.filename}"), [f])


class HighLowView(discord.ui.View):
    """View для игры High-Low."""

    def __init__(self, guild_id: int, user_id: int, bet: int, session_id: str = None,
                 state: dict = None):
        super().__init__(timeout=60)
        self.guild_id = guild_id
        self.user_id = user_id
        self.bet = bet
        self.session_id = session_id
        self.max_rounds = 5
        self.game_over = False
        # P0.3: стартовое число — outcome-relevant информация.
        # Оно НЕ раскрывается до нажатия «Начать» (commitment point).
        # Хранится только в памяти view и в durable state (server-side).
        self.phase = "awaiting_start"  # awaiting_start | playing
        # Fencing: _gen bumps on recovery resume; _state_version is
        # the last confirmed DB version (None => no CAS pin yet).
        self._gen = 0
        self._state_version = None
        # rev.5: unknown COMMIT + unreachable DB -> block new actions
        # until reconciliation; actual credited shown on payout.
        self._db_blocked = False
        self._pending_action_id = None
        self._last_credited = None
        # G3: версия правил зафиксирована при создании сессии.
        self.rules_version = game_rules.RULES_VERSION
        if state:
            self.current_number = int(state.get("current_number", 1))
            self.round = int(state.get("round", 1))
            self.wins = int(state.get("wins", 0))
            self.phase = state.get("phase", "playing")
            self.game_over = bool(state.get("game_over", False))
            self._gen = int(state.get("_gen", 0))
            self.rules_version = state.get(
                "rules_version", self.rules_version)
        else:
            self.current_number = secrets.randbelow(100) + 1
            self.round = 1
            self.wins = 0

    def _persist_state(self) -> dict:
        return {
            "current_number": self.current_number,
            "round": self.round,
            "wins": self.wins,
            "phase": self.phase,
            "max_rounds": self.max_rounds,
            "game_over": self.game_over,
            "rules_version": self.rules_version,
            "_gen": self._gen,
        }

    def _is_g3(self) -> bool:
        return game_rules.is_g3_version(self.rules_version)

    def _progress_pct(self) -> int:
        """Текущий gross-% по лестнице побед (G3) или legacy 1.3^wins."""
        if self._is_g3():
            return game_rules.HIGH_LOW_PROGRESS[
                min(self.wins, len(game_rules.HIGH_LOW_PROGRESS) - 1)]
        return int(100 * (1.3 ** self.wins))

    def _win_gross(self) -> int:
        """Gross-выплата за 5 побед (для UI)."""
        if self._is_g3():
            return self.bet * game_rules.HIGH_LOW_PROGRESS[self.max_rounds] // 100
        return int(self.bet * (1.3 ** self.max_rounds))

    def _sync_cancel_label(self) -> None:
        """После commitment «Отмена» становится «Сдаться»."""
        for item in self.children:
            if isinstance(item, HighLowCancelButton):
                item.label = "Сдаться" if self.phase == "playing" else "Отмена"

    def sync_buttons(self) -> None:
        """Показать актуальный набор кнопок под текущую фазу."""
        self.clear_items()
        if self.phase == "awaiting_start" and not self.game_over:
            self.add_item(HighLowStartButton(self))
            self.add_item(HighLowCancelButton(self))
        elif not self.game_over:
            self.add_item(HighLowHigherButton(self))
            self.add_item(HighLowLowerButton(self))
            self.add_item(HighLowCancelButton(self))

    async def on_timeout(self) -> None:
        """Тайм-аут = поражение (ставка не возвращается)."""
        if self.game_over:
            return
        self.game_over = True  # до settle — защита от двойного расчёта
        if self.session_id:
            try:
                # Lifecycle-fenced settle: gen-check, durable deadline
                # под FOR UPDATE; pre-commit refund не = поражение.
                res = await game_sessions.lifecycle_settle(
                    self.session_id, kind="timeout",
                    expected_gen=self._gen,
                )
                if res.settled and not res.refunded:
                    from services.game_stats import record_game
                    await record_game(self.guild_id, "high_low", self.bet, 0)
                logger.info(
                    f"HighLow timeout: session {self.session_id} "
                    f"settled={res.settled} refunded={res.refunded} "
                    f"err={res.error}")
            except Exception as e:
                logger.error(f"HighLow on_timeout settle failed: {e}")
            return
        # Legacy-режим без durable-сессии: сохранить старое поведение.
        try:
            lock = get_user_lock(self.guild_id, self.user_id)
            async with lock:
                await user_balance_store.add_balance(self.guild_id, self.user_id, self.bet)
            logger.info(f"HighLow timeout: refunded {self.bet} to {self.user_id}")
        except Exception as e:
            logger.error(f"HighLow on_timeout refund failed: {e}")

    def create_embed(self, state: str = "playing", result: str = None) -> discord.Embed:
        """Создать embed для разных состояний игры."""
        embed = discord.Embed(
            title=f"**HIGH-LOW | /high_low**",
            color=discord.Color.from_rgb(69, 69, 69)
        )

        if state == "playing":
            if self._is_g3():
                pct = self._progress_pct()
                multiplier = pct / 100
                current_prize = self.bet * pct // 100
                step_text = ("Лесенка G3: 1.30 / 1.70 / 2.20 / 2.90 / 3.80 — "
                             "выплата только после 5 побед, без досрочного "
                             "вывода. Равное число — верный ответ.")
            else:
                multiplier = 1.3 ** self.wins
                current_prize = int(self.bet * multiplier)
                step_text = ("Каждая правильная догадка увеличивает "
                             "множитель на 1.3x!")
            if self.phase == "awaiting_start":
                number_text = "••• (нажмите «Начать»)"
                rules_text = ("Ставка принята. Нажмите «Начать» — после этого "
                              "число будет открыто, и отменить игру без потери "
                              "ставки будет нельзя. Угадайте, будет ли "
                              "следующее число выше или ниже текущего. " +
                              step_text +
                              " Тайм-аут — поражение.")
            else:
                number_text = f"**{self.current_number}**"
                rules_text = ("Угадайте будет следующее число выше или ниже "
                              "текущего. " + step_text +
                              " Отмена возможна только до раскрытия числа — "
                              "затем это сдача (ставка проигрывается). "
                              "Тайм-аут — поражение.")

            embed.add_field(
                name=f"  Информация",
                value=f"• Текущее число: {number_text}\n"
                      f"• Раунд: **{self.round}/{self.max_rounds}**\n"
                      f"• Побед: **{self.wins}**\n"
                      f"• Текущий приз: **{current_prize}** {get_emoji('money')}\n"
                      f"• Множитель: **{multiplier:.2f}x**",
                inline=False
            )
            embed.add_field(
                name=f"  Правила",
                value=rules_text,
                inline=False
            )

        elif state == "won":
            final_prize = (self._last_credited
                           if self._last_credited is not None
                           else self._win_gross())
            embed.color = discord.Color.green()
            embed.add_field(
                name=f"  Результат",
                value=f" Вы прошли все раунды!\n"
                      f"• Побед: **{self.wins}/{self.max_rounds}**\n"
                      f"• Выигрыш: **{final_prize}** {get_emoji('money')}!",
                inline=False
            )

        elif state == "lost":
            embed.color = discord.Color.red()
            embed.add_field(
                name=f"  Результат",
                value=f" Вы проиграли на раунде {self.round}!\n"
                      f"• Побед: **{self.wins}**\n"
                      f"• Проигрыш: **{self.bet}** {get_emoji('money')}.",
                inline=False
            )

        return embed

    async def handle_guess(self, interaction: discord.Interaction, guess: str) -> None:
        """Обработать догадку (только в фазе playing)."""
        if self.phase != "playing":
            await interaction.response.send_message(
                "Сначала нажмите «Начать».", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        if getattr(self, "_resolving", False):
            await interaction.response.send_message("Дождитесь результата предыдущего хода.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        self._resolving = True
        try:
            # Defer interaction
            await interaction.response.defer()

            # Transactional game action (P0.1): RNG-исход вычисляется
            # внутри одной PG-транзакции из authoritative DB state и
            # сохраняется в minigame_actions — повтор action_id вернёт
            # ТОТ ЖЕ next_number, а не новый бросок.
            if self.session_id:
                gv = self

                def compute(st, sess):
                    if st.get("game_over") or st.get("phase") != "playing":
                        raise game_sessions.ActionReject("not_playing")
                    cur = int(st["current_number"])
                    rnd = int(st.get("round", 1))
                    wins = int(st.get("wins", 0))
                    maxr = int(st.get("max_rounds", 5))
                    nxt = secrets.randbelow(100) + 1
                    correct = (
                        nxt == cur
                        or (guess == "higher" and nxt > cur)
                        or (guess == "lower" and nxt < cur)
                    )
                    bet = int(sess["player1_bet"])
                    ns = dict(st)
                    ns["current_number"] = nxt
                    ns["round"] = rnd + 1
                    if not correct:
                        ns["game_over"] = True
                        return {
                            "state": ns, "counts_attempt": True,
                            "action_result": {
                                "kind": "wrong", "next_number": nxt,
                                "round": rnd + 1, "wins": wins},
                            "terminal": {"result": "lost",
                                         "reason": "round_lost",
                                         "credit_amount": 0}}
                    ns["wins"] = wins + 1
                    if rnd + 1 > maxr:
                        ns["game_over"] = True
                        if game_rules.is_g3_version(st.get("rules_version")):
                            prize = bet * game_rules.HIGH_LOW_PROGRESS[
                                ns["wins"]] // 100
                        else:
                            prize = int(bet * (1.3 ** ns["wins"]))
                        return {
                            "state": ns, "counts_attempt": True,
                            "action_result": {
                                "kind": "won", "next_number": nxt,
                                "wins": ns["wins"], "prize": prize},
                            "terminal": {"result": "won", "reason": "win",
                                         "credit_amount": prize}}
                    return {
                        "state": ns, "counts_attempt": True,
                        "action_result": {
                            "kind": "correct", "next_number": nxt,
                            "round": rnd + 1, "wins": ns["wins"]},
                        "terminal": None}

                if await _db_blocked_gate(interaction, gv):
                    return
                action_id = f"hlg:{interaction.id}"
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
                    # Unknown COMMIT outcome — reconcile через
                    # сохранённый action row, без нового RNG.
                    logger.error(f"HighLow apply_action failed: {e}")
                    out = await _reconcile_hl_action(
                        interaction, gv, action_id)
                    if out is None:
                        return
                if not out.ok:
                    if out.error == "version_conflict":
                        if await _sync_hl_view_from_db(gv):
                            await interaction.edit_original_response(
                                view=compose(gv.create_embed("playing"), gv))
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
                        "not_playing": "Игра не в фазе хода.",
                    }.get(out.error, "Не удалось выполнить ход.")
                    await interaction.followup.send(msg, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                    if out.error in ("not_active", "expired", "stale_view"):
                        gv.game_over = True
                    return

                # COMMIT подтверждён — синхронизируем локальный state.
                gv._state_version = out.state_version
                ns = out.state or {}
                gv.current_number = int(ns.get("current_number", gv.current_number))
                gv.round = int(ns.get("round", gv.round))
                gv.wins = int(ns.get("wins", gv.wins))
                gv.phase = ns.get("phase", gv.phase)
                gv.game_over = bool(ns.get("game_over", gv.game_over))
                gv.rules_version = ns.get(
                    "rules_version", gv.rules_version)
                gv._sync_cancel_label()
                ar = out.action_result or {}
                kind = ar.get("kind")
                nxt = ar.get("next_number")

                if kind == "wrong":
                    gv.game_over = True
                    await interaction.followup.send(f"Неправильно! Следующее число: {nxt}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                    if not out.replayed:
                        from services.game_stats import record_game
                        await record_game(gv.guild_id, "high_low", gv.bet, 0)
                    result_embed = gv.create_embed("lost")
                    result_view = discord.ui.View(timeout=None)
                    result_view.add_item(HighLowPlayAgainButton(gv.bet, gv.user_id))
                    cv, atts = await _hl_card(result_embed, result_view, gv)
                    await interaction.edit_original_response(view=cv, attachments=atts)
                elif kind == "won":
                    gv.game_over = True
                    credited = (out.terminal or {}).get("credited")
                    if credited is not None:
                        gv._last_credited = int(credited)
                    shown_prize = (gv._last_credited
                                   if gv._last_credited is not None
                                   else ar.get("prize", 0))
                    await interaction.followup.send(f"Правильно! Финальный приз: {shown_prize}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                    if not out.replayed:
                        from services.game_stats import record_game
                        await record_game(gv.guild_id, "high_low", gv.bet, shown_prize)
                    result_embed = gv.create_embed("won")
                    result_view = discord.ui.View(timeout=None)
                    result_view.add_item(HighLowPlayAgainButton(gv.bet, gv.user_id))
                    cv, atts = await _hl_card(result_embed, result_view, gv)
                    await interaction.edit_original_response(view=cv, attachments=atts)
                else:
                    await interaction.followup.send(f"Правильно! Следующее число: {nxt}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                    cv, atts = await _hl_card(gv.create_embed("playing"), gv, gv)
                    await interaction.edit_original_response(view=cv, attachments=atts)
                return

            # Legacy in-memory path (без durable-сессии).
            next_number = secrets.randbelow(100) + 1
            correct = (
                (guess == "higher" and next_number > self.current_number)
                or (guess == "lower" and next_number < self.current_number)
                or next_number == self.current_number
            )
            if correct:
                self.wins += 1
                await interaction.followup.send(f"Правильно! Следующее число: {next_number}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            else:
                self.game_over = True
                await interaction.followup.send(f"Неправильно! Следующее число: {next_number}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            self.current_number = next_number
            self.round += 1
            self._sync_cancel_label()
            if self.game_over:
                from services.game_stats import record_game
                await record_game(self.guild_id, "high_low", self.bet, 0)
                result_embed = self.create_embed("lost")
                result_view = discord.ui.View(timeout=None)
                result_view.add_item(HighLowPlayAgainButton(self.bet, self.user_id))
                await interaction.edit_original_response( view=compose(result_embed, result_view))
            elif self.round > self.max_rounds:
                self.game_over = True
                final_prize = int(self.bet * (1.3 ** self.wins))
                lock = get_user_lock(self.guild_id, self.user_id)
                async with lock:
                    await user_balance_store.add_balance(
                        self.guild_id, self.user_id, final_prize)
                from services.game_stats import record_game
                await record_game(self.guild_id, "high_low", self.bet, final_prize)
                result_embed = self.create_embed("won")
                result_view = discord.ui.View(timeout=None)
                result_view.add_item(HighLowPlayAgainButton(self.bet, self.user_id))
                await interaction.edit_original_response( view=compose(result_embed, result_view))
            else:
                updated_embed = self.create_embed("playing")
                await interaction.edit_original_response( view=compose(updated_embed, self))
        finally:
            self._resolving = False


class HighLowStartButton(discord.ui.Button):
    """Кнопка «Начать» — commitment point: число раскрывается только
    после успешной durable-записи действия."""

    def __init__(self, game_view: HighLowView):
        super().__init__(style=discord.ButtonStyle.primary, label="Начать")
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.game_view.user_id:
            await interaction.response.send_message("Это не ваша игра.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        if self.game_view.game_over or self.game_view.phase != "awaiting_start":
            await interaction.response.send_message("Игра уже начата.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        if getattr(self.game_view, "_resolving", False):
            await interaction.response.send_message("Дождитесь результата предыдущего хода.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        self.game_view._resolving = True
        try:
            await interaction.response.defer()

            if self.game_view.session_id:
                # Commitment фиксируется ДО раскрытия стартового числа —
                # одной транзакцией через action engine.
                gv = self.game_view

                def compute(st, sess):
                    if st.get("game_over") or st.get("phase") != "awaiting_start":
                        raise game_sessions.ActionReject("already_started")
                    ns = dict(st)
                    ns["phase"] = "playing"
                    return {
                        "state": ns, "counts_attempt": True,
                        "action_result": {"kind": "started"},
                        "terminal": None}

                if await _db_blocked_gate(interaction, gv):
                    return
                action_id = f"hlstart:{interaction.id}"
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
                    logger.error(f"HighLow start apply_action failed: {e}")
                    out = await _reconcile_hl_action(
                        interaction, gv, action_id)
                    if out is None:
                        return
                if not out.ok:
                    if out.error == "version_conflict":
                        if await _sync_hl_view_from_db(gv):
                            gv.sync_buttons()
                            cv, atts = await _hl_card(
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
                        "already_started": "Игра уже начата.",
                    }.get(out.error, "Не удалось начать игру.")
                    await interaction.followup.send(msg, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                    if out.error in ("not_active", "expired", "stale_view"):
                        gv.game_over = True
                    return
                gv._state_version = out.state_version
                ns = out.state or {}
                gv.phase = ns.get("phase", "playing")
                gv.current_number = int(ns.get("current_number", gv.current_number))
                gv.round = int(ns.get("round", gv.round))
                gv.wins = int(ns.get("wins", gv.wins))
                gv.game_over = bool(ns.get("game_over", gv.game_over))
                gv.rules_version = ns.get(
                    "rules_version", gv.rules_version)
            else:
                self.game_view.phase = "playing"

            self.game_view._sync_cancel_label()
            self.game_view.sync_buttons()
            embed = self.game_view.create_embed("playing")
            cv, atts = await _hl_card(embed, self.game_view, self.game_view)
            await interaction.edit_original_response(view=cv, attachments=atts)
        finally:
            self.game_view._resolving = False


class HighLowHigherButton(discord.ui.Button):
    """Кнопка выбора 'Выше'."""

    def __init__(self, game_view: HighLowView):
        super().__init__(style=discord.ButtonStyle.success, label="Выше")
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.game_view.user_id:
            await interaction.response.send_message("Это не ваша игра.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        if self.game_view.game_over:
            await interaction.response.send_message("Игра уже завершена.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        await self.game_view.handle_guess(interaction, "higher")


class HighLowLowerButton(discord.ui.Button):
    """Кнопка выбора 'Ниже'."""

    def __init__(self, game_view: HighLowView):
        super().__init__(style=discord.ButtonStyle.danger, label="Ниже")
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.game_view.user_id:
            await interaction.response.send_message("Это не ваша игра.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        if self.game_view.game_over:
            await interaction.response.send_message("Игра уже завершена.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        await self.game_view.handle_guess(interaction, "lower")


class HighLowCancelButton(discord.ui.Button):
    """Кнопка отмены игры."""

    def __init__(self, game_view: HighLowView):
        super().__init__(style=discord.ButtonStyle.secondary, label="Отмена")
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
                logger.error(f"HighLow cancel settle failed: {e}")
            if res is not None and res.settled:
                if res.refunded:
                    await interaction.response.edit_message( view=text_card("Игра отменена. Ставка возвращена."), allowed_mentions=discord.AllowedMentions.none())
                else:
                    from services.game_stats import record_game
                    await record_game(gv.guild_id, "high_low", gv.bet, 0)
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


class HighLowPlayAgainButton(discord.ui.Button):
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
        if not game_rules.is_valid_bet("high_low", self.bet):
            self._activated = False
            lo, hi = game_rules.bet_bounds("high_low")
            await interaction.response.send_message(
                f"Ставка должна быть от {lo:,} до {hi:,} монет.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        # Стартовое число генерируется здесь (CSPRNG) и сразу
        # персистится — view только отображает.
        first_number = secrets.randbelow(100) + 1
        init_state = {
            "current_number": first_number, "round": 1, "wins": 0,
            "phase": "awaiting_start", "max_rounds": 5, "game_over": False,
            "rules_version": game_rules.RULES_VERSION, "_gen": 0,
        }

        start = await game_sessions.start_paid_session(
            guild_id=guild_id, user_id=user_id,
            game_id="high_low", bet=self.bet,
            state=init_state,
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

        # Создание карточки — внутри защищённого блока (см. команду):
        # ошибка view/embed/compose -> идемпотентный refund.
        try:
            game_view = HighLowView(guild_id, user_id, self.bet,
                                    session_id=start.session_id,
                                    state=init_state)
            game_view.sync_buttons()
            game_view._sync_cancel_label()
            embed = game_view.create_embed("playing")
            cv, atts = await _hl_card(embed, game_view, game_view)
            await interaction.response.edit_message(view=cv, attachments=atts, allowed_mentions=discord.AllowedMentions.none())
        except Exception as e:
            logger.error(f"HighLow replay card failed: {e}")
            try:
                await game_sessions.refund_if_uncommitted(start.session_id)
            except Exception as e2:
                logger.error(f"HighLow post-debit refund failed: {e2}")


async def _sync_hl_view_from_db(game_view: "HighLowView") -> bool:
    """Синхронизация view с authoritative DB state после
    version_conflict. _gen не трогаем — stale View не воскрешается."""
    try:
        sess = await game_sessions.get_session(game_view.session_id)
    except Exception as e:
        logger.error(f"HighLow state sync failed: {e}")
        return False
    if not sess or sess.get("status") != "active" or not sess.get("state"):
        return False
    st = sess["state"]
    game_view.current_number = int(st.get("current_number", game_view.current_number))
    game_view.round = int(st.get("round", game_view.round))
    game_view.wins = int(st.get("wins", game_view.wins))
    game_view.phase = st.get("phase", game_view.phase)
    game_view.game_over = bool(st.get("game_over", game_view.game_over))
    game_view.rules_version = st.get(
        "rules_version", game_view.rules_version)
    game_view._state_version = int(sess.get("state_version") or 0)
    game_view._sync_cancel_label()
    return True


async def _db_blocked_gate(interaction, game_view) -> bool:
    """True => caller MUST stop. Verifies the PENDING action_id
    outcome, checks generation, restores authoritative state (sync
    failure keeps the block), renders stored terminal result — no
    new move in the reconciliation callback, no new RNG/attempt."""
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

    term = (stored or {}).get("terminal")
    if term:
        tres = term.get("result")
        if term.get("credited") is not None:
            game_view._last_credited = int(term["credited"])
        game_view.game_over = True
        if sess and sess.get("state"):
            st = sess["state"]
            game_view.current_number = int(st.get("current_number", game_view.current_number))
            game_view.round = int(st.get("round", game_view.round))
            game_view.wins = int(st.get("wins", game_view.wins))
            game_view.phase = st.get("phase", game_view.phase)
            game_view.rules_version = st.get(
                "rules_version", game_view.rules_version)
        embed = game_view.create_embed("won" if tres == "won" else "lost")
        rv = discord.ui.View(timeout=None)
        rv.add_item(HighLowPlayAgainButton(
            game_view.bet, game_view.user_id))
        cv, atts = await _hl_card(embed, rv, game_view)
        try:
            await interaction.edit_original_response(view=cv, attachments=atts)
        except Exception as e:
            logger.error(f"HighLow reconcile terminal edit failed: {e}")
            await interaction.followup.send(
                "Технические неполадки при отображении результата.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return True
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
        await _unblock()
        game_view.game_over = True
        await interaction.followup.send(
            "Эта карточка устарела — игра продолжена в "
            "восстановленной карточке.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return True
    if not await _sync_hl_view_from_db(game_view):
        await interaction.followup.send(
            "Технические неполадки. Действия временно недоступны — "
            "не повторяйте ход.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return True
    # Buttons must match the authoritative phase (awaiting_start vs
    # playing) after reconciliation.
    game_view.sync_buttons()
    cv, atts = await _hl_card(
        game_view.create_embed("playing"), game_view, game_view)
    try:
        await interaction.edit_original_response(view=cv, attachments=atts)
    except Exception as e:
        logger.error(f"HighLow reconcile sync edit failed: {e}")
        await interaction.followup.send(
            "Технические неполадки. Действия временно недоступны — "
            "не повторяйте ход.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return True
    await _unblock()
    await interaction.followup.send(
        "Состояние игры восстановлено. Повторите ход.",
        ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    return True


async def _reconcile_hl_action(interaction, game_view, action_id):
    """Unknown COMMIT outcome: перечитать сохранённое действие —
    без повторного RNG и без лишней попытки."""
    try:
        stored = await game_sessions.peek_action(
            game_view.session_id, action_id)
    except Exception as e:
        logger.error(f"HighLow reconcile failed: {e}")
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
    try:
        sess = await game_sessions.get_session(game_view.session_id)
    except Exception:
        sess = None
    st = (sess or {}).get("state") or {}
    game_view.current_number = int(st.get("current_number", game_view.current_number))
    game_view.round = int(st.get("round", game_view.round))
    game_view.wins = int(st.get("wins", game_view.wins))
    game_view.phase = st.get("phase", game_view.phase)
    game_view.game_over = bool(st.get("game_over", game_view.game_over))
    game_view.rules_version = st.get(
        "rules_version", game_view.rules_version)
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


class HighLowCog(commands.Cog):
    """High-Low game cog."""

    def __init__(self, bot: "TournamentBot"):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(games_group, self, ["high_low"])
        try:
            await game_sessions.ensure_schema()
        except Exception as e:
            logger.error(f"game_sessions schema init failed: {e}")

    @games_group.command(name="high_low", description="Угадай выше или ниже (до 3.80x после 5 побед)")
    @app_commands.describe(bet="Ставка в монетах (100-3,500)")
    async def high_low(
        self,
        interaction: discord.Interaction,
        bet: int,
    ):
        """Запустить игру High-Low."""
        guild_id = interaction.guild_id
        user_id = interaction.user.id

        # G3 admission: 100–3 500, целое число.
        if not game_rules.is_valid_bet("high_low", bet):
            lo, hi = game_rules.bet_bounds("high_low")
            await interaction.response.send_message(
                f"Ставка должна быть от {lo:,} до {hi:,} монет.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        # Стартовое число генерируется здесь (CSPRNG) и сразу
        # персистится — view только отображает.
        first_number = secrets.randbelow(100) + 1
        init_state = {
            "current_number": first_number, "round": 1, "wins": 0,
            "phase": "awaiting_start", "max_rounds": 5, "game_over": False,
            "rules_version": game_rules.RULES_VERSION, "_gen": 0,
        }

        start = await game_sessions.start_paid_session(
            guild_id=guild_id, user_id=user_id,
            game_id="high_low", bet=bet,
            state=init_state,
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

        # Создание карточки — внутри защищённого блока: любая ошибка
        # (view/embed/compose/send) после списания ставки ведёт к
        # идемпотентному refund_if_uncommitted.
        try:
            game_view = HighLowView(guild_id, user_id, bet,
                                    session_id=start.session_id,
                                    state=init_state)
            game_view.sync_buttons()
            game_view._sync_cancel_label()
            embed = game_view.create_embed("playing")
            cv, atts = await _hl_card(embed, game_view, game_view)
            await interaction.response.send_message(view=cv, files=atts, allowed_mentions=discord.AllowedMentions.none())
            try:
                card = await interaction.original_response()
                await game_sessions.bind_message(
                    start.session_id, interaction.channel_id, card.id)
            except Exception as e:
                logger.error(f"HighLow bind_message failed: {e}")
        except Exception as e:
            logger.error(f"HighLow card create/send failed: {e}")
            try:
                await game_sessions.refund_if_uncommitted(start.session_id)
            except Exception as e2:
                logger.error(f"HighLow post-debit refund failed: {e2}")


async def setup(bot: "TournamentBot"):
    """Setup the cog."""
    await bot.add_cog(HighLowCog(bot))
