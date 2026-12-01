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
    expected = {"common": 0x9CA3AF, "uncommon": 0x22C55E,
                "rare": 0x3B82F6, "epic": 0xA855F7,
                "legendary": 0xF59E0B, "mythic": 0xEF4444}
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
    assert await whoami_store.claim_and_record(GUILD, USER, "e1") is None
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
    winners = [r for r in results if r is None]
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
        assert await whoami_store.claim_and_record(
            GUILD, uid, f"e{i:03d}") is None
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
    assert await whoami_store.claim_and_record(GUILD, uid, "x") is None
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
    assert await whoami_store.claim_and_record(GUILD, uid, "e") is None
