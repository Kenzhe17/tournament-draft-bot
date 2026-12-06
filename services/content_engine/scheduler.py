"""Daily scheduler for Auto Content Engine (04:00 Asia/Almaty)."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from typing import Any

from .config import SCHEDULE_TZ
from .engine import ContentEngine

logger = logging.getLogger(__name__)


def _next_run(now: datetime, hour: int = 4, minute: int = 0) -> datetime:
    target = now.replace(hour=hour, minute=minute, second=0,
                         microsecond=0, tzinfo=SCHEDULE_TZ)
    if now >= target:
        target += timedelta(days=1)
    return target


async def run_forever(engine: ContentEngine | None = None, *,
                      hour: int = 4, minute: int = 0,
                      dry_run: bool = False) -> None:
    """Бесконечный цикл ежедневного запуска. Идемпотентность — внутри
    ContentEngine.run_daily (content_engine_runs run_key)."""
    engine = engine or ContentEngine()
    while True:
        now = datetime.now(SCHEDULE_TZ)
        nxt = _next_run(now, hour=hour, minute=minute)
        wait = max(1.0, (nxt - now).total_seconds())
        logger.info("content engine next run at %s (sleep %.0fs)",
                    nxt.isoformat(), wait)
        await asyncio.sleep(wait)
        try:
            res = await engine.run_daily(dry_run=dry_run)
            logger.info("content engine daily result: %s",
                        {k: v.get("status") for k, v in
                         res.get("games", {}).items()})
        except Exception:
            logger.exception("content engine daily run failed")


async def run_once(engine: ContentEngine | None = None, *,
                   run_date=None, dry_run: bool = False) -> dict[str, Any]:
    engine = engine or ContentEngine()
    return await engine.run_daily(run_date=run_date, dry_run=dry_run)
