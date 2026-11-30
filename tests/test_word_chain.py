"""Unit-тесты автономного модуля word_chain.

Покрытие без PG/Discord:
- нормализация (NFKC, casefold, ё→е, хвостовые ь/ъ/ы);
- bundled RU-каталог 5000 слов с provenance/license;
- make_config/state roundtrip и неизменяемость словаря в config;
- evaluate_move: повтор, неизвестное слово, буква, тот же автор,
  дубль message_id, too_fast/move_limit;
- конкурентные ходы: одинаковый seq → ровно один patch выигрывает;
- ничья: победитель — первый достигший финального максимума;
- dead-end и досрочный финал.
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import word_chain as wc


def _dict(words):
    return wc.WordChainDictionary(words)


def _state(words, start="сад"):
    return wc.initial_state(_dict(words), start)


# ------------------------------------------------------------- нормализация

def test_normalize_word_rules():
    n = wc.normalize_word
    assert n("  Ёлка  ") == "елка"
    assert n("САД") == "сад"
    assert n("самолёт") == "самолет"
    assert n("aбв") is None          # не кириллица
    assert n("са д") is None         # пробел
    assert n("сад!") is None         # пунктуация не удаляется
    assert n("ё") is None            # после ё→е остаётся 1 буква <2
    assert n(123) is None


def test_chain_letter_trailing_skip():
    cl = wc.chain_letter
    assert cl("день") == "н"        # ь пропущена
    assert cl("весы") == "с"        # ы пропущена
    assert cl("объявление") == "е"
    assert cl("ёлка") == "а"        # ё→е до выбора буквы
    assert cl("бульон") == "н"
    assert cl("не слово") is None


# ------------------------------------------------------------- каталог

def test_bundled_catalog_valid_and_licensed():
    data = wc.bundled_catalog()
    assert data is not None
    assert wc.bundled_version() == "wc_ru_openrussian_v1"
    errors = wc.validate_catalog(data, min_entries=wc.MIN_DICTIONARY_WORDS)
    assert errors == []
    entries = wc.catalog_entries(data)
    assert len(entries) >= 3000
    ids = {e["id"] for e in entries}
    words = {e["word"] for e in entries}
    assert len(ids) == len(entries)
    assert len(words) == len(entries)
    assert {e["difficulty"] for e in entries} == {"easy", "medium", "hard"}
    prov = data["provenance"]
    assert "CC BY-SA 4.0" in prov["license"]
    assert "openrussian" in prov["source"].lower() or \
        "Badestrand" in prov["source"]


def test_validate_catalog_rejects_bad():
    bad = {
        "schema_version": 1, "content_version": "x", "locale": "ru",
        "game": "word_chain", "provenance": {
            "source": "s", "license": "l", "attribution": "a"},
        "entries": [
            {"id": "wc_" + "0" * 16, "word": "САД",
             "category": "c", "difficulty": "easy", "enabled": True},
            {"id": "wc_" + "0" * 16, "word": "дом",
             "category": "c", "difficulty": "easy", "enabled": True},
            {"id": "bad", "word": "лес!",
             "category": "c", "difficulty": "x", "enabled": "yes"},
        ],
    }
    errors = wc.validate_catalog(bad)
    assert errors
    assert any("duplicate id" in e for e in errors)
    assert any("canonical" in e for e in errors)
    assert any("bad difficulty" in e for e in errors)


# ------------------------------------------------------------- config/state

def test_make_config_snapshot_roundtrip():
    data = wc.bundled_catalog()
    cfg = wc.make_config(data, random.Random(11))
    assert cfg is not None
    assert cfg["rules_version"] == wc.RULES_VERSION
    assert cfg["answer_mode"] == "chat"
    assert len(cfg["allowed_words"]) >= 3000
    st = wc.state_from_config(cfg, {})
    assert st.start_word == cfg["start_word"]
    assert st.required_letter == wc.chain_letter(cfg["start_word"])
    assert not st.is_dead_end
    # Снимок в config делает состояние независимым от bundled-файла.
    cfg2 = dict(cfg)
    cfg2["allowed_words"] = [cfg["start_word"]] + \
        cfg["allowed_words"][:99]
    st2 = wc.state_from_config(cfg2, {})
    assert len(st2.dictionary.words) <= 100


def test_state_from_actions_roundtrip():
    words = ["сад", "дом", "мост", "томат"]
    st = _state(words)
    r1 = wc.evaluate_move(st, user_id=1, text="ДОМ",
                          message_id=10, ts=1.0, now=1.0)
    assert r1.accepted
    actions = {}
    actions.update(r1.patch)
    r2 = wc.evaluate_move(r1.state, user_id=2, text="мост",
                          message_id=11, ts=3.0, now=3.0)
    assert r2.accepted
    actions.update(r2.patch)
    st2 = wc.state_from_config(
        {"start_word": "сад", "allowed_words": words}, actions)
    assert [m.word for m in st2.moves] == ["дом", "мост"]
    assert st2.last_user_id == 2
    assert st2.scores == {1: 1, 2: 1}


# ------------------------------------------------------------- ходы

def test_evaluate_move_accept_and_patch_keys():
    st = _state(["сад", "дом", "мост", "арбуз"])
    r = wc.evaluate_move(st, user_id=7, text="  ДОМ ",
                         message_id=123, ts=10.0, now=10.0)
    assert r.accepted and r.reason == "ok"
    assert r.move is not None and r.move.seq == 1
    assert r.move.word == "дом"
    assert set(r.patch) == {"wc:m:1", "wc:msg:123"}
    assert set(r.absent_keys) == set(r.patch)
    assert r.state is not None and len(r.state.moves) == 1
    assert r.state.public_state()["move_count"] == 1


def test_evaluate_move_rejections():
    # сад(д) -> дом(м) -> мед(д): после «мед» снова требуется «д»,
    # поэтому уже использованное «дом» — валидный по букве дубль.
    st = _state(["сад", "дом", "мед", "арбуз"])
    base = {"user_id": 1, "ts": 1.0, "now": 1.0}
    assert wc.evaluate_move(st, text="лес", **base).reason == "unknown_word"
    assert wc.evaluate_move(st, text="арбуз", **base).reason == "wrong_letter"
    assert wc.evaluate_move(st, text="са д", **base).reason == "invalid_format"

    r1 = wc.evaluate_move(st, user_id=1, text="дом",
                          message_id=1, ts=1.0, now=1.0)
    assert r1.accepted
    st1 = r1.state  # последнее «дом» → требуется «м»
    # тот же автор не может сразу снова
    assert wc.evaluate_move(st1, user_id=1, text="мед",
                            ts=2.0, now=2.0).reason == "same_player"
    # дубль message_id на другом валидном слове
    assert wc.evaluate_move(st1, user_id=2, text="мед",
                            message_id=1, ts=2.0, now=2.0
                            ).reason == "duplicate_message"
    # слишком быстрый следующий ход
    assert wc.evaluate_move(st1, user_id=2, text="мед",
                            message_id=2, ts=1.2, now=1.2
                            ).reason == "too_fast"
    # принимаем «мед» → снова требуется «д», «дом» уже использовано
    r2 = wc.evaluate_move(st1, user_id=2, text="мед",
                          message_id=2, ts=3.0, now=3.0)
    assert r2.accepted
    st2 = r2.state
    assert wc.evaluate_move(st2, user_id=1, text="дом",
                            ts=5.0, now=5.0).reason == "duplicate_word"


def test_move_limit():
    st = _state(["сад", "дом"])
    r = wc.evaluate_move(st, user_id=1, text="дом",
                         ts=1.0, now=1.0, max_moves=0)
    assert r.reason == "move_limit"


# ------------------------------------------------------------- конкуренция

def test_concurrent_moves_single_seq_winner():
    """Два валидных хода с одного state дают один seq; must_absent
    гарантирует, что в actions попадёт только первый patch."""
    words = ["сад", "дом", "дуб", "мост"]
    st = _state(words)
    ra = wc.evaluate_move(st, user_id=1, text="дом",
                          message_id=101, ts=1.0, now=1.0)
    rb = wc.evaluate_move(st, user_id=2, text="дуб",
                          message_id=102, ts=1.0, now=1.0)
    assert ra.accepted and rb.accepted
    assert ra.move.seq == rb.move.seq == 1
    # общий ключ seq — именно он решает гонку в PG must_absent.
    shared = {k for k in ra.absent_keys} & {k for k in rb.absent_keys}
    assert shared == {"wc:m:1"}
    # Первый patch применён; второй обязан быть отклонён БД, т.к.
    # его must_absent-ключ «wc:m:1» уже существует в actions.
    actions = dict(ra.patch)
    assert "wc:m:1" in actions
    assert set(rb.absent_keys) & set(actions)
    st_final = wc.state_from_config(
        {"start_word": "сад", "allowed_words": words}, actions)
    assert [m.word for m in st_final.moves] == ["дом"]
    assert st_final.scores == {1: 1}


def test_loser_can_retry_after_reload():
    """Проигравший гонку ход может быть переоценён на свежем state —
    если он всё ещё валиден (здесь «дуб» после «дом» невалиден по
    букве, поэтому честный retry отклоняется)."""
    words = ["сад", "дом", "дуб"]
    st = _state(words)
    ra = wc.evaluate_move(st, user_id=1, text="дом",
                          message_id=101, ts=1.0, now=1.0)
    actions = dict(ra.patch)
    fresh = wc.state_from_config(
        {"start_word": "сад", "allowed_words": words}, actions)
    retry = wc.evaluate_move(fresh, user_id=2, text="дуб",
                             message_id=102, ts=2.0, now=2.0)
    # «дом» требует «м», «дуб» начинается с «д» → по правилам невалиден.
    assert not retry.accepted and retry.reason == "wrong_letter"


# ------------------------------------------------------------- итог/ничья

def _play(st, seq):
    """seq: [(uid, word, ts), ...] — сыграть валидные ходы подряд."""
    actions = {}
    for uid, word, ts in seq:
        r = wc.evaluate_move(st, user_id=uid, text=word,
                             message_id=uid * 100 + ts,
                             ts=ts, now=ts)
        assert r.accepted, (word, r.reason)
        actions.update(r.patch)
        st = r.state
    return st, actions


def test_outcome_no_moves_no_winner():
    st = _state(["сад", "дом"])
    out = wc.compute_outcome(st)
    assert out["winners"] == [] and out["reason"] == "no_winner"


def test_outcome_tie_first_to_final_max():
    # «сад»-д->«дом»-м->«море»-е? нужен реальный словарь; используем
    # синтетический: сад(д) -> дом(м) -> мох(х) -> хлеб(б) -> борт(т)
    words = ["сад", "дом", "мох", "хлеб", "борт", "трава"]
    st = _state(words)
    # u1: дом(д->м), мох(м->х), хлеб(х->б) = 3 хода
    # u2: трава? после хлеб требуется б; «борт» u2 = 2 хода; u1 снова?
    # Проще: u1 дом,мох,хлеб (3); u2 борт (1). Нет ничьей.
    # Для ничьей: u1 дом(1), u2 мох? после дом требуется м — «мох» да.
    # Цепочка: сад->дом(u1), дом->мох(u2), мох->хлеб(u1), хлеб->борт(u2).
    # u1=2 (дом,хлеб), u2=2 (мох,борт); u2 достиг 2 раньше (seq4 vs seq5? нет)
    seq = [(1, "дом", 1.0), (2, "мох", 3.0), (1, "хлеб", 5.0),
           (2, "борт", 7.0)]
    st2, _ = _play(st, seq)
    out = wc.compute_outcome(st2)
    assert out["reason"] == "most_moves"
    # u1 последний (3-й) ход seq5, u2 последний (2-й) seq7 → max=2? нет:
    # scores u1=2 (дом,хлеб), u2=2 (мох,борт); final max=2, u1 достиг на
    # seq5? u1 второй ход seq5, u2 второй seq7 → победитель u1.
    assert out["winners"] == [1]


def test_outcome_single_winner_exactly_one():
    words = ["сад", "дом", "мох", "хлеб", "борт"]
    st = _state(words)
    st2, _ = _play(st, [(1, "дом", 1.0), (2, "мох", 3.0),
                        (1, "хлеб", 5.0), (2, "борт", 7.0)])
    out = wc.compute_outcome(st2, payout=100, prize_type="coins")
    assert len(out["winners"]) == 1
    assert out["payout"] == 100
    assert out["stats"]["top_score"] == 2


# ------------------------------------------------------------- dead-end

def test_dead_end_detection_and_finish_policy():
    # Мини-словарь, где после «мост» нет продолжений на «т».
    words = ["сад", "дом", "мост"]
    st = _state(words)
    assert not st.is_dead_end
    r = wc.evaluate_move(st, user_id=1, text="дом",
                         message_id=1, ts=1.0, now=1.0)
    assert r.accepted
    st1 = r.state  # последнее «дом» → требуется «м», есть «мост»
    assert not st1.is_dead_end
    r2 = wc.evaluate_move(st1, user_id=2, text="мост",
                          message_id=2, ts=3.0, now=3.0)
    assert r2.accepted
    st2 = r2.state  # «мост» → требуется «т», слов на «т» нет
    assert st2.is_dead_end
    # Политика: dead-end — штатный досрочный финиш, правила не меняются.
    out = wc.compute_outcome(st2)
    assert out["winners"] == [1]  # u1:1, u2:1? у u2 тоже 1 → tie


def test_choose_start_never_dead_ends_immediately():
    data = wc.bundled_catalog()
    entries = wc.catalog_entries(data)
    dictionary = wc.WordChainDictionary.from_entries(entries)
    for seed in range(20):
        word = wc.choose_start_word(dictionary, random.Random(seed),
                                    entries=entries)
        assert word is not None
        st = wc.initial_state(dictionary, word)
        assert not st.is_dead_end


# ------------------------------------------------------------- UI payload

def test_ui_active_and_final_payloads():
    from services import word_chain_ui as ui

    words = ["сад", "дом", "мед"]
    st = _state(words)
    st, _ = _play(st, [(1, "дом", 1.0), (2, "мед", 3.0)])
    active = ui.active_text(st, "100 монет", 1700000000,
                            slowmode_applied=True)
    assert active["title"].startswith("🔗")
    assert active["required_letter"] == "Д"
    assert active["last_word"] == "мед"
    assert active["move_count"] == 2
    assert active["players"] == 2
    assert "<@1>" in active["leaderboard"][0]
    assert "5 сек" in active["meta"]

    out = wc.compute_outcome(st, payout=100, prize_type="coins")
    final = ui.final_text(st, out, reward_label="100 монет",
                          elapsed=12.34)
    assert final["winner"] == "<@1>"
    assert final["reward"] == "100 монет"
    assert "12,3" in final["elapsed"]

    empty = ui.final_text(_state(words), wc.compute_outcome(_state(words)))
    assert empty["winner"] is None
