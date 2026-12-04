"""P1: дедупликация update_tournament_message.

Проверяет:
- повторный апдейт без изменений НЕ делает message.edit;
- изменение контента → edit выполняется;
- кэшированный Message.edit без fetch_message;
- NotFound инвалидирует кэш;
- announce_phase_matches вызывается на каждый апдейт.
"""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

# Корневой bot.py — точка входа (Dockerfile: python bot.py);
# пакет bot/ — legacy, поэтому грузим файл напрямую.
_spec = importlib.util.spec_from_file_location(
    "root_bot", Path(__file__).resolve().parent.parent / "bot.py"
)
bot_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bot_module)


def _guild():
    return SimpleNamespace(id=1)


def _tournament():
    return SimpleNamespace(
        id="t1", guild_id=1, channel_id=2, message_id=42,
        phase="SETUP",
    )


class _FakeMessage:
    def __init__(self, channel, mid=42):
        self.channel = channel
        self.id = mid
        self.edits = []
        self._n = 0

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        self._n += 1
        return self


class _FakeChannel:
    def __init__(self, mid=42):
        self.id = 2
        self.fetches = 0
        self.sends = []
        self.message = _FakeMessage(self, mid)
        self._mid = mid
        self._next_send_id = 1000
        self.fail_next_edit = False

    async def fetch_message(self, mid):
        self.fetches += 1
        if mid == self.message.id:
            return self.message
        for sent in self.sends:
            if sent.id == mid:
                return sent
        raise bot_module.discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "msg"
        )

    async def send(self, **kwargs):
        self._next_send_id += 1
        msg = _FakeMessage(self, self._next_send_id)
        self.sends.append(msg)
        return msg


def _make_bot(monkeypatch, embed_desc="v1"):
    bot = object.__new__(bot_module.TournamentBot)
    bot._registered_view_keys = set()
    bot._register_view = lambda view: None
    bot.build_view_for_tournament = lambda t, **kw: SimpleNamespace(
        children=[SimpleNamespace(
            custom_id="btn", label="OK", disabled=False,
            style=None, emoji=None, content="", placeholder="",
            value="", title="", description="",
        )]
    )

    async def _embed(t, guild):
        return SimpleNamespace(
            to_dict=lambda: {"description": embed_desc, "title": "T"}
        )

    def _compose(embed, view):
        return SimpleNamespace(children=[])

    monkeypatch.setattr(bot_module, "build_embed_for_phase", _embed)
    monkeypatch.setattr(bot_module, "compose", _compose)
    return bot


@pytest.fixture(autouse=True)
def _clean_caches():
    bot_module._EDIT_CACHE.clear()
    bot_module._EDIT_LOCKS.clear()
    yield
    bot_module._EDIT_CACHE.clear()
    bot_module._EDIT_LOCKS.clear()


class TestUpdateDedup:
    @pytest.mark.asyncio
    async def test_second_identical_update_skips_edit(
        self, monkeypatch
    ):
        announces = []

        async def _announce(t, g, b):
            announces.append(1)

        import services.match_announcer as ma
        monkeypatch.setattr(ma, "announce_phase_matches", _announce)

        bot = _make_bot(monkeypatch)
        guild = _guild()
        channel = _FakeChannel()
        guild.get_channel = lambda cid: channel
        t = _tournament()

        await bot.update_tournament_message(guild, t)
        await bot.update_tournament_message(guild, t)
        await bot.update_tournament_message(guild, t)

        # 3 апдейта → 1 fetch + 1 edit (остальные — sig совпал).
        assert channel.fetches == 1
        assert len(channel.message.edits) == 1
        # Анонс — на каждый апдейт (идемпотентность внутри него).
        assert len(announces) == 3

    @pytest.mark.asyncio
    async def test_changed_content_triggers_edit(self, monkeypatch):
        import services.match_announcer as ma

        async def _announce(t, g, b):
            return None

        monkeypatch.setattr(ma, "announce_phase_matches", _announce)

        state = {"desc": "v1"}
        bot = object.__new__(bot_module.TournamentBot)
        bot._registered_view_keys = set()
        bot._register_view = lambda view: None
        bot.build_view_for_tournament = lambda t, **kw: SimpleNamespace(
            children=[]
        )

        async def _embed(t, guild):
            return SimpleNamespace(
                to_dict=lambda: {"description": state["desc"]}
            )

        monkeypatch.setattr(bot_module, "build_embed_for_phase", _embed)
        monkeypatch.setattr(
            bot_module, "compose", lambda e, v: SimpleNamespace(children=[])
        )

        guild = _guild()
        channel = _FakeChannel()
        guild.get_channel = lambda cid: channel
        t = _tournament()

        await bot.update_tournament_message(guild, t)
        assert len(channel.message.edits) == 1

        # Без изменений — пропуск.
        await bot.update_tournament_message(guild, t)
        assert len(channel.message.edits) == 1

        # Изменился контент (новый pick/фаза/статус) — edit снова.
        state["desc"] = "v2"
        await bot.update_tournament_message(guild, t)
        assert len(channel.message.edits) == 2
        # fetch_message не вызывался повторно — Message кэширован.
        assert channel.fetches == 1

    @pytest.mark.asyncio
    async def test_notfound_invalidates_cache(self, monkeypatch):
        import services.match_announcer as ma

        async def _announce(t, g, b):
            return None

        monkeypatch.setattr(ma, "announce_phase_matches", _announce)
        saved = []
        monkeypatch.setattr(
            bot_module, "store",
            SimpleNamespace(set=lambda t: saved.append(t)),
        )
        bot = _make_bot(monkeypatch)

        guild = _guild()
        channel = _FakeChannel()
        guild.get_channel = lambda cid: channel
        t = _tournament()

        await bot.update_tournament_message(guild, t)
        assert len(channel.message.edits) == 1

        # Сообщение «удалено» — edit бросает NotFound → подтверждённый
        # 404: карточка пересоздаётся и message_id перепривязывается.
        async def _nf(**kw):
            raise bot_module.discord.NotFound(
                SimpleNamespace(status=404, reason="Not Found"), "msg"
            )

        channel.message.edit = _nf
        async def _embed2(t, guild):
            return SimpleNamespace(
                to_dict=lambda: {"description": "v2"}
            )

        monkeypatch.setattr(bot_module, "build_embed_for_phase", _embed2)
        ok = await bot.update_tournament_message(guild, t)

        assert ok is True
        assert len(channel.sends) == 1
        assert t.message_id == channel.sends[0].id
        assert saved == [t]
        new_key = f"1:2:{t.id}:{t.message_id}"
        assert new_key in bot_module._EDIT_CACHE
        assert f"1:2:{t.id}:42" not in bot_module._EDIT_CACHE

    @pytest.mark.asyncio
    async def test_fetch_notfound_repairs_binding(self, monkeypatch):
        """fetch_message → NotFound: замена + persist, без edit."""
        import services.match_announcer as ma

        async def _announce(t, g, b):
            return None

        monkeypatch.setattr(ma, "announce_phase_matches", _announce)
        saved = []
        monkeypatch.setattr(
            bot_module, "store",
            SimpleNamespace(set=lambda t: saved.append(t)),
        )
        bot = _make_bot(monkeypatch)

        guild = _guild()
        channel = _FakeChannel(mid=999)  # fetch всегда 404
        guild.get_channel = lambda cid: channel
        t = _tournament()

        ok = await bot.update_tournament_message(guild, t)

        assert ok is True
        assert channel.fetches == 1
        assert len(channel.sends) == 1
        assert t.message_id == channel.sends[0].id
        assert saved == [t]
        # Старая карточка не редактировалась — её не существовало.
        assert channel.message.edits == []

    @pytest.mark.asyncio
    async def test_ambiguous_fetch_failure_creates_no_duplicate(
        self, monkeypatch
    ):
        """Timeout/5xx/Forbidden → False, новых сообщений нет."""
        import services.match_announcer as ma

        async def _announce(t, g, b):
            return None

        monkeypatch.setattr(ma, "announce_phase_matches", _announce)
        saved = []
        monkeypatch.setattr(
            bot_module, "store",
            SimpleNamespace(set=lambda t: saved.append(t)),
        )
        bot = _make_bot(monkeypatch)

        guild = _guild()
        channel = _FakeChannel(mid=999)

        async def _http_error(mid):
            channel.fetches += 1
            raise bot_module.discord.HTTPException(
                SimpleNamespace(status=500, reason="boom"), "msg"
            )

        channel.fetch_message = _http_error
        guild.get_channel = lambda cid: channel
        t = _tournament()

        ok = await bot.update_tournament_message(guild, t)

        assert ok is False
        assert channel.sends == []
        assert t.message_id == 42
        assert saved == []
