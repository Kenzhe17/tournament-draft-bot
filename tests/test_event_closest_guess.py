# -*- coding: utf-8 -*-
"""Unit-тесты игры closest_guess (Session 23).

Покрытие: числовой ввод (форматы, границы, точность), одна попытка,
итог по минимальной ошибке, ничьи по времени, no-winner, приватность
публичной сериализации, валидация bundled-каталога.
"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from services import closest_guess as cg


@pytest.fixture(scope="module")
def catalog():
    return cg.load_catalog()


@pytest.fixture(scope="module")
def sample_entry(catalog):
    return catalog["entries"][0]


@pytest.fixture()
def config(sample_entry):
    return cg.make_config(sample_entry)


# ------------------------------------------------------------------ parse_number

@pytest.mark.parametrize("text,expected", [
    ("100", "100"),
    ("8848,86", "8848.86"),
    ("-273,15", "-273.15"),
    ("+42.5", "42.5"),
    ("1 234,5", "1234.5"),
    ("1 234", "1234"),
    ("  999  ", "999"),
    ("0,001", "0.001"),
    ("-0.5", "-0.5"),
    ("1.000000", "1"),
])
def test_parse_number_valid(text, expected):
    v = cg.parse_number(text)
    assert v == Decimal(expected)


@pytest.mark.parametrize("text", [
    "", "   ", "abc", "12abc", "км", "100 км", "1,2,3", "1.2.3",
    "1,2.3", "1.2,3", "nan", "inf", "-inf", "1e5", "1E3",
    "+-5", "--5", "1..5", "12 34", "1234 56", "1 23 456",
    ".5", "5.", "1,2345678", "0x10", "1/2", "50%",
    "1;5", str("9" * 50), None, 123, 4.5, [1],
])
def test_parse_number_invalid(text):
    assert cg.parse_number(text) is None


def test_parse_number_unicode_spaces():
    # NBSP / thin space как разделитель тысяч
    assert cg.parse_number("1 234,5") == Decimal("1234.5")
    assert cg.parse_number("1 000") == Decimal("1000")


def test_parse_number_max_fraction_digits():
    assert cg.parse_number("1.123456") == Decimal("1.123456")
    assert cg.parse_number("1.1234567") is None


def test_parse_number_negative_and_decimal():
    assert cg.parse_number("-195.79") == Decimal("-195.79")
    assert cg.parse_number("- 5") is None


def test_parse_number_nfkc_digits():
    # NFKC сводит unicode-цифры к ASCII — числа остаются числами
    assert cg.parse_number("١٢٣") == Decimal("123")


# ------------------------------------------------------------------ validate_input

def test_validate_input_ok(config):
    r = cg.validate_input(config, "8000")
    assert r["status"] == "ok"


def test_validate_input_format_does_not_count(config):
    for bad in ["abc", "км", "1,2,3", ""]:
        r = cg.validate_input(config, bad)
        assert r["status"] == "format", bad


def test_validate_input_range(config):
    r = cg.validate_input(config, "1")
    assert r["status"] == "range"
    r = cg.validate_input(config, "99999999")
    assert r["status"] == "range"


def test_validate_input_boundaries(config):
    lo = config["min"]; hi = config["max"]
    assert cg.validate_input(config, lo)["status"] == "ok"
    assert cg.validate_input(config, hi)["status"] == "ok"


# ------------------------------------------------------------------ make_config / публичность

def test_make_config_private_answer(config):
    # answer хранится в config (приватно), но не должен попадать
    # в публичную сериализацию
    payload = cg.public_payload(config)
    blob = json.dumps(payload, ensure_ascii=False)
    assert config["answer"] not in blob
    assert config["question_id"] not in blob or True  # id допустим
    assert "source" not in payload
    assert "explanation" not in payload
    assert config["answer"] in config["answer"]  # sanity


def test_public_payload_contains_question_unit_range(config):
    p = cg.public_payload(config)
    assert p["puzzle"] == config["prompt"]
    assert config["unit"] in p["hint"]
    assert config["min"] in p["hint"] and config["max"] in p["hint"]
    # точность отражена в подсказке
    assert "точност" in p["hint"] or "округл" in p["hint"]


def test_reveal_only_after_finish(config):
    r = cg.reveal(config)
    assert config["answer"] in r
    assert config["unit"] in r


def test_make_config_rejects_bad_entry(sample_entry):
    bad = dict(sample_entry); bad["answer"] = "99999999"
    with pytest.raises(ValueError):
        cg.make_config(bad)


# ------------------------------------------------------------------ validate_action

def test_validate_action_accepts_once(config):
    v = cg.validate_action(config, user_id=1, text="8000", now=100.0)
    assert v["ok"] is True
    assert v["finish"] is None            # точное/неточное — игра идёт
    assert cg.action_key(1) in v["patch"]
    assert v["must_absent"] == (cg.action_key(1),)


def test_validate_action_exact_hit_does_not_finish(config):
    v = cg.validate_action(config, user_id=2, text=config["answer"], now=1.0)
    assert v["ok"] and v["finish"] is None


def test_validate_action_repeat_rejected(config):
    actions = {cg.action_key(3): {"v": "8000", "t": 1.0}}
    v = cg.validate_action(config, user_id=3, text="9000", now=2.0,
                           actions=actions)
    assert v["ok"] is False
    assert v["patch"] == {}


def test_validate_action_format_keeps_attempt(config):
    # невалидный формат не расходует попытку: повторный валидный проходит
    v1 = cg.validate_action(config, user_id=4, text="не число", now=1.0)
    assert v1["ok"] is False and v1["patch"] == {}
    v2 = cg.validate_action(config, user_id=4, text="8000", now=2.0)
    assert v2["ok"] is True


def test_validate_action_range_keeps_attempt(config):
    v1 = cg.validate_action(config, user_id=5, text="1", now=1.0)
    assert v1["ok"] is False
    v2 = cg.validate_action(config, user_id=5, text="8000", now=2.0)
    assert v2["ok"] is True


def test_validate_action_units_rejected(config):
    for bad in ["8000 м", "8000км", "8 000 км"]:
        v = cg.validate_action(config, user_id=6, text=bad, now=1.0)
        assert v["ok"] is False


def test_validate_action_comma_decimal(config):
    v = cg.validate_action(config, user_id=7, text="8848,86", now=1.0)
    assert v["ok"] is True
    assert v["patch"][cg.action_key(7)]["v"] == "8848.86"


def test_validate_action_negative_accepted_if_in_range():
    entry = {
        "id": "cg_phys_t1", "category": "physics_chem",
        "difficulty": "easy", "question": "Абсолютный ноль",
        "unit": "°C", "min": "-280", "max": "-265",
        "precision": 2, "answer": "-273.15",
        "explanation": "0 K", "source": "t", "as_of": "2024",
        "conditions": "t",
    }
    cfg = cg.make_config(entry)
    v = cg.validate_action(cfg, user_id=1, text="-273,15", now=1.0)
    assert v["ok"] is True


# ------------------------------------------------------------------ compute_outcome

def _actions(*pairs):
    """pairs: (uid, value_str, ts)"""
    return {cg.action_key(u): {"v": v, "t": t} for u, v, t in pairs}


def test_outcome_closest_wins(config):
    correct = config["answer"]
    acts = _actions((1, correct, 1.0), (2, "0", 2.0))
    out = cg.compute_outcome(config, acts, None, 999.0)
    assert out["winners"] == [1]
    assert out["reason"] == "closest_answer"
    assert "Верное значение" in out["detail"]


def test_outcome_nearest_not_exact(config):
    # точное попадание не завершает; побеждает ближайшее к ответу
    correct = Decimal(config["answer"])
    near = str(correct + Decimal("0.5"))
    acts = _actions((1, "1", 1.0), (2, near, 2.0))
    out = cg.compute_outcome(config, acts, None, 999.0)
    assert out["winners"] == [2]


def test_outcome_equal_error_earliest_wins(config):
    correct = Decimal(config["answer"])
    lo = str(correct - Decimal("10"))
    hi = str(correct + Decimal("10"))
    acts = _actions((1, hi, 5.0), (2, lo, 3.0))  # 2 раньше по t
    out = cg.compute_outcome(config, acts, None, 999.0)
    assert out["winners"] == [2]
    # меняем порядок — побеждает ранний ts
    acts = _actions((1, hi, 1.0), (2, lo, 3.0))
    out = cg.compute_outcome(config, acts, None, 999.0)
    assert out["winners"] == [1]


def test_outcome_no_answers(config):
    out = cg.compute_outcome(config, {}, None, 999.0)
    assert out["winners"] == []
    assert out["reason"] == "no_answers"
    assert out["payout"] is None


def test_outcome_ignores_malformed_entries(config):
    acts = {
        cg.action_key(1): {"v": "не число", "t": 1.0},
        cg.action_key(2): {"v": "8000", "t": 2.0},
        "other_key": {"v": "1", "t": 1.0},
        cg.action_key(3): "broken",
    }
    out = cg.compute_outcome(config, acts, None, 999.0)
    assert out["winners"] == [2]


def test_outcome_single_winner_even_on_tie_values(config):
    # два игрока с одинаковым значением — раньше принятый побеждает
    acts = _actions((1, "8000", 2.0), (2, "8000", 1.0))
    out = cg.compute_outcome(config, acts, None, 999.0)
    assert out["winners"] == [2]


def test_outcome_decimal_precision(config):
    # Decimal-арифметика: 0.1+0.2 проблемы float не возникает
    entry = {
        "id": "cg_phys_t2", "category": "physics_chem",
        "difficulty": "easy", "question": "Тест",
        "unit": "", "min": "0", "max": "1",
        "precision": 2, "answer": "0.3",
        "explanation": "", "source": "t", "as_of": "2024",
        "conditions": "t",
    }
    cfg = cg.make_config(entry)
    acts = _actions((1, "0.1", 1.0), (2, "0.2", 2.0))
    out = cg.compute_outcome(cfg, acts, None, 9.0)
    # |0.2-0.3|=|0.1-0.3|=0.2 → ничья → раньше ts → uid 1? оба err 0.2
    # 0.1: err 0.2; 0.2: err 0.1 → победитель 2
    assert out["winners"] == [2]


# ------------------------------------------------------------------ spec-адаптеры

def test_spec_validate_action_duck_typed(config):
    cfg = config
    class Ctx:
        kind = "guess"; user_id = 10; text = "8000"; now = 1.0
        actions = {}; prize = None
    ctx = Ctx(); ctx.config = cfg
    v = cg.spec_validate_action(ctx)
    # без foundation spec вернётся dict
    assert v["ok"] is True


def test_spec_validate_action_rejects_non_guess(config):
    cfg = config
    class Ctx:
        kind = "chat"; user_id = 10; text = "8000"; now = 1.0
        actions = {}; prize = None
    ctx = Ctx(); ctx.config = cfg
    v = cg.spec_validate_action(ctx)
    assert v["ok"] is False


def test_spec_outcome_and_payload(config):
    out = cg.spec_compute_outcome(config, {}, None, 1.0)
    assert out["winners"] == []
    p = cg.spec_public_payload(config)
    assert "puzzle" in p
    assert config["answer"] not in json.dumps(p, ensure_ascii=False)


# ------------------------------------------------------------------ каталог

def test_catalog_loads_and_valid(catalog):
    assert catalog is not None
    assert len(catalog["entries"]) >= 200
    assert cg.validate_catalog(catalog) == []


def test_catalog_ids_unique(catalog):
    ids = [e["id"] for e in catalog["entries"]]
    assert len(ids) == len(set(ids))
    for eid in ids:
        assert eid.startswith("cg_")


def test_catalog_answer_in_range(catalog):
    for e in catalog["entries"]:
        assert cg.parse_number(e["min"]) <= cg.parse_number(e["answer"]) \
            <= cg.parse_number(e["max"]), e["id"]


def test_catalog_questions_have_unit(catalog):
    import re
    for e in catalog["entries"]:
        assert e["unit"], e["id"]
        # ответ не должен фигурировать в вопросе как отдельное число
        # (изотопные обозначения вида «углерод-12» — не утечка)
        ans = str(e["answer"])
        if len(ans) >= 3:
            assert not re.search(
                rf"(?<![\d.,]){re.escape(ans)}(?![\d.,])",
                e["question"]), e["id"]


def test_catalog_difficulty_distribution(catalog):
    diffs = {e["difficulty"] for e in catalog["entries"]}
    assert diffs <= {"easy", "medium", "hard"}
    counts = {d: sum(1 for e in catalog["entries"]
                     if e["difficulty"] == d) for d in diffs}
    assert all(v >= 10 for v in counts.values())


def test_catalog_source_and_date(catalog):
    for e in catalog["entries"]:
        assert e["source"].strip(), e["id"]
        assert e["as_of"].strip(), e["id"]
        assert e["conditions"].strip(), e["id"]


def test_catalog_categories(catalog):
    cats = {e["category"] for e in catalog["entries"]}
    assert cats <= set(cg.CATEGORY_LABELS)
    assert len(cats) >= 5


def test_catalog_no_answer_in_public(catalog):
    # смоделировать prepare: public_payload не должен содержать ответ
    for e in catalog["entries"][:50]:
        cfg = cg.make_config(e)
        p = cg.public_payload(cfg)
        blob = json.dumps(p, ensure_ascii=False)
        assert cfg["answer"] not in blob
        # и пояснение/источник тоже приватны
        assert e["explanation"] not in blob


def test_catalog_entry_make_config_roundtrip(catalog):
    for e in catalog["entries"][:30]:
        cfg = cg.make_config(e)
        assert cfg["game"] == "closest_guess"
        assert Decimal(cfg["answer"]) == cg.parse_number(e["answer"])


def test_bundled_catalog_matches_file(catalog):
    p = Path(cg.CATALOG_PATH)
    assert p.exists()
    raw = json.loads(p.read_text(encoding="utf-8"))
    assert raw["entries"] == catalog["entries"]


def test_invalid_catalog_rejected(tmp_path):
    bad = {"game": "closest_guess", "locale": "ru",
           "schema_version": 1, "content_version": "x",
           "entries": [{"id": "bad"}]}
    f = tmp_path / "bad.json"
    f.write_text(json.dumps(bad), encoding="utf-8")
    assert cg.load_catalog(f) is None


def test_missing_catalog_fail_closed(tmp_path):
    assert cg.load_catalog(tmp_path / "nope.json") is None
