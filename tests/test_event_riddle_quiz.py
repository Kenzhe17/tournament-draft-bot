"""riddle_quiz — тесты под EVENT EXTENSION CONTRACT v1.

Покрытие: registry.discover(), GameSpec/CatalogSpec соответствие,
make_config/public_payload без утечек ответа, validate_action для
chat_first_correct (первый верный + winner-guard), compute_outcome,
reveal/result_extra, bundled-каталог и rollout-гейт eligible_extensions.
"""
from __future__ import annotations

import json
import random

from services.event_types import registry
from services.event_types import riddle_quiz as rq
from services.event_types.spec import ActionContext, InputMode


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
    assert rq.answer_matches("0,75", accepted)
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


# ------------------------------------------------------------ registry/spec

def test_registry_discover_finds_riddle_quiz():
    registry.discover()
    assert registry.get_spec("riddle_quiz") is rq.SPEC
    assert "riddle_quiz" in registry.extension_ids()
    assert registry.is_extension("riddle_quiz")


def test_spec_contract_fields():
    spec = rq.SPEC
    assert spec.game_id == "riddle_quiz"
    assert spec.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert spec.slowmode is True
    assert spec.duration == 40.0
    assert spec.media is None
    assert spec.item_prize is True
    assert spec.ui.chat_hint
    assert spec.catalog is not None
    assert spec.catalog.locale == "ru"
    assert set(spec.catalog.entry_fields) >= {
        "riddle", "answer", "accepted", "explanation"}
    assert set(spec.catalog.required_fields) == set(
        spec.catalog.entry_fields)


def test_rollout_gate_requires_enabled_type():
    registry.discover()
    assert "riddle_quiz" in registry.eligible_extensions(
        disabled=[], enabled_types=["riddle_quiz"])
    assert "riddle_quiz" not in registry.eligible_extensions(
        disabled=[], enabled_types=[])
    assert "riddle_quiz" not in registry.eligible_extensions(
        disabled=["riddle_quiz"], enabled_types=["riddle_quiz"])


# ------------------------------------------------------------ catalog

def test_bundled_catalog_loads_and_validates():
    data = rq.bundled_catalog()
    assert data is not None
    assert rq.validate_catalog(data) == []
    assert rq.SPEC.catalog.validate(data) == []
    entries = data["entries"]
    assert len(entries) == 250
    assert data["game"] == "riddle_quiz"
    assert data["locale"] == "ru"
    assert rq.SPEC.catalog.bundled_version() == data["content_version"]
    for e in entries:
        assert e["enabled"] is True
        assert e["difficulty"] in rq.DIFFICULTIES
        assert isinstance(e["category"], str) and e["category"].strip()
        assert rq.normalize(e["answer"]) in {
            rq.normalize(a) for a in e["accepted"]}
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
        }],
    }
    errors = rq.validate_catalog(bad)
    assert any("answer token" in e for e in errors)


def test_validate_catalog_rejects_answer_not_in_accepted():
    bad = {
        "schema_version": 1,
        "content_version": "x",
        "locale": "ru",
        "game": "riddle_quiz",
        "entries": [{
            "id": "x2",
            "riddle": "У меня есть ключи, но нет замков. Что я?",
            "answer": "пианино",
            "accepted": ["клавиши"],
            "explanation": "У пианино клавиши, а не ключи.",
            "category": "Быт и предметы",
            "difficulty": "easy",
            "enabled": True,
        }],
    }
    errors = rq.validate_catalog(bad)
    assert any("answer not in accepted" in e for e in errors)


def test_stable_id_deterministic():
    assert rq.stable_id("Одинаковая загадка") == \
        rq.stable_id("  одинаковая   загадка ")
    assert rq.stable_id("Одинаковая загадка").startswith("riddle_")


# ------------------------------------------------------------ hooks

def _entry_with_alias() -> dict:
    for e in rq.bundled_entries():
        if len(e.get("accepted") or []) > 1:
            return e
    return rq.bundled_entries()[0]


def _config(entry: dict | None = None) -> dict:
    entry = entry or _entry_with_alias()
    cfg = rq.SPEC.make_config(
        {"type": "coins", "amount": 100}, {}, random.Random(0),
        content=entry)
    assert isinstance(cfg, dict)
    return cfg


def _ctx(cfg: dict, *, text: str | None, kind: str = "chat",
         user_id: int = 42, actions: dict | None = None) -> ActionContext:
    return ActionContext(
        game_id=rq.GAME_ID,
        event_id="evt_test",
        guild_id=1,
        channel_id=2,
        user_id=user_id,
        kind=kind,
        action=None,
        text=text,
        now=100.0,
        config=cfg,
        actions=actions or {},
        prize={"type": "coins", "amount": 100},
        rng=random.Random(1),
    )


def test_make_config_builds_secret_keys():
    entry = _entry_with_alias()
    cfg = _config(entry)
    assert cfg["content_id"] == entry["id"]
    assert cfg["answer"] == entry["answer"]
    assert rq.normalize(entry["answer"]) in cfg["answer_keys"]
    assert len(cfg["answer_keys"]) >= 1
    assert cfg["explanation"] == entry["explanation"]


def test_public_payload_hides_answer_and_explanation():
    entry = _entry_with_alias()
    cfg = _config(entry)
    pub = rq.SPEC.public_payload(cfg, now=0, start_ts=0)
    blob = json.dumps(pub, ensure_ascii=False)
    assert "answer" not in pub
    assert "answer_keys" not in pub
    assert "explanation" not in pub
    assert cfg["answer"] not in blob
    assert cfg["explanation"] not in blob
    assert cfg["riddle"] in blob
    assert pub.get("chat_hint")
    assert pub.get("status")


def test_validate_action_first_correct_alias():
    entry = _entry_with_alias()
    cfg = _config(entry)
    alias = entry["accepted"][1]
    verdict = rq.SPEC.validate_action(_ctx(cfg, text=alias))
    assert verdict is not None
    assert verdict.ok is True
    assert verdict.finish == "correct_answer"
    assert verdict.patch["winner"] == 42
    assert "winner" in verdict.must_absent
    assert verdict.ack


def test_validate_action_rejects_wrong_nonchat_and_existing_winner():
    entry = _entry_with_alias()
    cfg = _config(entry)
    assert rq.SPEC.validate_action(_ctx(cfg, text="точно не ответ")) is None
    assert rq.SPEC.validate_action(
        _ctx(cfg, text=entry["accepted"][0], kind="button")) is None
    assert rq.SPEC.validate_action(
        _ctx(cfg, text=entry["accepted"][0],
             actions={"winner": 999})) is None
    assert rq.SPEC.validate_action(_ctx(cfg, text="")) is None
    assert rq.SPEC.validate_action(_ctx(cfg, text=None)) is None


def test_compute_outcome_winner_payout_item_and_timeout():
    cfg = _config()
    out = rq.SPEC.compute_outcome(
        cfg, {"winner": 42, "winner_ts": 1.0},
        {"type": "coins", "amount": 100}, now=200.0)
    assert out["winners"] == [42]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 100

    item = rq.SPEC.compute_outcome(
        cfg, {"winner": 7}, {"type": "item", "item_id": "x"}, now=1.0)
    assert item["payout"] is None
    assert item["winners"] == [7]

    none = rq.SPEC.compute_outcome(
        cfg, {}, {"type": "coins", "amount": 5}, now=1.0)
    assert none["winners"] == []
    assert none["reason"] == "timeout"

    bad = rq.SPEC.compute_outcome(
        cfg, {"winner": "abc"}, {"type": "coins", "amount": 1}, now=1.0)
    assert bad["winners"] == []
    assert bad["reason"] == "timeout"


def test_reveal_and_result_extra_only_after_finish():
    cfg = _config()
    assert rq.SPEC.reveal(cfg) == cfg["answer"]
    extra = rq.SPEC.result_extra(cfg, {"reason": "correct_answer"})
    assert extra and extra[0].startswith("Пояснение:")
    assert cfg["explanation"] in extra[0]


def test_make_config_fail_closed_on_bad_content():
    assert rq.SPEC.make_config({}, {}, random.Random(0), content=None) is None
    assert rq.SPEC.make_config(
        {}, {}, random.Random(0),
        content={"riddle": "коротко", "answer": "x"}) is None
