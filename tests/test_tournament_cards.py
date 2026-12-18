"""Турнирные карточки: тег-доступ, единый список, компактные
матчи, кнопка победителя, орг-панель, COMPLETE."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import discord
from models.tournament import (
    FormationMode,
    Tournament,
    TournamentPhase,
    TournamentSize,
)

GUILD = SimpleNamespace(id=1, name="r!z3")


def _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.SETUP,
        size=TournamentSize.SIXTEEN) -> Tournament:
    t = Tournament(guild_id=1, channel_id=2, size=size,
                   formation_mode=mode, phase=phase,
                   organizer_id=555)
    t.id = "1_1700000000001"
    return t


def _fill_random(t: Tournament, n: int) -> None:
    t.players_pool = [f"P{i}" for i in range(n)]


def _fill_draft_reg(t: Tournament) -> None:
    n = t.captain_count
    for c in range(1, 5):
        t.set_circle_list(c, [f"C{c}_{i}" for i in range(n)])


def _fill_teams(t: Tournament, n_teams: int) -> None:
    names = [f"T{i}" for i in range(n_teams * 4)]
    t.captains = names[::4]
    t.teams = []
    for i in range(n_teams):
        roster = names[i * 4:(i * 4) + 4]
        t.teams.append({
            "captain": roster[0],
            "players": roster,
            "circle1": roster[0],
            "circle2": roster[1],
            "circle3": roster[2],
            "circle4": roster[3],
        })
    t.team_names = {}


def _texts(view) -> list[str]:
    """Все TextDisplay.content из LayoutView components."""
    out: list[str] = []

    def walk(node):
        if isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, dict):
            if node.get("type") == 10:
                out.append(str(node.get("content", "")))
            for k in ("components", "items"):
                if k in node:
                    walk(node[k])

    walk(view.to_components())
    return out


# ---------------------------------------------------------------- 1-3

class TestRegistrationCard:
    @pytest.mark.asyncio
    async def test_tag_access_text(self):
        from utils.embeds import build_setup_embed
        t = _mk(mode=FormationMode.RANDOM)
        _fill_random(t, 4)
        embed = await build_setup_embed(t, GUILD)
        assert "Участники, что поставили тег" in embed.description
        assert "даже в закрытые турниры" in embed.description
        assert "могут войти в закрытый турнир при наличии места" \
            not in embed.description

    @pytest.mark.asyncio
    async def test_random_single_list(self):
        """Все игроки — одним списком, без 'продолжение'."""
        from utils.embeds import build_setup_embed
        t = _mk(mode=FormationMode.RANDOM,
                size=TournamentSize.THIRTY_TWO)
        _fill_random(t, 20)
        embed = await build_setup_embed(t, GUILD)
        assert "продолжение" not in embed.description
        assert embed.description.count("**Участники") == 1
        for i in range(20):
            assert f"P{i}" in embed.description

    @pytest.mark.asyncio
    async def test_rules_voting_no_fake_status(self):
        """RULES_VOTING рендерится как регистрация без текста
        про голосование."""
        from utils.embeds import build_embed_for_phase
        t = _mk(mode=FormationMode.DRAFT,
                phase=TournamentPhase.RULES_VOTING)
        _fill_draft_reg(t)
        embed = await build_embed_for_phase(t, GUILD)
        assert "голосован" not in embed.description.lower()


# ---------------------------------------------------------------- 4

class TestDraftSelect:
    def _draft_tournament(self) -> Tournament:
        t = _mk(mode=FormationMode.DRAFT,
                phase=TournamentPhase.DRAFT)
        n = t.captain_count
        for c in range(1, 5):
            t.set_circle_list(c, [f"P{c}_{i}" for i in range(n)])
        t.captains = list(t.circle1)
        t.captain_order = list(range(t.captain_count))
        t.is_test = True
        t.start_draft()
        return t

    def test_select_only_current_circle(self):
        from views.draft_view import build_draft_view
        t = self._draft_tournament()
        view = build_draft_view(t)
        assert view is not None
        select = next(
            item for item in view.children
            if isinstance(item, discord.ui.Select)
        )
        current = set(t.available[str(t.current_circle)])
        values = {opt.value for opt in select.options}
        assert values <= current
        assert values == current

    def test_select_follows_circle_advance(self):
        from views.draft_view import build_draft_view
        t = self._draft_tournament()
        t.current_circle = 3
        view = build_draft_view(t)
        select = next(
            item for item in view.children
            if isinstance(item, discord.ui.Select)
        )
        values = {opt.value for opt in select.options}
        assert values == set(t.available["3"])
        assert not values & set(t.available["2"])

    @pytest.mark.asyncio
    async def test_no_25_limit_text(self):
        from utils.embeds import build_draft_embed
        t = self._draft_tournament()
        embed = await build_draft_embed(t, GUILD)
        assert "Выбор ограничен" not in embed.description
        assert "25 вариантов" not in embed.description


# ---------------------------------------------------------------- 5

class TestAdminPanelButton:
    def test_panel_is_button_not_select(self):
        from views.matches_view import (
            AdminPanelButton, QualifiersView, SemifinalsView,
        )
        from views.final_view import FinalView
        t = _mk(phase=TournamentPhase.QUALIFIERS,
                size=TournamentSize.THIRTY_TWO)
        _fill_teams(t, 8)
        t.qualifier_matches = [(0, 1), (2, 3), (4, 5), (6, 7)]
        t.qualifier_winners = [None] * 4
        t.semifinal_matches = [(0, 2), (4, 6)]
        t.semifinal_winners = [None] * 2
        t.final_teams = [0, 4]

        for view in (
            QualifiersView(1, 2, t.qualifier_matches,
                           t.qualifier_winners, t),
            SemifinalsView(1, 2, t.semifinal_matches,
                           t.semifinal_winners, t),
            FinalView(1, 2, t.final_teams, t),
        ):
            btns = [
                c for c in view.children
                if isinstance(c, AdminPanelButton)
            ]
            assert len(btns) == 1
            assert btns[0].label == "Выбрать победителя"
            assert not any(
                isinstance(c, discord.ui.Select) for c in view.children
            )

    @pytest.mark.asyncio
    async def test_button_denies_without_permissions(self):
        from views.matches_view import AdminPanelButton

        t = _mk(phase=TournamentPhase.QUALIFIERS,
                size=TournamentSize.THIRTY_TWO)
        _fill_teams(t, 8)
        t.qualifier_matches = [(0, 1)]
        t.qualifier_winners = [None]

        btn = AdminPanelButton(1, 2, t, "qualifier")

        sent = []

        class _Resp:
            async def send_message(self, content=None, **kw):
                sent.append((content, kw))

        ix = SimpleNamespace(
            user=SimpleNamespace(
                id=999,
                guild_permissions=SimpleNamespace(administrator=False),
                roles=[],
            ),
            guild=SimpleNamespace(id=1, roles=[]),
            response=_Resp(),
        )
        await btn.callback(ix)
        assert sent and sent[0][1].get("ephemeral") is True


# ---------------------------------------------------------------- 6

class TestOrgPanel:
    def test_roles_new_format(self):
        from views.org_role_view import OrgPanelView, OrgSlotState

        state = OrgSlotState()
        state.guild_id = 1
        view = OrgPanelView(guild=None, state=state)
        text = "\n".join(_texts(view))

        assert "// организаторы" in text
        assert text.startswith("## ")
        assert "< Роли" in text
        assert "получи доступ" not in text
        assert "Выберите свободную роль" not in text
        assert " roles организаторов" not in text
        assert "свободна" in text


# ---------------------------------------------------------------- 7-10

class TestBracketCards:
    def _qualifier_t(self) -> Tournament:
        t = _mk(phase=TournamentPhase.QUALIFIERS,
                size=TournamentSize.THIRTY_TWO)
        _fill_teams(t, 8)
        t.qualifier_matches = [(0, 1), (2, 3), (4, 5), (6, 7)]
        t.qualifier_winners = [None] * 4
        t.semifinal_matches = [(0, 2), (4, 6)]
        t.semifinal_winners = [None] * 2
        t.final_teams = [0, 4]
        return t

    @pytest.mark.asyncio
    async def test_compact_match_format(self):
        from utils.embeds import build_qualifiers_embed
        t = self._qualifier_t()
        embed = await build_qualifiers_embed(t, GUILD)
        d = embed.description
        assert " **Матчи:**" in d
        assert "**1** vs **2**" in d
        assert "**3** vs **4**" in d
        assert "Отбор 1" not in d
        assert "Полуфинал" not in d
        assert "Финал" not in d
        assert "**01**" not in d
        assert "Ожидаются данные" in d

    @pytest.mark.asyncio
    async def test_semifinal_compact(self):
        from utils.embeds import build_semifinals_embed
        t = self._qualifier_t()
        t.phase = TournamentPhase.SEMIFINALS
        embed = await build_semifinals_embed(t, GUILD)
        d = embed.description
        assert "**1** vs **3**" in d  # semifinal_matches (0,2)
        assert "**5** vs **7**" in d  # (4,6)
        assert "Полуфинал 1" not in d

    @pytest.mark.asyncio
    async def test_final_compact(self):
        from utils.embeds import build_final_embed
        t = _mk(phase=TournamentPhase.FINAL, size=TournamentSize.EIGHT)
        _fill_teams(t, 2)
        t.final_teams = [0, 1]
        embed = await build_final_embed(t, GUILD)
        d = embed.description
        assert "**1** vs **2**" in d
        assert "**Финал**" not in d
        assert "**01**" not in d

    @pytest.mark.asyncio
    async def test_room_status_real_state(self):
        """«Комната открыта» только при реальной записи в room_store."""
        from storage.room_store import match_key, room_store
        from utils.embeds import build_qualifiers_embed
        t = self._qualifier_t()
        embed = await build_qualifiers_embed(t, GUILD)
        assert "Комната открыта" not in embed.description
        assert "Ожидаются данные" in embed.description

        room_store.upsert_room(
            t.guild_id, t.channel_id,
            match_key(str(t.id), "qualifier", 0),
            "123456", "pw", 1, tournament_id=str(t.id))
        embed2 = await build_qualifiers_embed(t, GUILD)
        assert "Комната открыта" in embed2.description
        # Остальные матчи без комнат — по-прежнему «Ожидаются данные»
        assert embed2.description.count("Ожидаются данные") == 3

    @pytest.mark.asyncio
    async def test_winner_on_top(self):
        from utils.embeds import build_winner_embed
        t = _mk(phase=TournamentPhase.COMPLETE,
                size=TournamentSize.THIRTY_TWO)
        _fill_teams(t, 8)
        t.winner_team_index = 0
        embed = await build_winner_embed(t, GUILD)
        d = embed.description
        head = d.split("**Список команд:**")[0]
        assert head.startswith("-# 4×4")
        assert "**Победитель:**" in head
        assert head.index("**Победитель:**") < head.index("Организатор")
        assert "4×4" in d and "32 игроков" in d and "8 команд" in d
