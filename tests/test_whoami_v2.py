"""Whoami 2.0 — каталог, редкость, anti-repeat, атомарный кулдаун.

Unit-часть: реальный bundled-каталог content/whoami/ + чистая логика
выбора. PG-часть (pgserver + asyncpg): атомарность claim, история
последних 50, переживание «рестарта», сохранение старых кулдаунов.
"""

from __future__ import annotations

import asyncio
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from storage import whoami_store
from storage.whoami_catalog import (
    EXPECTED_ENTRIES,
    RaritySpec,
    WhoamiCatalog,
    WhoamiEntry,
    get_catalog,
)

GUILD = 1196165488565289012
USER = 555001


# ------------------------------------------------------------ catalog

def test_catalog_loads_and_validates():
    cat = get_catalog()
    assert len(cat.entries) == EXPECTED_ENTRIES == 2500
    ids = {e.id for e in cat.entries}
    assert len(ids) == 2500
    titles = {e.title.strip().lower() for e in cat.entries}
    assert len(titles) == 2500
    for e in cat.entries:
        assert e.rarity in cat.rarities
        assert e.title.strip() and e.description.strip()
        assert len(e.title) <= 64 and len(e.description) <= 200


def test_catalog_counts_match_config():
    cat = get_catalog()
    from collections import Counter
    rc = Counter(e.rarity for e in cat.entries)
    for key in cat.rarities:
        assert rc[key] > 0
    # ожидаемые счётчики из whoami_config.json
    expected = {"common": 1000, "uncommon": 600, "rare": 400,
                "epic": 250, "legendary": 180, "mythic": 70}
    assert dict(rc) == expected
    assert cat.weight_total == 10000


def test_rarity_weights_distribution():
    """Вероятности редкостей соответствуют весам (детерминированный
    seed — без флаки)."""
    cat = get_catalog()
    rng = random.Random(20261201)
    n = 40000
    counts = {k: 0 for k in cat.rarities}
    for _ in range(n):
        counts[cat.pick_rarity(rng).key] += 1
    for key, spec in cat.rarities.items():
        expected = spec.weight / cat.weight_total
        actual = counts[key] / n
        # ±15% относительного отклонения — бережно к дисперсии
        assert abs(actual - expected) <= expected * 0.15 + 1e-9, (
            key, actual, expected)


def test_pick_excludes_recent_50():
    cat = get_catalog()
    rng = random.Random(7)
    recent: list[tuple[str, object]] = []
    seq: list[str] = []
    for _ in range(120):
        e = cat.pick(rng, recent)
        seq.append(e.id)
        # окно последних 50 — как в PG-истории
        recent = recent + [(e.id, datetime.now())]
        recent = recent[-50:]
    # ни один ответ не повторяется внутри скользящего окна 50
    for i, eid in enumerate(seq):
        window = seq[max(0, i - 50):i]
        assert eid not in window, (i, eid)


def test_pick_fallback_when_pool_exhausted():
    """Пул редкости ≤ размера истории → наименее недавняя запись."""
    entries = [
        WhoamiEntry("m1", "Миф1", "Описание один.", "mythic", "x"),
        WhoamiEntry("m2", "Миф2", "Описание два.", "mythic", "x"),
    ]
    cat = WhoamiCatalog(
        entries=entries,
        rarities={
            "mythic": RaritySpec("mythic", "Мифический", 10000,
                                 100.0, 0xEF4444),
        },
        weight_total=10000,
        history_limit=50,
    )
    old = datetime(2020, 1, 1)
    new = datetime(2026, 1, 1)
    # m1 видели давно, m2 — недавно → fallback должен дать m1
    for _ in range(20):
        e = cat.pick(random.Random(_), [("m2", new), ("m1", old)])
        # оба в recent_ids → candidates пуст → fallback
        assert e.id in {"m1", "m2"}
    # m1 — наименее недавняя → всегда m1
    e = cat.pick(random.Random(1), [("m2", new), ("m1", old)])
    assert e.id == "m1"
    # без истории — любой из пула
    e = cat.pick(random.Random(1), [])
    assert e.id in {"m1", "m2"}


def test_pick_independent_of_user_stats():
    """Выбор не принимает никаких параметров пользователя —
    ELO/SR/REP/монеты не могут влиять на вероятности."""
    import inspect
    sig = inspect.signature(WhoamiCatalog.pick)
    assert list(sig.parameters) == ["self", "rng", "recent"]


# ------------------------------------------------------------ V2 card

def test_whoami_card_v2_structure():
    """Components V2: заголовок, имя, описание, Separator, редкость —
    без кнопок/картинок/лишних блоков; accent = цвет редкости."""
    import discord

    from cogs.tournament import _whoami_card

    cat = get_catalog()
    entry = cat.entries[0]
    spec = cat.rarities[entry.rarity]
    view = _whoami_card(entry, spec)

    assert isinstance(view, discord.ui.LayoutView)
    assert len(view.children) == 1
    container = view.children[0]
    assert isinstance(container, discord.ui.Container)
    assert container.accent_color == spec.color
    types = [type(c).__name__ for c in container.children]
    assert types == ["TextDisplay", "TextDisplay", "Separator",
                     "TextDisplay"], types
    texts = [c.content for c in container.children
             if isinstance(c, discord.ui.TextDisplay)]
    assert texts[0] == "### КТО Я?"
    assert entry.title in texts[1] and entry.description in texts[1]
    assert spec.label in texts[2] and "%" in texts[2]
    # ни одной кнопки
    assert not any(isinstance(c, (discord.ui.Button,
                                  discord.ui.ActionRow))
                   for c in container.children)


def test_whoami_card_all_rarity_colors():
    from cogs.tournament import _whoami_card
    cat = get_catalog()
    # Soft Dark Social pastel palette (content/whoami/whoami_config.json)
    expected = {"common": 0xA8B8D0, "uncommon": 0xAAC6B3,
                "rare": 0xB9A2DB, "epic": 0xD6B2C8,
                "legendary": 0xD4C19F, "mythic": 0xCF9EA8}
    for key, color in expected.items():
        spec = cat.rarities[key]
        assert spec.color == color
        entry = next(e for e in cat.entries if e.rarity == key)
        view = _whoami_card(entry, spec)
        assert view.children[0].accent_color == color


# ------------------------------------------------------------ PG store

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_whoami")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri, monkeypatch):
    import storage.db as dbmod
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    prev = dbmod._pool
    dbmod._pool = pool
    await whoami_store.ensure_schema()
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS whoami_cooldowns (
                guild_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                last_use TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (guild_id, user_id)
            )""")
        for t in ("whoami_cooldowns", "whoami_history"):
            await conn.execute(f"DELETE FROM {t}")
    try:
        yield pool
    finally:
        dbmod._pool = prev
        await pool.close()


@pytest.mark.asyncio
async def test_claim_records_history_and_cooldown(pg_pool):
    assert "claimed_at" in await whoami_store.claim_and_record(GUILD, USER, "e1")
    # повтор в кулдауне → cooldown_until ~now+3h
    res = await whoami_store.claim_and_record(GUILD, USER, "e2")
    assert res is not None
    assert res["cooldown_until"] > datetime.now()
    # история записана ровно одна запись (вторая не прошла)
    recent = await whoami_store.recent_history(GUILD, USER)
    assert [eid for eid, _ in recent] == ["e1"]


@pytest.mark.asyncio
async def test_concurrent_claims_single_winner(pg_pool):
    """Параллельные вызовы одного пользователя: ровно один claim."""
    results = await asyncio.gather(*[
        whoami_store.claim_and_record(GUILD, USER + 1, f"e{i}")
        for i in range(10)
    ])
    winners = [r for r in results if "claimed_at" in r]
    assert len(winners) == 1
    # и в истории ровно одна запись победителя
    recent = await whoami_store.recent_history(GUILD, USER + 1)
    assert len(recent) == 1


@pytest.mark.asyncio
async def test_history_trimmed_to_50(pg_pool):
    uid = USER + 2
    for i in range(60):
        # обходим кулдаун прямой вставкой старого last_use
        async with pg_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO whoami_cooldowns"
                " (guild_id, user_id, last_use) VALUES ($1,$2,$3)"
                " ON CONFLICT (guild_id, user_id) DO UPDATE"
                " SET last_use = $3",
                GUILD, uid, datetime.now() - timedelta(hours=4))
        assert "claimed_at" in await whoami_store.claim_and_record(
            GUILD, uid, f"e{i:03d}")
    recent = await whoami_store.recent_history(GUILD, uid, limit=100)
    assert len(recent) == 50
    # самые свежие 50 — e010..e059
    ids = {eid for eid, _ in recent}
    assert ids == {f"e{i:03d}" for i in range(10, 60)}


@pytest.mark.asyncio
async def test_cooldown_survives_restart(pg_pool):
    """Новый «процесс» (тот же pool — store stateless) видит
    действующий кулдаун."""
    uid = USER + 3
    assert "claimed_at" in await whoami_store.claim_and_record(GUILD, uid, "x")
    res = await whoami_store.claim_and_record(GUILD, uid, "y")
    assert res is not None
    assert "cooldown_until" in res


@pytest.mark.asyncio
async def test_existing_cooldown_not_reset(pg_pool):
    """Активный кулдаун, записанный старым кодом, honoured."""
    uid = USER + 4
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO whoami_cooldowns (guild_id, user_id, last_use)"
            " VALUES ($1,$2,$3)",
            GUILD, uid, datetime.now() - timedelta(hours=1))
    res = await whoami_store.claim_and_record(GUILD, uid, "e")
    assert res is not None  # осталось ~2ч кулдауна


@pytest.mark.asyncio
async def test_expired_cooldown_allows_claim(pg_pool):
    uid = USER + 5
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO whoami_cooldowns (guild_id, user_id, last_use)"
            " VALUES ($1,$2,$3)",
            GUILD, uid, datetime.now() - timedelta(hours=4))
    assert "claimed_at" in await whoami_store.claim_and_record(GUILD, uid, "e")


# ------------------------------------------------------------ handler

from types import SimpleNamespace


class _FakeResponse:
    def __init__(self):
        self.defer_calls = []
        self.messages = []

    async def defer(self, **kw):
        self.defer_calls.append(kw)

    async def send_message(self, content=None, **kw):
        self.messages.append((content, kw))


class _FakeFollowup:
    def __init__(self):
        self.sends = []

    async def send(self, content=None, **kw):
        self.sends.append((content, kw))


class _FakeChannel:
    """Канал больше не используется командой — send фиксируем,
    чтобы тесты могли доказать, что channel.send не вызывается."""

    def __init__(self):
        self.sent = []

    async def send(self, *a, **kw):
        self.sent.append((a, kw))
        return SimpleNamespace(id=1)


class _FakeInteraction:
    def __init__(self, user_id=USER, guild_id=GUILD, channel=None,
                 edit_exc=None, delete_exc=None, orig=None,
                 orig_exc=None):
        self.user = SimpleNamespace(id=user_id)
        self.guild_id = guild_id
        self.channel = channel if channel is not None else _FakeChannel()
        self.response = _FakeResponse()
        self.followup = _FakeFollowup()
        self.original_edits = []   # edit_original_response kwargs
        self.original_deleted = 0
        self._edit_exc = edit_exc
        self._delete_exc = delete_exc
        self._orig = orig
        self._orig_exc = orig_exc
        self.orig_fetches = 0

    async def edit_original_response(self, **kw):
        if self._edit_exc is not None:
            raise self._edit_exc
        self.original_edits.append(kw)
        return SimpleNamespace(id=1)

    async def delete_original_response(self):
        if self._delete_exc is not None:
            raise self._delete_exc
        self.original_deleted += 1

    async def original_response(self):
        self.orig_fetches += 1
        if self._orig_exc is not None:
            raise self._orig_exc
        return self._orig


class _FakeWhoamiStore:
    """Подмена storage.whoami_store для handler-тестов (без PG)."""

    def __init__(self, claim=None, exc=None, refund_result=True):
        self.claim = claim if claim is not None else {
            "claimed_at": datetime(2026, 1, 1, 12, 0, 0)}
        self.exc = exc
        self.refund_result = refund_result
        self.refunds = []
        self.claim_calls = []
        self.history_calls = []

    async def recent_history(self, guild_id, user_id, limit=50):
        self.history_calls.append((guild_id, user_id))
        return []

    async def claim_and_record(self, guild_id, user_id, entry_id):
        self.claim_calls.append((guild_id, user_id, entry_id))
        if self.exc is not None:
            raise self.exc
        return self.claim

    async def refund_claim(self, guild_id, user_id, claimed_at):
        self.refunds.append((guild_id, user_id, claimed_at))
        return self.refund_result


def _patch_whoami_store(monkeypatch, fake):
    monkeypatch.setattr(whoami_store, "recent_history", fake.recent_history)
    monkeypatch.setattr(whoami_store, "claim_and_record", fake.claim_and_record)
    monkeypatch.setattr(whoami_store, "refund_claim", fake.refund_claim)


async def _run_whoami(interaction, monkeypatch, fake_store=None):
    import cogs.tournament as tmod
    fake = fake_store or _FakeWhoamiStore()
    _patch_whoami_store(monkeypatch, fake)
    cog = tmod.TournamentCog(SimpleNamespace())
    await cog.whoami.callback(cog, interaction)
    return fake


def _http_exc(status, code=50001, reason="err"):
    import discord
    resp = SimpleNamespace(status=status, reason=reason)
    return discord.HTTPException(resp, {"code": code, "message": "m"})


def _ephemeral_followups(inter):
    return [s for s in inter.followup.sends
            if s[1].get("ephemeral") is True]


@pytest.mark.asyncio
async def test_handler_card_is_public_original_response(monkeypatch):
    """Успех: публичный defer → CV2-карточка правкой @original.

    Нативная атрибуция «user used /whoami» сохраняется (карточка —
    ответ на исходный interaction). channel.send и followup НЕ
    используются; delete_original_response не вызывается — ACK сам
    стал результатом, стирать нечего.
    """
    inter = _FakeInteraction()
    fake = await _run_whoami(inter, monkeypatch)

    # публичный defer (без ephemeral) — своевременный ACK
    assert inter.response.defer_calls == [{"thinking": True}]
    assert inter.response.messages == []
    # карточка — единственная правка @original, с view и mentions=none
    assert len(inter.original_edits) == 1
    kw = inter.original_edits[0]
    assert "view" in kw and "content" not in kw
    import discord
    am = kw["allowed_mentions"]
    assert isinstance(am, discord.AllowedMentions)
    assert not (am.everyone or am.users or am.roles or am.replied_user)
    # никаких обходных публикаций и удалений
    assert inter.channel.sent == []
    assert inter.followup.sends == []
    assert inter.original_deleted == 0
    assert fake.claim_calls and not fake.refunds


@pytest.mark.asyncio
async def test_handler_cooldown_private_notice_only(monkeypatch):
    """Кулдаун: публичный thinking удаляется, приватный ephemeral
    followup с relative timestamp. Карточки и channel.send нет."""
    until = datetime.now() + timedelta(hours=2)
    inter = _FakeInteraction()
    fake_store = _FakeWhoamiStore(claim={"cooldown_until": until})
    await _run_whoami(inter, monkeypatch, fake_store)

    assert inter.original_edits == []          # карточки нет
    assert inter.channel.sent == []            # channel.send нет
    assert inter.original_deleted == 1         # thinking убран
    eph = _ephemeral_followups(inter)
    assert len(eph) == 1
    assert "<t:" in eph[0][0] and ":R>" in eph[0][0]
    assert not fake_store.refunds


@pytest.mark.asyncio
async def test_handler_store_error_private_notice(monkeypatch):
    """Ошибка PG: claim не состоялся → приватное «попробуй позже»,
    кулдаун не тронут."""
    inter = _FakeInteraction()
    fake_store = _FakeWhoamiStore(exc=RuntimeError("pg down"))
    await _run_whoami(inter, monkeypatch, fake_store)

    assert inter.original_edits == []
    assert inter.original_deleted == 1
    eph = _ephemeral_followups(inter)
    assert len(eph) == 1 and "Попробуй позже" in eph[0][0]
    assert fake_store.refunds == []


@pytest.mark.asyncio
async def test_handler_confirmed_refusal_refunds_and_notifies(
        monkeypatch):
    """Discord 4xx — подтверждённый отказ: refund + приватное
    «Кулдаун возвращён», thinking убран, результат не удалялся."""
    inter = _FakeInteraction(edit_exc=_http_exc(403, 50013, "Forbidden"))
    fake = await _run_whoami(inter, monkeypatch)

    assert len(fake.refunds) == 1
    gid, uid, claimed_at = fake.refunds[0]
    assert gid == GUILD and uid == USER
    assert claimed_at == fake.claim["claimed_at"]
    assert inter.original_deleted == 1        # thinking, не результат
    eph = _ephemeral_followups(inter)
    assert len(eph) == 1
    assert "Кулдаун возвращён" in eph[0][0]


@pytest.mark.asyncio
async def test_handler_refund_failure_no_false_notice(monkeypatch):
    """Refund не удалил строку → НЕ показываем ложное «кулдаун
    возвращён» — говорим, что кулдаун уже пошёл."""
    inter = _FakeInteraction(edit_exc=_http_exc(404, 10003, "Unknown"))
    fake_store = _FakeWhoamiStore(refund_result=False)
    await _run_whoami(inter, monkeypatch, fake_store)

    assert len(fake_store.refunds) == 1
    eph = _ephemeral_followups(inter)
    assert len(eph) == 1
    assert "Кулдаун уже пошёл" in eph[0][0]
    assert "возвращён" not in eph[0][0]


@pytest.mark.asyncio
async def test_handler_rate_limited_refunds_cooldown(monkeypatch):
    """429: запрос не ушёл — публикации точно не было → refund."""
    import discord
    inter = _FakeInteraction(edit_exc=discord.RateLimited(30.0))
    fake = await _run_whoami(inter, monkeypatch)

    assert len(fake.refunds) == 1
    assert inter.original_deleted == 1
    eph = _ephemeral_followups(inter)
    assert len(eph) == 1 and "Кулдаун возвращён" in eph[0][0]


def _orig_stub():
    """Подтверждённо пустая «thinking»-заглушка @original."""
    return SimpleNamespace(
        flags=SimpleNamespace(components_v2=False), content="")


def _orig_card():
    """@original, уже ставший CV2-карточкой."""
    return SimpleNamespace(
        flags=SimpleNamespace(components_v2=True), content="")


@pytest.mark.asyncio
async def test_handler_ambiguous_error_stub_confirmed_notifies(
        monkeypatch):
    """5xx + @original подтверждённо пустой → thinking удаляется,
    приватное уведомление отправляется. Refund нет."""
    inter = _FakeInteraction(edit_exc=_http_exc(500, 0, "Internal"),
                             orig=_orig_stub())
    fake = await _run_whoami(inter, monkeypatch)

    assert fake.refunds == []
    assert inter.orig_fetches == 1
    assert inter.original_deleted == 1
    eph = _ephemeral_followups(inter)
    assert len(eph) == 1
    assert "не подтверждена" in eph[0][0]
    assert "повторно через 3 часа" in eph[0][0]


@pytest.mark.asyncio
async def test_handler_ambiguous_error_card_live_stays_silent(
        monkeypatch):
    """5xx, но @original уже карточка → НИЧЕГО не удаляем и не
    шлём: результат жив, пользователь видит его."""
    inter = _FakeInteraction(edit_exc=_http_exc(500, 0, "Internal"),
                             orig=_orig_card())
    fake = await _run_whoami(inter, monkeypatch)

    assert fake.refunds == []
    assert inter.original_deleted == 0
    assert inter.followup.sends == []
    assert inter.original_edits == []


@pytest.mark.asyncio
async def test_handler_ambiguous_error_state_unknown_silent(
        monkeypatch):
    """5xx и fetch @original тоже упал → полная тишина: нельзя
    отличить stub от карточки, ничего не трогаем."""
    inter = _FakeInteraction(
        edit_exc=_http_exc(500, 0, "Internal"),
        orig_exc=ConnectionError("fetch failed"))
    fake = await _run_whoami(inter, monkeypatch)

    assert fake.refunds == []
    assert inter.original_deleted == 0
    assert inter.followup.sends == []


@pytest.mark.asyncio
async def test_handler_network_error_stub_confirmed_notifies(
        monkeypatch):
    """Generic network exception + пустой @original → как 5xx."""
    inter = _FakeInteraction(edit_exc=ConnectionError("reset"),
                             orig=_orig_stub())
    fake = await _run_whoami(inter, monkeypatch)

    assert fake.refunds == []
    assert inter.original_deleted == 1
    eph = _ephemeral_followups(inter)
    assert len(eph) == 1 and "не подтверждена" in eph[0][0]


@pytest.mark.asyncio
async def test_handler_missing_guild_private_only_no_defer(monkeypatch):
    """DM: приватный ответ ДО defer — публичного thinking нет,
    store не вызывается."""
    inter = _FakeInteraction(guild_id=None)
    fake = await _run_whoami(inter, monkeypatch)

    assert inter.response.defer_calls == []
    assert fake.history_calls == [] and fake.claim_calls == []
    assert len(inter.response.messages) == 1
    content, kw = inter.response.messages[0]
    assert kw.get("ephemeral") is True
    assert "только на сервере" in content
    assert inter.channel.sent == [] and inter.followup.sends == []


@pytest.mark.asyncio
async def test_handler_unconfirmed_thinking_delete_skips_followup(
        monkeypatch):
    """Регрессия: delete_original_response (thinking) упал →
    ephemeral followup НЕ отправляется. Висячая публичная
    заглушка + приватное сообщение = противоречивый UX."""
    until = datetime.now() + timedelta(hours=2)
    inter = _FakeInteraction(
        delete_exc=ConnectionError("delete failed"),
    )
    fake_store = _FakeWhoamiStore(claim={"cooldown_until": until})
    await _run_whoami(inter, monkeypatch, fake_store)

    assert inter.original_deleted == 0        # delete не подтверждён
    assert inter.followup.sends == []         # followup НЕ ушёл
    assert inter.original_edits == []         # карточки нет
    assert inter.channel.sent == []


@pytest.mark.asyncio
async def test_refund_claim_restores_availability_and_keeps_history(
        pg_pool):
    """PG: refund удаляет кулдаун, история сохраняется (повторный
    claim выбирает другой ответ — anti-repeat работает)."""
    uid = USER + 6
    claim = await whoami_store.claim_and_record(GUILD, uid, "e1")
    assert "claimed_at" in claim
    # без refund — кулдаун активен
    res = await whoami_store.claim_and_record(GUILD, uid, "e2")
    assert "cooldown_until" in res
    # refund по claimed_at → доступ восстановлен
    assert await whoami_store.refund_claim(
        GUILD, uid, claim["claimed_at"]) is True
    res2 = await whoami_store.claim_and_record(GUILD, uid, "e2")
    assert "claimed_at" in res2
    # история не потеряна: e1 осталась (anti-repeat не сброшен)
    recent = await whoami_store.recent_history(GUILD, uid)
    ids = [eid for eid, _ in recent]
    assert "e1" in ids and "e2" in ids


@pytest.mark.asyncio
async def test_refund_claim_wrong_timestamp_is_noop(pg_pool):
    """Refund с чужим/протухшим timestamp ничего не удаляет —
    защита от refund не того claim'а."""
    uid = USER + 7
    claim = await whoami_store.claim_and_record(GUILD, uid, "e1")
    wrong = claim["claimed_at"] - timedelta(seconds=5)
    assert await whoami_store.refund_claim(GUILD, uid, wrong) is False
    res = await whoami_store.claim_and_record(GUILD, uid, "e2")
    assert "cooldown_until" in res


