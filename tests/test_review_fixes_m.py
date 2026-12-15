"""Code-review fixes M2/M3/M4: randomizer public card, match
idempotency, deleteall card cleanup."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


# ------------------------------------------------------------------ helpers

def _member(user_id: int, *, admin: bool = False):
    m = MagicMock()
    m.id = user_id
    m.guild_permissions = SimpleNamespace(administrator=admin)
    m.roles = []
    m.mention = f"<@{user_id}>"
    m.display_name = f"u{user_id}"
    return m


def _interaction(user_id: int, *, admin: bool = False):
    i = MagicMock()
    i.user = _member(user_id, admin=admin)
    i.user.id = user_id
    i.guild = MagicMock()
    i.guild.id = 1
    i.guild.roles = []
    i.guild.get_role = MagicMock(return_value=None)
    i.guild.get_member = MagicMock(return_value=None)
    i.guild_id = 1
    i.channel_id = 2
    i.response = MagicMock()
    i.response.send_message = AsyncMock()
    i.response.edit_message = AsyncMock()
    i.response.is_done = MagicMock(return_value=False)
    i.response.defer = AsyncMock()
    i.followup = MagicMock()
    i.followup.send = AsyncMock()
    i.client = MagicMock()
    i.client.user = SimpleNamespace(id=999)
    return i


# ------------------------------------------------------------------ M2

@pytest.mark.asyncio
async def test_confirm_updates_public_card_not_ephemeral(tmp_path,
                                                         monkeypatch):
    """_ConfirmButton живёт на ephemeral — карточка обновляется
    через channel_id/message_id, ephemeral получает только note."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    from storage.randomizer_store import RandomizerStore
    import views.randomizer_view as rv
    from views.randomizer_view import _ConfirmButton, _can_manage

    store = RandomizerStore()
    monkeypatch.setattr(rv, "randomizer_store", store)
    st = await store.create(guild_id=1, channel_id=77, organizer_id=9,
                            name="t", teams=2, players=2)
    rid = st["id"]
    for u in (1, 2, 3):
        await store.join(rid, u)
    await store.update(rid, closed=True, message_id=555)

    # Публичная карточка: channel 77 → message 555.
    card_msg = MagicMock()
    card_msg.author = SimpleNamespace(id=999)
    card_msg.edit = AsyncMock()
    channel = MagicMock()
    channel.fetch_message = AsyncMock(return_value=card_msg)
    bot = MagicMock()
    bot.user = SimpleNamespace(id=999)
    bot.get_channel = MagicMock(return_value=channel)
    bot.fetch_channel = AsyncMock(return_value=channel)

    interaction = _interaction(9)  # organizer_id=9
    interaction.client = bot
    # _can_manage: organizer_id совпадает → права есть.
    assert _can_manage(interaction.user, interaction.guild,
                       await store.get(rid))

    btn = _ConfirmButton(rid)
    await btn.callback(interaction)

    # Публичная карточка отредактирована через fetch_message+edit.
    channel.fetch_message.assert_awaited_once_with(555)
    card_msg.edit.assert_awaited_once()
    edit_kwargs = card_msg.edit.await_args.kwargs
    assert "view" in edit_kwargs
    # Ephemeral-сообщение НЕ редактировалось как карточка.
    interaction.response.edit_message.assert_not_called()
    # Ephemeral получил только текстовый note.
    interaction.response.send_message.assert_awaited_once()
    note = interaction.response.send_message.await_args.args[0]
    assert "заверш" in note.lower()

    cur = await store.get(rid)
    assert cur["finished"] is True
    assert cur["teams_result"]

    # Повторное нажатие — без повторного распределения.
    first_teams = cur["teams_result"]
    card_msg.edit.reset_mock()
    await btn.callback(interaction)
    cur2 = await store.get(rid)
    assert cur2["teams_result"] == first_teams
    interaction.response.send_message.assert_awaited()
    assert "уже заверш" in \
        interaction.response.send_message.await_args.args[0].lower()


# ------------------------------------------------------------------ M3

def _winner_button(tournament, match_type="qualifier", match_index=0,
                   team_index=0):
    from views.matches_view import ConfirmFinalWinnerButton
    return ConfirmFinalWinnerButton(
        guild_id=tournament.guild_id, channel_id=tournament.channel_id,
        tournament=tournament, match_type=match_type,
        match_index=match_index, team_index=team_index,
        team_name="Team", match=(0, 1))


class _FakeStore:
    def __init__(self, tournament):
        self.t = tournament
        self.sets = 0

    def get(self, guild_id, channel_id):
        return self.t

    def set(self, tournament):
        self.sets += 1


@pytest.mark.asyncio
async def test_match_idempotent_second_confirm_skipped(monkeypatch):
    """Повторный confirm qualifier не трогает impl вообще."""
    import views.matches_view as mv
    from models.tournament import Tournament, TournamentPhase

    t = Tournament(guild_id=1, channel_id=2)
    t.organizer_id = 9
    t.phase = TournamentPhase.QUALIFIERS
    t.id = "t1"
    mid = "t1_qualifier_0"
    t.processed_elo_matches.add(mid)  # уже подтверждён ранее

    fake = _FakeStore(t)
    monkeypatch.setattr(mv, "store", fake)

    btn = _winner_button(t)
    impl = AsyncMock()
    btn._confirm_impl = impl
    inter = _interaction(9)  # organizer → can_manage_tournament True

    await btn.callback(inter)
    impl.assert_not_called()
    assert fake.sets == 0
    inter.response.send_message.assert_awaited_once()
    assert "уже подтверждён" in \
        inter.response.send_message.await_args.args[0]


@pytest.mark.asyncio
async def test_match_claim_released_on_failure(monkeypatch):
    """Сбой внутри impl снимает claim — повторная попытка возможна,
    но параллельный дубль отсечён маркером."""
    import views.matches_view as mv
    from models.tournament import Tournament, TournamentPhase

    t = Tournament(guild_id=1, channel_id=2)
    t.organizer_id = 9
    t.phase = TournamentPhase.QUALIFIERS
    t.id = "t1"

    fake = _FakeStore(t)
    monkeypatch.setattr(mv, "store", fake)

    btn = _winner_button(t)
    calls = []

    async def flaky(interaction, fresh, match_id):
        calls.append(match_id)
        if len(calls) == 1:
            raise RuntimeError("discord api down")

    btn._confirm_impl = flaky
    inter = _interaction(9)

    with pytest.raises(RuntimeError):
        await btn.callback(inter)
    # Маркер снят — турнир не «завис».
    assert "t1_qualifier_0" not in t.processed_elo_matches

    # Повторный вызов доходит до impl снова.
    await btn.callback(inter)
    assert calls == ["t1_qualifier_0", "t1_qualifier_0"]
    assert "t1_qualifier_0" in t.processed_elo_matches


@pytest.mark.asyncio
async def test_match_claim_blocks_parallel_second(monkeypatch):
    """Пока первый confirm «в полёте», второй видит маркер."""
    import views.matches_view as mv
    from models.tournament import Tournament, TournamentPhase

    t = Tournament(guild_id=1, channel_id=2)
    t.organizer_id = 9
    t.phase = TournamentPhase.QUALIFIERS
    t.id = "t1"

    fake = _FakeStore(t)
    monkeypatch.setattr(mv, "store", fake)

    btn = _winner_button(t)
    entered = []

    async def slow_impl(interaction, fresh, match_id):
        entered.append(match_id)
        # Имитация: второй callback вызывается «параллельно» пока
        # первый ждёт — маркер уже стоит.
        if len(entered) == 1:
            btn2 = _winner_button(t)
            impl2 = AsyncMock()
            btn2._confirm_impl = impl2
            await btn2.callback(_interaction(9))
            impl2.assert_not_called()

    btn._confirm_impl = slow_impl
    await btn.callback(_interaction(9))
    assert entered == ["t1_qualifier_0"]


# ------------------------------------------------------------------ M4

@pytest.mark.asyncio
async def test_deleteall_removes_tournament_cards(monkeypatch):
    import cogs.tournament as ct
    from models.tournament import Tournament, TournamentPhase

    owner_id = 777
    monkeypatch.setattr(ct, "BOT_OWNER_ID", owner_id)

    t1 = Tournament(guild_id=1, channel_id=10)
    t1.id = "ta"
    t1.phase = TournamentPhase.SEMIFINALS
    t1.message_id = 5001
    t2 = Tournament(guild_id=1, channel_id=11)
    t2.id = "tb"
    t2.phase = TournamentPhase.FINAL
    t2.message_id = 5002
    t_done = Tournament(guild_id=1, channel_id=12)
    t_done.id = "tc"
    t_done.phase = TournamentPhase.COMPLETE
    t_done.message_id = 5003

    fake_store = MagicMock()
    fake_store.get_by_guild = MagicMock(return_value=[t1, t2, t_done])
    fake_store.delete = MagicMock()
    monkeypatch.setattr(ct, "store", fake_store)

    msgs = {}
    channels = {}
    for cid, mid in ((10, 5001), (11, 5002), (12, 5003)):
        ch = MagicMock()
        ch.fetch_message = AsyncMock(
            return_value=MagicMock(
                author=MagicMock(id=999), delete=AsyncMock()))
        channels[cid] = ch
        msgs[(cid, mid)] = ch.fetch_message.return_value

    bot = MagicMock()
    bot.user = SimpleNamespace(id=999)
    bot.get_channel = MagicMock(side_effect=lambda cid: channels.get(cid))
    bot.fetch_channel = AsyncMock(side_effect=lambda cid: channels.get(cid))

    cog = ct.TournamentCog(bot)
    inter = _interaction(owner_id)
    inter.guild_id = 1

    await ct.TournamentCog.tournament_deleteall.callback(cog, inter)

    # Удалены карточки только активных турниров, по их channel+message.
    channels[10].fetch_message.assert_awaited_once_with(5001)
    msgs[(10, 5001)].delete.assert_awaited_once()
    channels[11].fetch_message.assert_awaited_once_with(5002)
    msgs[(11, 5002)].delete.assert_awaited_once()
    # Завершённый турнир — карточка НЕ тронута.
    channels[12].fetch_message.assert_not_called()
    # store.delete вызван для двух активных.
    assert fake_store.delete.call_count == 2


@pytest.mark.asyncio
async def test_deleteall_survives_missing_channel_and_message(
        monkeypatch):
    import cogs.tournament as ct
    import discord
    from models.tournament import Tournament, TournamentPhase

    monkeypatch.setattr(ct, "BOT_OWNER_ID", 777)

    t1 = Tournament(guild_id=1, channel_id=10)
    t1.id = "ta"
    t1.phase = TournamentPhase.SEMIFINALS
    t1.message_id = 5001

    fake_store = MagicMock()
    fake_store.get_by_guild = MagicMock(return_value=[t1])
    fake_store.delete = MagicMock()
    monkeypatch.setattr(ct, "store", fake_store)

    bot = MagicMock()
    bot.user = SimpleNamespace(id=999)
    bot.get_channel = MagicMock(return_value=None)
    bot.fetch_channel = AsyncMock(side_effect=discord.NotFound(
        MagicMock(status=404), "channel"))

    cog = ct.TournamentCog(bot)
    inter = _interaction(777)
    inter.guild_id = 1

    await ct.TournamentCog.tournament_deleteall.callback(cog, inter)
    # Канал недоступен — store-запись всё равно удалена.
    fake_store.delete.assert_called_once_with(1, 10)
    inter.followup.send.assert_awaited()

    # NotFound на сообщении — тоже не падает.
    ch = MagicMock()
    ch.fetch_message = AsyncMock(side_effect=discord.NotFound(
        MagicMock(status=404), "message"))
    bot.get_channel = MagicMock(return_value=ch)
    fake_store.delete.reset_mock()
    await ct.TournamentCog.tournament_deleteall.callback(cog, inter)
    fake_store.delete.assert_called_once_with(1, 10)
