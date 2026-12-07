"""Single-process READY recovery and owned background task lifecycle."""
from __future__ import annotations
import asyncio
import logging
from collections.abc import Callable, Coroutine

logger = logging.getLogger(__name__)


class RecoveryTasks:
    def __init__(self):
        self._tasks: dict[str, asyncio.Task] = {}
        self.closing = False
        self.commands_synced = False

    def start(self, name: str, factory: Callable[[], Coroutine]) -> asyncio.Task | None:
        """No await between check and registration. Factories run only once."""
        if self.closing:
            return None
        task = self._tasks.get(name)
        if task is not None and not task.done():
            return task
        task = asyncio.create_task(factory(), name=f"recovery:{name}")
        self._tasks[name] = task
        task.add_done_callback(lambda done: self._finished(name, done))
        return task

    def _finished(self, name: str, task: asyncio.Task) -> None:
        if self._tasks.get(name) is task:
            self._tasks.pop(name, None)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.error("Recovery task %s failed (%s)", name, type(exc).__name__)

    async def ready(self, factory: Callable[[], Coroutine]) -> None:
        task = self.start("ready", factory)
        if task is not None:
            # A cancelled Discord event waiter must not cancel shared recovery.
            await asyncio.shield(task)

    async def close(self) -> None:
        self.closing = True
        current = asyncio.current_task()
        tasks = [t for t in self._tasks.values() if t is not current]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
