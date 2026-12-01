"""Тесты extension-игры word_chain («Цепочка слов», contract v1).

Покрытие:
- нормализация (NFKC, casefold, ё→е, хвостовые ь/ъ/ы);
- bundled RU-каталог 5000 слов с provenance/license;
- spec-контракт: registry discover, CatalogSpec.validate;
- make_config → config snapshot → state roundtrip;
- validate_action: chat/move/button kinds, все отказы,
  must_absent-гард seq-ключа, dead-end finish;
- конкуренция: одинаковый seq → ровно один patch выигрывает;
- ничья: победитель — первый достигший финального максимума;
- compute_outcome через spec-контракт (rebuild из config+actions);
- public_payload без секретов, reveal/result_extra;
- engine dispatch: _handle_chat_answer → kind="chat" → patch.
"""

from __future__ import annotations

import random
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import event_types
from services.event_types import ActionContext, InputMode
from services.event_types import word_chain as wc

WORDS = ["сад", "дом", "мост", "мед", "арбуз", "мох", "хлеб",
         "борт", "трава", "лес"]


@pytest.fixture(autouse=True)
def _registry():
    event_types.reset_for_tests()
    if event_types.get_spec(wc.GAME_ID) is None:
        event_types.register(wc.SPEC)
    yield
    event_types.reset_for_tests()


def _dict(words=None):
    return wc.WordChainDictionary(words or WORDS)


def _state(words=None, start="сад"):
    d = _dict(words)
    return wc.WordChainState(dictionary=d, start_word=start)


def _cfg(words=None, start="сад"):
    return {"rules_version": wc.RULES_VERSION,
            "start_word": start,
            "allowed_words": list(words or WORDS),
            "dictionary_fingerprint": "",
            "content_version": "test"}


def _ctx(cfg, actions=None, *, uid=1, kind="chat", text="дом",
         action=None, now=None):
    return ActionContext(
        game_id=wc.GAME_ID, event_id="e2e00001", guild_id=1,
        channel_id=200, user_id=uid, kind=kind, action=action,
        text=text, now=time.time() if now is None else now,
        config=cfg, actions=actions or {},
        prize={"type": "coins", "amount": 100, "item_id": None},
        rng=random.Random(0))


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
    assert wc.bundled_version() == "wc_ru_openrussian_v2"
    assert wc.validate_catalog(data) == []
    entries = wc.bundled_entries()
    assert len(entries) >= 3000
    ids = {e["id"] for e in entries}
    words = {e["word"] for e in entries}
    assert len(ids) == len(entries)
    assert len(words) == len(entries)
    assert {e["difficulty"] for e in entries} == \
        {"easy", "medium", "hard"}
    prov = data["provenance"]
    assert "CC BY-SA 4.0" in prov["license"]
    assert "Badestrand" in prov["source"]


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
    errors = wc.validate_catalog(bad, min_entries=10)
    assert errors
    assert any("entries count" in e for e in errors)
    assert any("duplicate id" in e for e in errors)
    assert any("canonical" in e for e in errors)
    assert any("bad difficulty" in e for e in errors)


# ------------------------------------------- dictionary hardening (P1)

# Слова, удалённые при курировании v1→v2 — regression-сторож:
# ни одно не должно вернуться в bundled-каталог.
_REMOVED_PROPER_NAMES = frozenset(["австралия", "азия", "англия", "британия", "великобритания", "венгрия", "венера", "владивосток", "греция", "грузия", "днепр", "европа", "израиль", "иран", "испания", "италия", "кавказ", "казахстан", "канада", "коминтерн", "крым", "латвия", "ленинград", "литва", "лондон", "минск", "москва", "нева", "новосибирск", "одесса", "париж", "пекин", "петербург", "питер", "польша", "псков", "рим", "россия", "русь", "сеул", "тайвань", "таллинн", "турция", "украина", "урал", "финляндия", "чечня", "швейцария", "швеция", "эстония", "япония", "марс"])
_REMOVED_CALENDAR = frozenset(["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь", "понедельник", "вторник", "четверг", "пятница", "суббота", "воскресенье"])
_REMOVED_OTHER = frozenset(
    ["аллах", "библия", "пасха",           # религия/праздник
     "пять", "тридцать", "пятнадцать",     # числительные
     "прочее", "остальное",               # местоимения
     "жид", "стерва", "бомж"])            # сленг/оскорбления


def test_dictionary_hardening_regression():
    """P1: словарь v2 — только нарицательные существительные.

    Проверяет, что курирование не откатилось: имена собственные,
    месяцы/дни недели, религиозные имена, не-существительные и
    оскорбительная лексика отсутствуют; объём ≥3000."""
    data = wc.bundled_catalog()
    assert data is not None
    assert wc.bundled_version() == "wc_ru_openrussian_v2"
    entries = wc.bundled_entries()
    assert len(entries) >= 3000
    words = {e["word"] for e in entries}
    removed = _REMOVED_PROPER_NAMES | _REMOVED_CALENDAR | \
        _REMOVED_OTHER
    leaked = sorted(words & removed)
    assert not leaked, f"курированные слова вернулись: {leaked}"
    # Ни одно слово не содержит ё (нормализация ё→е).
    assert not any("ё" in w for w in words)
    # Каждое слово — валидная каноническая форма и даёт
    # пригодную букву продолжения.
    dictionary = wc.WordChainDictionary(words)
    for w in words:
        assert wc.normalize_word(w) == w
        assert wc.chain_letter(w) is not None
    # Ни одно слово не является мгновенным тупиком.
    assert all(dictionary.continuations(
        wc.chain_letter(w), {w}) for w in words)
    # Покрытие букв: игра не упирается в пустой алфавит.
    first_letters = {w[0] for w in words}
    assert len(first_letters) >= 25


def test_removed_words_actually_gone_from_json():
    """Санити-чек самих удалённых записей в файле каталога."""
    data = wc.bundled_catalog()
    removed = _REMOVED_PROPER_NAMES | _REMOVED_CALENDAR | \
        _REMOVED_OTHER
    assert len(removed) == 81
    prov = (data or {}).get("provenance") or {}
    cur = prov.get("curation") or {}
    assert cur.get("entries_after") == len(
        (data or {}).get("entries") or [])
    assert cur.get("removed_total") == 81


# ------------------------------------------------------------- spec/registry

def test_spec_contract_and_registry():
    assert wc.SPEC.game_id == "word_chain"
    assert wc.SPEC.input_mode == InputMode.SERIAL_MOVES
    assert wc.SPEC.duration == 45.0
    assert wc.SPEC.catalog is not None
    assert wc.SPEC.catalog.locale == "ru"
    assert wc.SPEC.catalog.bundled() is not None
    assert wc.SPEC.catalog.bundled_version() == \
        "wc_ru_openrussian_v2"
    event_types.discover()
    spec = event_types.get_spec("word_chain")
    assert spec is wc.SPEC
    assert event_types.is_extension("word_chain")
    assert "word_chain" in event_types.catalog_game_ids()
    # Rollout: тип выключен, пока не в extension_enabled_types.
    assert "word_chain" not in \
        event_types.eligible_extensions(None, None)
    assert event_types.eligible_extensions(
        None, ["word_chain"]) == ["word_chain"]


def test_event_content_dispatch_catalog():
    """Generic content pipeline видит игру как catalog-тип и
    валидирует bundled через spec.catalog.validate."""
    from services import event_content
    assert event_content.is_catalog_game("word_chain")
    assert "word_chain" in event_content.catalog_games()
    entries = event_content.bundled_entries("word_chain")
    assert len(entries) >= 3000
    assert event_content.bundled_version("word_chain") == \
        "wc_ru_openrussian_v2"
    assert event_content.validate_catalog(
        wc.bundled_catalog(), "word_chain") == []


# ------------------------------------------------------------- config/state

def test_make_config_snapshot_roundtrip():
    rng = random.Random(11)
    prize = {"type": "coins", "amount": 100, "item_id": None}
    content = {"id": "wc_" + "a" * 16, "word": "человек",
               "category": "Профессии и общество",
               "difficulty": "easy", "enabled": True}
    cfg = wc.make_config(prize, {}, rng, content=content)
    assert cfg is not None
    assert cfg["rules_version"] == wc.RULES_VERSION
    assert cfg["start_word"] == "человек"
    assert len(cfg["allowed_words"]) >= 3000
    st = wc.state_from_config(cfg, {})
    assert st.start_word == "человек"
    assert st.required_letter == wc.chain_letter("человек")
    assert not st.is_dead_end
    # Снимок в config делает состояние независимым от bundled-файла.
    cfg2 = dict(cfg)
    cfg2["allowed_words"] = [cfg["start_word"]] + \
        cfg["allowed_words"][:99]
    st2 = wc.state_from_config(cfg2, {})
    assert len(st2.dictionary.words) <= 100


def test_make_config_fail_closed_and_filters():
    rng = random.Random(0)
    cfg = wc.make_config({}, {}, rng, content=None)
    assert cfg is not None and cfg["start_word"]
    # content-seed вне словаря → fallback на weighted choice.
    cfg2 = wc.make_config(
        {}, {}, random.Random(1),
        content={"id": "wc_" + "b" * 16, "word": "zzнеттакогослова",
                 "category": "x", "difficulty": "easy",
                 "enabled": True})
    assert cfg2 is not None
    # disabled_categories сужают словарь, но не ломают игру
    # (большая категория «Нейтральные существительные» = 3193
    # записи — её отключение корректно fail-closed ниже
    # MIN_DICTIONARY_WORDS).
    cfg3 = wc.make_config(
        {}, {"catalog_disabled_categories": {"word_chain": [
            "Спорт и игры"]}}, rng, content=None)
    assert cfg3 is not None
    assert len(cfg3["allowed_words"]) == \
        len(cfg["allowed_words"]) - 77
    assert wc.make_config(
        {}, {"catalog_disabled_categories": {"word_chain": [
            "Нейтральные существительные"]}}, rng,
        content=None) is None


def test_state_from_actions_roundtrip():
    cfg = _cfg()
    r1 = wc.evaluate_move(_state(), user_id=1, text="ДОМ", now=1.0)
    assert r1.accepted
    actions = dict(r1.patch)
    r2 = wc.evaluate_move(r1.state, user_id=2, text="мост",
                          now=3.0)
    assert r2.accepted
    actions.update(r2.patch)
    st2 = wc.state_from_config(cfg, actions)
    assert [m.word for m in st2.moves] == ["дом", "мост"]
    assert st2.last_user_id == 2
    assert st2.scores == {1: 1, 2: 1}


# ------------------------------------------------------------- ходы

def test_evaluate_move_accept_and_patch_keys():
    st = _state()
    r = wc.evaluate_move(st, user_id=7, text="  ДОМ ", now=10.0)
    assert r.accepted and r.reason == "ok"
    assert r.move is not None and r.move.seq == 1
    assert r.move.word == "дом"
    assert set(r.patch) == {"wc:m:1"}
    assert set(r.absent_keys) == {"wc:m:1"}
    assert r.state is not None and len(r.state.moves) == 1


def test_evaluate_move_rejections():
    st = _state()
    base = {"user_id": 1, "now": 1.0}
    assert wc.evaluate_move(st, text="зонт", **base).reason == \
        "unknown_word"
    assert wc.evaluate_move(st, text="арбуз", **base).reason == \
        "wrong_letter"
    assert wc.evaluate_move(st, text="са д", **base).reason == \
        "invalid_format"

    r1 = wc.evaluate_move(st, user_id=1, text="дом", now=1.0)
    assert r1.accepted
    st1 = r1.state  # последнее «дом» → требуется «м»
    # тот же автор не может сразу снова
    assert wc.evaluate_move(st1, user_id=1, text="мед",
                            now=2.0).reason == "same_player"
    # слишком быстрый следующий ход (<1 c)
    assert wc.evaluate_move(st1, user_id=2, text="мед",
                            now=1.2).reason == "too_fast"
    # принимаем «мед» → снова требуется «д», «дом» уже использовано
    r2 = wc.evaluate_move(st1, user_id=2, text="мед", now=3.0)
    assert r2.accepted
    st2 = r2.state
    assert wc.evaluate_move(st2, user_id=1, text="дом",
                            now=5.0).reason == "duplicate_word"


def test_move_limit():
    st = _state()
    # 60 ходов уже в actions: «мост» — валидное слово на «м»
    # (последнее слово «дом» → требуется «м»), лимит проверяется
    # до too_fast.
    moves = tuple(
        wc.ChainMove(seq=i, user_id=i % 2 + 1, word="дом",
                     ts=float(i))
        for i in range(1, wc.MAX_CHAIN_MOVES))
    # Последнее слово «трава» → требуется «а»; «арбуз» валиден
    # и не использован — доходим до проверки лимита.
    moves = moves + (wc.ChainMove(
        seq=wc.MAX_CHAIN_MOVES, user_id=2, word="трава",
        ts=float(wc.MAX_CHAIN_MOVES)),)
    full = wc.WordChainState(dictionary=st.dictionary,
                             start_word=st.start_word, moves=moves)
    r = wc.evaluate_move(full, user_id=1, text="арбуз",
                         now=float(wc.MAX_CHAIN_MOVES) + 5.0)
    assert r.reason == "move_limit"


# ------------------------------------------------------------- validate_action

def test_validate_action_chat_accept():
    cfg = _cfg()
    v = wc.validate_action(_ctx(cfg))
    assert v is not None and v.ok
    assert list(v.patch) == ["wc:m:1"]
    assert v.must_absent == ("wc:m:1",)
    assert v.finish is None
    move = v.patch["wc:m:1"]
    assert move["word"] == "дом" and move["user_id"] == 1


def test_validate_action_rejections_silent():
    cfg = _cfg()
    for text in ("лес", "арбуз", "са д", "дом!"):
        v = wc.validate_action(_ctx(cfg, text=text))
        assert v is not None and not v.ok
    # Не-chat/move kind → None (игнор).
    assert wc.validate_action(_ctx(cfg, kind="button")) is None
    assert wc.validate_action(_ctx(cfg, kind="guess")) is None


def test_validate_action_serial_chain():
    cfg = _cfg()
    actions = {}
    for uid, word, ts in ((1, "дом", 1.0), (2, "мост", 3.0),
                          (1, "трава", 5.0)):
        v = wc.validate_action(
            _ctx(cfg, actions, uid=uid, text=word, now=ts))
        assert v is not None and v.ok, word
        actions.update(v.patch)
    st = wc.state_from_config(cfg, actions)
    assert [m.word for m in st.moves] == ["дом", "мост", "трава"]
    assert st.scores == {1: 2, 2: 1}


def test_validate_action_dead_end_finish():
    # «мост» → требуется «т»; в словаре нет слов на «т».
    cfg = _cfg(words=["сад", "дом", "мост"])
    v1 = wc.validate_action(_ctx(cfg, text="дом", now=1.0))
    assert v1 is not None and v1.ok
    actions = dict(v1.patch)
    v2 = wc.validate_action(
        _ctx(cfg, actions, uid=2, text="мост", now=3.0))
    assert v2 is not None and v2.ok
    assert v2.finish == "dead_end"


# ------------------------------------------------------------- конкуренция

def test_concurrent_moves_single_seq_winner():
    """Два валидных хода с одного state дают один seq;
    must_absent гарантирует, что в actions попадёт только
    первый patch."""
    words = ["сад", "дом", "дуб", "мост"]
    st = _state(words)
    ra = wc.evaluate_move(st, user_id=1, text="дом", now=1.0)
    rb = wc.evaluate_move(st, user_id=2, text="дуб", now=1.0)
    assert ra.accepted and rb.accepted
    assert ra.move.seq == rb.move.seq == 1
    shared = set(ra.absent_keys) & set(rb.absent_keys)
    assert shared == {"wc:m:1"}
    actions = dict(ra.patch)
    assert set(rb.absent_keys) & set(actions)
    st_final = wc.state_from_config(_cfg(words), actions)
    assert [m.word for m in st_final.moves] == ["дом"]
    assert st_final.scores == {1: 1}


# ------------------------------------------------------------- итог/ничья

def _play(cfg, seq):
    """seq: [(uid, word, ts), ...] — валидные ходы подряд."""
    actions = {}
    for uid, word, ts in seq:
        v = wc.validate_action(
            _ctx(cfg, actions, uid=uid, text=word, now=ts))
        assert v is not None and v.ok, (word, v)
        actions.update(v.patch)
    return actions


def test_outcome_no_moves_no_winner():
    out = wc.compute_outcome(_cfg(), {}, {"type": "coins",
                                        "amount": 100}, time.time())
    assert out["winners"] == [] and out["reason"] == "no_winner"
    assert out["payout"] is None


def test_outcome_tie_first_to_final_max():
    # сад(д)->дом(м,u1), дом->мох(х,u2), мох->хлеб(б,u1),
    # хлеб->борт(т,u2): оба по 2 хода; u1 достиг 2-го на seq5,
    # u2 — на seq7 → победитель u1.
    cfg = _cfg()
    actions = _play(cfg, [(1, "дом", 1.0), (2, "мох", 3.0),
                          (1, "хлеб", 5.0), (2, "борт", 7.0)])
    out = wc.compute_outcome(
        cfg, actions, {"type": "coins", "amount": 100}, 10.0)
    assert out["reason"] == "time_up"
    assert out["winners"] == [1]
    assert out["payout"] == 100
    assert out["stats"]["top_score"] == 2


def test_outcome_single_winner_exactly_one_and_item_prize():
    cfg = _cfg()
    actions = _play(cfg, [(1, "дом", 1.0), (2, "мох", 3.0),
                          (1, "хлеб", 5.0)])
    out = wc.compute_outcome(
        cfg, actions, {"type": "item", "amount": 0,
                       "item_id": "x"}, 10.0)
    assert len(out["winners"]) == 1
    assert out["payout"] is None  # item-приз платится ledger'ом
    assert out["winners"] == [1]


def test_outcome_dead_end_reason():
    cfg = _cfg(words=["сад", "дом", "мост"])
    actions = _play(cfg, [(1, "дом", 1.0), (2, "мост", 3.0)])
    out = wc.compute_outcome(
        cfg, actions, {"type": "coins", "amount": 50}, 4.0)
    assert out["reason"] == "dead_end"
    assert out["winners"]  # ничья 1:1 → первый достигший max


def test_outcome_restart_rebuild():
    """После «рестарта» состояние восстанавливается только из
    config+actions — тот же outcome."""
    cfg = _cfg()
    actions = _play(cfg, [(1, "дом", 1.0), (2, "мост", 3.0),
                          (1, "трава", 5.0)])
    prize = {"type": "coins", "amount": 100}
    o1 = wc.compute_outcome(cfg, actions, prize, 10.0)
    o2 = wc.compute_outcome(dict(cfg), dict(actions), prize, 99.0)
    assert o1["winners"] == o2["winners"]
    assert o1["detail"] == o2["detail"]


# ------------------------------------------------------------- dead-end/start

def test_choose_start_never_dead_ends_immediately():
    entries = wc.bundled_entries()
    dictionary = wc.WordChainDictionary.from_entries(entries)
    for seed in range(20):
        word = wc.choose_start_word(dictionary, random.Random(seed),
                                    entries=entries)
        assert word is not None
        st = wc.WordChainState(dictionary=dictionary,
                               start_word=word)
        assert not st.is_dead_end


# ------------------------------------------------------------- public/UI

def test_public_payload_no_secrets():
    cfg = wc.make_config(
        {"type": "coins", "amount": 100}, {}, random.Random(3),
        content=None)
    assert cfg is not None
    p = wc.public_payload(cfg, now=time.time(),
                          start_ts=time.time())
    blob = str(p)
    assert "allowed_words" not in blob
    assert cfg["start_word"] in p["puzzle"]
    assert wc.chain_letter(cfg["start_word"]).upper() in \
        p["puzzle"]
    assert p["rows"] == []
    # Через spec-обёртку — то же самое.
    p2 = event_types.spec_public_payload(wc.SPEC, cfg)
    assert p2.get("puzzle") == p["puzzle"]


def test_attempt_shaped_and_reveal_result_extra():
    assert wc.attempt_shaped("дом")
    assert wc.attempt_shaped("Ёлка")
    assert not wc.attempt_shaped("дом дерево")
    assert not wc.attempt_shaped("123")
    assert not wc.attempt_shaped("")
    cfg = _cfg()
    actions = _play(cfg, [(1, "дом", 1.0), (2, "мост", 3.0)])
    out = wc.compute_outcome(cfg, actions,
                             {"type": "coins", "amount": 1}, 9.0)
    assert "Стартовое слово" in (wc.reveal(cfg) or "")
    extra = wc.result_extra(cfg, out)
    assert any("Ходов" in x for x in extra)
    assert any("Игроков" in x for x in extra)


# ------------------------------------------------------------- engine dispatch

@pytest.mark.asyncio
async def test_engine_chat_dispatch_serial_moves(monkeypatch):
    """Сквозной путь engine: chat-сообщение → validate_action
    kind='chat' → patch_actions → session.actions.

    NB: ``_is_chat_session`` в engine v1 возвращает True только
    для chat_first_correct — для serial_moves маршрутизация
    on_message пока не подключена (contract gap, см. отчёт).
    Здесь проверяется, что _handle_chat_answer сам по себе
    корректно диспатчит ЛЮБОЙ extension-спек в kind='chat'."""
    from cogs import coin_drop

    now = time.time()
    cfg = wc.make_config(
        {"type": "coins", "amount": 100}, {}, random.Random(5),
        content=None)
    assert cfg is not None
    session = coin_drop._EventSession.from_row({
        "event_id": "5ea1b001", "guild_id": 1, "channel_id": 200,
        "game_type": "word_chain",
        "prize": {"type": "coins", "amount": 100,
                  "item_id": None},
        "config": {**cfg, "started_ts": now - 1.0},
        "actions": {}, "state": "active",
        "deadline_at": datetime.now(UTC)
        + timedelta(seconds=40),
        "close_at": None, "message_id": 999})
    session.set_deadlines(now + 40, None)
    cog = coin_drop.CoinDropCog(bot=SimpleNamespace(
        loop=None, get_guild=lambda g: None))
    cog._rng = random.Random(0)
    monkeypatch.setattr(
        coin_drop.event_store, "patch_actions",
        AsyncMock(return_value=True))
    monkeypatch.setattr(cog, "_refresh_card", AsyncMock())

    # Гейт engine v1: serial_moves пока НЕ считается чат-сессией.
    assert coin_drop._is_chat_session(session) is False
    # attempt_shaped уже generic — работает для нашего spec.
    assert coin_drop._chat_attempt_shaped("word_chain", "дом")
    assert not coin_drop._chat_attempt_shaped(
        "word_chain", "не слово!")

    word = wc.chain_letter(cfg["start_word"])
    answer = next(
        w for w in cfg["allowed_words"]
        if w.startswith(word) and w != cfg["start_word"])
    msg = SimpleNamespace(
        author=SimpleNamespace(id=42, bot=False),
        content=f"  {answer}  ",
        edited_at=None,
        created_at=datetime.now(UTC),
        webhook_id=None, type=None, guild=None)
    await cog._handle_chat_answer(msg, session)
    assert any(k.startswith("wc:m:") for k in session.actions)
    move = next(v for k, v in session.actions.items()
                if k.startswith("wc:m:"))
    assert move["user_id"] == 42
    cog._refresh_card.assert_awaited()


@pytest.mark.asyncio
async def test_engine_chat_invalid_move_silent(monkeypatch):
    from cogs import coin_drop

    now = time.time()
    cfg = _cfg()
    session = coin_drop._EventSession.from_row({
        "event_id": "5ea1b002", "guild_id": 1, "channel_id": 200,
        "game_type": "word_chain",
        "prize": {"type": "coins", "amount": 1,
                  "item_id": None},
        "config": {**cfg, "started_ts": now - 1.0},
        "actions": {}, "state": "active",
        "deadline_at": datetime.now(UTC)
        + timedelta(seconds=40),
        "close_at": None, "message_id": 999})
    session.set_deadlines(now + 40, None)
    cog = coin_drop.CoinDropCog(bot=SimpleNamespace(
        loop=None, get_guild=lambda g: None))
    cog._rng = random.Random(0)
    pa = AsyncMock(return_value=True)
    monkeypatch.setattr(coin_drop.event_store, "patch_actions", pa)
    monkeypatch.setattr(cog, "_refresh_card", AsyncMock())

    msg = SimpleNamespace(
        author=SimpleNamespace(id=42, bot=False),
        content="это не слово!",
        edited_at=None,
        created_at=datetime.now(UTC),
        webhook_id=None, type=None, guild=None)
    await cog._handle_chat_answer(msg, session)
    assert session.actions == {}
    pa.assert_not_awaited()
