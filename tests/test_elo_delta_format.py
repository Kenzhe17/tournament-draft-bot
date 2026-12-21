"""FACEIT-style ELO delta formatter: стрелка + цветные цифры.

Покрывает delta ∈ {0, ±1, ±8, ±10, ±24, ±125, -38}:
последовательность emoji, цвет каждой цифры, стрелка направления,
отсутствие знаков +/−, нейтральный 0, fallback без Discord ID.
"""

import pytest

from services import elo_delta_format as f


@pytest.fixture(autouse=True)
def _no_ids(monkeypatch):
    """По умолчанию тесты — fallback-режим (как при пустых ID)."""
    monkeypatch.setattr(f, "ELO_EMOJI_IDS", {})


@pytest.fixture
def with_ids(monkeypatch):
    """Все 22 emoji «загружены»: выдать каждому тестовый ID."""
    ids = {name: 1000 + i for i, name in enumerate(f.ELO_EMOJI_FILES)}
    monkeypatch.setattr(f, "ELO_EMOJI_IDS", ids)
    return ids


def test_config_covers_22_emoji():
    assert len(f.ELO_EMOJI_FILES) == 22
    names = set(f.ELO_EMOJI_FILES)
    assert "elo_up" in names and "elo_down" in names
    for d in range(10):
        assert f"elo_g{d}" in names and f"elo_r{d}" in names


def test_zero_is_neutral():
    assert f.format_elo_delta(0) == "0"
    assert f.elo_delta_digits(0) == "0"
    assert f.elo_delta_arrow(0) == "➖"
    assert "+" not in f.format_elo_delta(0)
    assert "−" not in f.format_elo_delta(0) and "-" not in f.format_elo_delta(0)


@pytest.mark.parametrize("delta", [1, 8, 10, 24, 125])
def test_positive_fallback(delta):
    out = f.format_elo_delta(delta)
    assert out.startswith("🔼 ")
    assert out.endswith(str(delta))
    assert "+" not in out and "−" not in out and "-" not in out


@pytest.mark.parametrize("delta", [-1, -8, -10, -38, -125])
def test_negative_fallback(delta):
    out = f.format_elo_delta(delta)
    assert out.startswith("🔽 ")
    assert out.endswith(str(abs(delta)))
    assert "+" not in out and "−" not in out and "-" not in out


def test_positive_custom_emoji_sequence(with_ids):
    # +24 → зелёная стрелка + зелёные цифры 2 и 4, в правильном порядке.
    assert f.format_elo_delta(24) == (
        f"<:elo_up:{with_ids['elo_up']}> "
        f"<:elo_g2:{with_ids['elo_g2']}>"
        f"<:elo_g4:{with_ids['elo_g4']}>")
    assert f.elo_delta_digits(125) == (
        f"<:elo_g1:{with_ids['elo_g1']}>"
        f"<:elo_g2:{with_ids['elo_g2']}>"
        f"<:elo_g5:{with_ids['elo_g5']}>")


def test_negative_custom_emoji_sequence_and_color(with_ids):
    # -38 → красная стрелка + красные цифры 3 и 8.
    assert f.format_elo_delta(-38) == (
        f"<:elo_down:{with_ids['elo_down']}> "
        f"<:elo_r3:{with_ids['elo_r3']}>"
        f"<:elo_r8:{with_ids['elo_r8']}>")
    # Цвет строго по знаку: ни одной зелёной цифры у отрицательной дельты.
    digits = f.elo_delta_digits(-125)
    assert "elo_g" not in digits and digits.count("<:") == 3


def test_mixed_signs_never_in_output(with_ids):
    for d in (0, 1, -1, 8, -8, 10, -10, 24, -24, 125, -125, 38, -38):
        out = f.format_elo_delta(d)
        assert "+" not in out and "−" not in out and "-" not in out


def test_partial_ids_fallback_per_emoji(monkeypatch):
    """Частично заполненные ID: только известные эмодзи — custom."""
    monkeypatch.setattr(f, "ELO_EMOJI_IDS", {"elo_up": 42})
    out = f.format_elo_delta(8)
    assert out.startswith("<:elo_up:42> ")
    assert out.endswith("8")  # цифра без ID — текстовый fallback


# ------------------------------------------------- «Моё место» stats


def test_elo_stats_line_format():
    """Строка статистики «Моё место»: matches/wins/win rate,
    один знак после запятой, без деления на ноль."""
    from services.ratings_board import _elo_stats_line
    assert _elo_stats_line(
        {"wins": 3, "losses": 2, "matches": 5}) == (
        "Матчи: **5** · Победы: **3** · Win rate: **60.0%**")
    assert _elo_stats_line(
        {"wins": 0, "losses": 0, "matches": 0}) == (
        "Матчи: **0** · Победы: **0** · Win rate: **0.0%**")
    assert _elo_stats_line(
        {"wins": 2, "losses": 0, "matches": 2}) == (
        "Матчи: **2** · Победы: **2** · Win rate: **100.0%**")
    assert _elo_stats_line(
        {"wins": 1, "losses": 3, "matches": 4}) == (
        "Матчи: **4** · Победы: **1** · Win rate: **25.0%**")
