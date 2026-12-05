"""SESSION 20A P0.4 — Admin Hub relocation ownership tests.

Hermetic: ui_bindings_store заменён in-memory fake с CAS
семантикой (та же, что в test_panel_publish); Discord-объекты —
минимальные fakes. Проверяется durable relocation identity:
retire/restore/cleanup фехтуются relocation_id, чужая
relocation-запись не откатывается и не удаляется.
"""

import time

import pytest

from cogs.admin_hub import AdminHubCog
from services import panel_publish as pp


# ----------------------------------------------------------------------
# Fakes
# ----------------------------------------------------------------------

class FakeBindings:
    def __init__(self):
        self.data = {}

    def _d(self, gid):
        return self.data.setdefault(
            gid, {"items": {}, "kind_versions": {}})

    async def snapshot(self, guild_id, kind):
        d = self._d(guild_id)
        items = [dict(v) for v in d["items"].values()
                 if v.get("kind") == kind]
        items.sort(key=lambda x: (x.get("updated_at", 0),
                                  x.get("version", 0)),
                   reverse=True)
        return (dict(items[0]) if items else None,
                int(d["kind_versions"].get(kind, 0)))

    async def get(self, guild_id, kind):
        d = self._d(guild_id)
        items = [dict(v) for v in d["items"].values()
                 if v.get("kind") == kind]
        items.sort(key=lambda x: (x.get("updated_at", 0),
                                  x.get("version", 0)),
                   reverse=True)
        return items

    async def upsert(self, guild_id, kind, channel_id, message_id, *,
                     payload=None, expected_version=None):
        d = self._d(guild_id)
        actual = int(d["kind_versions"].get(kind, 0))
        if expected_version is not None \
                and actual != int(expected_version):
            raise pp.BindingsConflictError(kind, expected_version,
                                           actual)
        version = actual + 1
        d["kind_versions"][kind] = version
        item = {
            "kind": kind, "channel_id": int(channel_id),
            "message_id": int(message_id), "version": version,
            "updated_at": int(time.time()),
        }
        if payload:
            item["payload"] = dict(payload)
        d["items"][f"{kind}:{channel_id}:{message_id}"] = item
        return version

    async def remove(self, guild_id, kind, channel_id, message_id, *,
                     expected_version=None):
        d = self._d(guild_id)
        actual = int(d["kind_versions"].get(kind, 0))
        if expected_version is not None \
                and actual != int(expected_version):
            raise pp.BindingsConflictError(kind, expected_version,
                                           actual)
        return d["items"].pop(
            f"{kind}:{channel_id}:{message_id}", None) is not None


class FakeUser:
    def __init__(self, uid):
        self.id = uid


class FakeBot:
    def __init__(self, uid=42):
        self.user = FakeUser(uid)


class FakeMessage:
    def __init__(self, mid, channel_id, deleted=False):
        self.id = mid
        self.channel = type("C", (), {"id": channel_id})()
        self.deleted = deleted

    async def delete(self):
        self.deleted = True


class FakeChannel:
    def __init__(self, cid, send_error=None):
        self.id = cid
        self._send_error = send_error
        self.sent = []
        self._fetchable = {}

    async def send(self, view=None, **kw):
        if self._send_error:
            raise self._send_error
        msg = FakeMessage(5000 + len(self.sent), self.id)
        self.sent.append(msg)
        return msg

    async def fetch_message(self, mid):
        if mid in self._fetchable:
            return self._fetchable[mid]
        for m in self.sent:
            if m.id == mid:
                return m
        raise Exception("not found")

    def history(self, limit=None, after=None):
        async def _gen():
            return
            yield
        return _gen()


class FakeGuild:
    def __init__(self, gid=1, channels=None):
        self.id = gid
        self._channels = dict(channels or {})

    def get_channel(self, cid):
        return self._channels.get(int(cid))

    async def fetch_channel(self, cid):
        import discord
        ch = self._channels.get(int(cid))
        if ch is None:
            raise discord.NotFound(discord.Response(), "gone")
        return ch


class FakeInteraction:
    def __init__(self, guild, user):
        self.guild = guild
        self.user = user
        self.guild_id = guild.id


@pytest.fixture
def store(monkeypatch):
    fake = FakeBindings()
    monkeypatch.setattr(pp, "ui_bindings_store", fake)
    import storage.ui_bindings_store as sub
    monkeypatch.setattr(sub, "ui_bindings_store", fake)
    return fake


def _cog():
    return AdminHubCog(FakeBot())


async def _seed_published(store, gid, ch_id, msg_id,
                          payload=None):
    await store.upsert(
        gid, "admin_hub", ch_id, msg_id,
        payload=payload or {"state": "published", "nonce": "n1"},
        expected_version=None)


def _published(store, gid):
    import asyncio
    # sync helper для assert'ов — используем asyncio.run нельзя
    # внутри loop; вместо этого читаем data напрямую.
    d = store._d(gid)
    return [dict(v) for v in d["items"].values()
            if v.get("kind") == "admin_hub"]


# ----------------------------------------------------------------------
# Tests
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_relocate_happy_path_single_binding(store):
    """Retire → publish → cleanup: ровно одна authoritative
    привязка, старая запись снята, старое сообщение удалено."""
    gid = 1
    ch_old = FakeChannel(10)
    ch_new = FakeChannel(20)
    guild = FakeGuild(channels={10: ch_old, 20: ch_new})
    old_msg = FakeMessage(555, 10)
    ch_old._fetchable[555] = old_msg
    await _seed_published(store, gid, 10, 555)
    published = _published(store, gid)[0]

    cog = _cog()
    rid = "reloc01"
    ok, ver = await cog._retire_published(gid, published, rid)
    assert ok
    items = _published(store, gid)
    assert items[0]["payload"]["state"] == "relocated"
    assert items[0]["payload"]["relocation_id"] == rid
    # split_items: authoritative binding отсутствует.
    pub2, _intent = pp.split_items(items)
    assert pub2 is None

    # Публикация новой карточки.
    msg, outcome = await cog._publish_fresh(guild, ch_new, ver)
    assert outcome == "bound" and msg is not None

    suffix = await cog._cleanup_relocated(guild, published, rid)
    assert "удалена" in suffix
    assert old_msg.deleted
    items = _published(store, gid)
    assert len(items) == 1
    assert int(items[0]["message_id"]) == msg.id
    assert int(items[0]["channel_id"]) == 20
    assert pp.split_items(items)[0] is not None


@pytest.mark.asyncio
async def test_restore_refuses_when_other_binding_committed(
        store):
    """MANDATORY: relocation fails ambiguously, другой writer
    committed новую привязку, rollback attempted → новый
    authoritative binding ВЫЖИВАЕТ, старая НЕ воскрешается."""
    gid = 1
    await _seed_published(store, gid, 10, 555)
    published = _published(store, gid)[0]
    cog = _cog()
    rid = "reloc02"
    ok, _ver = await cog._retire_published(gid, published, rid)
    assert ok

    # Другой writer committed новую authoritative карточку
    # (ambiguous publish outcome).
    await store.upsert(
        gid, "admin_hub", 20, 777,
        payload={"state": "published", "nonce": "other"},
        expected_version=None)

    status = await cog._restore_published(gid, published, rid)
    assert status == "published_exists"
    items = _published(store, gid)
    pub, _i = pp.split_items(items)
    assert pub is not None
    assert int(pub["message_id"]) == 777
    assert int(pub["channel_id"]) == 20
    # Старая запись осталась relocated — не воскрешена.
    old = next(it for it in items
               if int(it["message_id"]) == 555)
    assert old["payload"]["state"] == "relocated"


@pytest.mark.asyncio
async def test_restore_foreign_relocation_id_refused(store):
    """Restore с чужим relocation_id → foreign, запись не
    тронута."""
    gid = 1
    await _seed_published(store, gid, 10, 555)
    published = _published(store, gid)[0]
    cog = _cog()
    ok, _ = await cog._retire_published(gid, published, "mine01")
    assert ok
    status = await cog._restore_published(
        gid, published, "foreign9")
    assert status == "foreign"
    items = _published(store, gid)
    assert items[0]["payload"]["state"] == "relocated"
    assert items[0]["payload"]["relocation_id"] == "mine01"


@pytest.mark.asyncio
async def test_cleanup_does_not_delete_foreign_record(store):
    """Cleanup не удаляет запись, принадлежащую другому
    relocation_id."""
    gid = 1
    ch_old = FakeChannel(10)
    guild = FakeGuild(channels={10: ch_old})
    old_msg = FakeMessage(555, 10)
    ch_old._fetchable[555] = old_msg
    await _seed_published(store, gid, 10, 555)
    published = _published(store, gid)[0]
    cog = _cog()
    ok, _ = await cog._retire_published(gid, published, "mine01")
    assert ok
    suffix = await cog._cleanup_relocated(
        guild, published, "foreign9")
    assert "ВНИМАНИЕ" in suffix
    assert not old_msg.deleted
    assert len(_published(store, gid)) == 1


@pytest.mark.asyncio
async def test_retire_foreign_fresh_relocation_conflicts(store):
    """Чужая свежая in-flight relocation → retire не
    перехватывает."""
    gid = 1
    await _seed_published(store, gid, 10, 555)
    published = _published(store, gid)[0]
    cog = _cog()
    ok, _ = await cog._retire_published(gid, published, "opA")
    assert ok
    # Вторая операция пытается retire ту же запись.
    ok2, _v = await cog._retire_published(gid, published, "opB")
    assert not ok2
    items = _published(store, gid)
    assert items[0]["payload"]["relocation_id"] == "opA"


@pytest.mark.asyncio
async def test_publish_relocate_failed_restores_old(store):
    """Полный _publish workflow: целевой канал send падает →
    старая привязка восстановлена в published."""
    gid = 1
    ch_old = FakeChannel(10)
    ch_new = FakeChannel(20, send_error=RuntimeError("discord down"))
    guild = FakeGuild(channels={10: ch_old, 20: ch_new})
    await _seed_published(store, gid, 10, 555)

    interaction = FakeInteraction(guild, FakeUser(1))
    cog = _cog()
    result = await cog._publish(interaction, guild, ch_new)
    assert "старая карточка сохранена" in result
    items = _published(store, gid)
    pub, intent = pp.split_items(items)
    # Authoritative binding — снова старая карточка.
    assert pub is not None
    assert int(pub["message_id"]) == 555
    assert int(pub["channel_id"]) == 10
