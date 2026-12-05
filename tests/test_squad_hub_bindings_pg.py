"""Squad Hub 3.0 — публикация публичной карточки через
ui_bindings CAS/intent-first протокол (реальный PostgreSQL,
pgserver, изолированный кластер).

Проверяемый контракт (services/squad_service, Session 13
hardening):

- согласованный items+version snapshot (Wave II
  ``ui_bindings_store.snapshot``): все переходы — intent claim,
  unknown delivery, published confirmation, intent removal,
  legacy adoption, dead-binding removal, reconciliation —
  выполняются с правильным ``expected_version``; CAS-конфликт
  → re-read/reconcile, не unconditional overwrite;
- независимые издатели БЕЗ общего asyncio.Lock — корректность
  только на CAS (тесты вызывают ``_ensure_hub_card`` напрямую);
- unknown delivery: reconcile сканирует историю ОТ intent.ts
  (не «limit=50»); неполный скан/Forbidden/timeout/кэш-мисс —
  unknown state, intent сохраняется, дубли блокируются;
- доказательство владения: author==bot + guild + channel +
  nonce — скопированный nonce в чужом сообщении не привязывается;
- NotFound vs Forbidden: только подтверждённый NotFound
  разрешает замену/републикацию; unknown — fail closed;
- persistent callbacks: add_view для bound message_id,
  guild-check в callbacks;
- team_store.guild_member_ids — авторитетное PG-множество.
"""

from __future__ import annotations

import asyncio
import time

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
BOT_ID = 909090


class _FakeResponse:
    status = 404
    reason = "Not Found"

    async def read(self):
        return b"{}"

    async def release(self):
        pass


class FakeUser:
    def __init__(self, uid: int, *, bot: bool = True):
        self.id = uid
        self.bot = bot
        self.display_name = f"user{uid}"


class FakeMessage:
    def __init__(self, mid: int, channel: "FakeChannel",
                 text: str = "", author_id: int = BOT_ID):
        self.id = mid
        self.channel = channel
        self.guild = channel.guild
        self.content = text
        self.components = []
        self.edits = []
        self.author = FakeUser(author_id)

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        return self

    async def delete(self):
        self.channel.messages.pop(self.id, None)


def _view_text(view) -> str:
    """Извлечь текст из LayoutView (TextDisplay.content + labels)."""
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


def _view_buttons(view) -> list:
    """Все Button-элементы LayoutView (вложенные в Container)."""
    out = []

    def _walk(item):
        if isinstance(item, discord.ui.Button):
            out.append(item)
        for attr in ("children", "components"):
            for sub in getattr(item, attr, None) or []:
                _walk(sub)

    for child in getattr(view, "children", []) or []:
        _walk(child)
    return out


class FakeChannel:
    """Messageable с fetch/history и инъекцией сбоев."""

    def __init__(self, cid: int = CH, guild: "FakeGuild" | None = None):
        self.id = cid
        self.guild = guild
        self.messages: dict[int, FakeMessage] = {}
        self.sent: list[FakeMessage] = []
        self._next = 1
        self.send_calls = 0
        self.fail_send: Exception | None = None
        self.forbidden_fetch = False
        self.forbidden_history = False
        self.send_hook = None  # async fn(msg) — сайд-эффект после send

    async def send(self, view=None, **kwargs):
        self.send_calls += 1
        if self.fail_send is not None:
            raise self.fail_send
        text = _view_text(view) if view is not None else ""
        msg = FakeMessage(self._next, self, text=text)
        self._next += 1
        self.messages[msg.id] = msg
        self.sent.append(msg)
        if self.send_hook is not None:
            await self.send_hook(msg)
        return msg

    async def fetch_message(self, mid: int):
        if self.forbidden_fetch:
            raise discord.Forbidden(
                _FakeResponse(), "missing access")
        msg = self.messages.get(int(mid))
        if msg is None:
            raise discord.NotFound(_FakeResponse(), "message not found")
        return msg

    async def history(self, limit=None, after=None, **_kw):
        if self.forbidden_history:
            raise discord.Forbidden(
                _FakeResponse(), "missing access")
        msgs = list(self.messages.values())
        # ``after`` — snowflake-граница; fake-id не snowflake,
        # тестовый набор мал — фильтр не применяем.
        if limit is None:
            for m in msgs:
                yield m
        else:
            for m in msgs[-int(limit):]:
                yield m

    def delete(self, mid: int) -> None:
        self.messages.pop(int(mid), None)


class FakeGuild:
    """guild.channels — кэш; channel_db — «авторитетное» хранилище
    для fetch_channel (cache miss ≠ канал удалён)."""

    def __init__(self, gid: int = G):
        self.id = gid
        self.channels: dict[int, FakeChannel] = {}
        self.channel_db: dict[int, FakeChannel] = {}

    def get_channel(self, cid: int):
        return self.channels.get(int(cid))

    async def fetch_channel(self, cid: int):
        ch = self.channel_db.get(int(cid))
        if ch is None:
            raise discord.NotFound(_FakeResponse(), "channel not found")
        return ch

    def drop_channel_cache(self, cid: int) -> None:
        self.channels.pop(int(cid), None)


class FakeBot:
    def __init__(self, guilds=()):
        self.user = FakeUser(BOT_ID)
        self.guilds = list(guilds)
        self.views: list[tuple[object, int | None]] = []

    def add_view(self, view, message_id=None):
        self.views.append((view, message_id))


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
    svc._HUB_VIEW_BOUND.clear()
    for _t in svc._HUB_ENSURE_TASKS.values():
        _t.cancel()
    svc._HUB_ENSURE_TASKS.clear()
    svc._HUB_ENSURE_CTX.clear()
    try:
        yield pool
    finally:
        team_store._teams.clear()
        svc._HUB_LOCKS.clear()
        svc._HUB_VIEW_BOUND.clear()
        for _t in svc._HUB_ENSURE_TASKS.values():
            _t.cancel()
        svc._HUB_ENSURE_TASKS.clear()
        svc._HUB_ENSURE_CTX.clear()
        dbmod._pool = None
        dbmod.DATABASE_URL = prev_url
        await pool.close()


def _guild_with_channel(gid: int = G, cid: int = CH):
    guild = FakeGuild(gid)
    ch = FakeChannel(cid, guild=guild)
    guild.channels[cid] = ch
    guild.channel_db[cid] = ch
    return guild, ch


def _bot(guild=None):
    return FakeBot(guilds=[guild] if guild is not None else [])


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


async def _intent(gid: int) -> dict | None:
    items = await ui_bindings_store.get(gid, svc.HUB_KIND)
    _pub, intent = svc._binding_items(items)
    return intent


async def _age_recovery(gid: int) -> dict:
    """Состарить recovery-claim intent'а за TTL (test setup).

    Возвращает payload intent'а. Имитирует истечение
    recovery-окна без реального sleep."""
    items = await ui_bindings_store.get(gid, svc.HUB_KIND)
    _pub, intent = svc._binding_items(items)
    assert intent is not None
    payload = dict(intent.get("payload") or {})
    assert payload.get("recovery") is True
    payload["updated_at"] = time.time() - svc._HUB_INTENT_TTL - 1
    await ui_bindings_store.upsert(
        gid, svc.HUB_KIND, int(intent["channel_id"]), 0,
        payload=payload)
    return payload


# ----------------------------------------------------------------------
# Публикация / дедупликация
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_publish_creates_single_binding(pg_pool,
                                                     hub_channel):
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None
    assert ch.send_calls == 1
    pub = await _published(G)
    assert pub is not None
    assert int(pub["message_id"]) == int(msg.id)
    assert (pub.get("payload") or {}).get("state") == "published"
    nonce = (pub.get("payload") or {}).get("nonce")
    # delivery-маркер — muted-футер, минимум технического шума
    assert f"squad hub · {nonce}" in msg.content
    # persistent view зарегистрирован для bound message_id
    assert any(mid == int(msg.id) for _v, mid in bot.views)


@pytest.mark.asyncio
async def test_ensure_is_idempotent(pg_pool, hub_channel):
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    m1 = await svc.ensure_hub_card(bot, guild)
    m2 = await svc.ensure_hub_card(bot, guild)
    assert m1 is not None and m2 is not None
    assert int(m1.id) == int(m2.id)
    assert ch.send_calls == 1


@pytest.mark.asyncio
async def test_concurrent_ensure_single_send(pg_pool, hub_channel):
    """Гонка первых публикаций через ensure (с lock) → 1 send."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    results = await asyncio.gather(*(
        svc.ensure_hub_card(bot, guild) for _ in range(6)))
    assert ch.send_calls == 1
    live = [r for r in results if r is not None]
    assert live and all(int(r.id) == int(live[0].id) for r in live)
    pub = await _published(G)
    assert pub is not None


@pytest.mark.asyncio
async def test_independent_publishers_without_lock(pg_pool,
                                                   hub_channel):
    """Два НЕЗАВИСИМЫХ издателя (без общего asyncio.Lock,
    имитация разных процессов) с устаревшими snapshot —
    CAS claim'а пропускает ровно одного, send один."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot1, bot2 = _bot(guild), _bot(guild)
    results = await asyncio.gather(
        svc._ensure_hub_card(bot1, guild),
        svc._ensure_hub_card(bot2, guild))
    assert ch.send_calls == 1
    live = [r for r in results if r is not None]
    assert live and all(int(r.id) == int(live[0].id) for r in live)
    items = await ui_bindings_store.get(G, svc.HUB_KIND)
    pub, intent = svc._binding_items(items)
    assert pub is not None and intent is None


@pytest.mark.asyncio
async def test_dead_bound_message_republishes(pg_pool, hub_channel):
    """Подтверждённый NotFound привязанного сообщения →
    привязка снята CAS'ом, новая публикация."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    m1 = await svc.ensure_hub_card(bot, guild)
    ch.delete(m1.id)
    m2 = await svc.ensure_hub_card(bot, guild)
    assert m2 is not None and int(m2.id) != int(m1.id)
    items = await ui_bindings_store.get(G, svc.HUB_KIND)
    pub, intent = svc._binding_items(items)
    assert pub is not None
    assert int(pub["message_id"]) == int(m2.id)
    assert intent is None
    assert ch.send_calls == 2


# ----------------------------------------------------------------------
# NotFound vs Forbidden (P0.3)
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_forbidden_fetch_keeps_binding(pg_pool, hub_channel):
    """Forbidden при fetch привязанного сообщения → unknown:
    привязка НЕ снимается, републикация НЕ выполняется."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    m1 = await svc.ensure_hub_card(bot, guild)
    ch.forbidden_fetch = True
    try:
        msg = await svc.ensure_hub_card(bot, guild)
    finally:
        ch.forbidden_fetch = False
    assert msg is None
    assert ch.send_calls == 1  # без републикации
    pub = await _published(G)
    assert pub is not None
    assert int(pub["message_id"]) == int(m1.id)


@pytest.mark.asyncio
async def test_channel_cache_miss_authoritative_lookup(
        pg_pool, hub_channel):
    """Кэш-промах канала ≠ удаление: fetch_channel находит
    канал — привязанное сообщение возвращается."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    m1 = await svc.ensure_hub_card(bot, guild)
    guild.drop_channel_cache(CH)
    assert guild.get_channel(CH) is None
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None and int(msg.id) == int(m1.id)
    assert ch.send_calls == 1


@pytest.mark.asyncio
async def test_channel_gone_republishes_in_configured(
        pg_pool, hub_channel):
    """Канал доказанно удалён (fetch_channel NotFound) →
    привязка мертва; publish идёт в настроенный канал."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    m1 = await svc.ensure_hub_card(bot, guild)
    # удаляем и из кэша, и из «авторитетного» хранилища
    guild.channels.pop(CH, None)
    guild.channel_db.pop(CH, None)
    # перенастраиваем hub на новый канал
    ch2 = FakeChannel(555, guild=guild)
    guild.channels[555] = ch2
    guild.channel_db[555] = ch2
    import unittest.mock as _m
    with _m.patch.object(svc, "hub_channel_id",
                         lambda _g, _c=555: _c):
        m2 = await svc.ensure_hub_card(bot, guild)
    assert m2 is not None
    assert int(m2.channel.id) == 555
    pub = await _published(G)
    assert int(pub["channel_id"]) == 555


# ----------------------------------------------------------------------
# Intent / unknown delivery reconcile (P0.2)
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fresh_pending_intent_blocks_publish(pg_pool,
                                                   hub_channel):
    """Свежий pending-intent → ensure не трогает: recovery-
    claim не обгоняет send другого издателя."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "pending", "nonce": "abc123",
                 "ts": time.time()})
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is None
    assert ch.send_calls == 0


@pytest.mark.asyncio
async def test_unknown_intent_reconciled_by_nonce(pg_pool,
                                                  hub_channel):
    """Неопределённая доставка: сообщение дошло — reconcile
    находит по nonce + author/guild/channel proof →
    published БЕЗ повторной отправки."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    nonce = "deadbeef01"
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "unknown", "nonce": nonce, "ts": 0})
    ghost = FakeMessage(9001, ch, text=f"карточка\n-# x {nonce}")
    ch.messages[ghost.id] = ghost

    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None and int(msg.id) == 9001
    assert ch.send_calls == 0  # blind retry не выполнялся
    pub = await _published(G)
    assert pub is not None
    assert int(pub["message_id"]) == 9001
    assert (pub.get("payload") or {}).get("reconciled") is True
    items = await ui_bindings_store.get(G, svc.HUB_KIND)
    _p, intent = svc._binding_items(items)
    assert intent is None
    # persistent view зарегистрирован для reconciled-сообщения
    assert any(mid == 9001 for _v, mid in bot.views)


@pytest.mark.asyncio
async def test_unknown_intent_not_found_republishes(pg_pool,
                                                    hub_channel):
    """Полный скан без nonce → доказанное отсутствие →
    recovery-claim; TTL НЕ авторизует resend — intent живёт
    до операторской сверки (operator_clear_intent), после
    которой карточка публикуется заново."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "unknown", "nonce": "nope",
                 "ts": 0})
    # Первый проход: отсутствие доказано, recovery-claim.
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is None
    assert ch.send_calls == 0
    intent = await _intent(G)
    assert intent is not None
    assert (intent.get("payload") or {}).get("recovery") is True
    # Recovery за TTL — send ВСЁ РАВНО запрещён: таймаут не
    # доказывает завершение исходного Discord-запроса.
    await _age_recovery(G)
    assert await svc.ensure_hub_card(bot, guild) is None
    assert ch.send_calls == 0
    # Операторская сверка снимает intent → публикация разрешена.
    assert await svc._PUBLISHER.operator_clear_intent(
        G, CH, expected_nonce="nope", actor="test",
        reason="manual review", evidence="channel inspected",
        delivery_reconciled_evidence="test: no live dup") == "cleared"
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None
    assert ch.send_calls == 1
    pub = await _published(G)
    assert pub is not None
    assert int(pub["message_id"]) == int(msg.id)


@pytest.mark.asyncio
async def test_stale_pending_intent_reconciled(pg_pool,
                                               hub_channel):
    """Зависший pending (send успешен, процесс упал до
    binding commit) старше TTL → reconcile находит сообщение
    по nonce → привязка без новой отправки."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    nonce = "restart01"
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "pending", "nonce": nonce,
                 "ts": time.time() - svc._HUB_INTENT_TTL - 10})
    # «Отправленное, но не привязанное» сообщение в канале.
    ghost = FakeMessage(9100, ch, text=f"-# squad hub · {nonce}")
    ch.messages[ghost.id] = ghost
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None and int(msg.id) == 9100
    assert ch.send_calls == 0
    pub = await _published(G)
    assert int(pub["message_id"]) == 9100


@pytest.mark.asyncio
async def test_reconcile_finds_message_beyond_50(pg_pool,
                                                hub_channel):
    """Nonce-сообщение старше последних 50 — старый
    limit=50 scan его бы пропустил и ложно «доказал»
    отсутствие; глубокий скан от intent.ts находит."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    nonce = "deepnonce1"
    # 60 «чужих» сообщений + ghost с nonce (всего 61).
    for i in range(60):
        ch.messages[100 + i] = FakeMessage(
            100 + i, ch, text=f"filler {i}",
            author_id=111)
    ghost = FakeMessage(50, ch, text=f"-# squad hub · {nonce}")
    ch.messages[ghost.id] = ghost
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "unknown", "nonce": nonce, "ts": 0})
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None and int(msg.id) == 50
    assert ch.send_calls == 0
    pub = await _published(G)
    assert int(pub["message_id"]) == 50


@pytest.mark.asyncio
async def test_reconcile_forbidden_history_keeps_intent(
        pg_pool, hub_channel):
    """Forbidden при скане истории → unknown state: intent
    сохраняется, дублирующая публикация блокируется."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "unknown", "nonce": "nope",
                 "ts": 0})
    ch.forbidden_history = True
    try:
        msg = await svc.ensure_hub_card(bot, guild)
    finally:
        ch.forbidden_history = False
    assert msg is None
    assert ch.send_calls == 0
    intent = await _intent(G)
    assert intent is not None  # НЕ очищен — состояние не доказано


@pytest.mark.asyncio
async def test_reconcile_copied_nonce_foreign_message(
        pg_pool, hub_channel):
    """Nonce в сообщении НЕ от бота — не доказательство:
    привязка не создаётся, publish идёт заново."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    nonce = "copied001"
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "unknown", "nonce": nonce, "ts": 0})
    evil = FakeMessage(9200, ch, text=f"-# squad hub · {nonce}",
                       author_id=424242)  # чужой пользователь
    ch.messages[evil.id] = evil
    # Отсутствие доказано → recovery-claim, send отложен.
    assert await svc.ensure_hub_card(bot, guild) is None
    assert ch.send_calls == 0
    # Даже за TTL send не авторизован — операторская сверка.
    await _age_recovery(G)
    assert await svc.ensure_hub_card(bot, guild) is None
    assert ch.send_calls == 0
    assert await svc._PUBLISHER.operator_clear_intent(
        G, CH, expected_nonce=nonce, actor="test",
        reason="manual review", evidence="channel inspected",
        delivery_reconciled_evidence="test: no live dup") \
        == "cleared"
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None and int(msg.id) != 9200
    assert ch.send_calls == 1
    pub = await _published(G)
    assert int(pub["message_id"]) == int(msg.id)


@pytest.mark.asyncio
async def test_reconcile_wrong_guild_message_rejected(
        pg_pool, hub_channel):
    """Nonce-сообщение из другого guild — не доказательство."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    nonce = "wronggld1"
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "unknown", "nonce": nonce, "ts": 0})
    other_guild = FakeGuild(G + 99)
    other_ch = FakeChannel(CH, guild=other_guild)
    foreign = FakeMessage(9300, other_ch,
                          text=f"-# squad hub · {nonce}")
    # «просочилось» в историю нашего канала с чужим guild
    foreign.guild = other_guild
    ch.messages[foreign.id] = foreign
    assert await svc.ensure_hub_card(bot, guild) is None
    assert ch.send_calls == 0
    await _age_recovery(G)
    assert await svc.ensure_hub_card(bot, guild) is None
    assert ch.send_calls == 0
    assert await svc._PUBLISHER.operator_clear_intent(
        G, CH, expected_nonce=nonce, actor="test",
        reason="manual review", evidence="channel inspected",
        delivery_reconciled_evidence="test: no live dup") \
        == "cleared"
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None and int(msg.id) != 9300
    assert ch.send_calls == 1


# ----------------------------------------------------------------------
# CAS conflict при подтверждении / дубли (P0.1/P0.2)
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_confirm_detects_concurrent_published(pg_pool,
                                                    hub_channel):
    """Пока шёл send, другой издатель подтвердил свою
    карточку → _confirm возвращает 'duplicate' и чужое
    сообщение — наш send становится доказанным дублем."""
    hub_channel()
    guild, ch = _guild_with_channel()
    m1 = FakeMessage(101, ch, text="card")
    ch.messages[101] = m1
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 101,
        payload={"state": "published", "nonce": "other"})
    m2 = FakeMessage(102, ch, text="ours")
    ch.messages[102] = m2
    outcome, other = await svc._confirm_hub_publish(
        guild, ch, 102, "oursnonce")
    assert outcome == "duplicate"
    assert other is not None and int(other.id) == 101


@pytest.mark.asyncio
async def test_publish_race_duplicate_removed(pg_pool,
                                              hub_channel):
    """Гонка: наш send завершился, но параллельный издатель
    уже опубликовал карточку → наш дубль удаляется,
    возвращается авторитетное сообщение."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)

    async def _racing_send(view=None, **kw):
        msg = await FakeChannel.send(ch, view=view, **kw)
        # «Параллельный издатель» подтверждает свою карточку.
        other = FakeMessage(999, ch, text="other card")
        ch.messages[999] = other
        await ui_bindings_store.upsert(
            G, svc.HUB_KIND, CH, 999,
            payload={"state": "published", "nonce": "other"})
        return msg

    ch.send = _racing_send  # type: ignore[assignment]
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None and int(msg.id) == 999
    pub = await _published(G)
    assert int(pub["message_id"]) == 999


@pytest.mark.asyncio
async def test_legacy_adopt_cas_dedup(pg_pool, hub_channel):
    """Два независимых ensure при живом legacy-состоянии →
    adopt-CAS пропускает одного, дублей нет, send=0."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot1, bot2 = _bot(guild), _bot(guild)
    legacy = FakeMessage(777, ch, text="старая карточка")
    ch.messages[legacy.id] = legacy
    await squad_store.set_hub_state(G, CH, legacy.id)
    results = await asyncio.gather(
        svc._ensure_hub_card(bot1, guild),
        svc._ensure_hub_card(bot2, guild))
    assert ch.send_calls == 0
    live = [r for r in results if r is not None]
    assert live and all(int(r.id) == 777 for r in live)
    pub = await _published(G)
    assert pub is not None
    assert int(pub["message_id"]) == 777
    assert (pub.get("payload") or {}).get("adopted") == "legacy"


@pytest.mark.asyncio
async def test_legacy_adopt_vs_fresh_intent(pg_pool, hub_channel):
    """Legacy adopt не должен обгонять свежий intent другого
    издателя: intent pending → ensure возвращает None."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    legacy = FakeMessage(777, ch, text="старая карточка")
    ch.messages[legacy.id] = legacy
    await squad_store.set_hub_state(G, CH, legacy.id)
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "pending", "nonce": "race01",
                 "ts": time.time()})
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is None
    assert ch.send_calls == 0
    assert await _published(G) is None


# ----------------------------------------------------------------------
# Legacy adopt + refresh + persistent views
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_legacy_hub_state_adopted(pg_pool, hub_channel):
    """Старая squad_hub_state с живым сообщением → binding
    создаётся усыновлением, новой отправки нет."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    legacy = FakeMessage(777, ch, text="старая карточка")
    ch.messages[legacy.id] = legacy
    await squad_store.set_hub_state(G, CH, legacy.id)

    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None and int(msg.id) == 777
    assert ch.send_calls == 0
    pub = await _published(G)
    assert pub is not None
    assert (pub.get("payload") or {}).get("adopted") == "legacy"
    assert any(mid == 777 for _v, mid in bot.views)


@pytest.mark.asyncio
async def test_hub_refresh_edits_bound_message(pg_pool,
                                               hub_channel):
    """_do_hub_refresh обновляет только привязанное сообщение."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    msg = await svc.ensure_hub_card(bot, guild)
    await svc._do_hub_refresh(guild)
    assert msg.edits, "bound message was not edited"
    other = FakeMessage(12345, ch, text="чужое")
    ch.messages[other.id] = other
    await svc._do_hub_refresh(guild)
    assert not other.edits


@pytest.mark.asyncio
async def test_hub_refresh_forbidden_keeps_binding(pg_pool,
                                                   hub_channel):
    """Forbidden при refresh-fetch → привязка сохраняется,
    сообщение не редактируется, републикации нет."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    m1 = await svc.ensure_hub_card(bot, guild)
    ch.forbidden_fetch = True
    try:
        await svc._do_hub_refresh(guild)
    finally:
        ch.forbidden_fetch = False
    assert not m1.edits
    assert ch.send_calls == 1
    assert await _published(G) is not None


@pytest.mark.asyncio
async def test_restore_registers_view_for_bound(pg_pool,
                                                hub_channel):
    """restore_hub_views регистрирует SquadHubView только для
    живого bound-сообщения."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    msg = await svc.ensure_hub_card(bot, guild)
    svc._HUB_VIEW_BOUND.clear()
    bot.views.clear()
    n = await svc.restore_hub_views(bot)
    assert n >= 1
    assert any(mid == int(msg.id) for _v, mid in bot.views)


# ----------------------------------------------------------------------
# Визуальный контракт карточки
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hub_card_visual_contract(pg_pool, hub_channel):
    """Social-Aesthetic: header/title/description, реальные
    счётчики, 5 действий, unicode-fallback эмодзи, nonce в
    muted-футере."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    msg = await svc.ensure_hub_card(bot, guild)
    text = msg.content
    assert "find your people" in text
    assert "squad hub" in text.lower()
    assert "Найди своих. Играй вместе." in text
    assert "Команды:" in text
    assert "Ведут набор:" in text
    assert "Ищут команду:" in text
    view = svc.render_hub_card({"teams": 1, "recruiting": 2,
                                "lfg": 3}, nonce="x1")
    buttons = _view_buttons(view)
    labels = [getattr(b, "label", "") for b in buttons]
    assert labels == ["Найти команду", "Создать", "Ищу команду",
                      "Моя команда", "Приглашения"]
    cids = [b.custom_id for b in buttons]
    assert cids == ["squad:find", "squad:create", "squad:lfg",
                    "squad:mine", "squad:invites"]
    # unicode-fallback эмодзи на кнопках (registry, без новых ключей)
    assert all(getattr(b, "emoji", None) is not None for b in buttons)
    # nonce — muted-футер, не баннер
    assert "-# squad hub · x1" in _view_text(view)


# ----------------------------------------------------------------------
# Integration residuals: ts/updated_at, nonce-фехтинг, recovery-gate,
# orphan-callbacks
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_intent_ts_preserved_on_unknown_transition(pg_pool):
    """pending → unknown сохраняет исходный ts создания;
    updated_at фиксирует время перехода отдельно."""
    created = time.time() - 100
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "pending", "nonce": "keepnonce",
                 "ts": created, "updated_at": created})
    await svc._mark_intent_unknown(G, CH, "keepnonce",
                                   created_ts=created)
    intent = await _intent(G)
    assert intent is not None
    payload = intent.get("payload") or {}
    assert payload.get("state") == "unknown"
    assert payload.get("nonce") == "keepnonce"
    assert payload.get("ts") == created  # НЕ сброшен на now
    assert payload.get("updated_at") > created


@pytest.mark.asyncio
async def test_send_failure_marks_unknown_with_ts(pg_pool,
                                                   hub_channel):
    """E2E: send упал → intent unknown; ts — время claim'а,
    updated_at — время перехода, nonce сохранён."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    ch.fail_send = RuntimeError("discord down")
    before = time.time()
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is None
    intent = await _intent(G)
    assert intent is not None
    payload = intent.get("payload") or {}
    assert payload.get("state") == "unknown"
    assert payload.get("ts") >= before
    assert payload.get("updated_at") >= payload.get("ts")
    assert payload.get("nonce")


@pytest.mark.asyncio
async def test_mark_intent_unknown_fenced_by_nonce(pg_pool):
    """Чужой nonce не должен перезаписывать intent другого
    издателя: _mark_intent_unknown — no-op при mismatch."""
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "pending", "nonce": "ownerA",
                 "ts": time.time()})
    await svc._mark_intent_unknown(G, CH, "intruderB")
    intent = await _intent(G)
    payload = intent.get("payload") or {}
    assert payload.get("nonce") == "ownerA"
    assert payload.get("state") == "pending"


@pytest.mark.asyncio
async def test_confirm_orphan_on_superseded_intent(pg_pool,
                                                   hub_channel):
    """Intent перехвачен другим nonce → confirm возвращает
    'orphan': наше сообщение НЕ становится привязкой."""
    hub_channel()
    guild, ch = _guild_with_channel()
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "pending", "nonce": "newowner",
                 "ts": time.time()})
    ours = FakeMessage(5001, ch, text="squad hub")
    ch.messages[ours.id] = ours
    outcome, _ = await svc._confirm_hub_publish(
        guild, ch, ours.id, "oldnonce")
    assert outcome == "orphan"
    assert await _published(G) is None
    # чужой intent не тронут
    intent = await _intent(G)
    assert (intent.get("payload") or {}).get("nonce") == "newowner"


@pytest.mark.asyncio
async def test_confirm_bound_keeps_foreign_intent(pg_pool,
                                                  hub_channel):
    """Retry-confirm: published уже наш, intent — чужой →
    'bound', чужой intent НЕ снимается."""
    hub_channel()
    guild, ch = _guild_with_channel()
    msg = FakeMessage(5002, ch, text="squad hub")
    ch.messages[msg.id] = msg
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, int(msg.id),
        payload={"state": "published", "nonce": "ours"})
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "pending", "nonce": "foreign",
                 "ts": time.time()})
    outcome, _ = await svc._confirm_hub_publish(
        guild, ch, int(msg.id), "ours")
    assert outcome == "bound"
    intent = await _intent(G)
    assert intent is not None
    assert (intent.get("payload") or {}).get("nonce") == "foreign"


@pytest.mark.asyncio
async def test_recovery_gate_blocks_while_publisher_active(
        pg_pool, hub_channel):
    """Stale pending + доказанное отсутствие → recovery-claim:
    send НЕ авторизован, пока исходный издатель может быть
    активен. Только после TTL — снятие intent и publish."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    old_ts = time.time() - svc._HUB_INTENT_TTL - 30
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "pending", "nonce": "slowpub",
                 "ts": old_ts, "updated_at": old_ts})
    # Проход 1: скан доказал отсутствие → recovery-claim.
    assert await svc.ensure_hub_card(bot, guild) is None
    assert ch.send_calls == 0
    intent = await _intent(G)
    payload = intent.get("payload") or {}
    assert payload.get("state") == "unknown"
    assert payload.get("recovery") is True
    assert payload.get("nonce") == "slowpub"
    assert payload.get("ts") == old_ts  # созданный ts сохранён
    # Отложенный retry запланирован — ensure на старте не
    # перезапустится; retry продолжает reconcile до
    # доказательства или операторской сверки.
    assert G in svc._HUB_ENSURE_TASKS
    # Проход 2: recovery свежий — send всё ещё заблокирован.
    assert await svc.ensure_hub_card(bot, guild) is None
    assert ch.send_calls == 0
    # Проход 3: recovery старше TTL — send ВСЁ РАВНО
    # заблокирован (таймаут ≠ завершение исходного запроса).
    await _age_recovery(G)
    assert await svc.ensure_hub_card(bot, guild) is None
    assert ch.send_calls == 0
    # Операторская сверка → publish разрешён.
    assert await svc._PUBLISHER.operator_clear_intent(
        G, CH, expected_nonce="slowpub", actor="test",
        reason="manual review", evidence="channel inspected",
        delivery_reconciled_evidence="test: no live dup") \
        == "cleared"
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None
    assert ch.send_calls == 1


@pytest.mark.asyncio
async def test_reconcile_recovery_with_published_skips_gate(
        pg_pool, hub_channel):
    """При живом published-binding доказанное отсутствие
    intent'а снимает его сразу — recovery-окно не нужно,
    publish-путь недостижим."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    live = FakeMessage(6001, ch, text="card")
    ch.messages[live.id] = live
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, int(live.id),
        payload={"state": "published", "nonce": "live"})
    await ui_bindings_store.upsert(
        G, svc.HUB_KIND, CH, 0,
        payload={"state": "unknown", "nonce": "ghost",
                 "ts": 0})
    msg = await svc.ensure_hub_card(bot, guild)
    assert msg is not None and int(msg.id) == 6001
    assert ch.send_calls == 0
    assert await _intent(G) is None  # снят без recovery-окна


# ----------------------------------------------------------------------
# Orphan-card callback authority (P0.4 residual)
# ----------------------------------------------------------------------


class _IxResponse:
    def __init__(self):
        self.messages: list[str] = []

    async def send_message(self, content, **_kw):
        self.messages.append(str(content))


class _IxFlags:
    def __init__(self, ephemeral: bool = False):
        self.ephemeral = ephemeral


class _IxMessage:
    def __init__(self, mid: int, channel, ephemeral: bool = False):
        self.id = mid
        self.channel = channel
        self.flags = _IxFlags(ephemeral)


class _Ix:
    def __init__(self, guild, message, channel_id: int):
        self.guild = guild
        self.message = message
        self.channel_id = channel_id
        self.response = _IxResponse()


@pytest.mark.asyncio
async def test_hub_message_is_bound(pg_pool, hub_channel):
    """Binding-авторитет: только published-привязка → True."""
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    msg = await svc.ensure_hub_card(bot, guild)
    assert await svc.hub_message_is_bound(G, CH, int(msg.id))
    assert not await svc.hub_message_is_bound(G, CH, 999999)
    assert not await svc.hub_message_is_bound(G, CH + 1,
                                              int(msg.id))


@pytest.mark.asyncio
async def test_orphan_card_callback_denied(pg_pool, hub_channel):
    """Кнопки на orphan/непривязанной карточке → ephemeral-отказ;
    на привязанной — проходят; ephemeral-меню — без проверки."""
    from views import squad_hub_view as hub_view
    hub_channel()
    guild, ch = _guild_with_channel()
    bot = _bot(guild)
    msg = await svc.ensure_hub_card(bot, guild)

    # Актуальная привязанная карточка → ок.
    ix = _Ix(guild, _IxMessage(int(msg.id), ch), CH)
    assert await hub_view._require_bound_card(ix) is True
    assert ix.response.messages == []

    # Orphan-сообщение (тот же вид кнопок, нет binding) → отказ.
    orphan = FakeMessage(7001, ch, text="squad hub")
    ch.messages[orphan.id] = orphan
    ix2 = _Ix(guild, _IxMessage(int(orphan.id), ch), CH)
    assert await hub_view._require_bound_card(ix2) is False
    assert ix2.response.messages

    # Эфемерное личное меню — проверка не применяется.
    ix3 = _Ix(guild, _IxMessage(7002, ch, ephemeral=True), CH)
    assert await hub_view._require_bound_card(ix3) is True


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
    await team_store.remove_member(team.team_id, 301,
                                   actor_id=300)
    ids = await team_store.guild_member_ids(gid)
    assert ids == {300}


@pytest.mark.asyncio
async def test_guild_member_ids_pg_unavailable(pg_pool,
                                               monkeypatch):
    """PG недоступен → membership_unknown, НЕ пустое
    множество (fail-closed, LFG не «открывает» всех)."""
    import storage.db as _db

    async def _boom():
        raise ConnectionError("pg down")

    monkeypatch.setattr(_db, "get_pool", _boom)
    with pytest.raises(TeamStoreError) as ei:
        await team_store.guild_member_ids(G + 4)
    assert getattr(ei.value, "code", "") == "membership_unknown"
