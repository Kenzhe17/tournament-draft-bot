"""In-memory rate limiter для AI Chat."""

from __future__ import annotations

import hashlib
import time
from datetime import datetime, timezone
from enum import Enum


class AcquireStatus(str, Enum):
    OK = "ok"
    USER_COOLDOWN = "user_cooldown"
    SERVER_COOLDOWN = "server_cooldown"
    DUPLICATE = "duplicate"
    CONCURRENT = "concurrent"
    DAILY_LIMIT = "daily_limit"


class AIRateLimiter:
    """Cooldowns, duplicate guard, concurrency и дневной счётчик.

    Состояние только в памяти процесса: после рестарта счётчики
    обнуляются, постоянного хранилища сообщений нет.
    """

    def __init__(
        self,
        *,
        user_cooldown: float,
        server_cooldown: float,
        max_concurrent: int,
        duplicate_window: float = 15.0,
        daily_limit: int = 0,
    ) -> None:
        self.user_cooldown = max(0.0, user_cooldown)
        self.server_cooldown = max(0.0, server_cooldown)
        self.max_concurrent = max(1, max_concurrent)
        self.duplicate_window = max(0.0, duplicate_window)
        self.daily_limit = max(0, daily_limit)
        self._user_last: dict[tuple[int, int], float] = {}
        self._server_last: dict[int, float] = {}
        self._duplicates: dict[tuple[int, int], tuple[str, float]] = {}
        self._inflight = 0
        self._day = datetime.now(timezone.utc).date()
        self._day_count = 0

    @staticmethod
    def prompt_hash(prompt: str) -> str:
        normalized = " ".join((prompt or "").lower().split())
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    def _prune(self, now: float) -> None:
        horizon = max(self.user_cooldown, self.duplicate_window, 1.0) + 1.0
        self._user_last = {
            k: v for k, v in self._user_last.items()
            if now - v <= horizon
        }
        self._duplicates = {
            k: v for k, v in self._duplicates.items()
            if now - v[1] <= self.duplicate_window + 1.0
        }
        self._server_last = {
            k: v for k, v in self._server_last.items()
            if now - v <= self.server_cooldown + 1.0
        }

    def try_acquire(
        self,
        *,
        guild_id: int,
        user_id: int,
        prompt: str,
    ) -> AcquireStatus:
        now = time.monotonic()
        self._prune(now)
        today = datetime.now(timezone.utc).date()
        if today != self._day:
            self._day = today
            self._day_count = 0

        user_key = (guild_id, user_id)
        last_user = self._user_last.get(user_key, 0.0)
        if self.user_cooldown and now - last_user < self.user_cooldown:
            return AcquireStatus.USER_COOLDOWN
        last_server = self._server_last.get(guild_id, 0.0)
        if self.server_cooldown and now - last_server < self.server_cooldown:
            return AcquireStatus.SERVER_COOLDOWN

        digest = self.prompt_hash(prompt)
        last_dup = self._duplicates.get(user_key)
        if (
            self.duplicate_window
            and last_dup is not None
            and last_dup[0] == digest
            and now - last_dup[1] < self.duplicate_window
        ):
            return AcquireStatus.DUPLICATE

        if self.daily_limit and self._day_count >= self.daily_limit:
            return AcquireStatus.DAILY_LIMIT
        if self._inflight >= self.max_concurrent:
            return AcquireStatus.CONCURRENT

        self._user_last[user_key] = now
        self._server_last[guild_id] = now
        self._duplicates[user_key] = (digest, now)
        self._inflight += 1
        self._day_count += 1
        return AcquireStatus.OK

    def release(self) -> None:
        self._inflight = max(0, self._inflight - 1)
