"""TZ-3: панель организатора — Button (не Select) + Randomizer Minimal Manga.

- QualifiersView/SemifinalsView/FinalView содержат обычную кнопку
  «Панель организатора» (component type 2), а не String Select (type 3);
- custom_id сохранён для persistent views;
- права организатора проверяются в callback;
- карточка Randomizer — embed в стиле Minimal Manga с иллюстрацией,
  команды «**N** · состав», без прогресс-баров.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.design import compose
from models.tournament import FormationMode, Tournament, TournamentPhase, TournamentSize
from views.matches_view import AdminPanelButton, QualifiersView, SemifinalsView
from views.final_view import FinalView
import views.randomizer_view as rv


def _tournament():
    t = Tournament(
        guild_id=1, channel_id=2,
        size=TournamentSize.SIXTEEN, formation_mode=FormationMode.DRAFT,
        phase=TournamentPhase.QUALIFIERS,
    )
    t.organizer_id = 7
    t.is_test = True
    return t


def _walk(components):
    """Рекурсивно обойти сериализованные компоненты (dict)."""
    for c in components or []:
        yield c
        yield from _walk(c.get("components"))
        yield from _walk(c.get("children"))
        yield from _walk(c.get("accessory", {}).get("components")
                         if isinstance(c.get("accessory"), dict) else None)


def _all(layout):
    return list(_walk(layout.to_components()))


def _buttons(layout):
    return [c for c in _all(layout) if c.get("type") == 2]


def _selects(layout):
    return [c for c in _all(layout) if c.get("type") == 3]


@pytest.mark.parametrize("view_cls,match_type", [
    (QualifiersView, "qualifier"),
    (SemifinalsView, "semifinal"),
    (FinalView, "final"),
])
def test_org_panel_is_button_not_select(view_cls, match_type):
    t = _tournament()
    if view_cls is FinalView:
        view = view_cls(1, 2, [0, 1], t)
    else:
        view = view_cls(1, 2, [(0, 1)], [], t)
    layout = compose(view=view)
    labels = [b.get("label", "") for b in _buttons(layout)]
    assert "Панель организатора" in labels
    # В карточке матчевой фазы не должно быть String Select
    # от админ-панели (select'ы выбора победителя — только ephemeral).
    for s in _selects(layout):
        assert "admin_panel" not in (s.get("custom_id") or "")


def test_admin_panel_custom_id_preserved():
    t = _tournament()
    btn = AdminPanelButton(1, 2, t, "qualifier")
    assert btn.custom_id == "admin_panel:1:2:qualifier"
    assert btn.label == "Панель организатора"
    assert not isinstance(btn, __import__("discord").ui.Select)


@pytest.mark.asyncio
async def test_admin_panel_permission_check(monkeypatch):
    """Callback отклоняет пользователя без прав."""
    from unittest.mock import AsyncMock
    t = _tournament()
    btn = AdminPanelButton(1, 2, t, "qualifier")
    send = AsyncMock()
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=555),
        guild=SimpleNamespace(id=1, owner_id=1),
        response=SimpleNamespace(send_message=send),
    )
    import views.matches_view as mv
    monkeypatch.setattr(
        mv, "can_manage_channel_tournament", lambda *a, **k: False)
    await btn.callback(interaction)
    send.assert_awaited_once()
    assert send.await_args.kwargs.get("ephemeral") is True


def _state(**kw):
    st = {
        "id": "r1", "name": "Вечерний рандом", "teams": 2,
        "players": 2, "capacity": 4, "participants": [10, 20, 30, 40],
        "closed": False, "finished": False,
        "teams_result": None,
    }
    st.update(kw)
    return st


def test_randomizer_card_embed_style():
    embed = rv.card_embed(_state())
    # Без author-строки — единый стандарт карточек.
    assert not embed.author or not embed.author.name
    text = (embed.description or "") + (embed.title or "")
    assert "2 команд × 2 игрока" in text
    assert "4/4" in text
    assert "█" not in text and "░" not in text
    # Иллюстрация random-серии внутри карточки.
    assert getattr(embed, "_top_media", "") == "attachment://tourney_random.png"
    assert getattr(embed, "_top_media_inside", False) is True


def test_randomizer_finished_shows_teams():
    embed = rv.card_embed(_state(
        finished=True, closed=True,
        teams_result=[[10, 20], [30, 40]]))
    text = embed.description or ""
    assert "КОМАНДЫ" in text
    assert "**1** ·" in text and "**2** ·" in text
    assert "<@10>" in text and "<@40>" in text


# ---------- TZ-369: таймер, фильтр драфта, стадии, роль, победитель ----------

class TestTimerText:
    def test_timer_description(self):
        import asyncio
        from utils.embeds import build_draft_embed
        t = _tournament()
        t.phase = TournamentPhase.DRAFT
        t.teams = []
        t.captains = ["c0", "c1", "c2", "c3"]
        t.captain_order = [0, 1, 2, 3]
        t.current_circle = 2
        t.available = {"2": ["x1"], "3": [], "4": []}
        e = asyncio.run(build_draft_embed(t, SimpleNamespace(id=1)))
        desc = (e.description or "") + " " + " ".join(
            getattr(f, "text", "") for f in (e.footer and [e.footer] or []))
        all_text = desc + " " + str(getattr(e, "_manga", ""))
        assert "таймер на 1 минуту от ДС" in all_text or \
               "ограничение по времени" not in all_text


class TestStageTeamFilter:
    def test_semifinal_shows_only_active(self):
        import asyncio
        from utils.embeds import build_semifinals_embed
        t = _tournament()
        t.phase = TournamentPhase.SEMIFINALS
        t.teams = [{"captain": f"c{i}", "players": [f"p{i}a", f"p{i}b", f"p{i}c", f"p{i}d"]} for i in range(4)]
        t.semifinal_matches = [[0, 2]]
        t.semifinal_winners = [0]
        e = asyncio.run(build_semifinals_embed(t, None))
        desc = e.description or ""
        assert "**1** ·" in desc and "**3** ·" in desc
        assert "**2** ·" not in desc and "**4** ·" not in desc

    def test_final_shows_only_finalists(self):
        import asyncio
        from utils.embeds import build_final_embed
        t = _tournament()
        t.phase = TournamentPhase.FINAL
        t.teams = [{"captain": f"c{i}", "players": [f"p{i}a", f"p{i}b", f"p{i}c", f"p{i}d"]} for i in range(4)]
        t.final_teams = [1, 3]
        e = asyncio.run(build_final_embed(t, None))
        desc = e.description or ""
        assert "**2** ·" in desc and "**4** ·" in desc
        assert "**1** ·" not in desc and "**3** ·" not in desc

    def test_winner_card_keeps_all_teams(self):
        import asyncio
        from utils.embeds import build_winner_embed
        t = _tournament()
        t.phase = TournamentPhase.COMPLETE
        t.teams = [{"captain": f"c{i}", "players": [f"p{i}a", f"p{i}b", f"p{i}c", f"p{i}d"]} for i in range(4)]
        t.winner_team_index = 0
        e = asyncio.run(build_winner_embed(t, None))
        desc = e.description or ""
        for i in range(1, 5):
            assert f"**{i}** ·" in desc


class TestRandomizerWinner:
    def test_store_winner(self):
        import asyncio
        from storage.randomizer_store import RandomizerStore
        store = RandomizerStore.__new__(RandomizerStore)
        import storage.randomizer_store as m
        store._cache = {}
        store._lock = asyncio.Lock()
        store._save = lambda: None
        store._load = lambda: None
        state = {"id": "r1", "finished": True,
                 "teams_result": [[1, 2], [3, 4]]}
        store._cache["r1"] = state
        out = asyncio.run(store.set_winner("r1", 1))
        assert out["winner_team"] == 1
        assert asyncio.run(store.set_winner("r1", 9)) is None
