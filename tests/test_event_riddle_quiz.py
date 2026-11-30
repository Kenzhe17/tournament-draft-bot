"""riddle_quiz — независимые тесты механики и bundled-каталога.

Покрытие: нормализация Unicode/ё/пунктуации, точное совпадение
ответов и алиасов, attempt-gate, публичная карточка без спойлера,
чистый outcome и валидация каталога (250 записей).
"""
from __future__ import annotations

import pytest

from services import riddle_quiz as rq


# ------------------------------------------------------------ normalize

def test_normalize_casefold_and_yo():
    assert rq.normalize("Ёлка") == rq.normalize("елка")
    assert rq.normalize("  Привет,   МИР! ") == "привет мир"


def test_normalize_punctuation_to_space():
    assert rq.normalize("well-known") == "well known"
    assert rq.normalize("3,5") == "3 5"
    assert rq.normalize("1/2") == "1 2"
    assert rq.normalize("C(5,2)=10") == "c 5 2 10"


def test_normalize_empty_and_nonstring():
    assert rq.normalize("") == ""
    assert rq.normalize(None) == ""
    assert rq.normalize(123) == ""


# ------------------------------------------------------------ answers

def test_answer_matches_exact_normalized():
    accepted = ["свет", "light"]
    assert rq.answer_matches("  СВЕТ! ", accepted)
    assert rq.answer_matches("light", accepted)
    assert not rq.answer_matches("света", accepted)
    assert not rq.answer_matches("", accepted)


def test_answer_matches_numeric_and_fraction():
    accepted = ["3/4", "0.75", "три четверти"]
    assert rq.answer_matches("0,75", accepted)  # comma/decimal equivalent
    assert rq.answer_matches("0.75", accepted)
    assert rq.answer_matches(" 3/4 ", accepted)
    assert not rq.answer_matches("075", accepted)


def test_attempt_shaped_gate():
    assert rq.attempt_shaped("свет")
    assert rq.attempt_shaped("3/4")
    assert rq.attempt_shaped("дед, отец и сын")
    assert not rq.attempt_shaped("")
    assert not rq.attempt_shaped("x" * 201)
    assert not rq.attempt_shaped("ответ <@123>")


# ------------------------------------------------------------ catalog

def test_bundled_catalog_loads_and_validates():
    data = rq.load_catalog()
    entries = data["entries"]
    assert len(entries) == 250
    assert data["game"] == "riddle_quiz"
    assert data["locale"] == "ru"
    for e in entries:
        assert e["enabled"] is True
        assert e["difficulty"] in rq.DIFFICULTIES
        assert e["category"] in rq.CATEGORIES
        assert e["accepted"][0] == e["answer"]


def test_catalog_has_no_duplicate_riddles():
    seen = set()
    for e in rq.bundled_entries():
        key = rq.normalize(e["riddle"])
        assert key not in seen
        seen.add(key)


def test_validate_catalog_rejects_spoiler():
    bad = {
        "schema_version": 1,
        "content_version": "x",
        "locale": "ru",
        "game": "riddle_quiz",
        "entries": [{
            "id": "x1",
            "riddle": "Какое слово всегда пишется неправильно?",
            "answer": "неправильно",
            "accepted": ["неправильно"],
            "explanation": "Парадокс формулировки.",
            "category": "Слова и язык",
            "difficulty": "medium",
            "enabled": True,
            "origin": "original",
            "source_refs": ["test"],
            "review_status": "editorial_reviewed",
        }],
    }
    errors = rq.validate_catalog(bad)
    assert any("answer token" in e for e in errors)


def test_stable_id_deterministic():
    assert rq.stable_id("Одинаковая загадка") == \
        rq.stable_id("  одинаковая   загадка ")
    assert rq.stable_id("Одинаковая загадка").startswith("riddle_")


# ------------------------------------------------------------ runtime

def _entry():
    return rq.bundled_entries()[0]


def test_make_config_and_public_payload_hide_answer():
    cfg = rq.make_config(_entry())
    assert cfg["input_mode"] == "chat_first_correct"
    pub = rq.public_payload(cfg)
    blob = str(pub)
    assert cfg["answer"] not in blob
    assert cfg["riddle"] in blob
    assert "chat_hint" in pub


def test_is_correct_uses_accepted_aliases():
    cfg = rq.make_config(_entry())
    good = cfg["accepted"][1] if len(cfg["accepted"]) > 1 \
        else cfg["answer"]
    assert rq.is_correct(cfg, good)
    assert not rq.is_correct(cfg, "точно не ответ")


def test_compute_outcome_first_winner_and_payout():
    cfg = rq.make_config(_entry())
    out = rq.compute_outcome(cfg, {"winner": 42},
                             {"type": "coins", "amount": 100}, now=0)
    assert out["winners"] == [42]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 100


def test_compute_outcome_item_prize_and_no_winner():
    cfg = rq.make_config(_entry())
    item = rq.compute_outcome(cfg, {"winner": 7},
                              {"type": "item", "item_id": "x"}, now=0)
    assert item["payout"] is None
    none = rq.compute_outcome(cfg, {},
                              {"type": "coins", "amount": 5}, now=0)
    assert none["reason"] == "no_winner"
    assert none["winners"] == []


def test_compute_outcome_bad_winner():
    cfg = rq.make_config(_entry())
    out = rq.compute_outcome(cfg, {"winner": "abc"},
                             {"type": "coins", "amount": 1}, now=0)
    assert out["reason"] == "no_winner"


def test_reveal_and_result_extra():
    cfg = rq.make_config(_entry())
    assert rq.reveal(cfg) == cfg["answer"]
    extra = rq.result_extra(cfg)
    assert extra and extra[0].startswith("Пояснение:")
    assert cfg["explanation"] in extra[0]


def test_constants_match_spec():
    assert rq.GAME == "riddle_quiz"
    assert rq.DURATION == 40.0
    assert rq.SLOWMODE_SECONDS == 5
    assert rq.CONTRACT_VERSION == 1
