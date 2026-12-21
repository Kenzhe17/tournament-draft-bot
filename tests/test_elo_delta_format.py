"""ELO delta V3 formatter: одно эмодзи на значение ±1..±20 и 0.

Покрывает: все 41 соответствие имя→файл, fallback-текст без
Discord ID, отсутствие старой комбинации «стрелка + цифры»,
корректную обработку значений вне диапазона V3.
"""

import pytest

from services import elo_delta_format as f


@pytest.fixture(autouse=True)
def _no_ids(monkeypatch):
    """По умолчанию тесты — fallback-режим (как при пустых ID)."""
    monkeypatch.setattr(f, "ELO_DELTA_IDS", {})


@pytest.fixture
def with_ids(monkeypatch):
    """Все 41 emoji «загружены»: выдать каждому тестовый ID."""
    ids = {name: 1000 + i for i, name in enumerate(f.ELO_DELTA_FILES)}
    monkeypatch.setattr(f, "ELO_DELTA_IDS", ids)
    return ids


def test_config_covers_41_emoji():
    assert len(f.ELO_DELTA_FILES) == 41
    names = set(f.ELO_DELTA_FILES)
    for i in range(1, 21):
        assert f"elo_plus_{i:02d}" in names
        assert f"elo_minus_{i:02d}" in names
    assert "elo_zero" in names
    # Старые стрелки/цифры удалены из конфигурации.
    assert "elo_up" not in names and "elo_down" not in names
    assert not any(n.startswith(("elo_g", "elo_r", "elo_pos", "elo_neg")) for n in names)


@pytest.mark.parametrize("delta", range(1, 21))
def test_positive_fallback(delta):
    assert f.format_elo_delta(delta) == f"+{delta}"


@pytest.mark.parametrize("delta", range(-20, 0))
def test_negative_fallback(delta):
    assert f.format_elo_delta(delta) == f"−{abs(delta)}"


def test_zero_fallback():
    assert f.format_elo_delta(0) == "0"


@pytest.mark.parametrize("delta", [21, 30, 100, -21, -30, -100])
def test_out_of_range_fallback_shows_real_value(delta):
    """Значения вне ±20 (legacy last_delta) — честный текст, не эмодзи."""
    out = f.format_elo_delta(delta)
    assert "<:" not in out
    assert str(abs(delta)) in out


def test_no_arrows_or_digit_assembly():
    """Старая схема «стрелка + отдельные цифры» не используется."""
    for d in (0, 1, -1, 7, -7, 12, -12, 20, -20):
        out = f.format_elo_delta(d)
        assert "🔼" not in out and "🔽" not in out and "➖" not in out
        assert not hasattr(f, "elo_delta_arrow")
        assert not hasattr(f, "elo_delta_digits")


@pytest.mark.parametrize("delta", [1, 7, 12, 20])
def test_positive_custom_emoji(with_ids, delta):
    name = f"elo_plus_{delta:02d}"
    assert f.format_elo_delta(delta) == f"<:{name}:{with_ids[name]}>"


@pytest.mark.parametrize("delta", [-1, -7, -12, -20])
def test_negative_custom_emoji(with_ids, delta):
    name = f"elo_minus_{-delta:02d}"
    assert f.format_elo_delta(delta) == f"<:{name}:{with_ids[name]}>"


def test_zero_custom_emoji(with_ids):
    assert (f.format_elo_delta(0)
            == f"<:elo_zero:{with_ids['elo_zero']}>")


def test_partial_ids_fallback_per_value(monkeypatch):
    """Эмодзи без ID → fallback только для этого значения."""
    monkeypatch.setattr(f, "ELO_DELTA_IDS",
                        {"elo_plus_07": 555})
    assert f.format_elo_delta(7) == "<:elo_plus_07:555>"
    assert f.format_elo_delta(8) == "+8"
    assert f.format_elo_delta(-7) == "−7"
    assert f.format_elo_delta(0) == "0"
