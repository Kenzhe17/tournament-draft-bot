"""Bounded off-loop image work. Never queue unlimited render jobs."""
from __future__ import annotations

import asyncio
from functools import partial
import logging

logger = logging.getLogger(__name__)


class RenderBudget:
    def __init__(self, *, queue_timeout=0.4, render_timeout=2.0):
        self._slots = asyncio.Semaphore(1)
        self.queue_timeout = queue_timeout
        self.render_timeout = render_timeout

    async def run(self, fn, *args, **kwargs):
        try:
            async with asyncio.timeout(self.queue_timeout):
                await self._slots.acquire()
        except TimeoutError:
            return None
        # A thread cannot be interrupted. Hold the slot until its actual
        # completion, even if its caller times out or is cancelled.
        try:
            future = asyncio.get_running_loop().run_in_executor(
                None, partial(fn, *args, **kwargs))
        except BaseException:
            self._slots.release()
            raise

        def finished(f):
            self._slots.release()
            if not f.cancelled():
                f.exception()  # consume late exceptions, no unhandled-future spam

        future.add_done_callback(finished)
        try:
            return await asyncio.wait_for(asyncio.shield(future), self.render_timeout)
        except TimeoutError:
            return None
        except Exception:
            logger.warning('image render failed; using text fallback')
            return None


_budget = RenderBudget()


async def render_blackjack(fn, *args, **kwargs):
    return await _budget.run(fn, *args, **kwargs)


async def render_image(fn, *args, **kwargs):
    """Generic bounded off-loop image render (G2.3 boards)."""
    return await _budget.run(fn, *args, **kwargs)
