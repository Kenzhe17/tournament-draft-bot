"""Approved organizer panel art wiring tests."""
from types import SimpleNamespace

from views.organizer_view import (
    ORGANIZER_ART_FILENAME,
    ORGANIZER_ART_PATH,
    organizer_art_edit_attachments,
    organizer_art_file,
    organizer_art_url,
)


def test_organizer_panel_uses_embedded_approved_gojo_mock():
    assert ORGANIZER_ART_PATH.is_file()
    assert ORGANIZER_ART_FILENAME == "gojo_organizer_mock.jpg"
    assert organizer_art_url() == "attachment://gojo_organizer_mock.jpg"
    file = organizer_art_file()
    try:
        assert file.filename == ORGANIZER_ART_FILENAME
    finally:
        file.close()


def test_organizer_art_attachment_preserves_existing_files():
    existing = SimpleNamespace(filename="other-panel-asset.txt")
    message = SimpleNamespace(attachments=[existing])
    attachments = organizer_art_edit_attachments(message)
    try:
        assert attachments[0] is existing
        assert attachments[1].filename == ORGANIZER_ART_FILENAME
    finally:
        attachments[1].close()


def test_organizer_art_is_not_duplicated_when_already_attached():
    existing = SimpleNamespace(filename=ORGANIZER_ART_FILENAME)
    message = SimpleNamespace(attachments=[existing])
    assert organizer_art_edit_attachments(message) is None
