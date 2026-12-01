"""missing_letters — unit-тесты extension-модуля (contract v1).

Покрытие без PG/Discord: bundled-каталог и валидатор, строгая
нормализация ответа, маски в config без пересчёта, чистый
validate_action/compute_outcome/reveal, отсутствие утечки
ответа в public_payload.
"""
from __future__ import annotations

import random
from collections import Counter
from types import SimpleNamespace

import pytest

from services.event_types import missing_letters as ml
from services.event_types import registry
from services.event_types.spec import ActionContext, InputMode


# ---------------------------------------------------------------- helpers

def _catalog():
    data = ml.bundled_catalog()
    assert data is not None
    return data


def _entry(difficulty=None):
    entries = [e for e in _catalog()["entries"] if e.get("enabled")]
    if difficulty:
        entries = [e for e in entries if e["difficulty"] == difficulty]
    assert entries
    return entries[0]


def _config(entry=None, **kw):
    e = entry or _entry()
    cfg = ml.make_config(
        {"type": "coins", "amount": 100}, {}, random.Random(0),
        content=e)
    cfg.update(kw)
    return cfg


def _ctx(cfg, text, *, uid=42, kind="chat", actions=None, now=1000.0):
    return ActionContext(
        game_id=ml.GAME_ID, event_id="evt1", guild_id=1,
        channel_id=2, user_id=uid, kind=kind, action=None,
        text=text, now=now, config=cfg, actions=actions or {},
        prize={"type": "coins", "amount": 100},
        rng=random.Random(0))


# ---------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_large():
    data = _catalog()
    assert data["game"] == "missing_letters"
    assert data["locale"] == "ru"
    assert ml.bundled_version() == data["content_version"]
    entries = [e for e in data["entries"] if e.get("enabled")]
    assert len(entries) >= 400
    assert {e["difficulty"] for e in entries} == {"easy", "medium",
                                                 "hard"}
    assert len({e["id"] for e in entries}) == len(entries)
    assert len({e["word"] for e in entries}) == len(entries)
    assert ml.validate_catalog(data) == []


def test_bundled_masks_show_true_display_letters():
    """Регрессия P1: сохранённые буквы маски обязаны совпадать
    с отображаемым словом, включая 'ё' (не 'е')."""
    entries = [e for e in _catalog()["entries"] if e.get("enabled")]
    assert entries
    for e in entries:
        word, mask = e["word"], e["mask"]
        assert len(mask) == len(word)
        for pos, (mch, wch) in enumerate(zip(mask, word)):
            if mch != "_":
                assert mch == wch, (
                    f"{e['id']}: mask shows {mch!r} but word has "
                    f"{wch!r} at pos {pos} ({word!r})")


def test_bundled_difficulty_quota_and_ratios():
    """Регрессия P1: сложность не однотипная — ~50/35/15 и
    скрытая доля соответствует уровню."""
    entries = [e for e in _catalog()["entries"] if e.get("enabled")]
    total = len(entries)
    counts = Counter(e["difficulty"] for e in entries)
    assert counts["easy"] / total == pytest.approx(0.50, abs=0.05)
    assert counts["medium"] / total == pytest.approx(0.35, abs=0.05)
    assert counts["hard"] / total == pytest.approx(0.15, abs=0.05)
    bands = {"easy": (0.15, 0.50), "medium": (0.30, 0.70),
             "hard": (0.55, 0.85)}
    for e in entries:
        r = ml._hidden_ratio(e["mask"])
        lo, hi = bands[e["difficulty"]]
        assert lo <= r <= hi, (e["id"], e["difficulty"], e["mask"])


def test_bundled_provenance_and_independent_lexicon():
    """Регрессия P1: источники задокументированы, каталог не
    является 100% копией words_ru."""
    data = _catalog()
    prov = data.get("provenance")
    assert isinstance(prov, dict)
    assert "words_ru" in prov.get("sources", {})
    assert "missing_letters_ru" in prov.get("sources", {})
    entries = [e for e in data["entries"] if e.get("enabled")]
    assert entries
    for e in entries:
        assert e.get("source_refs"), e["id"]
        assert e.get("origin"), e["id"]
        assert e.get("review_status"), e["id"]
    derived = [e for e in entries
               if "content/events/words_ru.json" in e["source_refs"]]
    editorial = [e for e in entries
                 if "editorial:missing_letters_ru" in e["source_refs"]]
    assert derived and editorial
    assert len(derived) < len(entries)
    assert len(editorial) >= 50


def _cat(entries):
    return {"schema_version": 1, "content_version": "t",
            "locale": "ru", "game": "missing_letters",
            "entries": entries}


def _good_entry(**kw):
    e = {"id": "ml_test1", "word": "ведро", "mask": "в_д_о",
         "category": "Быт", "difficulty": "easy", "enabled": True}
    e.update(kw)
    return e


def test_validate_catalog_rejects_bad_entries():
    bad = [
        _good_entry(id="x"), _good_entry(id="x"),          # dup id
        _good_entry(id="y", word="Ведро"),                  # uppercase
        _good_entry(id="z", word="ве дро"),                 # space
        _good_entry(id="w", mask="в__о"),                   # <3 preserved
        _good_entry(id="v", mask="вдро"),                   # no underscores
        _good_entry(id="u", mask="в_д_о_"),                 # len mismatch
        _good_entry(id="t", mask="в_д_x"),                  # bad char
        _good_entry(id="s", mask="в__д__о"),                # run>3? len ok?
        _good_entry(id="r", accepted=["ведро"]),            # accepted ban
        _good_entry(id="q", word="котёл", mask="к_т_л"),    # ё/е ok?
    ]
    errs = ml.validate_catalog(_cat(bad))
    assert errs
    text = "\n".join(errs)
    assert "duplicate id" in text
    assert "lowercase cyrillic" in text or "not normalized" in text
    assert "bad mask shape" in text or "mask does not match" in text
    assert "forbidden" in text


def test_validate_catalog_ambiguous_mask():
    # Две записи с маской, подходящей обоим словам каталога.
    a = _good_entry(id="a1", word="ведро", mask="в_д_о")
    b = _good_entry(id="b1", word="видро", mask="в_д_о")
    errs = ml.validate_catalog(_cat([a, b]))
    assert any("ambiguous mask" in e for e in errs)


def test_validate_catalog_empty_mask_and_hyphen():
    errs = ml.validate_catalog(_cat([
        _good_entry(id="h1", word="кто-то", mask="к_т_т"),
        _good_entry(id="h2", word="__", mask="___"),
    ]))
    assert errs


# ---------------------------------------------------------------- config/UI

def test_make_config_freezes_entry():
    e = _entry("hard")
    cfg = _config(e)
    assert cfg["word"] == e["word"]
    assert cfg["mask"] == e["mask"]
    assert cfg["accepted"] == [e["word"]]
    assert cfg["content_id"] == e["id"]
    assert cfg["content_difficulty"] == "hard"
    assert cfg["answer_mode"] == "chat"


def test_make_config_rejects_missing_or_bad():
    with pytest.raises(ValueError):
        ml.make_config({}, {}, random.Random(0), content=None)
    with pytest.raises(ValueError):
        ml.make_config({}, {}, random.Random(0),
                       content={"word": "ведро"})
    with pytest.raises(ValueError):
        ml.make_config({}, {}, random.Random(0), content={
            "word": "ведро", "mask": "в_д_о_x"})


def test_public_payload_no_secret_leak():
    e = _entry()
    cfg = _config(e)
    payload = ml.public_payload(cfg, now=1.0, start_ts=0.0)
    assert e["mask"] in payload["puzzle"]
    assert e["category"] in payload["hint"]
    assert payload["rows"] == []
    blob = str(payload)
    assert e["word"] not in blob
    assert e["id"] not in blob
    assert "accepted" not in blob


# ---------------------------------------------------------------- answers

def test_attempt_shaped():
    for ok in ("ведро", "ВЕДРО", "ёжик", "а" * 30):
        assert ml.attempt_shaped(ok), ok
    for bad in ("", "  ", "ведро!", "вед1ро", "вед ро", "a" * 31,
                "😀", "ответ: ведро"):
        assert not ml.attempt_shaped(bad), bad


def test_validate_action_correct_wins():
    cfg = _config(_entry())
    verdict = ml.validate_action(_ctx(cfg, cfg["word"].upper()))
    assert verdict.ok
    assert verdict.finish == "correct_answer"
    assert verdict.patch["winner"] == 42
    assert "winner_ts" in verdict.patch
    assert "winner" in verdict.must_absent


def test_validate_action_wrong_and_noise_ignored():
    cfg = _config(_entry())
    for text in ("неправильно", "ведро!", "вед ро", "123", "😀",
                 "   "):
        v = ml.validate_action(_ctx(cfg, text))
        assert not v.ok
        assert not v.patch
        assert v.finish is None


def test_validate_action_after_winner_and_wrong_kind():
    cfg = _config(_entry())
    v = ml.validate_action(
        _ctx(cfg, cfg["word"], actions={"winner": 7}))
    assert not v.ok
    v2 = ml.validate_action(_ctx(cfg, cfg["word"], kind="guess"))
    assert not v2.ok


def test_validate_action_yo_e_normalization():
    entries = [e for e in _catalog()["entries"]
               if "ё" in e["word"] and e["enabled"]]
    assert entries
    e = entries[0]
    cfg = _config(e)
    # 'ё' и 'е' — один ответ по правилам нормализации.
    alt = cfg["word"].replace("ё", "е")
    if alt != cfg["word"]:
        assert ml.validate_action(_ctx(cfg, alt)).ok
    assert ml.validate_action(_ctx(cfg, cfg["word"])).ok


def test_compute_outcome_and_reveal():
    cfg = _config(_entry())
    prize = {"type": "coins", "amount": 250}
    assert ml.compute_outcome(cfg, {}, prize, 1.0)["winners"] == []
    out = ml.compute_outcome(cfg, {"winner": 5}, prize, 1.0)
    assert out["winners"] == [5]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 250
    item = ml.compute_outcome(
        cfg, {"winner": 5}, {"type": "item"}, 1.0)
    assert item["payout"] is None
    assert ml.reveal(cfg) == cfg["word"]
    extra = ml.result_extra(cfg, out)
    assert any("Категория" in x for x in extra)
    assert ml.seed_fingerprint(_entry()) == \
        ml.seed_fingerprint(_entry())


# ---------------------------------------------------------------- spec/registry

def test_spec_contract():
    assert ml.SPEC.game_id == "missing_letters"
    assert ml.SPEC.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert ml.SPEC.duration == 25.0
    assert ml.SPEC.slowmode is True
    assert ml.SPEC.catalog is not None
    assert ml.SPEC.catalog.locale == "ru"
    assert ml.SPEC.ui.title == ml.TITLE


def test_registry_discover_registers_game():
    # ml уже импортирован тестом → SPEC зарегистрирован;
    # discover() идемпотентен и не должен ломать регистрацию.
    registry.discover()
    spec = registry.get_spec("missing_letters")
    assert spec is ml.SPEC
    assert "missing_letters" in registry.extension_ids()
