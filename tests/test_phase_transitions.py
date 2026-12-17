"""Переходы фаз турнира: промежуточной фазы «Команды сформированы»
(TEAMS) в штатном потоке нет.

- DRAFT: завершение 4-го круга -> _build_teams + generate_bracket
  -> сразу QUALIFIERS/SEMIFINALS/FINAL.
- RANDOM/BALANCED_SR: «Старт» -> distribute_* + generate_bracket
  -> сразу bracket-фаза.
- TEAMS остаётся только как legacy-значение для старых записей.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.tournament import (
    FormationMode,
    Tournament,
    TournamentPhase,
    TournamentSize,
)

_BRACKET_PHASES = {
    TournamentPhase.QUALIFIERS,
    TournamentPhase.SEMIFINALS,
    TournamentPhase.FINAL,
}


def _draft_ready() -> Tournament:
    t = Tournament(
        guild_id=1, channel_id=2,
        size=TournamentSize.SIXTEEN,
        formation_mode=FormationMode.DRAFT,
        phase=TournamentPhase.DRAFT,
    )
    t.is_test = True
    t.captains = [f"C{i}" for i in range(4)]
    t.captain_order = [0, 1, 2, 3]
    t.picks = {
        str(pos): {
            "2": f"P{pos}a", "3": f"P{pos}b", "4": f"P{pos}c",
        }
        for pos in range(4)
    }
    t.current_circle = 4
    return t


def test_draft_end_goes_straight_to_bracket():
    t = _draft_ready()
    t._advance_circle()
    assert t.phase != TournamentPhase.TEAMS
    assert t.phase in _BRACKET_PHASES
    # 16 игроков -> полуфинал + финал.
    assert t.phase == TournamentPhase.SEMIFINALS
    assert len(t.teams) == 4
    assert all(len(tm["players"]) == 4 for tm in t.teams)


def test_random_start_goes_straight_to_bracket():
    t = Tournament(
        guild_id=1, channel_id=2,
        size=TournamentSize.EIGHT,
        formation_mode=FormationMode.RANDOM,
        phase=TournamentPhase.SETUP,
    )
    t.is_test = True
    t.players_pool = [f"P{i}" for i in range(8)]
    t.player_user_ids = {n: 100 + i for i, n in enumerate(t.players_pool)}
    t.distribute_randomly()
    assert t.phase != TournamentPhase.TEAMS
    assert t.phase in _BRACKET_PHASES
    # 8 игроков -> сразу финал.
    assert t.phase == TournamentPhase.FINAL
    assert len(t.teams) == 2
    assert t.final_teams == [0, 1]


def test_teams_phase_has_no_new_entries():
    """Ни один штатный переход не присваивает phase=TEAMS."""
    t = _draft_ready()
    t._advance_circle()
    assert TournamentPhase.TEAMS not in {
        getattr(t, "phase", None),
    }


def _bracket_phase_for(size: TournamentSize) -> TournamentPhase:
    """Стадия первой фазы сетки по числу команд (size/4)."""
    t = Tournament(
        guild_id=1, channel_id=2, size=size,
        formation_mode=FormationMode.RANDOM,
        phase=TournamentPhase.TEAMS,
    )
    t.is_test = True
    n_teams = int(size.value) // 4
    t.teams = [
        {"captain": f"C{i}", "players": [f"P{i}{j}" for j in range(4)]}
        for i in range(n_teams)
    ]
    t.generate_bracket()
    return t.phase


def test_two_teams_go_straight_to_final():
    assert _bracket_phase_for(TournamentSize.EIGHT) == TournamentPhase.FINAL


def test_four_teams_start_at_semifinal():
    assert _bracket_phase_for(TournamentSize.SIXTEEN) == TournamentPhase.SEMIFINALS


def test_eight_teams_start_at_qualifiers():
    assert _bracket_phase_for(TournamentSize.THIRTY_TWO) == TournamentPhase.QUALIFIERS
