"""Unit-тесты игры true_false («Правда или ложь»).

Покрывают автономный модуль services/true_false.py: валидацию
каталога, нормализацию выбора, reducer одного выбора,
детерминированный выбор победителя и чистый evaluator.
Интеграционные PG-тесты (reserve/settle/reward ledger) — после
утверждения Foundation SHA; здесь только чистая логика.
"""
import copy
import json
import random
import sys
import unicodedata
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import true_false as tf


# ------------------------------------------------------------------
# Каталог
# ------------------------------------------------------------------

def test_catalog_loads_and_is_valid():
    data = tf.load_catalog()
    assert tf.validate_catalog(data) == []
    assert data["game"] == "true_false"
    assert len(data["entries"]) == 250


def test_catalog_balance_50_50():
    data = tf.load_catalog()
    t = sum(1 for e in data["entries"] if e["answer"] == "true")
    f = sum(1 for e in data["entries"] if e["answer"] == "false")
    assert t == f == 125


def test_catalog_fifty_per_category():
    counts = tf.catalog_counts()
    assert counts["total"] == 250
    assert counts["by_category"] == {
        "science": 50, "geography": 50, "history": 50,
        "culture": 50, "math": 50}


def test_catalog_source_refs_resolve():
    data = tf.load_catalog()
    sources = data["sources"]
    for e in data["entries"]:
        assert e["source_refs"], e["id"]
        for r in e["source_refs"]:
            assert r in sources, (e["id"], r)


def test_entries_have_no_answer_leak_in_public_projection():
    for e in tf.enabled_entries():
        pub = tf.entry_public(e)
        blob = json.dumps(pub, ensure_ascii=False).casefold()
        assert "answer" not in pub
        assert "explanation" not in pub
        assert "source" not in pub
        assert set(pub) == {"id", "statement", "category",
                            "difficulty"}


def test_enabled_entries_respect_filters():
    all_e = tf.enabled_entries()
    assert len(all_e) == 250
    sci = tf.enabled_entries(category="science")
    assert len(sci) == 50 and all(
        e["category"] == "science" for e in sci)
    hard = tf.enabled_entries(difficulty="hard")
    assert hard and all(e["difficulty"] == "hard" for e in hard)


def test_validate_catalog_rejects_bad_answer():
    data = copy.deepcopy(tf.load_catalog())
    data["entries"][0]["answer"] = "maybe"
    errs = tf.validate_catalog(data)
    assert any("answer" in e for e in errs)


def test_validate_catalog_rejects_unknown_category():
    data = copy.deepcopy(tf.load_catalog())
    data["entries"][0]["category"] = "sports"
    errs = tf.validate_catalog(data)
    assert any("category" in e for e in errs)


def test_validate_catalog_rejects_unknown_source():
    data = copy.deepcopy(tf.load_catalog())
    data["entries"][0]["source_refs"] = ["no_such_source"]
    errs = tf.validate_catalog(data)
    assert any("source_refs" in e for e in errs)


def test_validate_catalog_rejects_duplicate_statement():
    data = copy.deepcopy(tf.load_catalog())
    data["entries"][1]["statement"] = data["entries"][0]["statement"]
    errs = tf.validate_catalog(data)
    assert any("duplicate statement" in e for e in errs)


def test_validate_catalog_rejects_imbalance():
    data = copy.deepcopy(tf.load_catalog())
    # сделать почти все ответы true
    for e in data["entries"]:
        e["answer"] = "true"
    errs = tf.validate_catalog(data)
    assert any("imbalance" in e for e in errs)


def test_validate_catalog_rejects_unsafe_text():
    data = copy.deepcopy(tf.load_catalog())
    data["entries"][0]["statement"] = "ping <@123> everyone"
    errs = tf.validate_catalog(data)
    assert errs


def test_stable_ids_unique_and_prefixed():
    ids = [e["id"] for e in tf.load_catalog()["entries"]]
    assert len(set(ids)) == 250
    assert all(i.startswith("tf_") and len(i) == 19 for i in ids)


# ------------------------------------------------------------------
# Нормализация выбора
# ------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("true", "true"), ("True", "true"), (" TRUE ", "true"),
    ("правда", "true"), ("Правда", "true"), ("истина", "true"),
    ("верно", "true"), ("yes", "true"), (True, "true"),
    ("false", "false"), ("False", "false"), (" FALSE ", "false"),
    ("ложь", "false"), ("неверно", "false"), ("no", "false"),
    (False, "false"),
])
def test_normalize_choice_accepted(raw, expected):
    assert tf.normalize_choice(raw) == expected


@pytest.mark.parametrize("raw", [
    "", "  ", "maybe", "правдa", "ложь ", "1", "0", "null",
    None, 0, 1, [], {}, "правда ложь", "true false",
])
def test_normalize_choice_rejected(raw):
    # 'ложь ' с пробелом — допустим (strip), остальные нет
    if raw == "ложь ":
        assert tf.normalize_choice(raw) == "false"
    else:
        assert tf.normalize_choice(raw) is None


def test_normalize_cyrillic_casefold():
    assert tf.normalize("  Ёлка  ИГРА ") == "ёлка игра"


# ------------------------------------------------------------------
# Конфиг и публичный payload
# ------------------------------------------------------------------

def _sample_entry():
    return tf.enabled_entries()[0]


def test_make_config_and_public_payload_no_leak():
    cfg = tf.make_config(_sample_entry())
    assert cfg["answer"] in ("true", "false")
    pub = tf.public_payload(cfg)
    assert set(pub) == {"statement", "category_label",
                        "difficulty_label", "hint"}
    assert "answer" not in pub
    assert "explanation" not in pub


def test_correct_and_evaluation_result():
    cfg = tf.make_config(_sample_entry())
    good = cfg["answer"]
    bad = "false" if good == "true" else "true"
    assert tf.correct(cfg, good) is True
    assert tf.correct(cfg, bad) is False
    assert tf.correct(cfg, "чушь") is False
    assert tf.correct(cfg, None) is False
    r = tf.evaluation_result(cfg, good)
    assert r == {"valid": True, "correct": True,
                 "normalized": good}
    r2 = tf.evaluation_result(cfg, "ерунда")
    assert r2 == {"valid": False, "correct": False,
                  "normalized": None}


# ------------------------------------------------------------------
# apply_choice: один выбор на пользователя
# ------------------------------------------------------------------

def test_apply_choice_accepts_first_and_blocks_second():
    actions: dict = {}
    new, st = tf.apply_choice(actions, 42, "true", 100.0, 130.0)
    assert st == "accepted"
    assert new["choice:42"] == "true"
    assert new["ts:42"] == 100
    # исходный dict не изменён (reducer чистый)
    assert actions == {}
    # повтор — даже другой кнопкой — отклоняется
    new2, st2 = tf.apply_choice(new, 42, "false", 101.0, 130.0)
    assert st2 == "duplicate" and new2 is None
    # первый выбор сохраняется
    assert new["choice:42"] == "true"


def test_apply_choice_late_rejected():
    actions: dict = {}
    new, st = tf.apply_choice(actions, 7, "true", 131.0, 130.0)
    assert st == "late" and new is None


def test_apply_choice_boundary_exact_deadline():
    new, st = tf.apply_choice({}, 7, "true", 130.0, 130.0)
    assert st == "accepted"  # now == deadline ещё принимаем


def test_apply_choice_invalid_choice_and_uid():
    for bad_choice in ("maybe", "", None, 3, "да"):
        new, st = tf.apply_choice({}, 1, bad_choice, 0.0, 30.0)
        assert st == "invalid_choice" and new is None
    for bad_uid in (0, -5, "x", None):
        new, st = tf.apply_choice({}, bad_uid, "true", 0.0, 30.0)
        assert st == "invalid_choice" and new is None


def test_apply_choice_race_two_users_both_accepted():
    actions: dict = {}
    a1, s1 = tf.apply_choice(actions, 1, "true", 1.0, 30.0)
    a2, s2 = tf.apply_choice(a1, 2, "false", 1.0, 30.0)
    assert s1 == s2 == "accepted"
    assert a2["choice:1"] == "true" and a2["choice:2"] == "false"


def test_votes_parsing():
    actions = {"choice:1": "true", "choice:2": "false",
               "choice:x": "true", "ts:1": 5, "winner": 1,
               "choice:3": "garbage"}
    v = tf.votes(actions)
    assert v == {1: "true", 2: "false"}


# ------------------------------------------------------------------
# pick_winner: детерминизм
# ------------------------------------------------------------------

def test_pick_winner_empty_is_none():
    assert tf.pick_winner([], "seed") is None
    assert tf.pick_winner((), None) is None


def test_pick_winner_single_correct():
    assert tf.pick_winner([123], "any") == 123


def test_pick_winner_deterministic_same_seed():
    uids = list(range(1000, 1010))
    w1 = tf.pick_winner(uids, "event-42")
    w2 = tf.pick_winner(uids, "event-42")
    assert w1 == w2 and w1 in uids
    # порядок входа не влияет
    w3 = tf.pick_winner(list(reversed(uids)), "event-42")
    assert w3 == w1


def test_pick_winner_seed_matters():
    uids = list(range(1, 30))
    seeds = {tf.pick_winner(uids, f"evt-{i}") for i in range(20)}
    assert len(seeds) > 1  # seed реально меняет выбор


# ------------------------------------------------------------------
# compute_outcome
# ------------------------------------------------------------------

def _cfg(answer="true"):
    return {"answer": answer, "statement": "x",
            "explanation": "y", "content_id": "tf_x"}


def test_outcome_no_votes():
    out = tf.compute_outcome(_cfg(), {}, {"type": "coins",
                                        "amount": 100}, "s")
    assert out["winners"] == [] and out["reason"] == "no_votes"
    assert out["votes"] == 0


def test_outcome_all_wrong_no_winner():
    actions = {"choice:1": "false", "choice:2": "false"}
    out = tf.compute_outcome(_cfg("true"), actions,
                             {"type": "coins", "amount": 100}, "s")
    assert out["winners"] == [] and out["reason"] == "no_correct"
    assert out["votes"] == 2 and out["correct"] == 0


def test_outcome_all_correct_single_winner():
    actions = {"choice:1": "true", "choice:2": "true",
               "choice:3": "false"}
    out = tf.compute_outcome(_cfg("true"), actions,
                             {"type": "coins", "amount": 100}, "s")
    assert out["winners"] and out["winners"][0] in (1, 2)
    assert out["reason"] == "correct_choice"
    assert out["payout"] == 100
    assert out["votes"] == 3 and out["correct"] == 2


def test_outcome_deterministic_recompute():
    actions = {f"choice:{i}": ("true" if i % 2 else "false")
               for i in range(1, 15)}
    o1 = tf.compute_outcome(_cfg("true"), actions,
                            {"type": "xp", "amount": 50}, "evt-9")
    o2 = tf.compute_outcome(_cfg("true"), actions,
                            {"type": "xp", "amount": 50}, "evt-9")
    assert o1 == o2  # повторный settle не перевыбирает победителя


def test_outcome_item_prize_payout_none():
    actions = {"choice:1": "true"}
    out = tf.compute_outcome(_cfg("true"), actions,
                             {"type": "item", "amount": 0}, "s")
    assert out["winners"] == [1] and out["payout"] is None


def test_outcome_rejects_garbage_actions():
    actions = {"choice:abc": "true", "choice:4": "maybe",
               "random": "x"}
    out = tf.compute_outcome(_cfg("true"), actions, {}, "s")
    assert out["reason"] == "no_votes"


# ------------------------------------------------------------------
# Карточки
# ------------------------------------------------------------------

def test_active_text_hides_answer_and_votes():
    cfg = tf.make_config(_sample_entry())
    t = tf.active_text(cfg, "100 монет", deadline=1_700_000_030)
    blob = json.dumps(t, ensure_ascii=False).casefold()
    assert cfg["answer"] not in blob
    assert cfg["explanation"] not in blob
    assert cfg["statement"] in t["task"]
    assert "Правда" in t["instruction"]


def test_final_text_reveals_answer_and_explanation():
    cfg = tf.make_config(_sample_entry())
    t = tf.final_text(cfg, winner_id=555, actual_reward="100 монет",
                      correct_count=3, vote_count=9,
                      elapsed=12.34)
    assert t["winner"] == "<@555>"
    assert t["answer"] in ("Правда", "Ложь")
    assert t["explanation"] == cfg["explanation"]
    assert "3" in t["stats"] and "9" in t["stats"]


def test_final_text_no_winner():
    cfg = tf.make_config(_sample_entry())
    t = tf.final_text(cfg, winner_id=None, correct_count=0,
                      vote_count=4)
    assert t["winner"] is None
    assert t["reward"] == ""
    assert t["answer"] in ("Правда", "Ложь")


def test_actions_json_serializable():
    actions = {"choice:1": "true", "ts:1": 123}
    json.dumps(actions)  # не должно падать — actions уходит в JSONB


# ------------------------------------------------------------------
# GAME_SPEC / Rush-готовность
# ------------------------------------------------------------------

def test_game_spec_declares_contract():
    spec = tf.GAME_SPEC
    assert spec["game_id"] == "true_false"
    assert spec["duration_seconds"] == 30
    assert spec["input_mode"] == "persistent_buttons_single_choice"
    assert spec["determinism"]
    assert spec["scoring_compatible"] is True
