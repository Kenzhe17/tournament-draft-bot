"""Status Card dedup: fetch/edit ошибки не создают дубль,
потеря state восстанавливает карточку из истории канала,
file-lock защищает от параллельных инстансов."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import discord.components as dc
import pytest

import cogs.presence as presence

pytestmark = pytest.mark.asyncio

BOT_ID = 999001
GUILD_ID = 555001
CHANNEL_ID = 777001

CATALOG = {
    'templates': [
        {'id': 'tpl_a', 'display_name': 'Template A',
         'image': 'https://example.test/a.png', 'emoji_name': None},
    ],
    'kill_switch': False,
    'total_users': 3,
}


def _card_components(custom_id='st:card:select'):
    """Container → ActionRow → SelectMenu, как у StatusCardView."""
    sel = dc.SelectMenu({
        'type': 3, 'custom_id': custom_id,
        'placeholder': ': : : : :', 'min_values': 1, 'max_values': 1,
        'options': [{'label': 'A', 'value': 'tpl_a'}]})
    row = dc.ActionRow({'type': 1, 'components': [sel.to_dict()]})
    td = dc.TextDisplay({'type': 10, 'content': '## head'})
    sep = dc.SeparatorComponent(
        {'type': 14, 'divider': True, 'spacing': 1})
    return [dc.Container({
        'type': 9, 'accent_color': None, 'spoiler': False,
        'components': [td.to_dict(), sep.to_dict(),
                       row.to_dict()]}, None)]


class FakeMessage:
    def __init__(self, mid, author_id=BOT_ID, components=None,
                 edit_error=None):
        self.id = mid
        self.author = SimpleNamespace(id=author_id)
        self.components = components if components is not None else []
        self.edit_error = edit_error
        self.edits = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        if self.edit_error is not None:
            raise self.edit_error


class FakeChannel:
    def __init__(self, history=None):
        self.id = CHANNEL_ID
        self.guild = SimpleNamespace(emojis=[])
        self._history = list(history or [])
        self._by_id = {m.id: m for m in self._history}
        self.sent = []
        self._next_id = 900000
        self.fetch_error = None
        self.send_error = None

    def add_message(self, msg):
        self._history.insert(0, msg)
        self._by_id[msg.id] = msg

    async def fetch_message(self, mid):
        if self.fetch_error is not None:
            raise self.fetch_error
        msg = self._by_id.get(mid)
        if msg is None:
            raise discord.NotFound(MagicMock(), 'Unknown Message')
        return msg

    async def send(self, **kwargs):
        if self.send_error is not None:
            raise self.send_error
        self._next_id += 1
        msg = FakeMessage(self._next_id, components=[])
        self.sent.append(msg)
        self.add_message(msg)
        return msg

    async def history(self, limit=100):
        for m in self._history[:limit]:
            yield m


class FakeBot:
    def __init__(self, channel):
        self.user = SimpleNamespace(id=BOT_ID)
        self._channel = channel
        self.views = []

    def get_channel(self, cid):
        return self._channel if cid == CHANNEL_ID else None

    async def fetch_channel(self, cid):
        return self._channel

    def add_view(self, view, message_id=None):
        self.views.append((view, message_id))


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr('config.DATA_DIR', tmp_path)
    channel = FakeChannel()
    bot = FakeBot(channel)
    cog = presence.PresenceCog(bot)
    cog._sync_ticks = 0

    async def fake_catalog():
        return CATALOG

    monkeypatch.setattr(presence, '_catalog', fake_catalog)
    return SimpleNamespace(cog=cog, channel=channel, bot=bot,
                           tmp=tmp_path)


def _seed_state(tmp_path, message_id, channel_id=CHANNEL_ID):
    import json
    (tmp_path / 'status_card.json').write_text(json.dumps(
        {'channel_id': channel_id, 'message_id': message_id}))


def _http_error(cls):
    return cls(MagicMock(), 'err')


async def test_existing_card_is_edited(env):
    card = FakeMessage(111, components=_card_components())
    env.channel.add_message(card)
    _seed_state(env.tmp, 111)

    await env.cog._status_card_once(CHANNEL_ID)

    assert len(env.channel.sent) == 0
    assert len(card.edits) == 1
    assert env.channel._by_id[111] is card


async def test_notfound_creates_new_card(env):
    _seed_state(env.tmp, 111)  # сообщения 111 в канале нет

    await env.cog._status_card_once(CHANNEL_ID)

    assert len(env.channel.sent) == 1
    import json
    state = json.loads(
        (env.tmp / 'status_card.json').read_text())
    assert state['message_id'] == env.channel.sent[0].id


async def test_forbidden_fetch_does_not_create(env):
    env.channel.fetch_error = _http_error(discord.Forbidden)
    _seed_state(env.tmp, 111)

    await env.cog._status_card_once(CHANNEL_ID)

    assert len(env.channel.sent) == 0


async def test_http500_fetch_does_not_create(env):
    env.channel.fetch_error = _http_error(discord.HTTPException)
    _seed_state(env.tmp, 111)

    await env.cog._status_card_once(CHANNEL_ID)

    assert len(env.channel.sent) == 0


async def test_http429_fetch_does_not_create(env):
    err = discord.HTTPException(MagicMock(), 'rate limited')
    err.status = 429
    env.channel.fetch_error = err
    _seed_state(env.tmp, 111)

    await env.cog._status_card_once(CHANNEL_ID)

    assert len(env.channel.sent) == 0


async def test_lost_json_restores_card_from_history(env):
    # status_card.json отсутствует, но карточка в канале есть.
    card = FakeMessage(222, components=_card_components())
    env.channel.add_message(card)
    other = FakeMessage(223, author_id=12345,
                        components=_card_components())
    env.channel.add_message(other)  # чужая — не должна adopt'иться

    await env.cog._status_card_once(CHANNEL_ID)

    assert len(env.channel.sent) == 0
    assert len(card.edits) == 1
    assert len(other.edits) == 0
    import json
    state = json.loads(
        (env.tmp / 'status_card.json').read_text())
    assert state['message_id'] == 222


async def test_lost_json_no_card_sends_new(env):
    await env.cog._status_card_once(CHANNEL_ID)

    assert len(env.channel.sent) == 1


async def test_multiple_cards_not_deleted_adopts_newest(env):
    old = FakeMessage(301, components=_card_components())
    new = FakeMessage(302, components=_card_components())
    env.channel.add_message(old)
    env.channel.add_message(new)  # history: new первой

    await env.cog._status_card_once(CHANNEL_ID)

    assert len(env.channel.sent) == 0
    assert new.id in env.channel._by_id  # обе на месте
    assert old.id in env.channel._by_id
    assert len(new.edits) == 1
    assert len(old.edits) == 0
    import json
    state = json.loads(
        (env.tmp / 'status_card.json').read_text())
    assert state['message_id'] == 302


async def test_similar_text_without_structure_not_adopted(env):
    # Сообщение бота с похожим текстом, но БЕЗ SelectMenu —
    # не Status Card, adopt'иться не должно.
    fake = FakeMessage(401, components=[
        dc.TextDisplay({'type': 10, 'content': '## 🪽 ) ノライズ'})])
    env.channel.add_message(fake)

    await env.cog._status_card_once(CHANNEL_ID)

    assert len(env.channel.sent) == 1
    assert len(fake.edits) == 0


async def test_reinit_does_not_duplicate(env):
    _seed_state(env.tmp, 111)
    card = FakeMessage(111, components=_card_components())
    env.channel.add_message(card)

    await env.cog._status_card_once(CHANNEL_ID)
    await env.cog._status_card_once(CHANNEL_ID)
    await env.cog._status_card_once(CHANNEL_ID)

    assert len(env.channel.sent) == 0
    assert len(card.edits) == 3


async def test_parallel_instances_single_card(env, tmp_path):
    """Два «процесса» (два cog с общим DATA_DIR): file-lock
    не даёт обоим пройти publish-секцию одновременно."""
    channel = env.channel
    card = FakeMessage(111, components=_card_components())
    channel.add_message(card)
    _seed_state(tmp_path, 111)

    cog2 = presence.PresenceCog(env.bot)
    cog2._sync_ticks = 0

    # Займём file-lock вручную — второй инстанс должен пропустить тик.
    lock_path = tmp_path / 'status_card_publish.lock'
    fd = os.open(str(lock_path),
                 os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        await cog2._status_card_once(CHANNEL_ID)
        assert len(channel.sent) == 0
        assert len(card.edits) == 0  # тик пропущен целиком
    finally:
        os.close(fd)
        os.unlink(lock_path)

    # После освобождения lock — обычная работа.
    await cog2._status_card_once(CHANNEL_ID)
    assert len(channel.sent) == 0
    assert len(card.edits) == 1
