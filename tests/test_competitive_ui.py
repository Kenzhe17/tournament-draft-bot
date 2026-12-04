"""Competitive 5.0 UI invariants.

Проверяет только presentation-контракты: реальные поля данных,
компактные заголовки, отсутствие выдуманных показателей и
сохранение единой карточки у Ultimatum.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.br_tournament import BRTournament, BRFormat, BRTournamentPhase
from models.tournament import (
    FormationMode,
    RegistrationState,
    Tournament,
    TournamentPhase,
    TournamentSize,
)
from ultimatum.bracket import Format as UltFormat
from ultimatum.store import UltEntrant, UltTournament
from utils import embeds as embeds_mod
from views import br_view, ultimatum_view


@pytest.fixture(autouse=True)
def _no_external_stats(monkeypatch):
    async def _get_many(guild_id, user_ids):
        return {}

    async def _odds(match_id):
        return None

    monkeypatch.setattr(
        embeds_mod.player_stats_store, "get_many", _get_many, raising=False
    )
    monkeypatch.setattr(
        embeds_mod.bet_store, "get_current_odds_sync", _odds, raising=False
    )


def _guild():
    return SimpleNamespace(id=1)


def _classic(**kwargs) -> Tournament:
    t = Tournament(guild_id=1, channel_id=2, **kwargs)
    t.organizer_id = 10
    return t


@pytest.mark.asyncio
async def test_classic_setup_card_is_compact_and_uses_real_registration():
    t = _classic()
    t.phase = TournamentPhase.SETUP
    t.size = TournamentSize.EIGHT
    t.formation_mode = FormationMode.RANDOM
    t.registration = RegistrationState.OPEN
    t.players_pool = ["Alpha", "Beta"]

    embed = await embeds_mod.build_setup_embed(t, _guild())

    assert embed.title == "CLASSIC CLASH SQUAD — 8 · Открыто"
    assert "Формат: Classic Clash Squad" in embed.description
    assert "Регистрация: 2/8" in embed.description
    assert "Alpha" in embed.description and "Beta" in embed.description


@pytest.mark.asyncio
async def test_classic_qualifier_card_shows_only_real_kd():
    t = _classic()
    t.phase = TournamentPhase.QUALIFIERS
    t.size = TournamentSize.EIGHT
    t.formation_mode = FormationMode.DRAFT
    t.teams = [
        {"captain": "CapA", "circle1": "CapA", "circle2": "A2", "circle3": "A3", "circle4": "A4"},
        {"captain": "CapB", "circle1": "CapB", "circle2": "B2", "circle3": "B3", "circle4": "B4"},
    ]
    t.team_names = {0: "Alpha", 1: "Beta"}
    t.qualifier_matches = [(0, 1)]
    t.qualifier_winners = [None]
    t.temp_match_stats = {
        f"{t.id}_qualifier_0": {
            "CapA": {"kills": 7, "deaths": 4},
            "A2": {"kills": 3, "deaths": 6},
            "CapB": {"kills": 5, "deaths": 5},
            "B2": {"kills": 1, "deaths": 8},
        }
    }

    embed = await embeds_mod.build_qualifiers_embed(t, _guild())

    assert embed.title == "CLASSIC CLASH SQUAD — Отбор"
    assert "**Alpha** vs **Beta**" in embed.description
    assert "K/D" in embed.description
    assert "7/4" in embed.description and "1/8" in embed.description
    for forbidden in ("DMG", "Damage", "Assists", "ADR", "7:5"):
        assert forbidden not in embed.description


@pytest.mark.asyncio
async def test_classic_final_card_is_historical_and_compact():
    t = _classic()
    t.phase = TournamentPhase.COMPLETE
    t.size = TournamentSize.EIGHT
    t.formation_mode = FormationMode.DRAFT
    t.winner_team_index = 0
    t.teams = [
        {"captain": "CapA", "circle1": "CapA", "circle2": "A2", "circle3": "A3", "circle4": "A4"},
        {"captain": "CapB", "circle1": "CapB", "circle2": "B2", "circle3": "B3", "circle4": "B4"},
    ]
    t.team_names = {0: "Alpha", 1: "Beta"}
    t.temp_match_stats = {
        f"{t.id}_final_0": {
            "CapA": {"kills": 9, "deaths": 3},
            "A2": {"kills": 4, "deaths": 5},
            "CapB": {"kills": 2, "deaths": 7},
            "B2": {"kills": 6, "deaths": 4},
        }
    }

    embed = await embeds_mod.build_winner_embed(t, _guild())

    assert embed.title == "CLASSIC CLASH SQUAD — Победитель"
    assert "**Alpha**" in embed.description
    assert "**Капитан:** CapA" in embed.description
    assert "Best K/D" in embed.description
    assert "9/3" in embed.description
    for forbidden in ("Best AVG", "Лудик", "DMG", "Assists", "ADR"):
        assert forbidden not in embed.description


def test_br_public_card_uses_competitive_tokens_and_real_counter():
    t = BRTournament(
        id="br1",
        guild_id=1,
        channel_id=2,
        format=BRFormat.SOLO,
        phase=BRTournamentPhase.REGISTRATION,
        map_count=3,
        organizer_id=10,
    )

    embed = br_view.public_embed(t)

    assert "BATTLE ROYALE CUP — Solo · Индивидуально · Регистрация" in embed.title
    assert "Участие:" in embed.description
    assert embed.color.value == 0xB9A2DB


def test_ultimatum_main_card_covers_lifecycle_and_completed_table():
    t = UltTournament(
        id="ult1",
        format=UltFormat.SOLO,
        guild_id=1,
        name="УЛЬТИМАТУМ — СОЛО #test",
        status="COMPLETED",
        channel_id=2,
        message_id=55,
        champion_entrant_id=1,
    )
    entrants = [
        UltEntrant(1, "ult1", 1, [101], ["Champion"], wins=7, losses=0, final_place=1),
        UltEntrant(2, "ult1", 2, [102], ["Runner"], wins=5, losses=2, final_place=2),
    ]

    view = ultimatum_view.build_registration_view(t, entrants, [])
    texts = [
        getattr(item, "content", "")
        for item in view.container.children
        if hasattr(item, "content")
    ]
    joined = "\n".join(texts)

    assert "УЛЬТИМАТУМ — СОЛО #test" in texts[0]
    assert "**Чемпион:** Champion" in joined
    assert "7:0" in joined and "5:2" in joined
    assert "1 место" in joined and "2 место" in joined
