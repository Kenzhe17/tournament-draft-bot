"""Tests: /ктоя — каталог 400 фраз, кулдаун 3ч, CV2-карточка.

Каталог и выбор — без БД; кулдаун — real PostgreSQL (pgserver);
структура карточки — Components V2 (Container + TextDisplay).
"""

from __future__ import annotations

import asyncio
import os
import random
from datetime import timedelta

import pytest
import pytest_asyncio

os.environ.setdefault(
    "DATABASE_URL", "postgresql://unused:unused@localhost/unused")

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import discord  # noqa: E402

import storage.db as sdb  # noqa: E402
import storage.ktoya_store as ks  # noqa: E402
from storage import ktoya_catalog  # noqa: E402
from cogs.ktoya import _ktoya_card  # noqa: E402

pytestmark = pytest.mark.asyncio

GUILD = 999201
GUILD2 = 999202


# ------------------------------------------------------------- каталог


def test_catalog_total_and_distribution():
    """Ровно 400 фраз: 160 троллинг + 120 ирония + 80 эпичность
    + 40 милота; без пропусков, дублей и нумерации."""
    data = ktoya_catalog.load_catalog()
    cats = data["categories"]
    assert set(cats) == {"троллинг", "ирония", "эпичность", "милота"}
    assert [len(cats[k]) for k in
            ("троллинг", "ирония", "эпичность", "милота")] == \
        [160, 120, 80, 40]
    phrases = data["phrases"]
    assert len(phrases) == 400
    assert len(set(phrases)) == 400
    # Порядок = категории подряд (1–160, 161–280, 281–360, 361–400).
    flat = (cats["троллинг"] + cats["ирония"]
            + cats["эпичность"] + cats["милота"])
    assert phrases == flat
    # Нумерация «N. » в текст не попала.
    for p in phrases:
        assert not p[:4].rstrip(".").isdigit(), p


def test_pick_returns_catalog_phrase():
    rng = random.Random(42)
    seen = {ktoya_catalog.pick(rng) for _ in range(2000)}
    assert seen <= set(ktoya_catalog.load_catalog()["phrases"])
    # При 2000 выборов из 400 фраз покрытие должно быть широким.
    assert len(seen) > 300


# ------------------------------------------------------------- кулдаун


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_ktoya")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture()
def patched_db(pg_uri, monkeypatch):
    monkeypatch.setattr(sdb, "DATABASE_URL", pg_uri)
    monkeypatch.setattr(sdb, "_pool", None)
    ks._ready = False
    yield
    sdb._pool = None


async def _reset():
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        await conn.execute("DROP TABLE IF EXISTS ktoya_cooldowns")
    ks._ready = False


@pytest_asyncio.fixture(autouse=True)
async def clean(patched_db):
    await _reset()
    yield
    await sdb.close_pool()


async def test_claim_first_use_and_cooldown():
    """Первый вызов — claim; повтор в течение 3ч — cooldown_until;
    кулдауны независимы по guild/user."""
    res = await ks.claim(GUILD, 1)
    assert "claimed_at" in res
    res2 = await ks.claim(GUILD, 1)
    assert "cooldown_until" in res2
    # cooldown_until ≈ last_use + 3h.
    assert abs((res2["cooldown_until"] - res["claimed_at"])
               - timedelta(hours=3)) < timedelta(seconds=5)
    # Другой пользователь и другой guild — кулдаун не общий.
    assert "claimed_at" in await ks.claim(GUILD, 2)
    assert "claimed_at" in await ks.claim(GUILD2, 1)


async def test_claim_expires_after_3h():
    """После COOLDOWN claim снова проходит (имитация времени
    прямым сдвигом last_use в БД)."""
    await ks.claim(GUILD, 3)
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE ktoya_cooldowns
               SET last_use = last_use - interval '4 hours'
               WHERE guild_id=$1 AND user_id=3""", GUILD)
    assert "claimed_at" in await ks.claim(GUILD, 3)


async def test_refund_claim_timestamp_guard():
    """refund удаляет кулдаун только для точного claimed_at;
    чужой timestamp не трогает строку."""
    from datetime import datetime
    res = await ks.claim(GUILD, 1)
    # Чужой timestamp — refund ничего не удаляет.
    assert await ks.refund_claim(
        GUILD, 1, res["claimed_at"] - timedelta(seconds=1)) is False
    # Наш — удаляет, следующий claim проходит сразу.
    assert await ks.refund_claim(
        GUILD, 1, res["claimed_at"]) is True
    assert "claimed_at" in await ks.claim(GUILD, 1)


async def test_parallel_claims_single_winner():
    """Гонка: из N параллельных claim ровно один успешен —
    row-lock UPSITION не пропускает два кулдауна."""
    results = await asyncio.gather(
        *(ks.claim(GUILD, 7) for _ in range(8)))
    wins = [r for r in results if "claimed_at" in r]
    assert len(wins) == 1
    assert all("cooldown_until" in r for r in results if r not in wins)


# ------------------------------------------------------------- карточка


def _walk(items):
    for it in items:
        yield it
        yield from _walk(getattr(it, "children", []) or [])


def test_card_is_components_v2_single_container():
    """Один LayoutView → один Container → заголовок, Separator,
    TextDisplay с фразой. Embed/кнопок/футера нет."""
    import cogs.ktoya as ck
    view = _ktoya_card("<@123456789>", "Тестовая фраза.")
    assert isinstance(view, discord.ui.LayoutView)
    containers = [i for i in view.children
                  if isinstance(i, discord.ui.Container)]
    assert len(containers) == 1
    cont = containers[0]
    texts = [i.content for i in cont.children
             if isinstance(i, discord.ui.TextDisplay)]
    assert texts[0] == "> ### Кто я? · <@123456789>"
    assert texts[-1] == "Тестовая фраза."
    assert any(isinstance(i, discord.ui.Separator)
               for i in cont.children)
    # Никаких кнопок.
    assert not [i for i in _walk(view.children)
                if isinstance(i, discord.ui.Button)]


def test_command_registered_cyrillic_name():
    """Команда зарегистрирована как /ктоя и cog подключён
    в minimal runtime."""
    import cogs.ktoya as ck
    cmd = ck.KtoyaCog.ktoya
    assert cmd.name == "ктоя"
    src = open("bot_minimal.py", encoding="utf-8").read()
    assert '"cogs.ktoya"' in src
