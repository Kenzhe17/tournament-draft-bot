"""Squad Hub 3.0 — публикация публичной карточки через
ui_bindings CAS/intent-first протокол (реальный PostgreSQL,
pgserver, изолированный кластер).

Проверяемый контракт (services/squad_service):
- первая публикация — intent-first: pending-slot message_id=0,
  одна попытка send, затем published-binding + очистка intent;
- конкурентные ensure_hub_card не создают дубликатов (per-guild
  lock + CAS expected_version на версии kind'а);
- удалённое привязанное сообщение → републикация, старая
  привязка снята;
- свежий pending-intent блокирует повторную публикацию;
- state="unknown" (неподтверждённая доставка) → reconcile по
  nonce-маркеру в истории канала: найдено → published,
  не найдено → честная повторная публикация (не blind retry);
- legacy squad_hub_state усыновляется без дублирования;
- team_store.guild_member_ids — авторитетное PG-множество
  участников для исключения из LFG-каталога.
"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import discord

import storage.db as dbmod
from services import squad_service as svc
from storage import squad_store
from storage.squad_schema import ensure_squad_schema
from storage.team_store import team_store, TeamStoreError
from storage.ui_bindings_store import (
    ui_bindings_store, SETTINGS_KEY)
from models.team import Team

G = 777000
CH = 424200


class _FakeResponse:
    status = 404
    reason = "Not Found"

    async def read(self):
        return b"{}"

    async def release(self):
        pass


class FakeMessage:
    def __init__(self, mid: int, channel: "FakeChannel",
                 text: str = ""):
        self.id = mid
        self.channel = channel
        self.content = text
        self.components = []
        self.edits = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        return self


def _view_text(view) -> str:
    """Извлечь текст из LayoutView (TextDisplay.content)."""
    parts = []

    def _walk(item):
        c = getattr(item, "content", None)
        if isinstance(c, str):
            parts.append(c)
        for attr in ("children", "components"):
            for sub in getattr(item, attr, None) or []:
                _walk(sub)

    for child in getattr(view, "children", []) or []:
        _walk(child)
    return "\n".join(parts)


class FakeChannel:
    def __init__(self, cid: int = CH):
        self.id = cid
        self.messages: dict[int, FakeMessage] = {}
        self.sent: list[FakeMessage] = []
        self._next = 1
        self.send_calls = 0

    async def send(self, view=None, **kwargs):
        self.send_calls += 1
        text = _view_text(view) if view is not None else ""
        msg = FakeMessage(self._next, self, text=text)
        self._next += 1
        self.messages[msg.id] = msg
        self.sent.append(msg)
        return msg

    async def fetch_message(self, mid: int):
        msg = self.messages.get(int(mid))
        if msg is None:
            raise discord.NotFound(_FakeResponse(), "message not found")
        return msg

    async def history(self, limit: int = 50):
        for m in list(self.messages.values())[-int(limit):]:
            yield m

    def delete(self, mid: int) -> None:
        self.messages.pop(int(mid), None)


class FakeGuild:
    def __init__(self, gid: int = G):
        self.id = gid
        self.channels: dict[int, FakeChannel] = {}

    def get_channel(self, cid: int):
        return self.channels.get(int(cid))


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_squad_hub3")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=4, max_size=16)
    prev_url = dbmod.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS teams (
                team_id TEXT PRIMARY KEY,
                team_name TEXT NOT NULL,
                password TEXT NOT NULL DEFAULT '',
                captain_id BIGINT NOT NULL,
                guild_id BIGINT NOT NULL,
                members BIGINT[] NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await ensure_squad_schema(conn)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS bot_settings (
                guild_id BIGINT NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (guild_id, key)
            )
        """)
        for t in ("team_invites", "team_applications", "team_lfg",
                  "team_audit", "squad_hub_state", "teams"):
            await conn.execute(f"DELETE FROM {t}")
        await conn.execute(
            "DELETE FROM bot_settings WHERE key=$1", SETTINGS_KEY)
    team_store._teams.clear()
    svc._HUB_LOCKS.clear()
    try:
        yield pool
    finally:
        team_store._teams.clear()
        svc._HUB_LOCKS.clear()
        dbmod._pool = None
        dbmod.DATABASE_URL = prev_url
        await pool.close()


def _guild_with_channel(gid: int = G, cid: int = CH):
    guild = FakeGuild(gid)
    guild.channels[cid] = FakeChannel(cid)
    return guild, guild.channels[cid]


@pytest.fixture
def hub_channel(monkeypatch):
    """Перенаправить hub_channel_id на тестовый канал."""
    def _set(cid: int = CH):
        monkeypatch.setattr(
            svc, "hub_channel_id", lambda _gid, _c=cid: _c)
    return _set


async def _published(gid: int) -> dict | None:
    items = await ui_bindings_store.get(gid, svc.HUB_KIND)
    pub, _intent = svc._binding_items(items)
    return pub


# ----------------------------------------------------------------------
# Публикация / дедупликация
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_publish_creates_single_binding(pg_pool,
                                                     hub_channel):
    hub_channel()
    guild, ch = _guild_with_channel()
    msg = await svc.ensure_hub_card(None, guild)
    assert msg is not None
    assert ch.send_calls == 1
    pub = await _published(G)
    assert pub is not None
    assert int(pub["message_id"]) == int(msg.id)
    assert (pub.get("payload") or {}).get("state") == "published"
    # nonce-маркер присутствует в тексте карточки
    assert f"squad-hub:{(pub.get('payload') or {}).get('nonce')}" \
        in msg.content


@pytest.mark.asyncio
async def test_ensure_is_idempotent(pg_pool, hub_channel):
    hub_channel()
    guild, ch = _guild_with_channel()
    m1 = await svc.ensure_hub_card(None, guild)
    m2 = await svc.ensure_hub_card(None, guild)
    assert m1 is not None and m2 is not None
    assert int(m1.id) == int(m2.id)
    assert ch.send_calls == 1


@pytest.mark.asyncio
async def test_concurrent_ensure_single_send(pg_pool, hub_channel):
    """Гонка первых публикаций → ровно одно сообщение."""
    hub_channel()
    guild, ch = _guild_with_channel()
    results = await asyncio.gather(*(
        svc.ensure_hub_card(None, guild) for _ in range(6)))
    assert ch.send_calls == 1
    live = [r for r in results if r is not None]
    assert live and all(int(r.id) == int(live[0].id) for r in live)
    pub = await _published(G)
    assert pub is not None


@pytest.mark.asyncio
async def test_dead_bound_message_republishes(pg_pool, hub_channel):
    """Удалённая карточка → новая публикация, старая привязка
    снята, дублей bindings нет."""
    hub_channel()
    guild, ch = _guild_with_channel()
    m1 = await svc.ensure_hub_card(None, guild)
    ch.delete(m1.id)
    m2 = await svc.ensure_hub_card(None, guild)
    assert m2 is not None and int(m2.id) != int(m1.id)
    items = await ui_bindings_store.get(G, svc.HUB_KIND)
    pub, intent = svc._binding_items(items)
    assert pub is not None
    assert int(pub["message_id"]) == int(m2.id)
    assert intent is None
    assert ch.send_calls == 2


# ----------------------------------------------------------------------
# Intent / unknown delivery reconcile
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fresh_pending_intent_blocks_publish(pg_pool,
                                                   hub_channel):
    """Свежий pending-intent другого издателя → ensure ничего
    не отправляет (дedup между процессами)."""
    import time as _t
    hub_channel()
    guild, ch = _guild_with_channel()
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "pending", "nonce": "abc123",
                 "ts": _t.time()})
    msg = await svc.ensure_hub_card(None, guild)
    assert msg is None
    assert ch.send_calls == 0


@pytest.mark.asyncio
async def test_unknown_intent_reconciled_by_nonce(pg_pool,
                                                  hub_channel):
    """Неопределённая доставка: сообщение реально дошло до
    канала — reconcile находит его по nonce и помечает
    published БЕЗ повторной отправки."""
    hub_channel()
    guild, ch = _guild_with_channel()
    nonce = "deadbeef01"
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "unknown", "nonce": nonce, "ts": 0})
    # «Доставленное, но не подтверждённое» сообщение в канале.
    ghost = FakeMessage(9001, ch,
                        text=f"карточка\n-# squad-hub:{nonce}")
    ch.messages[ghost.id] = ghost

    msg = await svc.ensure_hub_card(None, guild)
    assert msg is not None and int(msg.id) == 9001
    assert ch.send_calls == 0  # blind retry не выполнялся
    pub = await _published(G)
    assert pub is not None
    assert int(pub["message_id"]) == 9001
    items = await ui_bindings_store.get(G, svc.HUB_KIND)
    _p, intent = svc._binding_items(items)
    assert intent is None


@pytest.mark.asyncio
async def test_unknown_intent_not_found_republishes(pg_pool,
                                                    hub_channel):
    """Unknown без доказанного сообщения → слот очищается и
    карточка публикуется заново (доказанное отсутствие,
    а не blind retry)."""
    hub_channel()
    guild, ch = _guild_with_channel()
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "unknown", "nonce": "nope",
                 "ts": 0})
    msg = await svc.ensure_hub_card(None, guild)
    assert msg is not None
    assert ch.send_calls == 1
    pub = await _published(G)
    assert pub is not None
    assert int(pub["message_id"]) == int(msg.id)


@pytest.mark.asyncio
async def test_stale_pending_intent_reconciled(pg_pool,
                                               hub_channel):
    """Зависший pending (издатель упал) старше TTL →
    reconcile; без сообщения → очистка + новая публикация."""
    import time as _t
    hub_channel()
    guild, ch = _guild_with_channel()
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "pending", "nonce": "stale",
                 "ts": _t.time() - svc._HUB_INTENT_TTL - 10})
    msg = await svc.ensure_hub_card(None, guild)
    assert msg is not None
    assert ch.send_calls == 1
    pub = await _published(G)
    assert int(pub["message_id"]) == int(msg.id)


# ----------------------------------------------------------------------
# Legacy adopt + refresh
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_legacy_hub_state_adopted(pg_pool, hub_channel):
    """Старая squad_hub_state с живым сообщением → binding
    создаётся усыновлением, новой отправки нет."""
    hub_channel()
    guild, ch = _guild_with_channel()
    legacy = FakeMessage(777, ch, text="старая карточка")
    ch.messages[legacy.id] = legacy
    await squad_store.set_hub_state(G, CH, legacy.id)

    msg = await svc.ensure_hub_card(None, guild)
    assert msg is not None and int(msg.id) == 777
    assert ch.send_calls == 0
    pub = await _published(G)
    assert pub is not None
    assert (pub.get("payload") or {}).get("adopted") == "legacy"


@pytest.mark.asyncio
async def test_hub_refresh_edits_bound_message(pg_pool,
                                               hub_channel):
    """_do_hub_refresh обновляет только привязанное сообщение."""
    hub_channel()
    guild, ch = _guild_with_channel()
    msg = await svc.ensure_hub_card(None, guild)
    await svc._do_hub_refresh(guild)
    assert msg.edits, "bound message was not edited"
    # Чужое сообщение не тронуто
    other = FakeMessage(12345, ch, text="чужое")
    ch.messages[other.id] = other
    await svc._do_hub_refresh(guild)
    assert not other.edits


# ----------------------------------------------------------------------
# Авторитетное множество участников (LFG exclusion)
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_guild_member_ids_authoritative(pg_pool):
    gid = G + 1
    t1 = Team(team_id="", team_name="Alpha", captain_id=100,
              guild_id=gid)
    t2 = Team(team_id="", team_name="Beta", captain_id=200,
              guild_id=gid)
    await team_store.create(t1)
    await team_store.create(t2)
    ids = await team_store.guild_member_ids(gid)
    assert ids == {100, 200}
    # Другой guild не затронут
    assert await team_store.guild_member_ids(G + 2) == set()


@pytest.mark.asyncio
async def test_guild_member_ids_tracks_atomic_join(pg_pool):
    """После join_team член появляется в авторитетном
    множестве — LFG-каталог не покажет его как свободного."""
    gid = G + 3
    team = Team(team_id="", team_name="Gamma", captain_id=300,
                guild_id=gid, join_mode="open", recruiting=True)
    await team_store.create(team)
    await team_store.join_team(team.team_id, 301, gid, via="open")
    ids = await team_store.guild_member_ids(gid)
    assert ids == {300, 301}
    # Выход — членство исчезает из множества
    await team_store.remove_member(team.team_id, 301,
                                   actor_id=300)
    ids = await team_store.guild_member_ids(gid)
    assert ids == {300}
