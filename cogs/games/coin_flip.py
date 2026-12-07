"""Coin Flip (Орёл или решка) — durable PvE мини-игра (I8.7/G3).

Ставка списывается и результат рассчитывается атомарно через
services.game_sessions (PG): kill-switch, дедупликация action_id,
idempotent settlement, recovery после рестарта. PvP-режим выведен —
G3 покрывает только PvE с gross-выплатой 160%.
"""

import io
import logging
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import discord
from utils.design import compose, text_card
from discord import app_commands
from discord.ext import commands

from services import game_sessions, game_rules
from storage.user_balance_store import user_balance_store
from utils.embeds import replace_emojis
from config import get_emoji

if TYPE_CHECKING:
    from main import TournamentBot

logger = logging.getLogger(__name__)

_ASSETS = Path(__file__).resolve().parents[2] / "assets" / "coin_flip"


def get_user_lock(guild_id: int, user_id: int):
    """Legacy helper — сохранён для совместимости импортов."""
    import asyncio
    if not hasattr(get_user_lock, "_locks"):
        get_user_lock._locks = {}
    key = (guild_id, user_id)
    if key not in get_user_lock._locks:
        get_user_lock._locks[key] = asyncio.Lock()
    return get_user_lock._locks[key]


class CoinFlipView(discord.ui.View):
    """View для игры Монетка (PvE, durable-сессия)."""

    def __init__(self, guild_id: int, user_id: int, bet: int,
                 session_id: str = None, state: dict = None):
        super().__init__(timeout=60)
        self.guild_id = guild_id
        self.user_id = user_id
        self.bet = bet
        self.session_id = session_id
        self.phase = "awaiting_choice"  # awaiting_choice | done
        self.choice: Optional[str] = None
        self.result: Optional[str] = None
        self.won = False
        self.game_over = False
        self.rules_version = game_rules.RULES_VERSION
        self._gen = 0
        self._state_version = None
        self._last_credited = None
        if state:
            self.phase = state.get("phase", "awaiting_choice")
            self.choice = state.get("choice")
            self.result = state.get("result")
            self.won = bool(state.get("won", False))
            self.game_over = bool(state.get("game_over", False))
            self.rules_version = state.get(
                "rules_version", self.rules_version)
            self._gen = int(state.get("_gen", 0))

    def _persist_state(self) -> dict:
        return {
            "phase": self.phase,
            "choice": self.choice,
            "result": self.result,
            "won": self.won,
            "game_over": self.game_over,
            "rules_version": self.rules_version,
            "_gen": self._gen,
        }

    async def on_timeout(self) -> None:
        """Тайм-аут до выбора стороны = uncommitted refund
        (lifecycle_settle сам различает refund/forfeit)."""
        if self.game_over:
            return
        self.game_over = True
        if self.session_id:
            try:
                res = await game_sessions.lifecycle_settle(
                    self.session_id, kind="timeout",
                    expected_gen=self._gen,
                )
                logger.info(
                    f"CoinFlip timeout: session {self.session_id} "
                    f"settled={res.settled} refunded={res.refunded} "
                    f"err={res.error}")
            except Exception as e:
                logger.error(f"CoinFlip on_timeout settle failed: {e}")
            return

    def _multiplier_text(self) -> str:
        if game_rules.is_g3_version(self.rules_version):
            return "1.60x"
        return "1.6x"

    def _win_amount(self) -> int:
        if self._last_credited is not None:
            return int(self._last_credited)
        if game_rules.is_g3_version(self.rules_version):
            return game_rules.settlement("coin_flip", self.bet, "win")
        return self.bet * 8 // 5

    def create_embed(self, state: str = "playing",
                     result: str = None) -> discord.Embed:
        """Embed для состояний: playing/menu, animating, result."""
        embed = discord.Embed(
            title="**COIN FLIP | /coin_flip**",
            color=discord.Color.from_rgb(69, 69, 69)
        )

        if state in ("playing", "menu", "awaiting_choice"):
            embed.add_field(
                name="  Информация о игре",
                value=f"• Режим: **PvE**\n"
                      f"• Игрок: <@{self.user_id}>\n"
                      f"• Ставка: **{self.bet}** {get_emoji('money')}\n"
                      f"• Множитель: **{self._multiplier_text()}**",
                inline=False
            )
            embed.add_field(
                name="  Правила",
                value="Выберите сторону монеты. Угадаете — получаете "
                      " gross-выплату 1.60× ставки. Отмена возможна до "
                      "выбора — затем это фиксация исхода. "
                      "Тайм-аут до выбора — возврат ставки.",
                inline=False
            )

        elif state == "animating":
            embed.add_field(
                name="  Результат",
                value="• Монета подбрасывается…",
                inline=False
            )

        elif state == "result":
            side_text = "Орёл" if self.choice == "heads" else "Решка"
            result_text = "Орёл" if self.result == "heads" else "Решка"
            if self.won:
                embed.color = discord.Color.green()
                embed.add_field(
                    name="  Результат",
                    value=f"• Ваша ставка: **{side_text}**\n"
                          f"• Выпало: **{result_text}**\n"
                          f"• Итог: Вы выиграли "
                          f"**{self._win_amount()}** {get_emoji('money')}!",
                    inline=False
                )
            else:
                embed.color = discord.Color.red()
                embed.add_field(
                    name="  Результат",
                    value=f"• Ваша ставка: **{side_text}**\n"
                          f"• Выпало: **{result_text}**\n"
                          f"• Итог: Вы проиграли **{self.bet}** "
                          f"{get_emoji('money')}.",
                    inline=False
                )

        return embed

    def sync_buttons(self) -> None:
        """Актуальный набор кнопок под фазу."""
        self.clear_items()
        if not self.game_over and self.phase == "awaiting_choice":
            self.add_item(CoinFlipHeadsButton(self))
            self.add_item(CoinFlipTailsButton(self))
            self.add_item(CoinFlipCancelButton(self))


class CoinFlipHeadsButton(discord.ui.Button):
    """Кнопка выбора Орла."""

    def __init__(self, game_view: CoinFlipView):
        super().__init__(style=discord.ButtonStyle.primary, label="Орёл")
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        await _handle_choice(interaction, self.game_view, "heads")


class CoinFlipTailsButton(discord.ui.Button):
    """Кнопка выбора Решки."""

    def __init__(self, game_view: CoinFlipView):
        super().__init__(style=discord.ButtonStyle.secondary, label="Решка")
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        await _handle_choice(interaction, self.game_view, "tails")


class CoinFlipCancelButton(discord.ui.Button):
    """Кнопка отмены (до выбора — полный возврат)."""

    def __init__(self, game_view: CoinFlipView):
        super().__init__(style=discord.ButtonStyle.danger, label="Отмена")
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.game_view.user_id:
            await interaction.response.send_message(
                "Это не ваша игра.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        gv = self.game_view
        if gv.game_over or getattr(gv, "_resolving", False):
            await interaction.response.send_message(
                "Игра уже завершена.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        gv.game_over = True
        if gv.session_id:
            try:
                res = await game_sessions.lifecycle_settle(
                    gv.session_id, kind="cancel", expected_gen=gv._gen)
            except Exception as e:
                res = None
                logger.error(f"CoinFlip cancel settle failed: {e}")
            if res is not None and res.settled:
                if res.refunded:
                    await interaction.response.edit_message(
                        view=text_card("Игра отменена. Ставка возвращена."),
                        allowed_mentions=discord.AllowedMentions.none())
                else:
                    await interaction.response.edit_message(
                        view=text_card("Ставка проиграна."),
                        allowed_mentions=discord.AllowedMentions.none())
                return
            err = res.error if res is not None else "error"
            msg = {
                "not_active": "Игра уже завершена.",
                "stale_view": "Эта карточка устарела — игра продолжена "
                             "в восстановленной карточке.",
            }.get(err, "Ошибка обработки. Сессия будет восстановлена "
                       "автоматически.")
            await interaction.response.edit_message(
                view=text_card(msg),
                allowed_mentions=discord.AllowedMentions.none())
            return
        await interaction.response.edit_message(
            view=text_card("Игра отменена. Ставка возвращена."),
            allowed_mentions=discord.AllowedMentions.none())


class CoinFlipPlayAgainButton(discord.ui.Button):
    """Кнопка сыграть снова (новая durable-сессия)."""

    def __init__(self, bet: int, user_id: int):
        super().__init__(style=discord.ButtonStyle.primary,
                         label="Сыграть снова")
        self.bet = bet
        self.user_id = user_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Это не ваша игра.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        if getattr(self, "_activated", False):
            await interaction.response.send_message(
                "Игра уже запущена.", ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        self._activated = True

        guild_id = interaction.guild_id
        user_id = interaction.user.id

        if not game_rules.is_valid_bet("coin_flip", self.bet):
            self._activated = False
            lo, hi = game_rules.bet_bounds("coin_flip")
            await interaction.response.send_message(
                f"Ставка должна быть от {lo:,} до {hi:,} монет.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return

        start = await game_sessions.start_paid_session(
            guild_id=guild_id, user_id=user_id,
            game_id="coin_flip", bet=self.bet,
            state={"phase": "awaiting_choice", "rules_version":
                   game_rules.RULES_VERSION, "_gen": 0},
            channel_id=interaction.channel_id,
            message_id=getattr(interaction.message, "id", None),
        )
        if not start.ok:
            self._activated = False
            msg = _start_error_text(start.error, guild_id, user_id)
            await interaction.response.send_message(
                msg, ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return

        try:
            game_view = CoinFlipView(
                guild_id, user_id, self.bet,
                session_id=start.session_id)
            game_view.sync_buttons()
            embed = game_view.create_embed("playing")
            await interaction.response.edit_message(
                view=compose(embed, game_view),
                allowed_mentions=discord.AllowedMentions.none())
        except Exception as e:
            logger.error(f"CoinFlip replay card failed: {e}")
            try:
                await game_sessions.refund_if_uncommitted(start.session_id)
            except Exception as e2:
                logger.error(f"CoinFlip post-debit refund failed: {e2}")


async def _start_error_text(error: str, guild_id: int,
                            user_id: int) -> str:
    if error == "insufficient":
        balance = await user_balance_store.get_balance(guild_id, user_id)
        return f"Недостаточно монет. У вас: {balance}"
    if error == "disabled":
        return "Игра временно отключена."
    if error == "already_active":
        return "У вас уже есть активная игра. Завершите её."
    return "Не удалось начать игру. Попробуйте позже."


async def _handle_choice(interaction: discord.Interaction,
                         gv: CoinFlipView, choice: str) -> None:
    """Выбор стороны → атомарный flip+settle в одной PG-транзакции."""
    if interaction.user.id != gv.user_id:
        await interaction.response.send_message(
            "Это не ваша игра.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    if gv.game_over or gv.phase != "awaiting_choice":
        await interaction.response.send_message(
            "Игра уже завершена.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    if getattr(gv, "_resolving", False):
        await interaction.response.send_message(
            "Дождитесь результата предыдущего хода.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    gv._resolving = True
    try:
        await interaction.response.defer()

        def compute(st, sess):
            if st.get("game_over") or st.get("phase") != "awaiting_choice":
                raise game_sessions.ActionReject("not_playing")
            bet = int(sess["player1_bet"])
            result = secrets.choice(["heads", "tails"])
            won = result == choice
            if game_rules.is_g3_version(st.get("rules_version")):
                w = game_rules.settlement("coin_flip", bet, "win")
            else:
                w = bet * 8 // 5
            ns = dict(st)
            ns.update(phase="done", game_over=True, choice=choice,
                      result=result, won=won)
            return {
                "state": ns, "counts_attempt": True,
                "action_result": {
                    "kind": "result", "choice": choice,
                    "result": result, "won": won,
                    "winnings": w if won else 0},
                "terminal": {
                    "result": "won" if won else "lost",
                    "reason": "flip",
                    "credit_amount": w if won else 0}}

        action_id = f"cf:{interaction.id}"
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
            logger.error(f"CoinFlip apply_action failed: {e}")
            out = await _reconcile_coin_action(
                interaction, gv, action_id)
            if out is None:
                return
        if not out.ok:
            msg = {
                "not_found": "Игра не найдена.",
                "not_active": "Игра уже завершена.",
                "expired": "Время на ход истекло.",
                "stale_view": "Эта карточка устарела — игра продолжена "
                             "в восстановленной карточке.",
                "forbidden": "Это не ваша игра.",
                "not_playing": "Игра уже завершена.",
            }.get(out.error, "Не удалось выполнить ход.")
            await interaction.followup.send(
                msg, ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            if out.error in ("not_active", "expired", "stale_view"):
                gv.game_over = True
            return

        # COMMIT подтверждён — фиксируем результат до анимации.
        gv._state_version = out.state_version
        ns = out.state or {}
        gv.phase = ns.get("phase", "done")
        gv.choice = ns.get("choice", choice)
        gv.result = ns.get("result")
        gv.won = bool(ns.get("won", False))
        gv.game_over = True
        gv._last_credited = (out.terminal or {}).get("credited")
        ar = out.action_result or {}
        if not out.replayed:
            from services.game_stats import record_game
            await record_game(
                gv.guild_id, "coin_flip", gv.bet,
                gv._last_credited if gv._last_credited is not None
                else (ar.get("winnings") or 0))

        # Анимация → результат (settlement уже зафиксирован в PG).
        gv.sync_buttons()
        anim_embed = gv.create_embed("animating")
        await interaction.edit_original_response(
            view=compose(anim_embed, gv),
            attachments=[],
            allowed_mentions=discord.AllowedMentions.none())
        import asyncio
        await asyncio.sleep(2)

        result_embed = gv.create_embed("result")
        result_view = discord.ui.View(timeout=None)
        result_view.add_item(CoinFlipPlayAgainButton(gv.bet, gv.user_id))
        coin = _coin_file(gv.result)
        kwargs = {"view": compose(result_embed, result_view),
                  "allowed_mentions": discord.AllowedMentions.none()}
        if coin is not None:
            kwargs["attachments"] = [coin]
        await interaction.edit_original_response(**kwargs)
    finally:
        gv._resolving = False


def _coin_file(result: Optional[str]):
    """Оригинальный ассет монеты (GIF) для подтверждённого результата."""
    if result not in ("heads", "tails"):
        return None
    for name in (f"{result}.gif", f"{result}_last.png"):
        path = _ASSETS / name
        if path.exists():
            return discord.File(str(path), filename=name)
    return None


async def _reconcile_coin_action(interaction, gv, action_id):
    """Unknown COMMIT outcome: перечитать сохранённое действие —
    без повторного RNG и без лишнего списания."""
    try:
        stored = await game_sessions.peek_action(
            gv.session_id, action_id)
    except Exception as e:
        logger.error(f"CoinFlip reconcile failed: {e}")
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
        sess = await game_sessions.get_session(gv.session_id)
    except Exception:
        sess = None
    st = (sess or {}).get("state") or {}
    gv.phase = st.get("phase", "done")
    gv.choice = st.get("choice")
    gv.result = st.get("result")
    gv.won = bool(st.get("won", False))
    gv.game_over = True
    gv._state_version = int(
        (sess or {}).get("state_version")
        or stored.get("state_version") or 0)
    term = stored.get("terminal") or {}
    if term.get("credited") is not None:
        gv._last_credited = int(term["credited"])
    return game_sessions.ActionOutcome(
        ok=True, replayed=True,
        state_version=gv._state_version, state=st,
        action_result=stored.get("action_result"),
        terminal=term,
    )


async def create_coin_flip_game(
    interaction: discord.Interaction,
    bet: int
) -> None:
    """Создать durable PvE-сессию Монетки."""
    guild_id = interaction.guild_id
    user_id = interaction.user.id

    if not game_rules.is_valid_bet("coin_flip", bet):
        lo, hi = game_rules.bet_bounds("coin_flip")
        await interaction.response.send_message(
            f"Ставка должна быть от {lo:,} до {hi:,} монет.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return

    start = await game_sessions.start_paid_session(
        guild_id=guild_id, user_id=user_id,
        game_id="coin_flip", bet=bet,
        state={"phase": "awaiting_choice",
               "rules_version": game_rules.RULES_VERSION, "_gen": 0},
        channel_id=interaction.channel_id,
    )
    if not start.ok:
        await interaction.response.send_message(
            await _start_error_text(start.error, guild_id, user_id),
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return

    try:
        game_view = CoinFlipView(guild_id, user_id, bet,
                                 session_id=start.session_id)
        game_view.sync_buttons()
        embed = game_view.create_embed("playing")
        await interaction.response.send_message(
            view=compose(embed, game_view),
            allowed_mentions=discord.AllowedMentions.none())
        try:
            card = await interaction.original_response()
            await game_sessions.bind_message(
                start.session_id, interaction.channel_id, card.id)
        except Exception as e:
            logger.error(f"CoinFlip bind_message failed: {e}")
    except Exception as e:
        logger.error(f"CoinFlip card create/send failed: {e}")
        try:
            await game_sessions.refund_if_uncommitted(start.session_id)
        except Exception as e2:
            logger.error(f"CoinFlip post-debit refund failed: {e2}")


from cogs.groups import games_group, bind_commands


class CoinFlipCog(commands.Cog):
    """Coin Flip game cog (durable PvE)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(games_group, self, ["coin_flip"])
        try:
            await game_sessions.ensure_schema()
        except Exception as e:
            logger.error(f"game_sessions schema init failed: {e}")

    @games_group.command(name="coin_flip",
                         description="Монетка - Орёл или Решка (1.60x)")
    @app_commands.describe(bet="Ставка в монетах (100-15,000)")
    async def coin_flip(
        self,
        interaction: discord.Interaction,
        bet: int,
    ):
        """Запустить игру Монетка."""
        try:
            from services.settings_service import settings_service
            if not settings_service.peek(
                    interaction.guild_id, "feature.minigames_enabled"):
                await interaction.response.send_message(
                    "Этот раздел временно отключён.", ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none())
                return
        except Exception:
            pass
        await create_coin_flip_game(interaction, bet)


async def setup(bot: commands.Bot):
    """Setup the cog."""
    await bot.add_cog(CoinFlipCog(bot))
