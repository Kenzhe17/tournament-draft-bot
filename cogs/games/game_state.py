"""Shared game state cleanup across mini-games.

Session 10 (Refactoring 5.0): coin flip / dice roll removed; the
remaining games keep per-cog locks that expire with their views.
"""

import logging

logger = logging.getLogger(__name__)


def clear_user_games(user_id: int) -> None:
    """Clear all active games for a user when thread is deleted."""
    logger.info(f"Game sessions for user {user_id} will be cleared with thread deletion")
