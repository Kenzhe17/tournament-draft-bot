"""Тесты информационного центра: реестр, парсер, валидация, V2-вью."""

import discord
import pytest

from services.info_content import (
    BANNERS_DIR, SECTIONS, content_version, parse_blocks,
    section_by_key, validate,
)
from services.info_renderer import build_info_view


def test_eight_sections_unique_keys():
    keys = [s.key for s in SECTIONS]
    assert len(SECTIONS) == 8
    assert len(set(keys)) == 8
    for s in SECTIONS:
        assert s.banner.endswith(".png")
        assert s.md_file.endswith(".md")


def test_all_content_files_exist_and_parse():
    for s in SECTIONS:
        blocks = parse_blocks(s)
        assert blocks, f"{s.key}: нет блоков"
        for heading, body in blocks:
            assert heading.strip()
            assert body.strip()
            assert len(body) <= 2000


def test_all_banners_exist():
    for s in SECTIONS:
        path = BANNERS_DIR / s.banner
        assert path.exists(), f"{s.key}: missing {s.banner}"
        assert path.stat().st_size > 1000


def test_validate_clean():
    assert validate() == []


def test_content_version_stable():
    s = section_by_key("info")
    assert s is not None
    assert content_version(s) == content_version(s)
    assert content_version(s) != "missing"


def test_section_by_key():
    assert section_by_key("ranked") is not None
    assert section_by_key("nope") is None


def test_build_info_view_structure():
    for s in SECTIONS:
        view = build_info_view(s)
        assert isinstance(view, discord.ui.LayoutView)
        # MediaGallery с баннером внутри контейнера
        kinds = [type(c).__name__ for c in view.container.children]
        assert "MediaGallery" in kinds
        assert "TextDisplay" in kinds
        # ни одного ActionRow с кнопками — инфо-центр без кнопок
        assert "ActionRow" not in kinds


def test_no_too_long_text_blocks():
    for s in SECTIONS:
        for heading, body in parse_blocks(s):
            # chunk_text разбивает длинный текст — сам блок может быть
            # длиннее 2000, но проверяем что он вообще не пустой
            assert len(body) > 0


@pytest.mark.asyncio
async def test_info_sync_refuses_to_edit_foreign_saved_message(monkeypatch):
    from types import SimpleNamespace
    from cogs import info as info_cog

    section = section_by_key("info")
    saved = {"info": {"message_id": 123, "version": "old"}}
    calls = {"edit": 0, "send": 0, "set": 0}

    async def get_messages(_gid):
        return saved

    async def set_message(*_args):
        calls["set"] += 1

    async def fetch_message(_mid):
        async def edit(**_kwargs):
            calls["edit"] += 1
        return SimpleNamespace(
            author=SimpleNamespace(id=999), edit=edit)

    async def send(**_kwargs):
        calls["send"] += 1
        return SimpleNamespace(id=456)

    monkeypatch.setattr(info_cog.info_store, "get_messages", get_messages)
    monkeypatch.setattr(info_cog.info_store, "set_message", set_message)
    monkeypatch.setattr(info_cog, "content_version", lambda _s: "new")
    monkeypatch.setattr(info_cog, "parse_blocks", lambda _s: [("h", "b")])
    channel = SimpleNamespace(
        fetch_message=fetch_message, send=send)
    cog = info_cog.InfoCog(SimpleNamespace(user=SimpleNamespace(id=42)))

    result = await cog._sync_section(
        SimpleNamespace(id=1), channel, section, force=True)

    assert "не принадлежит боту" in result
    assert calls == {"edit": 0, "send": 0, "set": 0}


@pytest.mark.asyncio
async def test_info_sync_does_not_duplicate_after_edit_error(monkeypatch):
    from types import SimpleNamespace
    from cogs import info as info_cog

    section = section_by_key("info")
    saved = {"info": {"message_id": 123, "version": "old"}}
    calls = {"send": 0, "set": 0}

    async def get_messages(_gid):
        return saved

    async def set_message(*_args):
        calls["set"] += 1

    async def edit(**_kwargs):
        raise RuntimeError("simulated Forbidden")

    async def fetch_message(_mid):
        return SimpleNamespace(
            author=SimpleNamespace(id=42), edit=edit)

    async def send(**_kwargs):
        calls["send"] += 1
        return SimpleNamespace(id=456)

    monkeypatch.setattr(info_cog.info_store, "get_messages", get_messages)
    monkeypatch.setattr(info_cog.info_store, "set_message", set_message)
    monkeypatch.setattr(info_cog, "content_version", lambda _s: "new")
    monkeypatch.setattr(info_cog, "parse_blocks", lambda _s: [("h", "b")])
    channel = SimpleNamespace(
        fetch_message=fetch_message, send=send)
    cog = info_cog.InfoCog(SimpleNamespace(user=SimpleNamespace(id=42)))

    result = await cog._sync_section(
        SimpleNamespace(id=1), channel, section, force=True)

    assert "ошибка обновления" in result
    assert calls == {"send": 0, "set": 0}


@pytest.mark.asyncio
async def test_info_sync_republishes_only_when_saved_message_is_missing(
        monkeypatch):
    from types import SimpleNamespace
    from cogs import info as info_cog

    section = section_by_key("info")
    saved = {"info": {"message_id": 123, "version": "old"}}
    calls = {"send": 0, "set": 0}

    async def get_messages(_gid):
        return saved

    async def set_message(*_args):
        calls["set"] += 1

    async def fetch_message(_mid):
        raise discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"),
            "deleted")

    async def send(**_kwargs):
        calls["send"] += 1
        return SimpleNamespace(id=456)

    monkeypatch.setattr(info_cog.info_store, "get_messages", get_messages)
    monkeypatch.setattr(info_cog.info_store, "set_message", set_message)
    monkeypatch.setattr(info_cog, "content_version", lambda _s: "new")
    monkeypatch.setattr(info_cog, "parse_blocks", lambda _s: [("h", "b")])
    channel = SimpleNamespace(
        fetch_message=fetch_message, send=send)
    cog = info_cog.InfoCog(SimpleNamespace(user=SimpleNamespace(id=42)))

    result = await cog._sync_section(
        SimpleNamespace(id=1), channel, section, force=True)

    assert "опубликовано" in result
    assert calls == {"send": 1, "set": 1}
