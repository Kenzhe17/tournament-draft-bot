from pathlib import Path


def test_presence_panel_uses_approved_neutral_copy():
    source = (
        Path(__file__).resolve().parents[1] / "cogs" / "presence.py"
    ).read_text(encoding="utf-8")

    assert "Оформления активности в профиле" in source
    assert "бесплатное оформление активности в Discord" not in source
