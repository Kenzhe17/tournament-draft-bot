"""D8 permanent panels: slots, publishers, ratings, stores.

Real PostgreSQL через pgserver (как test_social_panels).
Discord-слой замокан: channel/guild/bot — простые фейки.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio

os.environ.setdefault(
    "DATABASE_URL", "postgresql://unused:unused@localhost/unused"
)

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

from storage import db as dbmod  # noqa: E402
from storage import ui_bindings_store as bindings  # noqa: E402
from services import d8_panels, ratings_board  # noqa: E402
from services import profile_settings  # noqa: E402

pytestmark = pytest.mark.asyncio

GID = 1196165488565289012
CID = 555000111222333444
RID = 555000111222333445
ROLES_CID = 555000111222333446
CHAT_CID = 555000111222333447
STATUS_CID = 555000111222333448
MID = 999000111222333444
UID = 777000111222333444


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_d8_panels")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture(autouse=True)
async def pg(pg_uri, monkeypatch):
    monkeypatch.setattr(dbmod, "DATABASE_URL", pg_uri)
    monkeypatch.setattr(dbmod, "_pool", None)
    await bindings.install_schema()
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute("TRUNCATE ui_panel_bindings")
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS reputation_transactions ("
            " id BIGSERIAL PRIMARY KEY, guild_id BIGINT NOT NULL,"
            " user_id BIGINT NOT NULL, source TEXT NOT NULL,"
            " amount INTEGER NOT NULL, actor_user_id BIGINT NOT NULL DEFAULT 0,"
            " subject_user_id BIGINT NOT NULL DEFAULT 0,"
            " event_key TEXT NOT NULL UNIQUE,"
            " created_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        await conn.execute("DELETE FROM reputation_transactions")
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS banner_voice_daily ("
            " guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,"
            " day DATE NOT NULL, seconds INTEGER NOT NULL DEFAULT 0,"
            " PRIMARY KEY (guild_id, user_id, day))"
        )
        await conn.execute("DELETE FROM banner_voice_daily")
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS panel_message_daily ("
            " guild_id BIGINT NOT NULL, user_id BIGINT NOT NULL,"
            " day DATE NOT NULL, count INTEGER NOT NULL DEFAULT 0,"
            " PRIMARY KEY (guild_id, user_id, day))"
        )
        await conn.execute("DELETE FROM panel_message_daily")
    yield
    await dbmod.close_pool()


# ---------------------------------------------------------------- slots


async def test_all_slots_registered():
    expected = {
        "info", "roles", "ratings_voice", "ratings_msgs", "org",
    }
    assert expected <= set(d8_panels.ALL_SLOTS)
    for slot in ("ratings_voice", "ratings_msgs"):
        assert d8_panels.PANEL_BUILDERS[slot]["route"] == "ratings"
    assert d8_panels.PANEL_BUILDERS["org"]["route"] == "org"


# ---------------------------------------------------------------- roles card


def _guild(*, description="Сообщество тестовое", booster=False):
    role = SimpleNamespace(id=1207709399016013887, name="Бустер")
    return SimpleNamespace(
        id=GID,
        description=description,
        get_member=lambda uid: SimpleNamespace(id=uid, display_name="T"),
        get_role=lambda rid: role if booster else None,
    )


def _collect_selects(view):
    """Select-компоненты LayoutView — to_components отдаёт dict-дерево."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            cid = node.get("custom_id") or ""
            if str(cid).startswith("rz3:roles:"):
                found.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, (list, tuple)):
            for v in node:
                walk(v)
        else:
            cid = getattr(node, "custom_id", "") or ""
            if str(cid).startswith("rz3:roles:"):
                found.append(node)
            for attr in ("children", "items", "components"):
                val = getattr(node, attr, None)
                if callable(val):
                    try:
                        val = val()
                    except Exception:
                        continue
                if isinstance(val, (list, tuple, dict)):
                    walk(val)

    walk(view.to_components())
    # Только селекты (type 3); кнопки «очистить» (type 2) с тем же
    # префиксом custom_id не считаем.
    return [
        s for s in found
        if not isinstance(s, dict) or s.get("type") == 3
    ]


def _is_disabled(item) -> bool:
    if isinstance(item, dict):
        return item.get("disabled") is True
    return getattr(item, "disabled", None) is True


async def test_roles_view_selects_disabled():
    view, reason = await d8_panels.build_slot_view(
        "roles", _guild(), CID)
    assert reason is None and view is not None
    selects = _collect_selects(view)
    assert len(selects) == 2  # цвет + уведомления; бустер-роли нет на guild
    assert all(_is_disabled(s) for s in selects)


async def test_roles_view_booster_select_when_role_exists():
    """I8.8: booster-секция — 5 эксклюзивных ЦВЕТОВЫХ ролей бустера.
    Без настроенного discord.role_map опций нет → секция не рендерится,
    селекты остаются disabled (owner freeze)."""
    view, reason = await d8_panels.build_slot_view(
        "roles", _guild(booster=True), CID)
    assert reason is None
    selects = _collect_selects(view)
    assert len(selects) == 2  # color + notif placeholders
    assert all(_is_disabled(s) for s in selects)
    assert not [s for s in selects
                if "boost" in str(s.get("custom_id", ""))]


async def test_roles_view_interactive_when_role_map_configured(
        monkeypatch):
    """I8.8: настроенный discord.role_map → селекты активны,
    опции = self-assign роли каталога с подтверждёнными ID."""
    role_map = {
        "iskra": 111, "yantar": 112, "moonlight": 211,
        "events": 311, "news": 312, "boy": 411, "girl": 412,
        "organizer": 511, "admin": 512, "bot": 513, "member": 514,
    }
    from services import role_catalog
    monkeypatch.setattr(
        role_catalog, "role_map", lambda gid: dict(role_map))
    view, reason = await d8_panels.build_slot_view(
        "roles", _guild(booster=True), CID)
    assert reason is None
    selects = _collect_selects(view)
    cids = [str(s.get("custom_id", "")) for s in selects]
    assert any(c.endswith(":color") for c in cids)
    assert any(c.endswith(":notif") for c in cids)
    assert any(c.endswith(":boost") for c in cids)
    assert any(c.endswith(":gender") for c in cids)
    # admin-only функциональные роли НЕ попадают в селекты
    blob = str(selects)
    assert "organizer" not in blob and '"admin"' not in blob
    # активные (не disabled) — interactive mode
    assert not all(_is_disabled(s) for s in selects)
    color = [s for s in selects if cids[selects.index(s)].endswith(":color")][0]
    assert "iskra" in str(color.get("options"))


# ---------------------------------------------------------------- info card


def _route_map(gid, route, **kw):
    return {
        "info": CID, "roles": ROLES_CID, "bots": CID, "tickets": CID,
        "ratings": CID, "org": CID, "rules": RID, "chat": CHAT_CID,
        "status": STATUS_CID,
    }.get(route, 0)


async def test_info_view_fail_closed_without_channels(monkeypatch):
    monkeypatch.setattr(
        d8_panels.channel_routing, "configured_id",
        lambda gid, route, **kw: 0,
    )
    view, reason = await d8_panels.build_slot_view(
        "info", _guild(), CID)
    assert view is None and reason == "no_rules_channel"


async def test_info_view_builds_links(monkeypatch):
    monkeypatch.setattr(
        d8_panels.channel_routing, "configured_id", _route_map)
    view, reason = await d8_panels.build_slot_view(
        "info", _guild(), CID)
    assert reason is None and view is not None
    text = str(view.to_components())
    # Три кнопки: Правила (ephemeral), Статус и Роли — ссылки на каналы.
    assert f"/channels/{GID}/{ROLES_CID}" in text
    assert f"/channels/{GID}/{STATUS_CID}" in text
    assert "rz3:hub:v2:" in text
    assert ":info:rules" in text and ":info:status" not in text
    assert ":info:faq" not in text


async def test_info_view_without_status_channel(monkeypatch):
    """Без status-канала Info Card не публикуется (fail-closed)."""
    def no_status(gid, route, **kw):
        if route == "status":
            return 0
        return _route_map(gid, route, **kw)

    monkeypatch.setattr(
        d8_panels.channel_routing, "configured_id", no_status)
    view, reason = await d8_panels.build_slot_view(
        "info", _guild(), CID)
    assert view is None and reason == "no_status_channel"


async def test_info_view_illustration_and_buttons_only(monkeypatch):
    """Info Card — только иллюстрация и три кнопки, без текста."""
    monkeypatch.setattr(
        d8_panels.channel_routing, "configured_id", _route_map)
    view, reason = await d8_panels.build_slot_view(
        "info", _guild(), CID)
    assert reason is None and view is not None
    assert getattr(view, "_rz3_no_footer", False) is True
    blob = str(view.to_components())
    assert "Добро пожаловать в райз" not in blob
    assert "Нажми на кнопки" not in blob
    assert "powered by" not in blob
    # Иллюстрация на месте.
    assert "attachment://info.webp" in blob
    # Ровно три кнопки: Правила / Роли / Статус.
    for label in ("Правила", "Роли", "Статус"):
        assert label in blob


# ---------------------------------------------------------------- roles clear


async def test_roles_view_clear_options_and_buttons(
        monkeypatch):
    """В каждом селекте первая опция «Очистить» + кнопка на категорию."""
    role_map = {
        "iskra": 111, "yantar": 112, "moonlight": 211,
        "events": 311, "news": 312, "boy": 411, "girl": 412,
        "organizer": 511, "admin": 512, "bot": 513, "member": 514,
    }
    from services import role_catalog
    monkeypatch.setattr(
        role_catalog, "role_map", lambda gid: dict(role_map))
    view, reason = await d8_panels.build_slot_view(
        "roles", _guild(booster=True), CID)
    assert reason is None and view is not None
    blob = str(view.to_components())
    # Кнопки очистки по категориям.
    for kind in ("color", "notif", "gender"):
        assert f"rz3:roles:{GID}:{kind}:clear" in blob
    # «Очистить» — первая опция каждого селекта.
    selects = _collect_selects(view)
    for s in selects:
        opts = s.get("options") or []
        assert opts and opts[0].get("value") == "__clear__"
    # Описания категорий убраны — только заголовки ◜.
    assert "один оттенок" not in blob
    assert "о чём хочешь получать" not in blob
    assert "укажи свой пол" not in blob
    assert "доступны только бустерам" not in blob


# ---------------------------------------------------------------- files card


async def test_files_view_exact_list():
    view, reason = await d8_panels.build_slot_view(
        "files", _guild(), CID)
    assert reason is None and view is not None
    names = [n for n, _ in d8_panels._FILES_ENTRIES]
    assert names == [
        "FF V7A", "BS Cleaner", "MSI 5.22.75.6322",
        "MSI 5.21.151.6303", "MSI 5.12.120.6303",
        "MSI 5.9.300.6315", "Windows 10/11 activation",
    ]
    text = str(view.to_components())
    assert "MSI 5.12.120.6303" in text
    # Название — сама ссылка, без повторяющихся подписей drive.google.com.
    assert "[FF V7A](https://drive.google.com/file/d/" in text
    assert "drive.google.com]" not in text
    assert "файлы для участников" not in text
    # Баннер Годжо сверху карточки.
    assert "attachment://gojo_organizer_mock.jpg" in text
    # Заголовок карточки.
    assert "ノライズ // библиотека" in text
    assert "🪽" in text
    assert "хз какбута нужное чот" in text
    # Пинг роли — в самом низу карточки (после последней ссылки).
    assert text.index("<@&1268968155322257549>") > text.index(
        "Windows 10/11 activation")
    # Три группы с заголовками //.
    for g in ("ФАЙЛЫ", "ЭМУЛЯТОРЫ", "ДЛЯ ПК"):
        assert f"// {g}" in text


# ---------------------------------------------------------------- publish


def _bot():
    return SimpleNamespace(user=SimpleNamespace(id=42))


def _patch_channel(monkeypatch, sent):
    async def fake_resolve(guild, cid, send=False):
        return SimpleNamespace(
            id=cid,
            send=lambda **kw: _send(kw, sent),
            fetch_message=lambda mid: _raise(),
        )

    async def _send(kw, sent):
        sent.update(kw)
        return SimpleNamespace(id=MID, author=SimpleNamespace(id=42))

    async def _raise(mid):
        raise Exception("gone")

    monkeypatch.setattr(
        d8_panels.channel_routing, "configured_id", _route_map)
    monkeypatch.setattr(
        d8_panels.channel_routing, "resolve_explicit", fake_resolve)


async def test_publish_roles_binds_slot(pg, monkeypatch):
    sent = {}
    _patch_channel(monkeypatch, sent)
    status = await d8_panels.publish_panel(_bot(), _guild(), "roles")
    assert status == "published"
    b = await bindings.get(GID, "roles")
    assert b.active and b.channel_id == ROLES_CID and b.message_id == MID
    # I9.6: утверждённые иллюстрации прикрепляются к публикации.
    files = sent.get("files") or ([sent["file"]] if "file" in sent else [])
    names = sorted(getattr(f, "filename", "") for f in files)
    assert names == ["roles_bottom.webp", "roles_top.webp"]
    comps = str(sent["view"].to_components())
    assert "attachment://roles_top.webp" in comps
    assert "attachment://roles_bottom.webp" in comps


async def test_publish_info_binds_slot(pg, monkeypatch):
    sent = {}
    _patch_channel(monkeypatch, sent)
    status = await d8_panels.publish_panel(_bot(), _guild(), "info")
    assert status == "published"
    b = await bindings.get(GID, "info")
    assert b.active and b.channel_id == CID and b.message_id == MID
    files = sent.get("files") or ([sent["file"]] if "file" in sent else [])
    assert [getattr(f, "filename", "") for f in files] == ["info.webp"]
    assert "attachment://info.webp" in str(sent["view"].to_components())


async def test_publish_no_channel_fail_closed(pg, monkeypatch):
    monkeypatch.setattr(
        d8_panels.channel_routing, "configured_id",
        lambda gid, route, **kw: 0,
    )
    status = await d8_panels.publish_panel(_bot(), _guild(), "roles")
    assert status == "no_channel"


async def test_publish_ratings_binds_and_paginates(pg, monkeypatch):
    sent = {}
    _patch_channel(monkeypatch, sent)
    status = await d8_panels.publish_panel(_bot(), _guild(), "ratings_voice")
    assert status == "published"
    b = await bindings.get(GID, "ratings_voice")
    assert b.active and b.channel_id == CID
    comps = str(sent["view"].to_components())
    assert "rz3:rt:voice:" in comps


async def test_publish_unknown_slot(pg, monkeypatch):
    status = await d8_panels.publish_panel(_bot(), _guild(), "nope")
    assert status == "unknown_slot"


# ---------------------------------------------------------------- ratings


def _rating_guild():
    member = SimpleNamespace(id=UID, display_name="Top")
    return SimpleNamespace(
        id=GID,
        get_member=lambda uid: member if uid == UID else None,
    )


async def test_ratings_week_start_almaty():
    from datetime import datetime, timezone
    # Среда 15.10.2025 → понедельник 13.10.2025
    d = ratings_board.week_start_almaty(
        datetime(2025, 10, 15, 12, 0, tzinfo=timezone.utc))
    assert d == date(2025, 10, 13)


async def test_ratings_voice_and_msgs(pg):
    from storage.message_activity_store import message_activity_store

    start = ratings_board.week_start_almaty()
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO banner_voice_daily"
            " (guild_id, user_id, day, seconds) VALUES ($1,$2,$3,$4)",
            GID, UID, start, 5400,
        )
    await message_activity_store.add_batch(
        GID, start, [(UID, 7), (UID + 1, 3)])
    await message_activity_store.add_batch(
        GID, start - timedelta(days=14), [(UID + 2, 100)])

    voice = await ratings_board.render_card("voice", _rating_guild(), 0)
    assert "1 ч 30 мин" in str(voice.to_components())
    msgs = await ratings_board.render_card("msgs", _rating_guild(), 0)
    mtext = str(msgs.to_components())
    assert "**7 msg.**" in mtext
    assert "**100 msg.**" not in mtext  # прошлая неделя не считается
    # Кнопка «Моё место» между ‹ и ›.
    assert "rz3:rt:msgs:me" in mtext


async def test_ratings_pagination_bounds(pg):
    view = await ratings_board.render_card("msgs", _rating_guild(), 5)
    text = str(view.to_components())
    # страниц нет → clamp к 0, «следующая» disabled
    assert "страница 1/1" in text


# ---------------------------------------------------------------- misc


async def test_message_activity_batch_and_week(pg):
    from storage.message_activity_store import message_activity_store

    day = date(2025, 10, 14)
    await message_activity_store.add_batch(GID, day, [(UID, 2), (UID, 3)])
    await message_activity_store.add_batch(GID, day, [(UID, 4)])
    rows, total = await message_activity_store.weekly_leaderboard(
        GID, day - timedelta(days=day.weekday()))
    assert (UID, 9) in rows and total >= 1


async def test_profile_settings_validation():
    assert await profile_settings.set_description(
        GID, UID, "T", "") == (False, "Описание не может быть пустым.")
    ok, _ = await profile_settings.set_description(
        GID, UID, "T", "x" * (profile_settings.BIO_MAX + 1))
    assert ok is False
    ok, _ = await profile_settings.set_birthday(GID, UID, "T", "32.13.2020")
    assert ok is False
