from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import events_integration as ei  # noqa: E402
import events_status as es  # noqa: E402

REGISTRY_PATH = ROOT / "docs" / "events_integration" / "registry.json"


@pytest.fixture(scope="module")
def registry() -> dict:
    return ei.load_registry(REGISTRY_PATH)


def game_by_id(registry: dict, game_id: str) -> dict:
    return next(g for g in registry["games"] if g["game_id"] == game_id)


def test_registry_is_valid_and_complete(registry: dict) -> None:
    assert ei.validate_registry(registry) == []
    assert len(registry["games"]) == 23
    assert len({g["game_id"] for g in registry["games"]}) == 23
    assert len({g["expected_branch"] for g in registry["games"]}) == 23
    assert not ({g["game_id"] for g in registry["games"]} & set(ei.LEGACY_GAME_IDS))
    assert len(ei.LEGACY_GAME_IDS) + len(registry["games"]) == 35
    assert registry["expected_totals"]["discord_choice_limit"] == 25


def test_special_input_modes_and_durations(registry: dict) -> None:
    cases = {
        "memory_quiz": ("timed_phases", 30),
        "word_chain": ("serial_moves", 45),
        "closest_guess": ("private_guess", 35),
        "true_false": ("button_choice", 30),
    }
    for gid, (mode, duration) in cases.items():
        game = game_by_id(registry, gid)
        assert game["input_mode"] == mode
        assert game["duration_s"] == duration


def test_owned_vs_shared_classification(registry: dict) -> None:
    game = game_by_id(registry, "anime_frame")
    assert ei.classify_change(game, game["spec_path"]) == "owned"
    assert ei.classify_change(game, game["catalog_path"]) == "owned"
    assert ei.classify_change(game, game["media_dir"] + "/manifest.json") == "owned"
    assert ei.classify_change(game, "tests/test_event_anime_frame.py") == "owned"
    assert ei.classify_change(game, "services/event_games.py") == "shared"
    assert ei.classify_change(game, "services/event_types/registry.py") == "shared"
    assert ei.classify_change(game, "cogs/coin_drop.py") == "shared"
    assert ei.classify_change(game, "content/events/other_game.json") == "shared"
    assert ei.classify_change(game, "random_helper.py") == "unknown"


def fake_scan(**overrides):
    scan = {
        "game_id": "anime_frame",
        "session": 1,
        "expected_branch": "feat/event-anime-frame",
        "branch_exists": False,
        "head_sha": None,
        "worktree": None,
        "diff_base": None,
        "committed_files": [],
        "worktree_files": [],
        "changed_files": [],
        "owned_files": [],
        "shared_files": [],
        "unknown_files": [],
        "spec_present": False,
        "catalog": {"required": True, "present": False, "entries": None},
        "tests": [],
        "media_dir_present": False,
        "registry": {
            "title": "t", "category": "c", "duration_s": 30,
            "input_mode": "chat_first_correct", "content_kind": "catalog",
            "media_required": True, "content_target": "x", "pr": None,
            "content_audit": "pending", "runtime_audit": "pending",
            "integration_status": "blocked", "blockers": [],
        },
    }
    scan.update(overrides)
    return scan


def test_game_status_blocked_when_branch_missing() -> None:
    status, blockers = ei.game_status(fake_scan(), {"approved": False})
    assert status == "blocked"
    assert "branch missing" in blockers
    assert "spec missing" in blockers


def test_game_status_waiting_foundation_when_core_ready() -> None:
    scan = fake_scan(
        branch_exists=True,
        head_sha="a" * 40,
        spec_present=True,
        catalog={"required": True, "present": True, "entries": 10},
        tests=["tests/test_event_anime_frame.py"],
        media_dir_present=True,
        registry={
            **fake_scan()["registry"],
            "content_audit": "pass",
            "runtime_audit": "pass",
            "pr": 1,
        },
    )
    status, blockers = ei.game_status(scan, {"approved": False})
    assert status == "pending_foundation"
    assert blockers == []


def test_coordinator_statuses_cover_required_values() -> None:
    assert set(es.STATUS_ORDER) == {
        "NOT_STARTED", "IN_PROGRESS", "WAITING_FOUNDATION", "REVIEW",
        "NEEDS_FIX", "READY", "INTEGRATED", "VERIFIED",
    }
    assert len(es.KNOWN_DEFECTS["memory_quiz"]) >= 8
