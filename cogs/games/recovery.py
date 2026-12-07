"""Periodic recovery worker for orphaned paid-game sessions.

Runs every RECOVERY_INTERVAL seconds:
- active sessions past their deadline are orphan candidates;
- UNCOMMITTED orphans (committed_at IS NULL) -> idempotent refund
  via refund_if_uncommitted (safe to repeat);
- COMMITTED orphans -> boot-marker disambiguation (rev.5):
  * state['_boot'] == current process boot -> normal in-process game
    timeout -> TERMINAL settle via lifecycle_settle (committed ->
    forfeit), never resumed. Prevents the infinite
    expire->resume->expire loop for inactive players.
  * boot mismatch -> technical failure (process died) -> resume from
    persisted state with a fresh View, bounded by
    state['_recoveries'] < MAX_SESSION_RESUMES; afterwards terminal
    settle as well.
  Sessions lacking state/message coords are left active and logged
  for manual resolution — technical failures never become losses.
"""

from __future__ import annotations

import asyncio
import logging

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
                # The cog starts in setup_hook, before Discord is READY.
                await self.bot.wait_until_ready()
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

        # Timeout-vs-crash disambiguation (rev.5):
        # - state['_boot'] == current BOOT_ID -> the game timed out in
        #   THIS process. That is a normal game timeout, not a technical
        #   failure: settle terminally (committed -> forfeit), never
        #   resume — regardless of message coords. This is what
        #   prevents the infinite expire->resume->expire loop.
        # - boot mismatch (or missing, pre-rev.5 rows) -> the process
        #   died: a technical failure. Resume is allowed only while
        #   state['_recoveries'] < MAX_SESSION_RESUMES; afterwards the
        #   session is settled terminally too.
        recoveries = int((state or {}).get("_recoveries", 0) or 0)
        resume_fails = int((state or {}).get("_resume_failures", 0) or 0)
        delivery_pending = bool(
            (state or {}).get("_delivery_pending"))
        same_boot = bool(state) and state.get("_boot") == game_sessions.BOOT_ID
        # technical = cross-restart failure eligible for ONE bounded
        # resume; retry_delivery = claimed resume whose delivery is
        # pending/failed — retry delivery (bounded), NEVER a forfeit.
        # _delivery_pending covers crash between claim and Discord
        # delivery as well as any delivery-stage failure.
        technical = (not same_boot
                     and recoveries < game_sessions.MAX_SESSION_RESUMES)
        retry_delivery = delivery_pending or (
            0 < resume_fails
            < game_sessions.MAX_RESUME_DELIVERY_FAILURES)
        if state and not (technical or retry_delivery):
            try:
                res = await game_sessions.lifecycle_settle(
                    sid, kind="timeout")
            except Exception as e:
                logger.error(
                    "game recovery: terminal settle failed for %s: %s",
                    sid, e)
                return
            logger.warning(
                "game recovery: terminal settle for %s "
                "(game=%s user=%s same_boot=%s recoveries=%s) "
                "settled=%s refunded=%s err=%s",
                sid, row["game_id"], row["player1_id"],
                same_boot, recoveries, res.settled, res.refunded,
                res.error)
            return

        channel_id = row.get("channel_id")
        message_id = row.get("message_id")
        if not state or not channel_id or not message_id:
            # Coord-less committed orphan: BOUNDED backoff — after
            # MAX_ORPHAN_DEFERS pushes the session is frozen into
            # manual_review for the owner (audited game_abort remains
            # the escape hatch). No infinite silent waiting.
            logger.warning(
                "game recovery: committed orphan %s lacks state/coords "
                "(game=%s user=%s) — bounded backoff",
                sid, row["game_id"], row["player1_id"])
            try:
                n = await game_sessions.defer_orphan(sid, 600)
            except Exception as e:
                logger.error(f"game recovery: coord-less backoff failed {sid}: {e}")
                return
            if n is not None and n >= game_sessions.MAX_ORPHAN_DEFERS:
                try:
                    await game_sessions.mark_manual_review(
                        sid, reason="coord_less_orphan", actor_id=0)
                    await self._notify_owner(
                        f"🎮 Сессия {sid} ({row['game_id']}, "
                        f"user={row['player1_id']}, bet={row['player1_bet']}) "
                        f"переведена в manual_review: нет coords для "
                        f"восстановления. Разбор: /admin game_abort {sid}")
                except Exception as e:
                    logger.error(
                        f"game recovery: manual_review failed {sid}: {e}")
            return

        # Fencing claim: bump state['_gen'] so any stale View is
        # rejected by apply_action, extend deadline, stamp
        # recovery_claimed_at — CAS on state_version so a concurrent
        # live action makes the claim fail instead of being overwritten.
        # _recoveries/_boot mark this as a bounded technical-failure
        # resume: the next same-boot expiry settles terminally.
        new_state = dict(state)
        new_state["_gen"] = int(state.get("_gen", 0)) + 1
        new_state["_recoveries"] = recoveries + 1
        new_state["_boot"] = game_sessions.BOOT_ID
        # Durable marker ATOMIC with the claim: delivery is not
        # confirmed until the card edit succeeds. A crash between
        # claim and delivery leaves _delivery_pending=True -> the
        # session stays eligible for bounded retry/manual_review and
        # can never be mistaken for a normal timeout.
        new_state["_delivery_pending"] = True
        claim_secs = game_sessions._action_deadline_seconds(row["game_id"])
        try:
            new_ver = await game_sessions.claim_orphan(
                sid,
                expected_state_version=int(row["state_version"] or 0),
                new_state=new_state,
                claim_seconds=claim_secs,
            )
        except Exception as e:
            logger.error(f"game recovery: claim failed for {sid}: {e}")
            return
        if new_ver is None:
            # Session changed under us — a live handler owns it.
            logger.info("game recovery: claim lost for %s — skipping", sid)
            return
        state = new_state

        # Unified delivery pipeline: EVERY failure stage (channel
        # fetch, message fetch, view build, card edit) goes through
        # _delivery_failed — bounded counter + atomic manual_review
        # escalation. None of them may turn into a forfeit.
        try:
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                channel = await self.bot.fetch_channel(channel_id)
            if getattr(getattr(channel, "guild", None), "id", None) != row["guild_id"]:
                raise ValueError("recovery card guild mismatch")
            message = await channel.fetch_message(message_id)
        except Exception as e:
            logger.warning(
                "game recovery: cannot reach card for session %s: %s",
                sid, e)
            await self._delivery_failed(row, sid, "fetch_card", e)
            return

        try:
            game_view = self._build_view(row, state)
        except Exception as e:
            logger.warning(
                "game recovery: view build failed for %s: %s", sid, e)
            await self._delivery_failed(row, sid, "build_view", e)
            return
        if game_view is None:
            logger.warning(
                "game recovery: unsupported game %s session %s",
                row["game_id"], sid)
            await self._delivery_failed(row, sid, "unsupported_game", None)
            return

        try:
            embed = game_view.create_embed("playing")
            await message.edit(view=compose(embed, game_view))
        except Exception as e:
            logger.warning(
                "game recovery: resume edit failed for %s: %s", sid, e)
            await self._delivery_failed(row, sid, "edit", e)
            return
        # Delivery confirmed — a later normal timeout is terminal.
        try:
            await game_sessions.clear_resume_failures(sid)
        except Exception as e:
            logger.warning(
                "game recovery: clear_resume_failures failed %s: %s",
                sid, e)

        logger.warning(
            "game recovery: resumed committed session %s (game=%s user=%s)",
            sid, row["game_id"], row["player1_id"])

    async def _delivery_failed(self, row: dict, sid: str,
                               stage: str, exc) -> None:
        """Single failure path for all recovery-delivery stages.
        Atomically bumps the failure counter and escalates to
        manual_review at the limit. If the counter write itself
        fails, _delivery_pending remains set — the session retries
        next tick and can never forfeit on a bookkeeping error."""
        logger.warning(
            "game recovery: delivery stage '%s' failed for %s: %s",
            stage, sid, exc)
        try:
            res = await game_sessions.fail_resume_delivery(
                sid, 120,
                escalate_after=game_sessions.MAX_RESUME_DELIVERY_FAILURES)
        except Exception as e:
            logger.error(
                f"game recovery: resume-failure note failed {sid}: {e}")
            return
        if res is None:
            return
        n, transitioned = res
        if transitioned:
            await self._notify_owner(
                f"🎮 Сессия {sid} ({row['game_id']}, "
                f"user={row['player1_id']}, bet={row['player1_bet']}) "
                f"не доставлена после {n} попыток (stage={stage}) — "
                f"manual_review. Разбор: /admin game_abort {sid}")

    async def _notify_owner(self, text: str) -> None:
        """Best-effort DM to BOT_OWNER_ID — never breaks recovery."""
        try:
            from config import BOT_OWNER_ID
            if not BOT_OWNER_ID:
                return
            user = self.bot.get_user(BOT_OWNER_ID) \
                or await self.bot.fetch_user(BOT_OWNER_ID)
            await user.send(text)
        except Exception as e:
            logger.warning("game recovery: owner notify failed: %s", e)

    def _build_view(self, row: dict, state: dict):
        from cogs.games.guess_number import (
            GuessNumberView, GuessNumberGuessButton, GuessNumberCancelButton)
        from cogs.games.high_low import HighLowView
        from cogs.games.coin_flip import CoinFlipView
        gid = row["guild_id"]
        uid = row["player1_id"]
        bet = row["player1_bet"]
        sid = row["session_id"]
        if row["game_id"] == "coin_flip":
            view = CoinFlipView(gid, uid, bet, session_id=sid, state=state)
            view.sync_buttons()
            return view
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
