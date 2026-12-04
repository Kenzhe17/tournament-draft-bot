"""Draft Logic Freeze — regression gate для Competitive 5.0.

Драфт-логика (PICK_ORDERS, очередь ходов, формирование составов)
не должна меняться визуальным редизайном. Тест прогоняет полный
детерминированный драфт для 8/16/32 и сверяет последовательность
ходов капитанов с PICK_ORDERS и итоговые составы.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.tournament import (
    FormationMode,
    PICK_ORDERS,
    Tournament,
    TournamentPhase,
    TournamentSize,
)


def _mk(size: TournamentSize) -> Tournament:
    t = Tournament(guild_id=1, channel_id=2, size=size,
                   formation_mode=FormationMode.DRAFT)
    n = t.captain_count
    idx = 0
    for circle in range(1, 5):
        players = []
        for _ in range(n):
            name = f"P{idx}"
            players.append(name)
            t.player_user_ids[name] = 1000 + idx
            idx += 1
        t.set_circle_list(circle, players)
    t.captains = list(t.circle1)
    t.is_test = True
    t.shuffle_circles()
    t.start_draft()
    return t


def _expected_sequence(cap_count: int) -> list[tuple[str, int]]:
    """Эталонная последовательность (circle, captain_pos) из
    PICK_ORDERS — независимая от реализации advance_after_pick."""
    seq = []
    for circle in ("2", "3", "4"):
        order = PICK_ORDERS[cap_count][circle]["order"]
        seq.extend((circle, pos) for pos in order)
    return seq


@pytest.mark.parametrize(
    "size",
    [TournamentSize.EIGHT, TournamentSize.SIXTEEN, TournamentSize.THIRTY_TWO],
)
def test_draft_pick_order_parity(size):
    t = _mk(size)
    assert t.phase == TournamentPhase.DRAFT

    seq = []
    guard = 0
    while t.phase == TournamentPhase.DRAFT and guard < 500:
        guard += 1
        pos = t.current_picker_position()
        key = str(t.current_circle)
        avail = t.available.get(key) or []
        if pos is None or not avail:
            break
        seq.append((key, pos))
        t.pick_player(pos, avail[0])
        t.advance_after_pick()

    assert t.phase != TournamentPhase.DRAFT
    assert seq == _expected_sequence(t.captain_count)

    # Составы: captain + 3 пика у каждой команды, без потерь игроков.
    assert len(t.teams) == t.captain_count
    drafted = set()
    for team in t.teams:
        assert team["captain"]
        assert team["circle2"] and team["circle3"] and team["circle4"]
        drafted.update(
            p for p in (team["circle1"], team["circle2"],
                        team["circle3"], team["circle4"]) if p
        )
    assert len(drafted) == int(size.value)
