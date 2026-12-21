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
        self.deferred = False
        self.edited = []

    async def send_message(self, content=None, **kwargs):
        self.messages.append((content, kwargs))

    async def defer(self, **kwargs):
        self.deferred = True

    async def edit_message(self, **kwargs):
        self.edited.append(kwargs)


class _Followup:
    def __init__(self):
        self.sent = []

    async def send(self, content=None, **kwargs):
        self.sent.append((content, kwargs))


class _Inter:
    """Fake interaction с edit_original_response и data."""

    def __init__(self, uid, gid):
        self.user = _User(uid)
        self.guild = _Guild(gid)
        self.guild_id = gid
        self.client = object()
        self.response = _Resp()
        self.followup = _Followup()
        self.edits = []
        self.data = {}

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


async def test_toggle_refresh_keeps_buttons(monkeypatch):
    """После toggle сообщение с кнопками обновляется через
    edit_message — view не пустой, followup несёт подтверждение."""
    import discord
    holder = {"user_id": 101, "rank": 1, "channel_id": 555,
              "invited": [], "is_open": False, "is_hidden": False}
    inter = _interaction(uid=101)
    ch = _ToggleChannel()
    inter.guild.channels[555] = ch
    inter.guild.default_role = ch.guild.default_role
    monkeypatch.setattr(discord, "VoiceChannel", _ToggleChannel)

    async def fake_update(gid, uid, **kw):
        pass

    monkeypatch.setattr(wr, "update_voice_state", fake_update)
    panel = wr.VoiceRewardPanel(inter, holder)
    await panel._toggle_hide(inter)
    # Панель отредактирована: view содержит кнопки.
    assert inter.response.edited, "edit_message не вызван"
    view = inter.response.edited[-1]["view"]
    labels = [getattr(b, "label", None) for b in view.children]
    assert labels == [
        "Дать доступ", "Лимит", "Показать", "Открыть",
        "Название", "Статус"]
    # Подтверждение — отдельным ephemeral followup.
    assert "скрыт" in inter.followup.sent[-1][0]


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


# ------------------------------------------- «Дать доступ» AccessPanel


class _Member:
    def __init__(self, uid, name):
        self.id = uid
        self.display_name = name
        self.mention = f"<@{uid}>"


class _AccessGuild:
    def __init__(self, gid=42):
        self.id = gid
        self.default_role = object()
        self.me = _User(999)
        self.members = {101: _Member(101, "Owner"),
                        201: _Member(201, "Alice"),
                        202: _Member(202, "Bob")}
        self.channels = {}

    def get_channel(self, cid):
        return self.channels.get(cid)

    async def fetch_channel(self, cid):
        return self.channels.get(cid)

    def get_member(self, uid):
        return self.members.get(uid)

    async def fetch_member(self, uid):
        m = self.members.get(uid)
        if m is None:
            raise Exception("Not Found")
        return m


class _AccessChannel:
    def __init__(self, gid=42):
        self.id = 555
        self.category_id = wr.VOICE_CATEGORY_ID
        self.guild = _AccessGuild(gid)
        self.perm_calls = []

    async def set_permissions(self, target, overwrite=None,
                              reason=None):
        self.perm_calls.append((target, overwrite))


def _access_setup(monkeypatch, holder=None, uid=101):
    """AccessPanel + фейковый канал; возвращает (panel, inter, ch,
    updates)."""
    import discord
    import storage.weekly_rewards_store as wrs  # noqa: F401

    holder = holder or {"user_id": 101, "rank": 1, "channel_id": 555,
                        "invited": [], "is_open": False,
                        "is_hidden": False}
    inter = _interaction(uid=uid)
    ch = _AccessChannel()
    inter.guild = ch.guild
    ch.guild.channels[555] = ch
    monkeypatch.setattr(discord, "VoiceChannel", _AccessChannel)
    updates = []

    async def fake_update(gid, user_id, **kw):
        updates.append(kw)

    monkeypatch.setattr(wr, "update_voice_state", fake_update)
    return wr.AccessPanel(inter, holder), inter, ch, updates


async def test_access_panel_single_and_multi_grant(monkeypatch):
    panel, inter, ch, updates = _access_setup(monkeypatch)
    # Имитируем выбор в UserSelect: interaction.data.values.
    panel._picked = [201]
    await panel._on_confirm(inter)
    assert len(ch.perm_calls) == 1
    target, ow = ch.perm_calls[0]
    assert target.id == 201
    assert ow.view_channel is True and ow.connect is True
    assert ow.speak is True and ow.use_voice_activation is True
    assert panel.holder["invited"] == [201]
    assert updates == [{"invited": [201]}]

    # Повторное открытие панели — состояние сохраняется.
    panel2 = wr.AccessPanel(inter, panel.holder)
    panel2._picked = [201, 202]
    await panel2._on_confirm(inter)
    # 201 уже приглашён — пропущен, 202 выдан.
    assert [t.id for t, _ in ch.perm_calls] == [201, 202]
    assert panel2.holder["invited"] == [201, 202]
    assert updates[-1] == {"invited": [201, 202]}


async def test_access_panel_skips_owner_and_self(monkeypatch):
    panel, inter, ch, updates = _access_setup(monkeypatch)
    panel._picked = [101, 201]  # 101 — сам владелец
    await panel._on_confirm(inter)
    assert [t.id for t, _ in ch.perm_calls] == [201]
    assert panel.holder["invited"] == [201]
    content = inter.followup.sent[-1][0]
    assert "владелец" in content


async def test_access_panel_denies_non_owner(monkeypatch):
    panel, inter, ch, updates = _access_setup(
        monkeypatch, holder={"user_id": 101, "channel_id": 555,
                             "invited": [], "is_open": False,
                             "is_hidden": False}, uid=999)
    panel._picked = [201]
    await panel._on_confirm(inter)
    assert ch.perm_calls == []
    assert updates == []
    assert "владельцу" in inter.response.messages[-1][0]
    # И revoke/select пути тоже закрыты.
    await panel._on_cancel(inter)
    assert "владельцу" in inter.response.messages[-1][0]


async def test_access_panel_does_not_touch_other_members(monkeypatch):
    panel, inter, ch, updates = _access_setup(monkeypatch)
    panel._picked = [201]
    await panel._on_confirm(inter)
    # Только выбранный участник получил overwrite —
    # владелец и @everyone не затронуты.
    targets = {t.id for t, _ in ch.perm_calls}
    assert targets == {201}


async def test_access_panel_revoke_after_grant(monkeypatch):
    panel, inter, ch, updates = _access_setup(monkeypatch)
    panel._picked = [201, 202]
    await panel._on_confirm(inter)
    assert panel.holder["invited"] == [201, 202]

    # Отзыв 201 через revoke-select.
    inter.data = {"values": ["201"]}
    await panel._on_revoke_pick(inter)
    last_target, last_ow = ch.perm_calls[-1]
    assert last_target.id == 201
    assert last_ow is None  # overwrite удалён
    assert panel.holder["invited"] == [202]
    assert updates[-1] == {"invited": [202]}


async def test_access_panel_empty_selection(monkeypatch):
    panel, inter, ch, updates = _access_setup(monkeypatch)
    await panel._on_confirm(inter)  # _picked пуст
    assert ch.perm_calls == []
    assert "выбери участников" in inter.response.messages[-1][0]


async def test_access_panel_cancel(monkeypatch):
    panel, inter, ch, updates = _access_setup(monkeypatch)
    await panel._on_cancel(inter)
    assert inter.response.edited[-1]["view"] is None
    assert "Отменено" in inter.response.edited[-1]["content"]


# ------------------------------------- пагинация revoke-списка (>25)


def _invited_holder(n):
    return {"user_id": 101, "rank": 1, "channel_id": 555,
            "invited": list(range(201, 201 + n)),
            "is_open": False, "is_hidden": False}


def _revoke_select(panel):
    import discord
    for item in panel.children:
        if isinstance(item, discord.ui.Select) and \
                item is not panel.children[0]:
            return item
    return None


def test_access_panel_revoke_pagination_over_25(monkeypatch):
    """30 приглашённых: страница 0 — первые 25, страница 1 — остальные;
    отозвать можно любого, включая за пределами первых 25."""
    import discord
    holder = _invited_holder(30)
    inter = _interaction(uid=101)
    panel = wr.AccessPanel(inter, holder)

    sel = _revoke_select(panel)
    assert len(sel.options) == 25
    assert sel.options[0].value == "201"
    assert sel.options[-1].value == "225"

    # Страница 1 — оставшиеся 5.
    panel2 = wr.AccessPanel(inter, holder, page=1)
    sel2 = _revoke_select(panel2)
    assert len(sel2.options) == 5
    assert sel2.options[0].value == "226"
    assert sel2.options[-1].value == "230"


async def test_access_panel_revoke_beyond_first_25(monkeypatch):
    """Отзыв участника со второй страницы: удаляется только его
    overwrite, invited в БД обновляется."""
    import discord
    holder = _invited_holder(30)
    _p, inter, ch, updates = _access_setup(
        monkeypatch, holder=holder)
    panel = wr.AccessPanel(inter, holder, page=1)
    inter.data = {"values": ["230"]}
    await panel._on_revoke_pick(inter)
    targets = [t.id for t, _ in ch.perm_calls]
    assert targets == [230]
    assert ch.perm_calls[-1][1] is None  # overwrite удалён
    assert 230 not in holder["invited"]
    assert len(holder["invited"]) == 29
    assert updates[-1]["invited"] == holder["invited"]
    # Остальные приглашённые не затронуты.
    assert set(targets) == {230}


def test_access_panel_page_navigation_buttons(monkeypatch):
    """Стрелки ◀/▶ есть только при >25 приглашённых; на границах
    соответствующая кнопка disabled."""
    import discord
    inter = _interaction(uid=101)
    holder = _invited_holder(30)
    panel = wr.AccessPanel(inter, holder, page=0)
    nav = [i for i in panel.children
           if isinstance(i, discord.ui.Button)
           and i.label in ("◀", "▶")]
    assert len(nav) == 2
    assert nav[0].disabled is True    # ◀ на первой странице
    assert nav[1].disabled is False   # ▶ активна

    panel_mid = wr.AccessPanel(inter, holder, page=1)
    nav_mid = [i for i in panel_mid.children
               if isinstance(i, discord.ui.Button)
               and i.label in ("◀", "▶")]
    assert nav_mid[0].disabled is False
    assert nav_mid[1].disabled is True  # ▶ на последней странице

    # Одна страница — навигации нет.
    panel_small = wr.AccessPanel(inter, _invited_holder(10))
    assert not [i for i in panel_small.children
                if isinstance(i, discord.ui.Button)
                and i.label in ("◀", "▶")]


async def test_access_panel_page_turn_via_callback(monkeypatch):
    """Callback ▶ обновляет сообщение новой страницей и сохраняет
    выбор пользователя."""
    import discord
    holder = _invited_holder(30)
    inter = _interaction(uid=101)
    panel = wr.AccessPanel(inter, holder, page=0)
    panel._picked = [201]
    nxt = [i for i in panel.children
           if isinstance(i, discord.ui.Button) and i.label == "▶"][0]
    await nxt.callback(inter)
    new_view = inter.response.edited[-1]["view"]
    sel = _revoke_select(new_view)
    assert sel.options[0].value == "226"
    assert new_view._picked == [201]


# ------------------------------------------- имя канала «[🪽] name»


def test_reward_channel_name_basic_and_dedup():
    from storage.weekly_rewards_store import reward_channel_name
    assert reward_channel_name("Winner") == "[🪽] Winner"
    assert reward_channel_name("  spaced  ") == "[🪽] spaced"
    # Пользователь сам ввёл префикс — не дублируем.
    assert reward_channel_name("[🪽] Winner") == "[🪽] Winner"
    assert reward_channel_name("[🪽]Winner") == "[🪽] Winner"
    assert reward_channel_name("[🪽]  double  ") == "[🪽] double"


def test_reward_channel_name_empty_and_limit():
    from storage.weekly_rewards_store import reward_channel_name
    assert reward_channel_name("") == "[🪽]"
    assert reward_channel_name("[🪽]") == "[🪽]"
    assert reward_channel_name(None) == "[🪽]"
    long_name = reward_channel_name("x" * 200)
    assert len(long_name) <= 100
    assert long_name.startswith("[🪽] ")
    assert long_name == "[🪽] " + "x" * 96


async def test_create_reward_channel_uses_prefix(monkeypatch):
    """Создание канала награды: имя «[🪽] <display_name>»."""
    import discord
    import storage.weekly_rewards_store as wrs

    guild = _PermGuild()

    async def fake_set_channel(gid, kind, uid, cid):
        pass

    monkeypatch.setattr(wrs, "set_channel", fake_set_channel)
    monkeypatch.setattr(discord, "CategoryChannel", _FakeCategory)

    holder = {"user_id": 101, "channel_id": None,
              "invited": [], "is_open": False}
    await wrs.create_reward_channel(_perm_interaction(guild), holder)
    assert guild.created["name"] == "[🪽] Winner"


class _RenameChannel(_FakeVoiceChannel):
    def __init__(self):
        super().__init__()
        self.edits = []
        self.name = "old"

    async def edit(self, name=None, **kwargs):
        self.edits.append(name)
        self.name = name


async def test_name_modal_prefix_and_dedup(monkeypatch):
    """Переименование через панель: префикс добавляется автоматически
    и не дублируется при повторном вводе «[🪽]»."""
    import discord
    inter = _interaction(uid=101)
    ch = _RenameChannel()
    inter.guild.channels[ch.id] = ch
    holder = {"user_id": 101, "channel_id": ch.id,
              "invited": [], "is_open": False}
    panel = wr.VoiceRewardPanel(inter, holder)
    monkeypatch.setattr(discord, "VoiceChannel", _RenameChannel)

    modal = wr._NameModal(panel)
    modal.name._value = "my room"
    await modal.on_submit(inter)
    assert ch.edits == ["[🪽] my room"]

    modal2 = wr._NameModal(panel)
    modal2.name._value = "[🪽] my room"
    await modal2.on_submit(inter)
    assert ch.edits[-1] == "[🪽] my room"
    assert ch.edits.count("[🪽] [🪽] my room") == 0
