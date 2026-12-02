"""Periodic recovery worker for orphaned paid-game sessions.

Runs every RECOVERY_INTERVAL seconds:
- active sessions past their deadline are orphan candidates;
- UNCOMMITTED orphans (committed_at IS NULL) -> idempotent refund
  via refund_if_uncommitted (safe to repeat);
- COMMITTED orphans -> NEVER auto-refunded/forfeited: the game is
  resumed from persisted state by editing the original card message
  with a fresh discord.ui.View (new timeout => new deadline).
  Sessions lacking state/message coords are left active and logged
  for manual resolution — technical failures never become losses.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands

from services import game_sessions
from utils.design import compose

logger = logging.getLogger(__name__)

RECOVERY_INTERVAL = 60
MAX_RESUMES_PER_TICK = 10


class GameRecoveryCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._task: asyncio.Task | None = None

    async def cog_load(self) -> None:
        try:
            await game_sessions.ensure_schema()
        except Exception as e:
            logger.error(f"game_sessions schema init failed: {e}")
        self._task = asyncio.create_task(self._loop())

    async def cog_unload(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(RECOVERY_INTERVAL)
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("game recovery tick failed")

    async def _tick(self) -> None:
        rows = await game_sessions.expired_active_sessions(
            limit=MAX_RESUMES_PER_TICK)
        for row in rows:
            try:
                await self._handle(row)
            except Exception:
                logger.exception(
                    "game recovery failed for session %s", row["session_id"])

    async def _handle(self, row: dict) -> None:
        sid = row["session_id"]
        if row.get("committed_at") is None:
            # Pre-commitment orphan: idempotent full refund.
            credited = await game_sessions.refund_if_uncommitted(sid)
            if credited is not None:
                logger.warning(
                    "game recovery: refunded uncommitted orphan %s "
                    "(game=%s user=%s amount=%s)",
                    sid, row["game_id"], row["player1_id"], credited)
            return

        # Committed session: resume from persisted state — never
        # refund, never forfeit on technical failure.
        state = row.get("state")
        channel_id = row.get("channel_id")
        message_id = row.get("message_id")
        if not state or not channel_id or not message_id:
            logger.warning(
                "game recovery: committed orphan %s lacks state/coords "
                "(game=%s user=%s) — left active for manual resolution",
                sid, row["game_id"], row["player1_id"])
            return

        try:
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                channel = await self.bot.fetch_channel(channel_id)
            message = await channel.fetch_message(message_id)
        except Exception as e:
            logger.warning(
                "game recovery: cannot reach card for session %s: %s",
                sid, e)
            return

        game_view = self._build_view(row, state)
        if game_view is None:
            logger.warning(
                "game recovery: unsupported game %s session %s",
                row["game_id"], sid)
            return

        embed = game_view.create_embed("playing")
        try:
            await message.edit(view=compose(embed, game_view))
        except Exception as e:
            logger.warning(
                "game recovery: resume edit failed for %s: %s", sid, e)
            return

        # Fresh discord.View timeout => push the deadline forward so the
        # session is not re-processed while the resumed view is alive.
        new_deadline = datetime.now(timezone.utc) + timedelta(
            seconds=game_sessions.GAME_VIEW_TIMEOUT.get(
                row["game_id"], 120)
            + game_sessions.DEADLINE_GRACE_SECONDS)
        try:
            await game_sessions.save_state(sid, state, deadline=new_deadline)
        except Exception as e:
            logger.error(f"game recovery: deadline extend failed {sid}: {e}")
        logger.warning(
            "game recovery: resumed committed session %s (game=%s user=%s)",
            sid, row["game_id"], row["player1_id"])

    def _build_view(self, row: dict, state: dict):
        from cogs.games.guess_number import (
            GuessNumberView, GuessNumberGuessButton, GuessNumberCancelButton)
        from cogs.games.high_low import HighLowView
        gid = row["guild_id"]
        uid = row["player1_id"]
        bet = row["player1_bet"]
        sid = row["session_id"]
        if row["game_id"] == "guess_number":
            view = GuessNumberView(
                gid, uid, bet, int(state["secret_number"]),
                session_id=sid, state=state)
            view.add_item(GuessNumberGuessButton(view))
            view.add_item(GuessNumberCancelButton(view))
            view._sync_cancel_label()
            return view
        if row["game_id"] == "high_low":
            view = HighLowView(gid, uid, bet, session_id=sid, state=state)
            view.sync_buttons()
            view._sync_cancel_label()
            return view
        return None


async def setup(bot: commands.Bot):
    await bot.add_cog(GameRecoveryCog(bot))
