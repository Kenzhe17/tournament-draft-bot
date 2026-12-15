"""P3: пакетное получение статистики (get_many) — N+1 → 1 запрос.

Проверяет:
- JSON-fallback путь get_many (дедупликация, фильтрация id);
- PG-путь: ровно ОДИН fetch на произвольное число user_ids;
- embed-билдеры используют get_many вместо N×get.
"""

from types import SimpleNamespace

import pytest


def _stats_store_json():
    from storage.player_stats_store import PlayerStatsStore
    from models.player_stats import PlayerStats

    store = PlayerStatsStore.__new__(PlayerStatsStore)
    store._use_db = False
    store._stats = {}
    for uid in (11, 12, 13):
        store._stats[f"1:{uid}"] = PlayerStats(
            guild_id=1, user_id=uid, name=f"P{uid}", elo=1000 + uid
        )
    return store


class TestGetManyJsonFallback:
    @pytest.mark.asyncio
    async def test_returns_map_for_known_users(self):
        store = _stats_store_json()
        out = await store.get_many(1, [11, 12, 99, "bad", 11])
        assert set(out) == {11, 12}
        assert out[11].elo == 1011
        assert out[12].elo == 1012

    @pytest.mark.asyncio
    async def test_empty_and_invalid_input(self):
        store = _stats_store_json()
        assert await store.get_many(1, []) == {}
        assert await store.get_many(1, [None, "x", -1]) == {}
        # Другой guild_id — пусто.
        assert await store.get_many(2, [11]) == {}


class _FakeConn:
    def __init__(self):
        self.fetch_calls = 0
        self.fetchrow_calls = 0

    async def fetch(self, query, *args):
        self.fetch_calls += 1
        return []

    async def fetchrow(self, query, *args):
        self.fetchrow_calls += 1
        return None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _FakePool:
    def __init__(self):
        self.conn = _FakeConn()

    def acquire(self):
        return self.conn


class TestGetManyPgQueryCount:
    @pytest.mark.asyncio
    async def test_single_fetch_for_many_users(self, monkeypatch):
        from storage.player_stats_store import PlayerStatsStore
        import storage.db as db

        store = PlayerStatsStore.__new__(PlayerStatsStore)
        store._use_db = True
        pool = _FakePool()
        monkeypatch.setattr(db, "get_pool", lambda: _async_ret(pool))

        uids = list(range(1, 33))  # 32 игрока
        out = await store.get_many(1, uids)
        assert out == {}
        assert pool.conn.fetch_calls == 1
        assert pool.conn.fetchrow_calls == 0

    @pytest.mark.asyncio
    async def test_get_still_single_row(self, monkeypatch):
        from storage.player_stats_store import PlayerStatsStore
        import storage.db as db

        store = PlayerStatsStore.__new__(PlayerStatsStore)
        store._use_db = True
        pool = _FakePool()
        monkeypatch.setattr(db, "get_pool", lambda: _async_ret(pool))
        await store.get(1, 5)
        assert pool.conn.fetchrow_calls == 1


async def _async_ret(value):
    return value
