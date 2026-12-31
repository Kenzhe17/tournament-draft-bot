"""Editor presets на настоящем PostgreSQL (pgserver).

Покрывает: схему editor_presets, CRUD, изоляцию пользователей,
лимит 20 под конкурентной нагрузкой (advisory lock), каскад при
удалении editor_auth.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest
import pytest_asyncio

os.environ.setdefault(
    "TOKEN_ENCRYPTION_KEY",
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("PRESENCE_INTERNAL_TOKEN", "test-internal-token")
os.environ.setdefault("PRESENCE_PUBLIC_URL", "http://test.local/status")

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from presence.app import db as pdb  # noqa: E402
from presence.app import editor_presets as ep  # noqa: E402
from presence.app.config import SETTINGS as CFG  # noqa: E402
import presence.app.config as pconfig  # noqa: E402

pytestmark = pytest.mark.asyncio

DID_A = "555555555555555555"
DID_B = "666666666666666666"

PAYLOAD = {
    "config": {
        "activityType": "playing",
        "name": "Игра",
        "details": "Детали",
        "buttons": [{"label": "Играть"}, {"label": ""}],
    },
    "settings": {"hideWhenOffline": True},
}


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_editor_presets")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture(scope="module")
def patched_settings(pg_uri):
    import dataclasses

    mp = pytest.MonkeyPatch()
    new = dataclasses.replace(CFG, database_url=pg_uri)
    mp.setattr(pdb, "SETTINGS", new)
    mp.setattr(pconfig, "SETTINGS", new)
    yield new
    mp.undo()


@pytest_asyncio.fixture()
async def pg(patched_settings):
    await pdb.init()
    # editor_auth — FK-цель пресетов; editor_presets чистим между тестами.
    await pdb.execute(
        "DELETE FROM presence.editor_presets"
    )
    await pdb.execute("DELETE FROM presence.editor_auth")
    for did, name in ((DID_A, "User A"), (DID_B, "User B")):
        await pdb.execute(
            """INSERT INTO presence.editor_auth
                 (discord_id, username, access_token, scope)
               VALUES ($1, $2, 'enc', 'identify guilds')""",
            did,
            name,
        )
    yield pdb
    await pdb.close()


async def test_create_list_get_update_delete(pg):
    created = await ep.create_preset(DID_A, "Турнир", PAYLOAD)
    assert created["name"] == "Турнир"
    assert created["config"]["name"] == "Игра"
    assert created["settings"] == {"hideWhenOffline": True}
    pid = created["id"]

    items = await ep.list_presets(DID_A)
    assert len(items) == 1 and items[0]["id"] == pid
    assert await ep.count_presets(DID_A) == 1

    got = await ep.get_preset(DID_A, pid)
    assert got is not None and got["config"]["details"] == "Детали"

    # Частичное обновление: только имя — конфиг не трогаем.
    renamed = await ep.update_preset(DID_A, pid, name="Финал")
    assert renamed["name"] == "Финал"
    assert renamed["config"]["name"] == "Игра"

    # Только конфиг — имя сохраняется.
    new_payload = ep.validate_payload(
        {"config": {"name": "Другое"}, "settings": {"hideWhenOffline": False}}
    )
    updated = await ep.update_preset(DID_A, pid, payload=new_payload)
    assert updated["name"] == "Финал"
    assert updated["config"] == {"name": "Другое"}

    assert await ep.delete_preset(DID_A, pid) is True
    assert await ep.delete_preset(DID_A, pid) is False
    assert await ep.list_presets(DID_A) == []


async def test_user_isolation(pg):
    a = await ep.create_preset(DID_A, "A preset", PAYLOAD)
    b = await ep.create_preset(DID_B, "B preset", PAYLOAD)

    assert [p["name"] for p in await ep.list_presets(DID_A)] == ["A preset"]
    assert [p["name"] for p in await ep.list_presets(DID_B)] == ["B preset"]

    # Чужой preset_id не виден ни в get/update/delete.
    assert await ep.get_preset(DID_B, a["id"]) is None
    assert await ep.update_preset(DID_B, a["id"], name="hack") is None
    assert await ep.delete_preset(DID_B, a["id"]) is False
    assert (await ep.get_preset(DID_A, a["id"]))["name"] == "A preset"
    assert b["id"] != a["id"]


async def test_limit_20(pg):
    for i in range(ep.MAX_PRESETS_PER_USER):
        await ep.create_preset(DID_A, f"P{i}", PAYLOAD)
    assert await ep.count_presets(DID_A) == 20
    with pytest.raises(ep.PresetError) as exc:
        await ep.create_preset(DID_A, "P20", PAYLOAD)
    assert exc.value.status_code == 409
    assert exc.value.detail == "limit_reached"
    # Обновление существующего не требует свободного слота.
    pid = (await ep.list_presets(DID_A))[0]["id"]
    updated = await ep.update_preset(DID_A, pid, name="Renamed")
    assert updated["name"] == "Renamed"
    # Лимит per-user: у B всё ещё пусто.
    await ep.create_preset(DID_B, "B1", PAYLOAD)
    assert await ep.count_presets(DID_B) == 1


async def test_concurrent_create_respects_limit(pg):
    """25 параллельных create: advisory lock сериализует — ровно 20."""
    results = await asyncio.gather(
        *(
            ep.create_preset(DID_A, f"C{i}", PAYLOAD)
            for i in range(25)
        ),
        return_exceptions=True,
    )
    ok = [r for r in results if not isinstance(r, Exception)]
    errs = [r for r in results if isinstance(r, ep.PresetError)]
    assert len(ok) == ep.MAX_PRESETS_PER_USER
    assert len(errs) == 5
    assert all(e.detail == "limit_reached" for e in errs)
    assert await ep.count_presets(DID_A) == 20


async def test_member_presets_join_author(pg):
    await ep.create_preset(DID_A, "Alpha", PAYLOAD, visibility="public")
    await ep.create_preset(DID_B, "Beta", PAYLOAD, visibility="public")
    rows = await ep.list_member_presets()
    authors = {r["name"]: r["author"] for r in rows}
    assert authors["Alpha"] == "User A"
    assert authors["Beta"] == "User B"


# ------------------------------------------------- visibility (6.2)


async def test_visibility_default_private(pg):
    """Без явного visibility — private; старые строки тоже private
    (DEFAULT на уровне колонки)."""
    p = await ep.create_preset(DID_A, "Priv", PAYLOAD)
    assert p["visibility"] == "private"
    q = await ep.create_preset(DID_A, "Pub", PAYLOAD, visibility="public")
    assert q["visibility"] == "public"
    # Невалидное значение отклоняется.
    with pytest.raises(ep.PresetError) as exc:
        await ep.create_preset(DID_A, "Bad", PAYLOAD, visibility="team")
    assert exc.value.status_code == 422
    assert exc.value.detail == "invalid_visibility"


async def test_visibility_toggle(pg):
    p = await ep.create_preset(DID_A, "T", PAYLOAD)
    assert p["visibility"] == "private"
    pub = await ep.update_preset(DID_A, p["id"], visibility="public")
    assert pub["visibility"] == "public"
    priv = await ep.update_preset(DID_A, p["id"], visibility="private")
    assert priv["visibility"] == "private"
    with pytest.raises(ep.PresetError):
        await ep.update_preset(DID_A, p["id"], visibility="nope")
    # Чужой id — None, не трогаем.
    assert await ep.update_preset(DID_B, p["id"], visibility="public") is None


async def test_public_catalog(pg):
    priv = await ep.create_preset(DID_A, "Secret", PAYLOAD)
    pub = await ep.create_preset(DID_B, "Shared", PAYLOAD,
                                 visibility="public")
    cat = await ep.list_public_presets()
    assert [i["id"] for i in cat] == [pub["id"]]
    item = cat[0]
    # Каталог — метаданные + preview, без полного config.
    assert "config" not in item
    assert item["name"] == "Shared"
    assert item["author"] == "User B"
    assert item["preview"]["name"] == "Игра"
    assert item["preview"]["activityType"] == "playing"

    det = await ep.get_public_preset(pub["id"])
    assert det is not None
    assert det["config"]["name"] == "Игра"
    assert det["settings"] == {"hideWhenOffline": True}
    assert det["author"] == "User B"
    # Приватная и несуществующая неотличимы.
    assert await ep.get_public_preset(priv["id"]) is None
    assert await ep.get_public_preset(
        "123e4567-e89b-42d3-a456-426614174999"
    ) is None


async def test_public_to_private_leaves_catalog(pg):
    pub = await ep.create_preset(DID_A, "WasPublic", PAYLOAD,
                                 visibility="public")
    assert len(await ep.list_public_presets()) == 1
    await ep.update_preset(DID_A, pub["id"], visibility="private")
    assert await ep.list_public_presets() == []
    assert await ep.get_public_preset(pub["id"]) is None


async def test_member_presets_only_public(pg):
    await ep.create_preset(DID_A, "Pub", PAYLOAD, visibility="public")
    await ep.create_preset(DID_A, "Priv", PAYLOAD)  # private — не утекает
    await ep.create_preset(DID_B, "BPriv", PAYLOAD)
    rows = await ep.list_member_presets()
    assert [r["name"] for r in rows] == ["Pub"]


async def test_copy_preset(pg):
    src = await ep.create_preset(DID_A, "Shared", PAYLOAD,
                                 visibility="public")
    # Приватный оригинал не копируется.
    priv = await ep.create_preset(DID_A, "Priv", PAYLOAD)
    assert await ep.copy_preset(DID_B, priv["id"]) is None
    assert await ep.count_presets(DID_B) == 0

    copy = await ep.copy_preset(DID_B, src["id"])
    assert copy is not None
    assert copy["visibility"] == "private"
    assert copy["name"] == "Shared"
    assert copy["config"]["name"] == "Игра"
    assert copy["settings"] == {"hideWhenOffline": True}
    assert copy["id"] != src["id"]

    # Копия принадлежит копирующему.
    assert await ep.get_preset(DID_A, copy["id"]) is None
    owned = await ep.get_preset(DID_B, copy["id"])
    assert owned is not None and owned["name"] == "Shared"
    assert await ep.count_presets(DID_B) == 1

    # Независимость: правки и удаление оригинала не трогают копию.
    await ep.update_preset(DID_A, src["id"], name="Renamed")
    assert (await ep.get_preset(DID_B, copy["id"]))["name"] == "Shared"
    await ep.delete_preset(DID_A, src["id"])
    assert await ep.get_preset(DID_B, copy["id"]) is not None
    # Копия сама может стать публичной.
    pub_copy = await ep.update_preset(DID_B, copy["id"],
                                      visibility="public")
    assert pub_copy["visibility"] == "public"
    assert pub_copy["id"] in [i["id"] for i in await ep.list_public_presets()]


async def test_copy_preset_limit(pg):
    src = await ep.create_preset(DID_A, "Shared", PAYLOAD,
                                 visibility="public")
    for i in range(ep.MAX_PRESETS_PER_USER):
        await ep.create_preset(DID_B, f"B{i}", PAYLOAD)
    with pytest.raises(ep.PresetError) as exc:
        await ep.copy_preset(DID_B, src["id"])
    assert exc.value.status_code == 409
    assert exc.value.detail == "limit_reached"
    assert await ep.count_presets(DID_B) == ep.MAX_PRESETS_PER_USER


async def test_cascade_on_editor_auth_delete(pg):
    created = await ep.create_preset(DID_A, "Cascade", PAYLOAD)
    await pdb.execute(
        "DELETE FROM presence.editor_auth WHERE discord_id = $1", DID_A
    )
    assert await ep.count_presets(DID_A) == 0
    assert await ep.get_preset(DID_A, created["id"]) is None


async def test_public_catalog_usage_count(pg):
    """usage_count = DISTINCT discord_id с реальным применением
    (source_preset_id + state active/paused_offline)."""
    pub = await ep.create_preset(DID_A, "Shared", PAYLOAD,
                                 visibility="public")
    # DID_B применил pub — считается; DID_A в 'failed' — нет.
    await pg.execute(
        """INSERT INTO presence.editor_presence
             (discord_id, config, state, source_preset_id)
           VALUES ($1, '{}'::jsonb, 'active', $2::uuid)""",
        DID_B, pub["id"],
    )
    await pg.execute(
        """INSERT INTO presence.editor_presence
             (discord_id, config, state, source_preset_id)
           VALUES ($1, '{}'::jsonb, 'failed', $2::uuid)""",
        DID_A, pub["id"],
    )
    cat = {i["id"]: i for i in await ep.list_public_presets()}
    assert cat[pub["id"]]["usage_count"] == 1
    det = await ep.get_public_preset(pub["id"])
    assert det["usage_count"] == 1
