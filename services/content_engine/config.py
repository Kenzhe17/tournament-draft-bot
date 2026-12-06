"""Auto Content Engine configuration."""
from __future__ import annotations

import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo

TARGET_GAMES = (
    "anime_frame",
    "movie_frame",
    "cartoon_frame",
    "plot_guess",
    "character_guess",
    "emoji_quiz",
)

SCHEDULE_TZ = ZoneInfo("Asia/Almaty")
SCHEDULE_TIME = "04:00"
RUNS_PER_DAY = 2
BATCH_PER_RUN = 15
DAILY_TARGET_PER_GAME = RUNS_PER_DAY * BATCH_PER_RUN  # 30
RESERVE_DAYS = 7
NO_REPEAT_DAYS = 30
DIFFICULTY_WEIGHTS = {"easy": 60, "medium": 30, "hard": 10}
MIN_PUBLISH_PER_GAME = 15
MAX_COST_USD_PER_DAY = float(os.getenv("CONTENT_ENGINE_MAX_COST_USD", "5"))
ALLOW_FIXTURE_MEDIA = os.getenv(
    "CONTENT_ENGINE_ALLOW_FIXTURE_MEDIA", "0") == "1"
PROVIDER = os.getenv("CONTENT_ENGINE_PROVIDER", "bundled_facts")


@dataclass(frozen=True)
class EngineConfig:
    games: tuple[str, ...] = TARGET_GAMES
    runs_per_day: int = RUNS_PER_DAY
    batch_per_run: int = BATCH_PER_RUN
    daily_target_per_game: int = DAILY_TARGET_PER_GAME
    reserve_days: int = RESERVE_DAYS
    no_repeat_days: int = NO_REPEAT_DAYS
    difficulty_weights: dict[str, int] = None  # type: ignore[assignment]
    min_publish_per_game: int = MIN_PUBLISH_PER_GAME
    max_cost_usd_per_day: float = MAX_COST_USD_PER_DAY
    allow_fixture_media: bool = ALLOW_FIXTURE_MEDIA
    provider: str = PROVIDER

    def __post_init__(self):
        if self.difficulty_weights is None:
            object.__setattr__(self, "difficulty_weights",
                               dict(DIFFICULTY_WEIGHTS))


DEFAULT_CONFIG = EngineConfig()
