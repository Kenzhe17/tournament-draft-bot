"""Тесты Help 5.0: группировка по назначению, member/staff visibility,
отсутствие скрытых функций."""

from types import SimpleNamespace

import discord
import pytest

from services.help_guide import (
    HELP_SECTIONS, category_embed, main_embed, member_sections,
    section_by_key, staff_sections, visible_sections,
)
from views.help_view import HELP_SELECT_ID, HELP_STAFF_ID


def _user(uid=5):
    # Не discord.Member → staff-разделы не видны.
    return SimpleNamespace(id=uid, mention=f"<@{uid}>", display_name="U")


def _guild():
    return SimpleNamespace(id=1, roles=[])


def test_sections_grouped_by_purpose():
    keys = [s.key for s in HELP_SECTIONS]
    assert len(keys) >= 10
    assert "start" in keys and "rules" in keys
    assert "organizers" in keys and "content" in keys


def test_member_sections_public_only():
    secs = member_sections()
    assert len(secs) >= 8
    assert all(s.audience == "member" for s in secs)


def test_staff_sections_hidden_from_non_member():
    assert staff_sections(_user(), _guild()) == []
    assert staff_sections(_user(), None) == []


def test_visible_sections_member():
    secs = visible_sections(_user(), _guild())
    assert all(s.audience == "member" for s in secs)


def test_main_embed_member_view():
    emb = main_embed(_user(), _guild())
    desc = emb.description or ""
    assert "Справка" in emb.title or "СПРАВКА" in emb.title
    assert "Организаторам" not in desc
    assert "Контент и служебное" not in desc
    # Публичные разделы присутствуют
    assert "Турниры" in desc
    assert "Экономика" in desc


def test_category_embed_blocks_staff():
    assert category_embed("organizers", _user(), _guild()) is None
    assert category_embed("content", _user(), _guild()) is None
    # Несуществующий раздел → None
    assert category_embed("nope", _user(), _guild()) is None
    # Публичный раздел доступен
    emb = category_embed("tournaments", _user(), _guild())
    assert emb is not None
    assert "ТУРНИРЫ" in (emb.title or "").upper()


def test_hidden_features_not_advertised():
    all_text = ""
    for s in member_sections():
        all_text += s.label + s.description
        all_text += s.build(frozenset())
    low = all_text.lower()
    for banned in ("ocr", "pets", "wardrobe", "ranked mm", "cash cup"):
        assert banned not in low, f"скрытая функция '{banned}' в help"


def test_persistent_ids_stable():
    assert HELP_SELECT_ID.startswith("info:")
    assert HELP_STAFF_ID.startswith("info:")
