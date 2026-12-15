"""Randomizer store: join/close/shuffle-persistence, без турнира."""

from __future__ import annotations

import pytest

from storage.randomizer_store import RandomizerStore


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    s = RandomizerStore()
    return s


async def _create(store, **kw):
    args = dict(guild_id=1, channel_id=2, organizer_id=9,
                name="test", teams=2, players=2)
    args.update(kw)
    return await store.create(**args)


@pytest.mark.asyncio
async def test_join_close_shuffle_persistence(store):
    st = await _create(store)
    rid = st["id"]

    ok, reason = await store.join(rid, 100)
    assert (ok, reason) == (True, "joined")
    ok, reason = await store.join(rid, 100)
    assert (ok, reason) == (False, "duplicate")

    # capacity=4: четыре участника — ещё открыто, пятый закрывает.
    await store.join(rid, 101)
    await store.join(rid, 102)
    ok, reason = await store.join(rid, 103)
    assert (ok, reason) == (True, "joined")
    ok, reason = await store.join(rid, 104)
    assert (ok, reason) == (False, "full_closed")
    cur = await store.get(rid)
    assert cur["closed"] is True
    assert len(cur["participants"]) == 4

    # После закрытия join отклоняется.
    ok, reason = await store.join(rid, 105)
    assert (ok, reason) == (False, "closed")

    # «Перемешивание» = teams_result; состояние переживает «рестарт»
    # (новый инстанс store читает тот же DATA_DIR).
    await store.update(rid, teams_result=[[100, 102], [101, 103]],
                       finished=True)
    reloaded = RandomizerStore()
    cur = await reloaded.get(rid)
    assert cur["finished"] is True
    assert cur["teams_result"] == [[100, 102], [101, 103]]
    assert (await reloaded.list_open()) == []


@pytest.mark.asyncio
async def test_finished_rejects_join(store):
    st = await _create(store, teams=1, players=1)
    rid = st["id"]
    await store.join(rid, 1)  # capacity=1 → первый занимает место
    ok, reason = await store.join(rid, 2)
    assert (ok, reason) == (False, "full_closed")
    await store.update(rid, finished=True)
    ok, reason = await store.join(rid, 3)
    assert (ok, reason) == (False, "finished")


@pytest.mark.asyncio
async def test_leave_before_close(store):
    st = await _create(store, teams=2, players=2)
    rid = st["id"]
    await store.join(rid, 1)
    await store.join(rid, 2)

    ok, reason = await store.leave(rid, 1)
    assert (ok, reason) == (True, "left")
    cur = await store.get(rid)
    assert cur["participants"] == [2]

    # Повторный выход — безопасно.
    ok, reason = await store.leave(rid, 1)
    assert (ok, reason) == (False, "not_participant")
    # Нельзя удалить чужого участника — leave всегда про caller.
    ok, reason = await store.leave(rid, 999)
    assert (ok, reason) == (False, "not_participant")
    cur = await store.get(rid)
    assert cur["participants"] == [2]


@pytest.mark.asyncio
async def test_leave_after_close_and_finished(store):
    st = await _create(store, teams=1, players=1)
    rid = st["id"]
    await store.join(rid, 1)   # capacity=1
    await store.join(rid, 2)   # → full_closed
    ok, reason = await store.leave(rid, 1)
    assert (ok, reason) == (False, "closed")
    await store.update(rid, finished=True)
    ok, reason = await store.leave(rid, 1)
    assert (ok, reason) == (False, "finished")


@pytest.mark.asyncio
async def test_parallel_join_leave(store):
    import asyncio
    st = await _create(store, teams=2, players=5)  # capacity=10
    rid = st["id"]
    users = list(range(100, 130))
    results = await asyncio.gather(*(
        store.join(rid, u) for u in users))
    joined = sum(1 for ok, _ in results if ok)
    assert joined == 10  # capacity, автозакрытие
    cur = await store.get(rid)
    assert cur["closed"] is True
    assert len(cur["participants"]) == 10

    # leave после закрытия запрещён — список стабилен.
    leaves = await asyncio.gather(*(
        store.leave(rid, u) for u in users[:5]))
    assert all(not ok for ok, _ in leaves)
    cur = await store.get(rid)
    assert len(cur["participants"]) == 10


@pytest.mark.asyncio
async def test_finish_is_atomic_and_idempotent(store):
    st = await _create(store)
    rid = st["id"]
    await store.join(rid, 1)
    first = await store.finish(rid, teams_result=[[1]])
    assert first is not None and first["finished"] is True
    assert first["teams_result"] == [[1]]
    # Повторный finish не перезаписывает распределение.
    second = await store.finish(rid, teams_result=[[9, 9]])
    assert second is None
    cur = await store.get(rid)
    assert cur["teams_result"] == [[1]]


@pytest.mark.asyncio
async def test_randomizer_is_not_a_tournament(store):
    """Randomizer не создаёт турнирных записей и не трогает store турниров."""
    st = await _create(store)
    assert "tournament" not in st
    assert st["teams_result"] is None
    # В файле нет ключей турнирного хранилища.
    import json
    data = json.loads(open(store._path(), encoding="utf-8").read())
    assert set(data) == {st["id"]}
    assert all("bracket" not in v and "matches" not in v
               for v in data.values())
