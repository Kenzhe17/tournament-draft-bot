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
