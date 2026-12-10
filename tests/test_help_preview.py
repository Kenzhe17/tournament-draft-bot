"""Tests for the I7 help navigation preview."""
from services import help_preview


def test_help_preview_has_exact_route_candidates_and_categories():
    assert len(help_preview.ROUTES) == 26
    assert help_preview.RENAMING_CANDIDATES == 16
    assert tuple(help_preview.CATEGORY_LABELS) == (
        "profile", "social", "shop", "economy", "games")
    assert help_preview.PROTECTED_COMMANDS[0] == (
        "/tournament … ・ /vac ・ /unvac ・ /vacs ・ /voice")


def test_help_preview_category_paging_and_old_new_mode():
    rows, page, pages = help_preview.route_page("profile", 0, "new")
    assert page == 0 and pages == 2 and len(rows) == 4
    assert rows[0] == ("/profile", "профиль участника")
    old, _, _ = help_preview.route_page("profile", 0, "old")
    assert old[0] == ("/player profile", "профиль участника")


def test_help_preview_mapping_search_is_case_insensitive():
    results = help_preview.mapping_lines("/COIN")
    assert len(results) == 1
    assert "/games coin_flip → /coinflip" in results[0]
    assert help_preview.mapping_lines("no matching command") == ()


def test_help_preview_builds_components_with_mapping_and_controls():
    view = help_preview.build_help_preview_view(invoker_id=123)
    payload = str(view.to_components())
    assert "◜ справка" in payload
    assert "Текущие" in payload and "Новые" in payload
    assert "◜ без изменений" in payload
    assert "◜ карта команд" in payload
    assert "16 кандидатов на переименование" in payload
    assert "Поиск команды" in payload
