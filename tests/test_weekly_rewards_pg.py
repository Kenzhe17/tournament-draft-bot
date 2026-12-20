"""Real-PostgreSQL tests: Weekly Rewards (voice/msgs TOP-3 holders).

Покрывает ленивое недельное распределение: фиксация TOP-3
завершившейся недели, идемпотентность, ротацию периода, независимость
от текущего рейтинга, voice channel state (invited/is_open) — на
настоящем PostgreSQL через pgserver, без моков БД.
"""

from __future__ import annotations

import os
from datetime import date, timedelta

import pytest
import pytest_asyncio

os.environ.setdefault(
    "DATABASE_URL", "postgresql://unused:unused@localhost/unused")

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as sdb  # noqa: E402
import storage.weekly_rewards_store as wrs  # noqa: E402
import storage.banner_store as bs  # noqa: E402
from services import ratings_board  # noqa: E402

pytestmark = pytest.mark.asyncio

GUILD = 999001
GUILD2 = 999002


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_weekly_rewards")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture()
def patched_db(pg_uri, monkeypatch):
    monkeypatch.setattr(sdb, "DATABASE_URL", pg_uri)
    monkeypatch.setattr(sdb, "_pool", None)
    monkeypatch.setattr(wrs, "_ready", False)
    yield
    # Сброс пула после теста.
    sdb._pool = None


async def _reset():
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        for t in ("weekly_rewards", "banner_voice_daily",
                  "panel_message_daily"):
            await conn.execute(f"DROP TABLE IF EXISTS {t}")
    wrs._ready = False
    bs.banner_store._tables_ready = False
    from storage.message_activity_store import message_activity_store
    message_activity_store._ready = False


@pytest_asyncio.fixture(autouse=True)
async def clean(patched_db):
    await _reset()
    yield
    await sdb.close_pool()


async def _seed_voice(guild: int, start: date, days: int,
                      entries: list[tuple[int, int]]) -> None:
    """entries = [(user_id, seconds_per_day)] на каждый день."""
    await bs.banner_store._ensure()
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        for uid, sec in entries:
            for i in range(days):
                await conn.execute(
                    """INSERT INTO banner_voice_daily
                         (guild_id, user_id, day, seconds)
                       VALUES ($1,$2,$3,$4)
                       ON CONFLICT (guild_id,user_id,day)
                       DO UPDATE SET seconds =
                           banner_voice_daily.seconds + EXCLUDED.seconds""",
                    guild, uid, start + timedelta(days=i), sec)


async def _seed_msgs(guild: int, start: date, days: int,
                     entries: list[tuple[int, int]]) -> None:
    from storage.message_activity_store import message_activity_store
    await message_activity_store._ensure()
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        for uid, cnt in entries:
            for i in range(days):
                await conn.execute(
                    """INSERT INTO panel_message_daily
                         (guild_id, user_id, day, count)
                       VALUES ($1,$2,$3,$4)
                       ON CONFLICT (guild_id,user_id,day)
                       DO UPDATE SET count =
                           panel_message_daily.count + EXCLUDED.count""",
                    guild, uid, start + timedelta(days=i), cnt)


def _this_week() -> date:
    return ratings_board.week_start_almaty()


def _prev_week() -> date:
    return _this_week() - timedelta(days=7)


async def test_voice_top3_of_previous_week_become_holders():
    prev = _prev_week()
    # user1 > user2 > user3 > user4 за прошедшую неделю.
    await _seed_voice(GUILD, prev, 7,
                      [(101, 500), (102, 400), (103, 300), (104, 100)])
    rows = await wrs.ensure_period(GUILD, "voice")
    assert [r["user_id"] for r in rows] == [101, 102, 103]
    assert [r["rank"] for r in rows] == [1, 2, 3]
    assert all(r["channel_id"] is None for r in rows)
    assert all(r["is_open"] is False for r in rows)
    assert all(r["invited"] == [] for r in rows)


async def test_ensure_period_idempotent():
    prev = _prev_week()
    await _seed_voice(GUILD, prev, 7, [(101, 500), (102, 400)])
    first = await wrs.ensure_period(GUILD, "voice")
    # Изменение данных «прошлой недели» после фиксации не влияет.
    await _seed_voice(GUILD, prev, 7, [(999, 99999)])
    second = await wrs.ensure_period(GUILD, "voice")
    assert [r["user_id"] for r in second] == [
        r["user_id"] for r in first]


async def test_current_week_activity_does_not_change_holders():
    prev = _prev_week()
    cur = _this_week()
    await _seed_voice(GUILD, prev, 7, [(101, 100)])
    await _seed_voice(GUILD, cur, 1, [(555, 999999)])
    rows = await wrs.ensure_period(GUILD, "voice")
    assert [r["user_id"] for r in rows] == [101]


async def test_msgs_top3_and_no_channel_state():
    prev = _prev_week()
    await _seed_msgs(GUILD, prev, 7,
                     [(201, 50), (202, 40), (203, 30), (204, 20)])
    rows = await wrs.ensure_period(GUILD, "msgs")
    assert [r["user_id"] for r in rows] == [201, 202, 203]
    assert all(r["channel_id"] is None for r in rows)


async def test_holders_read_only_does_not_create_period():
    prev = _prev_week()
    await _seed_voice(GUILD, prev, 7, [(101, 500)])
    # holders() не должен фиксировать период — только чтение.
    assert await wrs.holders(GUILD, "voice") == []
    rows = await wrs.ensure_period(GUILD, "voice")
    assert len(rows) == 1
    assert await wrs.holders(GUILD, "voice") == rows


async def test_holder_for_and_voice_state_update():
    prev = _prev_week()
    await _seed_voice(GUILD, prev, 7, [(101, 500), (102, 400)])
    await wrs.ensure_period(GUILD, "voice")
    h = await wrs.holder_for(GUILD, "voice", 101)
    assert h is not None and h["rank"] == 1
    assert await wrs.holder_for(GUILD, "voice", 999) is None
    await wrs.set_channel(GUILD, "voice", 101, 777001)
    await wrs.update_voice_state(
        GUILD, 101, invited=[55, 66], is_open=False)
    h = await wrs.holder_for(GUILD, "voice", 101)
    assert h["channel_id"] == 777001
    assert h["invited"] == [55, 66]
    assert h["is_open"] is False
    # Частичное обновление: invited сохраняется при is_open=None.
    await wrs.update_voice_state(GUILD, 101, is_open=True)
    h = await wrs.holder_for(GUILD, "voice", 101)
    assert h["invited"] == [55, 66] and h["is_open"] is True


async def test_week_rotation_replaces_holders(monkeypatch):
    """Новый период: старые holders заменяются, строки старого
    периода удаляются, награды не накапливаются."""
    prev = _prev_week()
    cur = _this_week()
    nxt = cur + timedelta(days=7)
    await _seed_voice(GUILD, prev, 7, [(101, 500), (102, 400)])
    await wrs.ensure_period(GUILD, "voice")
    # Данные «текущей» недели — станут «прошлой» на следующей неделе.
    await _seed_voice(GUILD, cur, 7, [(201, 900), (202, 800)])
    # Имитируем наступление следующей недели.
    monkeypatch.setattr(
        ratings_board, "week_start_almaty", lambda now=None: nxt)
    rows = await wrs.ensure_period(GUILD, "voice")
    assert [r["user_id"] for r in rows] == [201, 202]
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        old = await conn.fetchval(
            "SELECT COUNT(*) FROM weekly_rewards WHERE guild_id=$1",
            GUILD)
    assert old == 2  # только новый период, старый удалён


async def test_less_than_three_participants():
    prev = _prev_week()
    await _seed_voice(GUILD, prev, 7, [(101, 500)])
    rows = await wrs.ensure_period(GUILD, "voice")
    assert len(rows) == 1


async def test_guilds_are_isolated():
    prev = _prev_week()
    await _seed_voice(GUILD, prev, 7, [(101, 500)])
    await _seed_voice(GUILD2, prev, 7, [(201, 900)])
    r1 = await wrs.ensure_period(GUILD, "voice")
    r2 = await wrs.ensure_period(GUILD2, "voice")
    assert [r["user_id"] for r in r1] == [101]
    assert [r["user_id"] for r in r2] == [201]


async def test_zero_participants_no_phantom_winners():
    rows = await wrs.ensure_period(GUILD, "voice")
    assert rows == []
    rows = await wrs.ensure_period(GUILD, "msgs")
    assert rows == []


async def test_two_participants_no_third_place():
    prev = _prev_week()
    await _seed_voice(GUILD, prev, 7, [(101, 500), (102, 400)])
    rows = await wrs.ensure_period(GUILD, "voice")
    assert [r["user_id"] for r in rows] == [101, 102]
    ranks = sorted(r["rank"] for r in rows)
    assert ranks == [1, 2]  # третьего места нет — фиктивного нет


async def test_rotation_enqueues_cleanup_for_old_channels(
        monkeypatch):
    """При смене периода канал старого обладателя попадает в
    persistent очередь отзыва, строка периода удаляется."""
    prev = _prev_week()
    cur = _this_week()
    nxt = cur + timedelta(days=7)
    await _seed_voice(GUILD, prev, 7, [(101, 500)])
    await wrs.ensure_period(GUILD, "voice")
    await wrs.set_channel(GUILD, "voice", 101, 777001)
    # Данные текущей недели → станут прошлыми на следующей.
    await _seed_voice(GUILD, cur, 7, [(201, 900)])
    monkeypatch.setattr(
        ratings_board, "week_start_almaty", lambda now=None: nxt)
    rows = await wrs.ensure_period(GUILD, "voice")
    assert [r["user_id"] for r in rows] == [201]
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        q = await conn.fetch(
            "SELECT * FROM weekly_reward_cleanup WHERE guild_id=$1",
            GUILD)
    assert len(q) == 1
    assert int(q[0]["channel_id"]) == 777001
    assert int(q[0]["holder_user_id"]) == 101


async def test_cleanup_queue_survives_and_retries(monkeypatch):
    """Очередь не теряется: без bot — no-op; с падающим fetch —
    attempts растёт, строка остаётся; с живым каналом — удаляется."""
    prev = _prev_week()
    cur = _this_week()
    nxt = cur + timedelta(days=7)
    await _seed_voice(GUILD, prev, 7, [(101, 500)])
    await wrs.ensure_period(GUILD, "voice")
    await wrs.set_channel(GUILD, "voice", 101, 777001)
    await _seed_voice(GUILD, cur, 7, [(201, 900)])
    monkeypatch.setattr(
        ratings_board, "week_start_almaty", lambda now=None: nxt)
    await wrs.ensure_period(GUILD, "voice")  # bot=None → в очереди

    # Без bot — ничего не делает.
    assert await wrs.process_pending_cleanups(GUILD, bot=None) == 0

    # Bot с падающим fetch_channel — retry, attempts++.
    class BadBot:
        def get_channel(self, cid):
            return None

        async def fetch_channel(self, cid):
            raise ConnectionError("discord down")

    done = await wrs.process_pending_cleanups(GUILD, bot=BadBot())
    assert done == 0
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT attempts, last_error FROM weekly_reward_cleanup"
            " WHERE guild_id=$1", GUILD)
    assert row["attempts"] == 1
    assert "discord down" in row["last_error"]


async def test_cleanup_success_removes_queue_row(monkeypatch):
    """Успешный отзыв overwrites удаляет строку из очереди."""
    import discord
    prev = _prev_week()
    cur = _this_week()
    nxt = cur + timedelta(days=7)
    await _seed_voice(GUILD, prev, 7, [(101, 500)])
    await wrs.ensure_period(GUILD, "voice")
    await wrs.set_channel(GUILD, "voice", 101, 777001)
    await _seed_voice(GUILD, cur, 7, [(201, 900)])
    monkeypatch.setattr(
        ratings_board, "week_start_almaty", lambda now=None: nxt)
    await wrs.ensure_period(GUILD, "voice")

    # Фейковый voice-канал с member/role overwrites.
    class FakeMe:
        id = 999

    class FakeGuild:
        me = FakeMe()

    class FakeTarget(discord.Object):
        def __init__(self, tid, kind):
            super().__init__(
                tid,
                type=discord.Member if kind == "member"
                else discord.Role)

    class FakeChannel:
        id = 777001
        category_id = wrs.VOICE_CATEGORY_ID
        guild = FakeGuild()

        def __init__(self):
            self.overwrites = [
                FakeTarget(101, "member"),   # старый владелец
                FakeTarget(55, "member"),    # приглашённый
                FakeTarget(1, "role"),       # @everyone — не трогаем
                FakeTarget(999, "member"),   # бот — не трогаем
            ]
            self.cleared = []

        async def set_permissions(self, target, overwrite=None):
            assert overwrite is None
            self.cleared.append(target.id)

    fake_ch = FakeChannel()

    class GoodBot:
        def get_channel(self, cid):
            return fake_ch if cid == 777001 else None

        async def fetch_channel(self, cid):
            return fake_ch

    monkeypatch.setattr(discord, "VoiceChannel", FakeChannel)
    done = await wrs.process_pending_cleanups(GUILD, bot=GoodBot())
    assert done == 1
    assert sorted(fake_ch.cleared) == [55, 101]  # member only
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        left = await conn.fetchval(
            "SELECT COUNT(*) FROM weekly_reward_cleanup"
            " WHERE guild_id=$1", GUILD)
    assert left == 0


async def test_cleanup_deleted_channel_closes_queue(monkeypatch):
    """Канал удалён вручную — NotFound при fetch → очередь закрывается
    без ошибок (отзывать нечего)."""
    import discord
    prev = _prev_week()
    cur = _this_week()
    nxt = cur + timedelta(days=7)
    await _seed_voice(GUILD, prev, 7, [(101, 500)])
    await wrs.ensure_period(GUILD, "voice")
    await wrs.set_channel(GUILD, "voice", 101, 777001)
    await _seed_voice(GUILD, cur, 7, [(201, 900)])
    monkeypatch.setattr(
        ratings_board, "week_start_almaty", lambda now=None: nxt)
    await wrs.ensure_period(GUILD, "voice")

    class GoneBot:
        def get_channel(self, cid):
            return None

        async def fetch_channel(self, cid):
            class _Resp:
                status = 404
                reason = "Not Found"

            raise discord.NotFound(_Resp(), "Unknown Channel")

    done = await wrs.process_pending_cleanups(GUILD, bot=GoneBot())
    assert done == 1
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        left = await conn.fetchval(
            "SELECT COUNT(*) FROM weekly_reward_cleanup"
            " WHERE guild_id=$1", GUILD)
    assert left == 0


async def test_clear_channel_keeps_reward():
    prev = _prev_week()
    await _seed_voice(GUILD, prev, 7, [(101, 500)])
    await wrs.ensure_period(GUILD, "voice")
    await wrs.set_channel(GUILD, "voice", 101, 777001)
    await wrs.clear_channel(GUILD, 101)
    h = await wrs.holder_for(GUILD, "voice", 101)
    assert h is not None           # награда сохранена
    assert h["channel_id"] is None  # канал можно создать заново
    # Чужого пользователя не трогаем.
    await wrs.set_channel(GUILD, "voice", 101, 777002)
    await wrs.clear_channel(GUILD, 999)
    h = await wrs.holder_for(GUILD, "voice", 101)
    assert h["channel_id"] == 777002


async def test_winner_left_guild_logged_not_blocking(
        monkeypatch, caplog):
    """Победитель вне сервера: строка создаётся, остальные не
    блокируются, ситуация логируется."""
    import logging
    prev = _prev_week()
    cur = _this_week()
    nxt = cur + timedelta(days=7)
    await _seed_voice(GUILD, prev, 7, [(101, 500), (102, 400)])
    await _seed_voice(GUILD, cur, 7, [(201, 900), (202, 800)])

    class FakeMe:
        id = 1

    class FakeGuild:
        me = FakeMe()

        def get_member(self, uid):
            return None if uid == 201 else object()

        async def fetch_member(self, uid):
            if uid == 201:
                raise Exception("Not Found")
            return object()

    class Bot:
        def get_guild(self, gid):
            return FakeGuild() if gid == GUILD else None

    monkeypatch.setattr(
        ratings_board, "week_start_almaty", lambda now=None: nxt)
    with caplog.at_level(logging.WARNING):
        rows = await wrs.ensure_period(GUILD, "voice", bot=Bot())
    assert [r["user_id"] for r in rows] == [201, 202]  # не блокирует
    assert any("201" in r.message and "not in guild" in r.message
               for r in caplog.records)
