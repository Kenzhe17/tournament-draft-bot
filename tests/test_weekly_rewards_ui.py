"""Unit tests: Weekly Rewards ⚙-панель — проверки доступа.

Без БД и Discord API: store-функции мокаются, interaction —
минимальный fake. Проверяем: ⚙ только у voice, только владельцу
награды, состояние кнопок панели (создать канал vs управление).
"""

from __future__ import annotations

import pytest

import services.weekly_rewards as wr

pytestmark = pytest.mark.asyncio


class _Resp:
    def __init__(self):
        self.messages = []

    async def send_message(self, content=None, **kwargs):
        self.messages.append((content, kwargs))


class _Inter:
    """Fake interaction с edit_original_response."""

    def __init__(self, uid, gid):
        self.user = _User(uid)
        self.guild = _Guild(gid)
        self.guild_id = gid
        self.client = object()
        self.response = _Resp()
        self.edits = []

    async def edit_original_response(self, **kwargs):
        self.edits.append(kwargs)


class _User:
    def __init__(self, uid: int):
        self.id = uid


class _FakeVoiceChannel:
    def __init__(self, cid=555, category_id=wr.VOICE_CATEGORY_ID):
        self.id = cid
        self.category_id = category_id


class _Guild:
    def __init__(self, gid: int = 42):
        self.id = gid
        self.channels = {}

    def get_member(self, uid):
        return None

    def get_channel(self, cid):
        return self.channels.get(cid)

    async def fetch_channel(self, cid):
        ch = self.channels.get(cid)
        if ch is None:
            raise Exception("Unknown Channel")
        return ch


def _interaction(uid: int = 101, gid: int = 42):
    return _Inter(uid, gid)


@pytest.fixture(autouse=True)
def _patch_store(monkeypatch):
    state = {"holder": None}

    async def ensure_period(guild_id, kind, bot=None):
        return []

    async def holder_for(guild_id, kind, user_id):
        h = state["holder"]
        if h and h["user_id"] == user_id:
            return h
        return None

    cleared = []

    async def clear_channel(guild_id, user_id):
        cleared.append((guild_id, user_id))

    monkeypatch.setattr(wr, "ensure_period", ensure_period)
    monkeypatch.setattr(wr, "holder_for", holder_for)
    monkeypatch.setattr(wr, "clear_channel", clear_channel)
    state["cleared"] = cleared
    return state


async def test_cfg_rejects_msgs_kind(_patch_store):
    inter = _interaction()
    await wr.handle_cfg(inter, "msgs")
    assert inter.response.messages[0][0] == "Недоступно."


async def test_cfg_rejects_non_holder(_patch_store):
    inter = _interaction(uid=999)
    await wr.handle_cfg(inter, "voice")
    content, kw = inter.response.messages[0]
    assert "обладателям Voice-награды" in content
    assert kw.get("ephemeral") is True


async def test_cfg_owner_without_channel_gets_create_button(_patch_store):
    _patch_store["holder"] = {
        "user_id": 101, "rank": 1, "channel_id": None,
        "invited": [], "is_open": True,
    }
    inter = _interaction(uid=101)
    await wr.handle_cfg(inter, "voice")
    content, kw = inter.response.messages[0]
    view = kw["view"]
    labels = [getattr(b, "label", None) for b in view.children]
    assert "Создать канал" in labels
    assert "Пригласить" not in labels
    assert kw.get("ephemeral") is True


async def test_cfg_owner_with_channel_gets_manage_buttons(
        _patch_store, monkeypatch):
    _patch_store["holder"] = {
        "user_id": 101, "rank": 1, "channel_id": 555,
        "invited": [77], "is_open": True, "is_hidden": False,
    }
    inter = _interaction(uid=101)
    # Живой voice-канал в целевой категории — isinstance-проверка
    # в handle_cfg требует настоящего discord.VoiceChannel.
    import discord
    monkeypatch.setattr(discord, "VoiceChannel", _FakeVoiceChannel)
    inter.guild.channels[555] = _FakeVoiceChannel()
    await wr.handle_cfg(inter, "voice")
    _content, kw = inter.response.messages[0]
    view = kw["view"]
    labels = [getattr(b, "label", None) for b in view.children]
    # Ровно 6 настроек в порядке ТЗ.
    assert labels == [
        "Дать доступ", "Лимит", "Скрыть", "Закрыть",
        "Название", "Статус"]
    for removed in ("Битрейт", "Отозвать доступ", "Пригласить"):
        assert removed not in labels


async def test_cfg_deleted_channel_clears_and_offers_recreate(
        _patch_store):
    """Владелец удалил канал вручную: channel_id сбрасывается,
    награда сохраняется, панель предлагает создать канал заново."""
    _patch_store["holder"] = {
        "user_id": 101, "rank": 1, "channel_id": 555,
        "invited": [], "is_open": False,
    }
    inter = _interaction(uid=101)
    await wr.handle_cfg(inter, "voice")
    assert _patch_store["cleared"] == [(42, 101)]
    _content, kw = inter.response.messages[0]
    labels = [getattr(b, "label", None) for b in kw["view"].children]
    assert "Создать канал" in labels


async def test_panel_owner_check(_patch_store):
    holder = {"user_id": 101, "channel_id": None,
              "invited": [], "is_open": True}
    panel = wr.VoiceRewardPanel(_interaction(uid=101), holder)
    assert panel._check_owner() is True
    panel2 = wr.VoiceRewardPanel(_interaction(uid=202), holder)
    assert panel2._check_owner() is False


async def test_info_texts_present():
    assert "голосовой" in wr.INFO_VOICE.lower() or \
        "канал" in wr.INFO_VOICE.lower()
    assert "рол" in wr.INFO_MSGS.lower()


# ------------------------------------------------- права канала (п.4)


class _FakeCategory:
    pass


class _FakeCreatedChannel:
    def __init__(self, cid=888001):
        self.id = cid


class _PermGuild:
    """Минимальный guild для create_reward_channel."""

    def __init__(self, gid=42):
        self.id = gid
        self.default_role = object()
        self.me = _User(999)
        self._channels = {wr.VOICE_CATEGORY_ID: _FakeCategory()}
        self._member = _User(101)
        self.created = None

    def get_channel(self, cid):
        return self._channels.get(cid)

    def get_member(self, uid):
        return self._member if uid == 101 else None

    async def create_voice_channel(self, name, category, overwrites,
                                   reason=None):
        self.created = {
            "name": name, "category": category,
            "overwrites": overwrites, "reason": reason}
        return _FakeCreatedChannel()


def _perm_interaction(guild):
    class I:
        pass
    i = I()
    i.user = _User(101)
    i.user.display_name = "Winner"
    i.guild = guild
    return i


async def test_create_reward_channel_permissions(monkeypatch):
    """@everyone: view+no-connect; владелец: view+connect без
    Manage*; бот: manage_channels только для управления каналом."""
    import discord
    import storage.weekly_rewards_store as wrs

    guild = _PermGuild()
    saved = []

    async def fake_set_channel(gid, kind, uid, cid):
        saved.append((gid, kind, uid, cid))

    monkeypatch.setattr(wrs, "set_channel", fake_set_channel)
    monkeypatch.setattr(discord, "CategoryChannel", _FakeCategory)

    holder = {"user_id": 101, "channel_id": None,
              "invited": [], "is_open": False}
    ch = await wrs.create_reward_channel(
        _perm_interaction(guild), holder)
    assert ch.id == 888001
    assert saved == [(42, "voice", 101, 888001)]

    ow = guild.created["overwrites"]
    everyone_ow = ow[guild.default_role]
    assert everyone_ow.view_channel is True
    assert everyone_ow.connect is False
    # VAD всегда разрешён @everyone — не форсируем Push-to-Talk.
    assert everyone_ow.use_voice_activation is True

    owner_ow = ow[guild.get_member(101)]
    assert owner_ow.view_channel is True
    assert owner_ow.connect is True
    assert owner_ow.speak is True
    assert owner_ow.use_voice_activation is True
    for attr in ("manage_channels", "manage_roles", "administrator"):
        assert getattr(owner_ow, attr) in (None, False), attr

    bot_ow = ow[guild.me]
    assert bot_ow.manage_channels is True
    assert bot_ow.administrator in (None, False)
    assert bot_ow.manage_roles in (None, False)
    # Канал создан в целевой категории.
    assert guild.created["category"] is guild._channels[
        wr.VOICE_CATEGORY_ID]


# ------------------------------------------- скрыть/открыть (п. 5)


class _ToggleChannel:
    """Фейковый voice-канал с записью set_permissions."""

    def __init__(self, gid=42):
        self.id = 555
        self.category_id = wr.VOICE_CATEGORY_ID
        self.guild = _PermGuild(gid)
        self.calls = []

    async def set_permissions(self, target, overwrite=None,
                              reason=None):
        self.calls.append((target, overwrite))


async def _run_toggle(panel_method, holder_overrides,
                      monkeypatch):
    """Прогон toggle-кнопки панели на фейковом канале.

    Возвращает (overwrite для @everyone, список update_voice_state).
    """
    import discord
    holder = {"user_id": 101, "rank": 1, "channel_id": 555,
              "invited": [], "is_open": False, "is_hidden": False,
              **holder_overrides}
    inter = _interaction(uid=101)
    ch = _ToggleChannel()
    inter.guild.channels[555] = ch
    inter.guild.default_role = ch.guild.default_role
    monkeypatch.setattr(discord, "VoiceChannel", _ToggleChannel)
    updates = []

    async def fake_update(gid, uid, **kw):
        updates.append(kw)

    monkeypatch.setattr(wr, "update_voice_state", fake_update)
    panel = wr.VoiceRewardPanel(inter, holder)
    await panel_method(panel, inter)
    assert len(ch.calls) == 1
    target, overwrite = ch.calls[0]
    assert target is ch.guild.default_role  # трогаем только @everyone
    return overwrite, updates, holder


@pytest.mark.parametrize("is_open,is_hidden", [
    (False, False), (True, False), (False, True), (True, True),
])
async def test_hide_show_combinations(monkeypatch, is_open, is_hidden):
    """Все 4 комбинации: скрыть/показать не меняет connect,
    открыть/закрыть не меняет view; VAD всегда allow, speak = open."""
    # Текущее состояние → toggle hide → проверяем overwrite.
    ow, updates, holder = await _run_toggle(
        lambda p, i: p._toggle_hide(i),
        {"is_open": is_open, "is_hidden": is_hidden}, monkeypatch)
    new_hidden = not is_hidden
    assert ow.view_channel is (not new_hidden)
    assert ow.connect is is_open          # connect не изменился
    assert ow.speak is is_open            # speak = open
    assert ow.use_voice_activation is True
    assert updates == [{"is_hidden": new_hidden}]
    assert holder["is_hidden"] is new_hidden
    assert holder["is_open"] is is_open   # open не изменился

    # Toggle open → view сохраняется.
    ow2, updates2, holder2 = await _run_toggle(
        lambda p, i: p._toggle_open(i),
        {"is_open": is_open, "is_hidden": new_hidden}, monkeypatch)
    new_open = not is_open
    assert ow2.view_channel is (not new_hidden)
    assert ow2.connect is new_open
    assert ow2.speak is new_open
    assert ow2.use_voice_activation is True
    assert updates2 == [{"is_open": new_open}]


async def test_everyone_overwrite_fields():
    ow = wr._everyone_overwrite(view=False, connect=True)
    assert ow.view_channel is False
    assert ow.connect is True
    assert ow.speak is True
    assert ow.use_voice_activation is True


async def test_create_reward_channel_idempotent(monkeypatch):
    """channel_id уже есть и канал жив — возвращает его, дубль
    не создаётся."""
    import discord
    import storage.weekly_rewards_store as wrs

    guild = _PermGuild()
    guild._channels[777] = _FakeCreatedChannel(777)
    monkeypatch.setattr(discord, "VoiceChannel", _FakeCreatedChannel)
    calls = []

    async def fake_create(**kw):
        calls.append(kw)
        return _FakeCreatedChannel()

    guild.create_voice_channel = fake_create
    holder = {"user_id": 101, "channel_id": 777,
              "invited": [], "is_open": False}
    ch = await wrs.create_reward_channel(
        _perm_interaction(guild), holder)
    assert ch.id == 777
    assert calls == []
