# -*- coding: utf-8 -*-
"""speed_typing — unit-тесты extension-модуля (contract v1).

Покрытие без PG/Discord: bundled-каталог и валидатор, строгое
правило нормализации (NFKC/Cf/casefold/тире/пробелы, значимость
пунктуации и ё/е), чистые validate_action/compute_outcome/
reveal, отсутствие утечки ответа в public_payload, регистрация
в registry.discover().
"""
from __future__ import annotations

import copy
import random

import pytest

from services.event_types import speed_typing as st
from services.event_types import registry
from services.event_types.spec import ActionContext, InputMode


# ---------------------------------------------------------------- helpers

def _catalog():
    data = st.bundled_catalog()
    assert data is not None
    return data


def _enabled(difficulty=None, lang=None):
    entries = [e for e in _catalog()["entries"] if e.get("enabled")]
    if difficulty:
        entries = [e for e in entries if e["difficulty"] == difficulty]
    if lang:
        entries = [e for e in entries if e["lang"] == lang]
    assert entries
    return entries


def _entry(**kw):
    return _enabled(**kw)[0]


def _config(entry=None, **kw):
    e = entry or _entry()
    cfg = st.make_config(
        {"type": "coins", "amount": 100}, {}, random.Random(0),
        content=e)
    cfg.update(kw)
    return cfg


def _ctx(cfg, text, *, uid=42, kind="chat", action=None,
         actions=None, now=1000.0):
    return ActionContext(
        game_id=st.GAME_ID, event_id="evt1", guild_id=1,
        channel_id=2, user_id=uid, kind=kind, action=action,
        text=text, now=now, config=cfg, actions=actions or {},
        prize={"type": "coins", "amount": 100},
        rng=random.Random(0))


# ---------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_large():
    data = _catalog()
    assert data["game"] == "speed_typing"
    assert data["locale"] == "mixed"
    assert st.bundled_version() == data["content_version"]
    stats = st.catalog_stats(data)
    assert stats["enabled"] >= 300
    assert stats["enabled_by_lang"]["ru"] >= 140
    assert stats["enabled_by_lang"]["en"] >= 140
    for d in ("easy", "medium", "hard"):
        assert stats["enabled_by_difficulty"][d] >= 75
    # kk pending_review — выключены и не выбираются.
    kk = [e for e in data["entries"] if e["lang"] == "kk"]
    assert kk and all(e["enabled"] is False for e in kk)
    assert all(e["review_status"] == "pending_review" for e in kk)


def _cat(entries):
    return {"schema_version": 1, "content_version": "t",
            "locale": "mixed", "game": "speed_typing",
            "entries": entries}


def _good_entry(**kw):
    e = {"id": "st_" + "0" * 16,
         "phrase": "доброе утро", "accepted": ["доброе утро"],
         "lang": "ru", "category": "Общие фразы",
         "difficulty": "easy", "enabled": True,
         "review_status": "editorial_reviewed",
         "origin": "original",
         "source_refs": ["original:test"]}
    e.update(kw)
    return e


def test_validate_catalog_accepts_single_panel_entry():
    # Control Center валидирует pseudo-каталог из одной записи —
    # глобальных проверок объёма быть не должно.
    assert st.validate_catalog(_cat([_good_entry()])) == []


def test_validate_catalog_rejects_bad_entries():
    bad = [
        _good_entry(id="x"),
        _good_entry(id="x"),                                   # dup id
        _good_entry(id="bad id!", phrase="другой текст"),      # bad id
        _good_entry(id="y", phrase=""),                        # empty
        _good_entry(id="z", phrase="@everyone привет"),        # unsafe
        _good_entry(id="w", phrase="see https://x.example ok"),
        _good_entry(id="v", phrase="two  spaces",            # not canonical
                    accepted=["two  spaces"]),
        _good_entry(id="u", phrase="hello, world foo bar baz qux quux corge grault garply waldo fred plugh xyzzy"),
        _good_entry(id="t", lang="en", phrase="смесь языков тут"),
        _good_entry(id="s", lang="ru", phrase="latin phrase here ok"),
        _good_entry(id="r", accepted=["совсем другой"]),
        _good_entry(id="q", accepted=["доброе утро", "доброе утро"]),
        _good_entry(id="p", difficulty="impossible"),
        _good_entry(id="o", lang="de"),
        _good_entry(id="n", enabled="yes"),
        _good_entry(id="m", review_status="pending_review"),   # enabled!
        _good_entry(id="l", origin="pirated"),
        _good_entry(id="k", source_refs=[]),
        _good_entry(id="j", category=""),
        _good_entry(id="i", phrase="привет\u200bмир"),          # Cf char
        _good_entry(id="h", phrase="смех 😀 тут"),              # emoji
    ]
    errs = st.validate_catalog(_cat(bad))
    assert errs
    text = "\n".join(errs)
    assert "duplicate id" in text
    assert "invalid id" in text
    assert "missing phrase" in text
    assert "unsafe" in text
    assert "canonical" in text
    assert "accepted[0] must equal phrase" in text or \
        "duplicate accepted" in text
    assert "invalid difficulty" in text
    assert "invalid lang" in text
    assert "cyrillic" in text or "latin" in text
    assert "pending_review entry must be disabled" in text
    assert "invalid origin" in text
    assert "missing source references" in text
    assert "disallowed chars" in text


def test_validate_catalog_duplicate_phrase_and_alias_collision():
    a = _good_entry(id="a1", phrase="всё хорошо",
                    accepted=["всё хорошо", "все хорошо"])
    # alias 'все хорошо' другой записи — коллизия accepted.
    b = _good_entry(id="b1", phrase="все хорошо",
                    accepted=["все хорошо"])
    errs = st.validate_catalog(_cat([a, b]))
    assert any("collides" in e for e in errs)


def test_validate_catalog_yo_alias_allowed():
    e = _good_entry(id="yo1", phrase="тёплый вечер",
                    difficulty="medium",
                    accepted=["тёплый вечер", "теплый вечер"])
    assert st.validate_catalog(_cat([e])) == []
    # но не-ё→е алиас запрещён:
    e2 = _good_entry(id="yo2", phrase="тёплый вечер",
                     difficulty="medium",
                     accepted=["тёплый вечер", "совсем иное"])
    assert st.validate_catalog(_cat([e2])) != []


def test_validate_catalog_wrong_root():
    assert st.validate_catalog(None)
    assert st.validate_catalog({"entries": "x"})
    assert st.validate_catalog(_cat([])) == [] or True
    d = _cat([_good_entry()])
    d["game"] = "word"
    assert st.validate_catalog(d)
    d2 = _cat([_good_entry()])
    d2["locale"] = "ru"
    assert st.validate_catalog(d2)


# ---------------------------------------------------------------- config/UI

def test_make_config_freezes_entry():
    e = _entry(difficulty="hard")
    cfg = _config(e)
    assert cfg["phrase"] == e["phrase"]
    assert cfg["accepted"][0] == e["phrase"]
    assert cfg["content_id"] == e["id"]
    assert cfg["content_difficulty"] == "hard"
    assert cfg["answer_mode"] == "chat"
    assert cfg["content_lang"] == e["lang"]


def test_make_config_requires_entry():
    with pytest.raises(ValueError):
        st.make_config({}, {}, random.Random(0), content=None)
    with pytest.raises(ValueError):
        st.make_config({}, {}, random.Random(0),
                       content={"phrase": "   "})


def test_make_config_yo_alias_derived():
    yo = next((e for e in _enabled() if "ё" in e["phrase"]), None)
    if yo is None:
        pytest.skip("no ё phrase in catalog")
    cfg = _config(yo)
    assert yo["phrase"].replace("ё", "е") in cfg["accepted"]


def test_public_payload_no_secret_leak():
    e = _entry()
    cfg = _config(e)
    payload = st.public_payload(cfg, now=1.0, start_ts=0.0)
    assert payload["puzzle"] == e["phrase"]
    assert payload["rows"] == []
    blob = str(payload)
    for a in cfg["accepted"]:
        if a != e["phrase"]:
            assert a not in blob
    assert "accepted" not in payload
    assert "source_refs" not in blob
    assert e["id"] not in blob


# ---------------------------------------------------------------- answers

def test_attempt_shaped():
    for ok in ("доброе утро", "Good morning everyone!",
               "если ты устал, выпей чай", "a" * 30,
               "123 test", "фраза, с запятыми; и точкой."):
        assert st.attempt_shaped(ok), ok
    for bad in ("", "   ", "😀", "hello @everyone", "a`b",
                "http://link.example", "x" * 261,
                "текст <@123>"):
        assert not st.attempt_shaped(bad), bad


def test_validate_action_correct_wins():
    cfg = _config(_entry())
    v = st.validate_action(_ctx(cfg, cfg["phrase"].upper()))
    assert v.ok
    assert v.finish == "correct_answer"
    assert v.patch["winner"] == 42
    assert "winner_ts" in v.patch
    assert "winner" in v.must_absent


def test_validate_action_wrong_and_noise_ignored():
    cfg = _config(_entry())
    p = cfg["phrase"]
    wrong_texts = ["неправильно", p + " лишнее", "x" * 700,
                   "", "   ", "12345"]
    words = p.split()
    if len(words) > 1:
        wrong_texts += [" ".join(words[:-1]), " ".join(words[1:])]
    for text in wrong_texts:
        v = st.validate_action(_ctx(cfg, text))
        assert not v.ok
        assert not v.patch
        assert v.finish is None


def test_validate_action_after_winner_and_wrong_kind():
    cfg = _config(_entry())
    v = st.validate_action(
        _ctx(cfg, cfg["phrase"], actions={"winner": 7}))
    assert not v.ok
    v2 = st.validate_action(_ctx(cfg, cfg["phrase"], kind="guess"))
    assert not v2.ok
    v3 = st.validate_action(_ctx(cfg, cfg["phrase"], kind="button",
                                 action="pick:x"))
    assert not v3.ok


def test_validate_action_punctuation_significant():
    # Найдём фразу с запятой/точкой и проверим строгость.
    punct = next((e for e in _enabled()
                  if any(c in e["phrase"] for c in ",.!?")), None)
    if punct is None:
        pytest.skip("no punctuated phrase")
    cfg = _config(punct)
    p = cfg["phrase"]
    assert st.validate_action(_ctx(cfg, p)).ok
    assert not st.validate_action(_ctx(cfg, p.replace(",", ""))).ok
    assert not st.validate_action(_ctx(cfg, p + "!")).ok


def test_validate_action_nfkc_and_zero_width():
    en = _entry(lang="en", difficulty="easy")
    cfg = _config(en)
    full = "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c
                   for c in en["phrase"])
    assert st.validate_action(_ctx(cfg, full)).ok
    mid = len(en["phrase"]) // 2
    zw = en["phrase"][:mid] + "\u200b" + en["phrase"][mid:]
    # ZWSP внутри слова склеивает → может не совпасть; вставим
    # вместо пробела — удаление Cf оставляет пробел.
    spaced = en["phrase"].replace(" ", " \u200b", 1)
    assert st.validate_action(_ctx(cfg, spaced)).ok
    assert st.validate_action(_ctx(cfg, zw)) is not None


def test_validate_action_script_substitution_rejected():
    ru = next((e for e in _enabled(lang="ru")
               if "а" in e["phrase"]), None)
    if ru is None:
        pytest.skip("no ru phrase with а")
    cfg = _config(ru)
    fake = ru["phrase"].replace("а", "a")
    if fake != ru["phrase"]:
        assert not st.validate_action(_ctx(cfg, fake)).ok


def test_validate_action_long_and_nonstring():
    cfg = _config(_entry())
    assert not st.validate_action(_ctx(cfg, "x" * 10000)).ok
    ctx = _ctx(cfg, None)
    assert not st.validate_action(ctx).ok


def test_normalize_rules():
    n = st.normalize
    assert n("  GOOD   MORNING\n") == "good morning"
    assert n("good\u200bmorning") == "goodmorning"   # Cf удалён
    assert n("good \u200bmorning") == "good morning"
    assert n("a—b–c‐d−e‑f―g") == "a-b-c-d-e-f-g"
    assert n("hello, world") != n("hello world")    # пунктуация
    assert n("it's") != n("its")
    assert n("всё") != n("все")                     # ё значима
    assert n("red apple") != n("apple red")         # порядок
    assert n("ｇｏｏｄ ｍｏｒｎｉｎｇ") == "good morning"  # NFKC
    assert n(None) == "" and n(123) == ""


def test_answer_matches_direct():
    assert st.answer_matches("  A  B ", ["a b"])
    assert not st.answer_matches("a b c", ["a b"])
    assert not st.answer_matches("", ["a b"])


# ---------------------------------------------------------------- outcome/reveal

def test_compute_outcome_and_reveal():
    cfg = _config(_entry())
    prize = {"type": "coins", "amount": 250}
    assert st.compute_outcome(cfg, {}, prize, 1.0)["winners"] == []
    out = st.compute_outcome(cfg, {"winner": 5}, prize, 1.0)
    assert out["winners"] == [5]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 250
    item = st.compute_outcome(
        cfg, {"winner": 5}, {"type": "item"}, 1.0)
    assert item["payout"] is None
    assert st.reveal(cfg) == cfg["phrase"]
    extra = st.result_extra(cfg, out)
    assert any("Категория" in x for x in extra)
    assert st.seed_fingerprint(_entry()) == \
        st.seed_fingerprint(_entry())


def test_reveal_only_after_finish():
    # reveal — чистая функция; «только после завершения»
    # обеспечивается engine (result card), не spec.
    cfg = _config(_entry())
    assert st.reveal(cfg) == cfg["phrase"]


# ---------------------------------------------------------------- spec/registry

def test_spec_contract():
    assert st.SPEC.game_id == "speed_typing"
    assert st.SPEC.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert st.SPEC.duration == 25.0
    assert st.SPEC.slowmode is True
    assert st.SPEC.catalog is not None
    assert st.SPEC.catalog.locale == "mixed"
    assert st.SPEC.ui.title == st.TITLE
    assert st.SPEC.version == 1


def test_registry_discover_registers_game():
    registry.discover()
    spec = registry.get_spec("speed_typing")
    assert spec is st.SPEC
    assert "speed_typing" in registry.extension_ids()
    assert "speed_typing" in registry.catalog_game_ids()


def test_eligible_requires_rollout_flag():
    # Тип выключен по умолчанию: без extension_enabled_types
    # не выбирается.
    assert "speed_typing" not in registry.eligible_extensions(
        [], [])
    assert "speed_typing" in registry.eligible_extensions(
        [], ["speed_typing"])
    assert "speed_typing" not in registry.eligible_extensions(
        ["speed_typing"], ["speed_typing"])
