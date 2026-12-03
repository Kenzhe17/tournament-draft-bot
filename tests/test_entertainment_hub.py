"""SESSION 17 — Entertainment 3.0: hub-навигация, скрытые игры,
Whoami 2.0 карточка/flow, справка о событиях.

Покрывает §13: hidden/removed game launch denied, hub показывает
только Blackjack/Whoami/события, whoami component-flow,
missing custom emoji fallback.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from storage.games_config import (
    get_all_games,
    get_game_by_id,
)
from views import games_view as gv


def _interaction(user_id=1, guild_id=42, channel_id=10,
                 interaction_type=None):
    state = {"done": False}

    async def _defer(**_kw):
        state["done"] = True

    kwargs = dict(
        user=SimpleNamespace(id=user_id),
        guild_id=guild_id,
        channel_id=channel_id,
        channel=SimpleNamespace(id=channel_id),
        client=SimpleNamespace(get_channel=lambda c: None,
                               fetch_channel=AsyncMock()),
        response=SimpleNamespace(
            send_message=AsyncMock(),
            edit_message=AsyncMock(),
            defer=AsyncMock(side_effect=_defer),
            is_done=Mock(side_effect=lambda: state["done"]),
        ),
        edit_original_response=AsyncMock(),
        followup=SimpleNamespace(send=AsyncMock()),
        delete_original_response=AsyncMock(),
        original_response=AsyncMock(),
    )
    if interaction_type is not None:
        kwargs["type"] = interaction_type
    return SimpleNamespace(**kwargs)


# ------------------------------------------------------------------
# Каталог игр: скрытые/удалённые не запускаются
# ------------------------------------------------------------------

class HiddenGamesTests(unittest.TestCase):
    def test_only_blackjack_is_launchable(self):
        ready = [g.id for g in get_all_games()
                 if gv._launchable(g)]
        assert ready == ["blackjack"]

    def test_removed_and_hidden_games_denied(self):
        for gid in ("guess_number", "high_low", "roulette",
                    "math_quiz", "coin_flip", "dice_roll"):
            game = get_game_by_id(gid)
            if game is None:
                continue  # полностью удалён из каталога — тоже ок
            assert not gv._launchable(game), gid

    def test_no_dev_games_in_any_category(self):
        for cat in ("luck", "quiz", "casino"):
            visible = gv._visible_games(cat)
            assert all(gv._launchable(g) for g in visible)
            assert all(g.status != "dev" for g in visible)


class GameSelectDenialTests(unittest.IsolatedAsyncioTestCase):
    async def test_dev_game_select_sends_ephemeral_denial(self):
        game = get_game_by_id("guess_number")
        assert game is not None and game.status == "dev"
        select = gv.GameSelect([game], user_id=1, guild_id=42,
                               category="luck", page=1)
        select._values = ["guess_number"]
        inter = _interaction()
        await select.callback(inter)
        inter.response.send_message.assert_awaited_once()
        call = inter.response.send_message.await_args
        assert call.kwargs.get("ephemeral") is True
        text = call.kwargs.get("content") or (call.args[0] if call.args else "")
        assert "недоступн" in text

    async def test_unknown_game_select_denied(self):
        select = gv.GameSelect([], user_id=1, guild_id=42,
                               category="luck", page=1)
        select._values = ["nonexistent_game"]
        inter = _interaction()
        await select.callback(inter)
        call = inter.response.send_message.await_args
        assert call.kwargs.get("ephemeral") is True
        text = call.kwargs.get("content") or (call.args[0] if call.args else "")
        assert "не найден" in text


# ------------------------------------------------------------------
# Entertainment Hub: только три раздела
# ------------------------------------------------------------------

class HubStructureTests(unittest.TestCase):
    def test_main_view_has_exactly_three_hub_buttons(self):
        view = gv.GamesMainView(user_id=1, guild_id=42)
        buttons = []
        for item in view.children:
            for node in getattr(item, "children", [item]):
                if isinstance(node, discord.ui.Button):
                    buttons.append(node)
        labels = {b.label for b in buttons}
        assert labels == {"Blackjack 3.0", "Whoami 2.0",
                          "Внезапные события"}
        # Нет select категорий и кнопок скрытых игр
        assert not any(isinstance(i, discord.ui.Select)
                       for i in view.children)
        custom_ids = {b.custom_id for b in buttons}
        assert custom_ids == {"hub_blackjack", "hub_whoami",
                              "hub_events"}

    def test_entertainment_items_only_three(self):
        items = gv.entertainment_items()
        assert [k for k, _t, _d in items] == [
            "blackjack", "whoami", "events"]

    def test_main_embed_lists_three_sections(self):
        user = SimpleNamespace(
            id=1, mention="<@1>",
            display_avatar=SimpleNamespace(url="http://x"))
        embed = gv.main_embed(user, 1234)
        text = embed.description
        assert "Blackjack 3.0" in text
        assert "Whoami" in text
        assert "Внезапные события" in text
        assert "1,234" in text

    def test_events_info_lists_all_twelve_types(self):
        from services.event_games import GAME_DEFS
        embed = gv.events_info_embed()
        text = embed.description
        assert len(GAME_DEFS) == 12
        for d in GAME_DEFS.values():
            assert d["title"] in text


class HubButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_blackjack_button_calls_start_blackjack(self):
        btn = gv.HubBlackjackButton(user_id=1, guild_id=42)
        inter = _interaction()
        with patch("games.blackjack.start_blackjack",
                   new=AsyncMock()) as m:
            await btn.callback(inter)
        m.assert_awaited_once_with(inter)

    async def test_whoami_button_calls_run_whoami(self):
        btn = gv.HubWhoamiButton(user_id=1, guild_id=42)
        inter = _interaction()
        with patch("services.whoami.run_whoami",
                   new=AsyncMock()) as m:
            await btn.callback(inter)
        m.assert_awaited_once_with(inter)

    async def test_events_button_sends_info_ephemeral(self):
        btn = gv.HubEventsButton(user_id=1, guild_id=42)
        inter = _interaction()
        await btn.callback(inter)
        inter.response.send_message.assert_awaited_once()
        kwargs = inter.response.send_message.await_args.kwargs
        assert kwargs.get("ephemeral") is True
        assert "Внезапные события" in kwargs["embed"].title

    async def test_hub_rejects_foreign_user(self):
        view = gv.GamesMainView(user_id=1, guild_id=42)
        inter = _interaction(user_id=999)
        assert await view.interaction_check(inter) is False
        kwargs = inter.response.send_message.await_args.kwargs
        assert kwargs.get("ephemeral") is True

    async def test_hub_rejects_foreign_guild(self):
        """interaction из другого guild → ephemeral-отказ,
        даже если user_id совпадает."""
        view = gv.GamesMainView(user_id=1, guild_id=42)
        inter = _interaction(user_id=1, guild_id=777)
        assert await view.interaction_check(inter) is False
        kwargs = inter.response.send_message.await_args.kwargs
        assert kwargs.get("ephemeral") is True

    async def test_hub_button_rejects_foreign_guild(self):
        btn = gv.HubBlackjackButton(user_id=1, guild_id=42)
        inter = _interaction(user_id=1, guild_id=777)
        assert await btn.interaction_check(inter) is False
        kwargs = inter.response.send_message.await_args.kwargs
        assert kwargs.get("ephemeral") is True


# ------------------------------------------------------------------
# Whoami 2.0: карточка и component-flow
# ------------------------------------------------------------------

class WhoamiCardTests(unittest.TestCase):
    def _entry_spec(self):
        from storage.whoami_catalog import (
            RaritySpec, WhoamiEntry, WhoamiCatalog)
        cat = WhoamiCatalog.load()
        entry = next(e for e in cat.entries if e.rarity == "mythic")
        spec = cat.rarities["mythic"]
        return cat, entry, spec

    def test_card_has_rarity_emoji_and_category(self):
        from cogs.tournament import _whoami_card
        cat, entry, spec = self._entry_spec()
        view = _whoami_card(entry, spec, cat)
        texts = []

        def _walk(item):
            yield item
            for ch in getattr(item, "children", []) or []:
                yield from _walk(ch)

        for item in view.container.children:
            for node in _walk(item):
                c = getattr(node, "content", None)
                if c:
                    texts.append(str(c))
        blob = "\n".join(texts)
        assert "КТО Я?" in blob
        assert spec.label in blob
        assert "0.5%" in blob
        # категория коллекции показана
        assert "коллекция" in blob
        # accent_color = цвет редкости
        assert view.container.accent_color == spec.color

    def test_card_survives_missing_custom_emoji(self):
        """Отсутствующий custom emoji → Unicode-fallback, карточка
        строится без исключений."""
        from cogs.tournament import _whoami_card
        cat, entry, spec = self._entry_spec()
        with patch("utils.design.emojis.rz_em",
                   side_effect=Exception("no emoji")):
            # _whoami_rarity_emoji ловит исключение сам — но
            # проверим и прямой fallback путь
            view = _whoami_card(entry, spec, cat)
        assert view is not None


class WhoamiComponentFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_component_flow_uses_ephemeral_defer_and_public_followup(self):
        """Кнопка хаба: defer(ephemeral) + публичный followup.send —
        @original ephemeral-меню не редактируется."""
        from services import whoami as ws
        from storage.whoami_catalog import get_catalog

        catalog = get_catalog()
        entry = catalog.entries[0]
        claimed_at = __import__("datetime").datetime.now()

        inter = _interaction(
            interaction_type=discord.InteractionType.component)

        with patch("storage.whoami_store.recent_history",
                          new=AsyncMock(return_value=[])), \
             patch("storage.whoami_store.claim_and_record",
                          new=AsyncMock(
                              return_value={"claimed_at": claimed_at})), \
             patch.object(ws, "_whoami_squad_line",
                          new=AsyncMock(return_value="")):
            await ws.run_whoami(inter)

        # ephemeral defer, НЕ публичный thinking
        inter.response.defer.assert_awaited_once()
        defer_kwargs = inter.response.defer.await_args.kwargs
        assert defer_kwargs.get("ephemeral") is True
        # карточка — публичный followup, @original не тронут
        inter.followup.send.assert_awaited_once()
        send_kwargs = inter.followup.send.await_args.kwargs
        assert "view" in send_kwargs
        inter.edit_original_response.assert_not_awaited()

    async def test_component_cooldown_notice_is_ephemeral(self):
        from services import whoami as ws
        from datetime import datetime, timedelta, timezone

        until = datetime.now(timezone.utc) + timedelta(hours=2)
        inter = _interaction(
            interaction_type=discord.InteractionType.component)
        with patch("storage.whoami_store.recent_history",
                          new=AsyncMock(return_value=[])), \
             patch("storage.whoami_store.claim_and_record",
                          new=AsyncMock(
                              return_value={"cooldown_until": until})):
            await ws.run_whoami(inter)
        inter.followup.send.assert_awaited_once()
        kwargs = inter.followup.send.await_args.kwargs
        assert kwargs.get("ephemeral") is True
        assert "уже узнали" in kwargs["content"]

    async def test_slash_flow_edits_original_response(self):
        """Slash /whoami: публичный defer + edit_original_response."""
        from services import whoami as ws

        claimed_at = __import__("datetime").datetime.now()
        inter = _interaction()  # type=None → не component
        with patch("storage.whoami_store.recent_history",
                          new=AsyncMock(return_value=[])), \
             patch("storage.whoami_store.claim_and_record",
                          new=AsyncMock(
                              return_value={"claimed_at": claimed_at})), \
             patch.object(ws, "_whoami_squad_line",
                          new=AsyncMock(return_value="")):
            await ws.run_whoami(inter)
        inter.response.defer.assert_awaited_once()
        assert not inter.response.defer.await_args.kwargs.get(
            "ephemeral")
        inter.edit_original_response.assert_awaited_once()
        inter.followup.send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
