"""Minimal Manga v2: оформление карточек + сохранение финальной карточки.

Покрывает:
- карточки без блоков «СТАТУС», без ASCII-прогресс-бара;
- команды отображаются единым форматом «**N** · состав»
  (+ кастомное имя после переименования);
- итоговая карточка: статус, строка «:winner:», общий список
  «КОМАНДЫ» без дублирования победителя;
- завершение турнира НЕ удаляет карточку: release_completed_tournament
  редактирует сообщение в финальную карточку, restore_final_card
  повторно редактирует то же сообщение без дубликатов;
- отмена/удаление — отдельный путь: _perform_tournament_delete
  по-прежнему удаляет карточку, но отклоняет COMPLETE.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import utils.embeds as embeds
from models.tournament import (
    FormationMode,
    RegistrationState,
    Tournament,
    TournamentPhase,
    TournamentSize,
)
from services import tournament_lifecycle as tl


def _guild():
    return SimpleNamespace(id=1)


def _tournament(mode=FormationMode.DRAFT, phase=TournamentPhase.SETUP):
    t = Tournament(
        guild_id=1,
        channel_id=2,
        size=TournamentSize.SIXTEEN,
        formation_mode=mode,
        phase=phase,
    )
    t.organizer_id = 7
    t.registration = RegistrationState.OPEN
    t.is_test = True
    return t


def _fill_teams(t: Tournament) -> None:
    names = [f"P{i}" for i in range(16)]
    t.player_user_ids = {n: 0 for n in names}
    t.captains = names[::4]
    t.teams = [
        {"captain": names[i * 4], "players": names[i * 4:i * 4 + 4]}
        for i in range(4)
    ]


def _embed_text(embed) -> str:
    text = embed.description or ""
    for f in embed.fields:
        text += "\n" + (f.name or "") + "\n" + (f.value or "")
    return text


# ---------------------------------------------------------------------------
# Оформление карточек
# ---------------------------------------------------------------------------


class TestMangaCards:
    @pytest.mark.asyncio
    async def test_setup_no_status_block_no_progress_bar(self):
        t = _tournament()
        t.circle1 = ["A", "B"]
        t.circle2 = ["C", "D", "E"]
        embed = await embeds.build_setup_embed(t, _guild())
        text = _embed_text(embed)
        assert "СТАТУС" not in text
        assert "█" not in text and "░" not in text
        # Карточка регистрации — только необходимое: без author,
        # инфо-блока, счётчиков и статусных строк.
        assert embed.author is None or not embed.author.name
        for banned in ("ИНФОРМАЦИЯ", "Участники:", "Команд:",
                       "Формат:", "регистрация открыта",
                       "ノ райз // турниры"):
            assert banned not in text
        assert "Круг 1" in text and "Круг 2" in text

    @pytest.mark.asyncio
    async def test_random_setup_no_progress_bar(self):
        t = _tournament(mode=FormationMode.RANDOM)
        t.players_pool = ["A", "B", "C"]
        embed = await embeds.build_setup_embed(t, _guild())
        text = _embed_text(embed)
        assert "█" not in text
        assert "УЧАСТНИКИ" in text
        assert "3/16" not in text

    @pytest.mark.asyncio
    async def test_teams_use_numbering(self):
        t = _tournament(phase=TournamentPhase.TEAMS)
        _fill_teams(t)
        embed = await embeds.build_teams_embed(t, _guild())
        text = _embed_text(embed)
        assert "СТАТУС" not in text
        assert "**КОМАНДЫ**" in text
        # Единый формат: «**N** · состав» одной строкой.
        assert "**1** ·" in text and "**4** ·" in text
        assert "Команда" not in text
        # Кастомные имена без переименования не показываются.
        assert "Шторм" not in text

    @pytest.mark.asyncio
    async def test_teams_show_custom_name_only_after_rename(self):
        t = _tournament(phase=TournamentPhase.TEAMS)
        _fill_teams(t)
        t.team_names[0] = "Шторм"
        # Имя записано, но команда не переименовывалась — не показываем.
        embed = await embeds.build_teams_embed(t, _guild())
        assert "Шторм" not in _embed_text(embed)
        t.team_names_changed_teams.add(0)
        embed = await embeds.build_teams_embed(t, _guild())
        text = _embed_text(embed)
        # Номер и имя — раздельные выделения: «**1** · Шторм».
        assert "**1** · Шторм" in text
        assert "**1 · Шторм**" not in text

    @pytest.mark.asyncio
    async def test_bracket_uses_numbering(self):
        t = _tournament(phase=TournamentPhase.SEMIFINALS)
        _fill_teams(t)
        t.semifinal_matches = [(0, 1)]
        embed = await embeds.build_semifinals_embed(t, _guild())
        text = _embed_text(embed)
        assert "СТАТУС" not in text
        assert "**1** vs **2**" in text

    @pytest.mark.asyncio
    async def test_winner_embed_single_team_list(self):
        t = _tournament(phase=TournamentPhase.COMPLETE)
        _fill_teams(t)
        t.winner_team_index = 0
        embed = await embeds.build_winner_embed(t, _guild())
        text = _embed_text(embed)
        assert "СТАТУС" not in text
        assert "ИТОГИ" not in text
        assert "Турнир завершён" in text
        assert "**КОМАНДЫ**" in text
        # Строка победителя отдельным блоком (эмодзи winner:
        # кастомный <:winner:id> или fallback 🏆), все команды
        # в общем списке.
        assert ("🏆" in text or "winner" in text)
        assert " - **1** ·" in text
        for i in range(1, 5):
            assert f"**{i}** ·" in text
        assert "★" not in text
        # Победитель не дублируется отдельным блоком со своим заголовком.
        assert "ПОБЕДИТЕЛЬ\n" not in text

    @pytest.mark.asyncio
    async def test_no_winner_line_before_complete(self):
        """Строка :winner: — только в завершённом турнире."""
        t = _tournament(phase=TournamentPhase.SEMIFINALS)
        _fill_teams(t)
        t.winner_team_index = 0  # даже если поле выставлено раньше
        embed = await embeds.build_semifinals_embed(t, _guild())
        assert ":winner:" not in _embed_text(embed)

        t2 = _tournament(phase=TournamentPhase.COMPLETE)
        _fill_teams(t2)
        # COMPLETE без winner_team_index — без строки победителя.
        embed2 = await embeds.build_winner_embed(t2, _guild())
        assert ":winner:" not in _embed_text(embed2)
        assert "**КОМАНДЫ**" in _embed_text(embed2)

    @pytest.mark.asyncio
    async def test_team_line_single_row_format(self):
        """Команда — одна строка «**N** · имя имя ...»."""
        t = _tournament(phase=TournamentPhase.TEAMS)
        _fill_teams(t)
        embed = await embeds.build_teams_embed(t, _guild())
        text = _embed_text(embed)
        for i, team in enumerate(t.teams, 1):
            line = next(
                ln for ln in text.splitlines()
                if ln.startswith(f"**{i}** ·")
            )
            for name in team["players"]:
                assert name in line


# ---------------------------------------------------------------------------
# Финальная карточка остаётся в канале
# ---------------------------------------------------------------------------


class _FakeMessage:
    def __init__(self, mid: int):
        self.id = mid
        self.edits: list[dict] = []
        self.deleted = 0

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        return self

    async def delete(self):
        self.deleted += 1


class _FakeChannel:
    def __init__(self, cid: int = 2):
        self.id = cid
        self.messages: dict[int, _FakeMessage] = {}

    async def fetch_message(self, mid: int):
        if mid not in self.messages:
            raise RuntimeError("not found")
        return self.messages[mid]


def _real_tournament(phase=TournamentPhase.COMPLETE) -> Tournament:
    t = Tournament(guild_id=1, channel_id=2)
    t.id = "t_done"
    t.message_id = 555
    t.phase = phase
    t.winner_team_index = 0
    return t


class TestFinalCardPersists:
    @pytest.mark.asyncio
    async def test_perform_delete_rejects_complete(self, monkeypatch):
        """Отмена/удаление не трогает завершённый турнир."""
        from cogs.tournament import _perform_tournament_delete

        msg = _FakeMessage(555)
        channel = _FakeChannel()
        channel.messages[555] = msg
        guild = SimpleNamespace(id=1, get_channel=lambda cid: channel)

        store_deleted = []
        import storage.json_store as js
        monkeypatch.setattr(
            js.store, "delete",
            lambda g, c: store_deleted.append((g, c)))

        t = _real_tournament()
        await _perform_tournament_delete(
            SimpleNamespace(), guild, 2, t, actor_user_id=1)

        assert msg.deleted == 0
        assert msg.edits == []
        assert store_deleted == []

    @pytest.mark.asyncio
    async def test_perform_delete_still_works_for_cancel(
            self, monkeypatch):
        """Отмена активного турнира — прежнее поведение: карточка
        удаляется, запись уходит из store."""
        from cogs.tournament import _perform_tournament_delete
        import storage.json_store as js
        import storage.organizer_store as org_mod
        from services import tournament_audit_service as audit_svc

        monkeypatch.setattr(org_mod.organizer_store, "get",
                            lambda *a, **kw: None)
        monkeypatch.setattr(audit_svc, "record",
                            lambda *a, **kw: _noop())
        store_deleted = []
        monkeypatch.setattr(
            js.store, "delete",
            lambda g, c: store_deleted.append((g, c)))

        msg = _FakeMessage(555)
        channel = _FakeChannel()
        channel.messages[555] = msg
        guild = SimpleNamespace(id=1, get_channel=lambda cid: channel)

        t = _real_tournament(phase=TournamentPhase.SETUP)
        await _perform_tournament_delete(
            SimpleNamespace(), guild, 2, t, actor_user_id=1)

        assert msg.deleted == 1
        assert store_deleted == [(1, 2)]

    @pytest.mark.asyncio
    async def test_release_edits_card_never_deletes(self, monkeypatch):
        """release_completed_tournament: edit → архив → store.delete;
        сообщение НЕ удаляется."""
        monkeypatch.setattr(tl.tournament_archive, "archive",
                            lambda t: True)
        store_deleted = []
        monkeypatch.setattr(
            tl.store, "delete",
            lambda g, c: store_deleted.append((g, c)))

        msg = _FakeMessage(555)
        channel = _FakeChannel()
        channel.messages[555] = msg
        guild = SimpleNamespace(id=1)
        guild.get_channel = lambda cid: channel

        async def _fake_card(message, tournament, g):
            message.edits.append({"view": "winner-card"})
            return True
        monkeypatch.setattr(
            tl, "render_final_card_to_message", _fake_card)

        t = _real_tournament()
        ok = await tl.release_completed_tournament(
            guild, t, channel=channel)

        assert ok is True
        assert len(msg.edits) == 1
        assert msg.deleted == 0
        assert store_deleted == [(1, 2)]

    @pytest.mark.asyncio
    async def test_restore_rerender_is_idempotent(self, monkeypatch):
        """Повторное восстановление редактирует то же сообщение —
        без новых сообщений и без удаления."""
        t = _real_tournament()
        entry = {
            "tournament_id": "t_done",
            "guild_id": 1,
            "channel_id": 2,
            "data": t.to_dict(),
        }
        monkeypatch.setattr(tl.tournament_archive, "get",
                            lambda tid: entry)

        msg = _FakeMessage(555)
        channel = _FakeChannel()
        channel.messages[555] = msg
        guild = SimpleNamespace(id=1)
        guild.get_channel = lambda cid: channel
        client = SimpleNamespace(get_guild=lambda gid: guild)

        edited = []

        async def _fake_card(message, tournament, g):
            edited.append(message.id)
            message.edits.append({"view": "winner"})
            return True
        monkeypatch.setattr(
            tl, "render_final_card_to_message", _fake_card)

        assert await tl.restore_final_card("t_done", client=client)
        assert await tl.restore_final_card("t_done", client=client)

        # То же сообщение, два edit — дубликатов нет.
        assert edited == [555, 555]
        assert len(channel.messages) == 1
        assert msg.deleted == 0
        assert len(msg.edits) == 2


async def _noop():
    return None
