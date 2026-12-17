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
