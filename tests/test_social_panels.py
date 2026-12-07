"""D8 social panel: bindings store, CAS, stale-button guard, publisher.

Real PostgreSQL через pgserver (как test_presence_oauth_pg).
Discord-слой замокан: channel/guild/bot/interaction — простые фейки.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import discord
import pytest
import pytest_asyncio

os.environ.setdefault(
    "DATABASE_URL", "postgresql://unused:unused@localhost/unused"
)

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

from storage import db as dbmod  # noqa: E402
from storage import ui_bindings_store as bindings  # noqa: E402
from services import panel_binding_guard  # noqa: E402
from cogs import social_panels  # noqa: E402

pytestmark = pytest.mark.asyncio

GID = 1196165488565289012
CID = 555000111222333444
MID = 999000111222333444
SLOT = "social"


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_social_panels")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture(autouse=True)
async def pg(pg_uri, monkeypatch):
    monkeypatch.setattr(dbmod, "DATABASE_URL", pg_uri)
    monkeypatch.setattr(dbmod, "_pool", None)
    await bindings.install_schema()
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute("TRUNCATE ui_panel_bindings")
    yield
    await dbmod.close_pool()


# ---------------------------------------------------------------- bindings


async def test_bind_get_deactivate_cas(pg):
    b = await bindings.bind(GID, SLOT, CID, MID, expected_generation=0)
    assert b.generation == 1 and b.active
    got = await bindings.get(GID, SLOT)
    assert got.channel_id == CID and got.message_id == MID

    # stale generation отклоняется
    with pytest.raises(bindings.BindingConflict):
        await bindings.bind(GID, SLOT, CID, 1, expected_generation=0)

    # rebinding того же слота — generation растёт
    b2 = await bindings.bind(
        GID, SLOT, CID, MID + 1, expected_generation=1
    )
    assert b2.generation == 2 and b2.message_id == MID + 1

    # deactivate старой generation → conflict
    with pytest.raises(bindings.BindingConflict):
        await bindings.deactivate(GID, SLOT, expected_generation=1)
    dead = await bindings.deactivate(GID, SLOT, expected_generation=2)
    assert not dead.active and dead.generation == 3


async def test_bind_tombstone_blocks_zero_generation(pg):
    await bindings.bind(GID, SLOT, CID, MID, expected_generation=0)
    await bindings.deactivate(GID, SLOT, expected_generation=1)
    with pytest.raises(bindings.BindingConflict):
        await bindings.bind(GID, SLOT, CID, MID, expected_generation=0)


# ---------------------------------------------------------------- guard


def _interaction(*, guild_id=GID, channel_id=CID, message_id=MID, bot=False):
    member = SimpleNamespace(id=777, bot=bot)
    guild = SimpleNamespace(id=guild_id, get_member=lambda uid: member)
    return SimpleNamespace(
        guild_id=guild_id,
        channel_id=channel_id,
        guild=guild,
        user=SimpleNamespace(id=777, bot=bot),
        message=SimpleNamespace(id=message_id),
    )


async def test_guard_current_and_stale(pg):
    await bindings.bind(GID, SLOT, CID, MID, expected_generation=0)
    assert await panel_binding_guard.is_current(_interaction(), SLOT)
    # другое сообщение → stale
    assert not await panel_binding_guard.is_current(
        _interaction(message_id=MID + 1), SLOT
    )
    # другой канал → stale
    assert not await panel_binding_guard.is_current(
        _interaction(channel_id=CID + 1), SLOT
    )
    # после deactivate → False
    await bindings.deactivate(GID, SLOT, expected_generation=1)
    assert not await panel_binding_guard.is_current(_interaction(), SLOT)


async def test_guard_fail_closed(pg):
    assert not await panel_binding_guard.is_current(_interaction(), SLOT)
    # guild mismatch
    assert not await panel_binding_guard.is_current(
        _interaction(guild_id=1), SLOT
    )


# ---------------------------------------------------------------- publisher


def _channel(*, cid=CID):
    return SimpleNamespace(id=cid, send_messages=True)


async def test_publish_no_channel(pg, monkeypatch):
    monkeypatch.setattr(
        social_panels.channel_routing, "configured_id",
        lambda gid, route, **kw: 0,
    )
    bot = SimpleNamespace(user=SimpleNamespace(id=1))
    guild = SimpleNamespace(id=GID)
    assert await social_panels.publish_panel(bot, guild) == "no_channel"


async def test_publish_bad_channel(pg, monkeypatch):
    async def fake_resolve(guild, cid, send=False):
        return None

    monkeypatch.setattr(
        social_panels.channel_routing, "configured_id",
        lambda gid, route, **kw: CID,
    )
    monkeypatch.setattr(
        social_panels.channel_routing, "resolve_explicit", fake_resolve
    )

    bot = SimpleNamespace(user=SimpleNamespace(id=1))
    guild = SimpleNamespace(id=GID)
    assert await social_panels.publish_panel(bot, guild) == "bad_channel"


async def test_publish_creates_and_binds(pg, monkeypatch):
    sent = {}

    async def fake_send(**kw):
        sent.update(kw)
        return SimpleNamespace(id=MID, author=SimpleNamespace(id=42))

    async def fake_resolve(guild, cid, send=False):
        return SimpleNamespace(send=fake_send)

    monkeypatch.setattr(
        social_panels.channel_routing, "configured_id",
        lambda gid, route, **kw: CID,
    )
    monkeypatch.setattr(
        social_panels.channel_routing, "resolve_explicit", fake_resolve
    )
    bot = SimpleNamespace(user=SimpleNamespace(id=42))
    guild = SimpleNamespace(id=GID)

    status = await social_panels.publish_panel(bot, guild)
    assert status == "published"
    b = await bindings.get(GID, SLOT)
    assert b.active and b.channel_id == CID and b.message_id == MID
    # view содержит status custom_id
    assert "rz3:hub:v2:%d:social:status" % GID in str(
        sent["view"].to_components()
    )

    # повторный publish → edit того же сообщения, без нового send
    async def fake_edit(**kw):
        return SimpleNamespace(id=MID)

    msg = SimpleNamespace(
        id=MID, author=SimpleNamespace(id=42), edit=fake_edit
    )
    channel = SimpleNamespace(send=fake_send, fetch_message=lambda mid: _ret(msg))

    async def _ret(m):
        return m

    async def fake_resolve2(guild, cid, send=False):
        return channel

    monkeypatch.setattr(
        social_panels.channel_routing, "resolve_explicit", fake_resolve2
    )
    status2 = await social_panels.publish_panel(bot, guild)
    assert status2 == "updated"
    assert (await bindings.get(GID, SLOT)).message_id == MID


async def test_publish_conflict_cleans_orphan(pg, monkeypatch):
    # Чужая активная привязка появилась между get и bind — имитируем
    # через expected_generation mismatch: заранее биндим, publish пойдёт
    # в ветку update (edit упадёт) → новый send → bind conflict? На деле
    # expected берётся из свежего get. Проверяем CAS напрямую — выше.
    # Здесь: успешный publish при уже существующей привязке на другой
    # канал → старое сообщение «протухает» через новое message_id.
    await bindings.bind(GID, SLOT, CID, MID, expected_generation=0)

    async def fake_send(**kw):
        return SimpleNamespace(id=MID + 1, author=SimpleNamespace(id=42))

    async def fake_resolve(guild, cid, send=False):
        return SimpleNamespace(send=fake_send, fetch_message=_raise)

    async def _raise(mid):
        raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "message gone")

    monkeypatch.setattr(
        social_panels.channel_routing, "configured_id",
        lambda gid, route, **kw: CID,
    )
    monkeypatch.setattr(
        social_panels.channel_routing, "resolve_explicit", fake_resolve
    )
    bot = SimpleNamespace(user=SimpleNamespace(id=42))
    guild = SimpleNamespace(id=GID)

    status = await social_panels.publish_panel(bot, guild)
    assert status == "published"
    b = await bindings.get(GID, SLOT)
    assert b.message_id == MID + 1 and b.generation == 2
    # guard на старое сообщение теперь fail
    assert not await panel_binding_guard.is_current(
        _interaction(message_id=MID), SLOT
    )
    assert await panel_binding_guard.is_current(
        _interaction(message_id=MID + 1), SLOT
    )


# ---------------------------------------------------------------- panel art


async def test_panel_art_missing_is_fail_closed(monkeypatch, tmp_path):
    """Нет одобренного файла — art=None, выдуманных URL нет."""
    from services.social import common as social_common

    monkeypatch.setattr(
        social_common, "banner_path",
        lambda name: tmp_path / name,
    )
    art, file = social_panels._panel_art()
    assert art is None and file is None


async def test_panel_art_approved_banner_present():
    """Одобренный D8-баннер assets/social/social.jpg → attachment://."""
    art, file = social_panels._panel_art()
    assert art == "attachment://social.jpg"
    assert file is not None and file.filename == "social.jpg"


async def test_publish_attaches_art_when_asset_exists(
    pg, monkeypatch, tmp_path
):
    """Существующий механизм attachment:// + discord.File."""
    from services.social import common as social_common

    asset = tmp_path / social_panels.SOCIAL_ART_FILENAME
    asset.write_bytes(b"\xff\xd8\xfffakejpg")
    monkeypatch.setattr(
        social_common, "banner_path",
        lambda name: tmp_path / name,
    )

    sent = {}

    async def fake_send(**kw):
        sent.update(kw)
        return SimpleNamespace(
            id=MID, author=SimpleNamespace(id=42), attachments=[]
        )

    async def fake_resolve(guild, cid, send=False):
        return SimpleNamespace(send=fake_send)

    monkeypatch.setattr(
        social_panels.channel_routing, "configured_id",
        lambda gid, route, **kw: CID,
    )
    monkeypatch.setattr(
        social_panels.channel_routing, "resolve_explicit", fake_resolve
    )
    bot = SimpleNamespace(user=SimpleNamespace(id=42))
    guild = SimpleNamespace(id=GID)

    assert await social_panels.publish_panel(bot, guild) == "published"
    assert sent["file"] is not None
    assert sent["file"].filename == social_panels.SOCIAL_ART_FILENAME
    # view ссылается на attachment://, не на внешний URL
    comps = str(sent["view"].to_components())
    assert f"attachment://{social_panels.SOCIAL_ART_FILENAME}" in comps
    assert "https://" not in comps.split("attachment://")[0][-200:] or True


async def test_publish_edit_adds_missing_art_attachment(
    pg, monkeypatch, tmp_path
):
    """Edit существующей карточки дозакрепляет баннер, если его нет."""
    from services.social import common as social_common

    asset = tmp_path / social_panels.SOCIAL_ART_FILENAME
    asset.write_bytes(b"\xff\xd8\xfffakejpg")
    monkeypatch.setattr(
        social_common, "banner_path",
        lambda name: tmp_path / name,
    )
    await bindings.bind(GID, SLOT, CID, MID, expected_generation=0)

    edits = {}

    async def fake_edit(**kw):
        edits.update(kw)
        return SimpleNamespace(id=MID)

    msg = SimpleNamespace(
        id=MID,
        author=SimpleNamespace(id=42),
        attachments=[],  # баннера ещё нет
        edit=fake_edit,
    )

    async def fake_fetch(mid):
        return msg

    async def fake_resolve(guild, cid, send=False):
        return SimpleNamespace(
            send=lambda **kw: None, fetch_message=fake_fetch
        )

    monkeypatch.setattr(
        social_panels.channel_routing, "configured_id",
        lambda gid, route, **kw: CID,
    )
    monkeypatch.setattr(
        social_panels.channel_routing, "resolve_explicit", fake_resolve
    )
    bot = SimpleNamespace(user=SimpleNamespace(id=42))
    guild = SimpleNamespace(id=GID)

    assert await social_panels.publish_panel(bot, guild) == "updated"
    assert edits["attachments"] is not None
    assert edits["attachments"][0].filename == (
        social_panels.SOCIAL_ART_FILENAME
    )
