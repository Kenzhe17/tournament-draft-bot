"""Regression tests for the approved compact games menu style."""

from pathlib import Path


def test_games_menu_does_not_add_member_avatar_thumbnails():
    """G2.3 game screens stay compact and do not show profile thumbnails."""
    source = (
        Path(__file__).resolve().parents[1] / "views" / "games_view.py"
    ).read_text(encoding="utf-8")

    assert "set_thumbnail(" not in source
