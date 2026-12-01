# -*- coding: utf-8 -*-
"""Тесты игры closest_guess по EVENT EXTENSION CONTRACT v1
(Session 23).

Покрытие: GameSpec/registry/discover, числовой ввод (форматы,
границы, точность, Decimal), private_guess — одна попытка,
must_absent-атомарность, итог по минимальной ошибке и ничьим,
no-winner, приватность public_payload/reveal, валидация
bundled-каталога (348 заданий), сквозной dispatch через
CoinDropCog (моки PG) и сериализация карточки V2.
"""
from __future__ import annotations

import json
import random
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services import event_types
from services.event_types import (
    ActionContext, InputMode, registry,
)
from services.event_types import closest_guess as cg


@pytest.fixture(autouse=True)
def _registered():
    """Модуль регистрирует SPEC при импорте; после reset_for_tests
    (другие тесты) регистрируем вручную — идемпотентно."""
    event_types.register(cg.SPEC)
    yield
    event_types.register(cg.SPEC)


@pytest.fixture(scope="module")
def catalog():
    return cg.bundled_catalog()


@pytest.fixture(scope="module")
def sample_entry(catalog):
    return catalog["entries"][0]


@pytest.fixture()
def config(sample_entry):
    return cg.make_config({}, {}, random.Random(0),
                          content=sample_entry)


def _ctx(config, uid=1, text="8000", kind="guess", now=100.0,
         actions=None):
    return ActionContext(
        game_id=cg.GAME_ID, event_id="e1", guild_id=1,
        channel_id=2, user_id=uid, kind=kind,
        action="answer" if kind == "guess" else None,
        text=text, now=now, config=config,
        actions=actions or {}, prize={"type": "coins",
                                      "amount": 100},
        rng=random.Random(0))


# ------------------------------------------------------------- registry

def test_spec_registered_and_discovered():
    spec = registry.get_spec("closest_guess")
    assert spec is cg.SPEC
    assert spec.input_mode == InputMode.PRIVATE_GUESS
    assert spec.duration == 35.0
    assert spec.catalog is not None
    assert "closest_guess" in registry.catalog_game_ids()
    # discover() после reset восстанавливает SPEC из sys.modules
    event_types.reset_for_tests()
    registry.discover()
    assert registry.get_spec("closest_guess") is cg.SPEC
    event_types.register(cg.SPEC)


def test_spec_contract_shape():
    s = cg.SPEC
    for hook in ("make_config", "public_payload",
                 "validate_action", "compute_outcome", "reveal"):
        assert getattr(s, hook) is not None
    assert s.game_id == "closest_guess"
    assert s.title == "Ближе всех"
    assert s.difficulty in ("easy", "medium", "hard")
    assert s.ui.modal_title


# ------------------------------------------------------------- parse_number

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
    assert cg.parse_number(text) == Decimal(expected)


@pytest.mark.parametrize("text", [
    "", "   ", "abc", "12abc", "км", "100 км", "1,2,3", "1.2.3",
    "1,2.3", "1.2,3", "nan", "inf", "-inf", "1e5", "1E3",
    "+-5", "--5", "1..5", "12 34", "1234 56", "1 23 456",
    ".5", "5.", "1,2345678", "0x10", "1/2", "50%",
    "1;5", str("9" * 50), None, 123, 4.5, [1],
])
def test_parse_number_invalid(text):
    assert cg.parse_number(text) is None


def test_parse_number_nfkc_digits():
    # NFKC сводит unicode-цифры к ASCII — числа остаются числами
    assert cg.parse_number("١٢٣") == Decimal("123")


def test_parse_number_max_fraction_digits():
    assert cg.parse_number("1.123456") == Decimal("1.123456")
    assert cg.parse_number("1.1234567") is None


# ------------------------------------------------------------- check_input

def test_check_input_ok(config):
    assert cg.check_input(config, "8000")["status"] == "ok"


def test_check_input_format(config):
    for bad in ["abc", "км", "1,2,3", ""]:
        assert cg.check_input(config, bad)["status"] == "format"


def test_check_input_range(config):
    assert cg.check_input(config, "1")["status"] == "range"
    assert cg.check_input(config, "99999999")["status"] == "range"


def test_check_input_boundaries(config):
    assert cg.check_input(config, config["min"])["status"] == "ok"
    assert cg.check_input(config, config["max"])["status"] == "ok"


# ------------------------------------------------------------- config/payload

def test_make_config_requires_entry():
    with pytest.raises(ValueError):
        cg.make_config({}, {}, random.Random(0), content=None)
    with pytest.raises(ValueError):
        cg.make_config({}, {}, random.Random(0),
                       content={"question": "x"})


def test_make_config_from_catalog(sample_entry, config):
    assert config["kind"] == "closest_guess"
    assert config["content_id"] == sample_entry["id"]
    assert Decimal(config["answer"]) == \
        cg.parse_number(sample_entry["answer"])
    assert config["prompt"] == sample_entry["question"]


def test_public_payload_no_leak(config, sample_entry):
    p = cg.public_payload(config)
    blob = json.dumps(p, ensure_ascii=False)
    assert config["answer"] not in blob
    assert sample_entry["answer"] not in blob
    for secret in ("explanation", "source", "as_of", "conditions"):
        assert str(sample_entry.get(secret) or "") not in blob
    assert config["prompt"] in blob
    assert config["unit"] in blob
    assert config["min"] in blob and config["max"] in blob
    # кнопка модалки присутствует
    rows = p.get("rows") or []
    flat = [b for r in rows for b in r]
    assert any(b.get("action") == "answer" for b in flat)


def test_public_payload_via_spec_wrapper(config):
    p = cg.SPEC.public_payload(config, now=1.0, start_ts=0.0)
    assert p["puzzle"] == config["prompt"]
    assert "answer" in json.dumps(
        [b.get("action") for r in p["rows"] for b in r])


def test_reveal(config):
    r = cg.SPEC.reveal(config)
    assert config["answer"] in r and config["unit"] in r


def test_result_extra_has_source(config, sample_entry):
    out = cg.SPEC.result_extra(
        config, {"winners": [], "reason": "x", "payout": None,
                 "detail": ""})
    blob = "\n".join(out)
    assert sample_entry["source"] in blob
    assert sample_entry["conditions"] in blob


# ------------------------------------------------------------- validate_action

def test_validate_accepts_once(config):
    v = cg.SPEC.validate_action(_ctx(config, text="8000"))
    assert v.ok is True
    assert v.finish is None           # игра не завершается досрочно
    key = f"guess:1"
    assert key in v.patch
    assert v.must_absent == (key,)
    assert v.ack


def test_validate_exact_hit_does_not_finish(config):
    v = cg.SPEC.validate_action(
        _ctx(config, text=config["answer"]))
    assert v.ok is True and v.finish is None


def test_validate_non_guess_kind_ignored(config):
    assert cg.SPEC.validate_action(
        _ctx(config, kind="chat")) is None
    assert cg.SPEC.validate_action(
        _ctx(config, kind="button")) is None


def test_validate_repeat_rejected(config):
    actions = {f"guess:3": "8000|1.000000"}
    v = cg.SPEC.validate_action(
        _ctx(config, uid=3, text="9000", actions=actions))
    assert v.ok is False and not v.patch


def test_validate_format_keeps_attempt(config):
    v1 = cg.SPEC.validate_action(_ctx(config, text="не число"))
    assert v1.ok is False and not v1.patch
    v2 = cg.SPEC.validate_action(_ctx(config, text="8000"))
    assert v2.ok is True


def test_validate_range_keeps_attempt(config):
    v1 = cg.SPEC.validate_action(_ctx(config, text="1"))
    assert v1.ok is False and not v1.patch
    v2 = cg.SPEC.validate_action(_ctx(config, text="8000"))
    assert v2.ok is True


def test_validate_units_rejected(config):
    for bad in ["8000 м", "8000км", "8 000 км"]:
        v = cg.SPEC.validate_action(_ctx(config, text=bad))
        assert v.ok is False


def test_validate_comma_decimal(config):
    v = cg.SPEC.validate_action(_ctx(config, text="8848,86"))
    assert v.ok is True
    assert v.patch["guess:1"].startswith("8848.86|")


def test_validate_negative_in_range():
    entry = {
        "id": "cg_phys_t1", "enabled": True,
        "category": "physics_chem", "difficulty": "easy",
        "question": "Абсолютный ноль, °C",
        "unit": "°C", "min": "-280", "max": "-265",
        "precision": 2, "answer": "-273.15",
        "explanation": "0 K", "source": "test", "as_of": "2024",
        "conditions": "test",
    }
    cfg = cg.make_config({}, {}, random.Random(0), content=entry)
    v = cg.SPEC.validate_action(_ctx(cfg, text="-273,15"))
    assert v.ok is True


# ------------------------------------------------------------- compute_outcome

def _actions(*pairs):
    """pairs: (uid, num_str, ts) → плоские скалярные значения."""
    return {f"guess:{u}": f"{n}|{t:.6f}" for u, n, t in pairs}


def test_outcome_closest_wins(config):
    correct = config["answer"]
    out = cg.SPEC.compute_outcome(
        config, _actions((1, correct, 1.0), (2, "1", 2.0)),
        {"type": "coins", "amount": 100}, 999.0)
    assert out["winners"] == [1]
    assert out["reason"] == "closest_answer"
    assert out["payout"] == 100
    assert "Верное значение" in out["detail"]


def test_outcome_nearest_not_exact(config):
    correct = Decimal(config["answer"])
    near = str(correct + Decimal("0.5"))
    out = cg.SPEC.compute_outcome(
        config, _actions((1, "1", 1.0), (2, near, 2.0)),
        {"type": "coins", "amount": 100}, 999.0)
    assert out["winners"] == [2]


def test_outcome_equal_error_earliest_wins(config):
    correct = Decimal(config["answer"])
    lo = str(correct - Decimal("10"))
    hi = str(correct + Decimal("10"))
    # uid=2 раньше по t → побеждает
    out = cg.SPEC.compute_outcome(
        config, _actions((1, hi, 5.0), (2, lo, 3.0)),
        {"type": "coins", "amount": 100}, 999.0)
    assert out["winners"] == [2]
    # меняем ts → побеждает uid=1
    out = cg.SPEC.compute_outcome(
        config, _actions((1, hi, 1.0), (2, lo, 3.0)),
        {"type": "coins", "amount": 100}, 999.0)
    assert out["winners"] == [1]


def test_outcome_same_value_earliest_wins(config):
    out = cg.SPEC.compute_outcome(
        config, _actions((1, "8000", 2.0), (2, "8000", 1.0)),
        {"type": "coins", "amount": 100}, 999.0)
    assert out["winners"] == [2]


def test_outcome_no_answers(config):
    out = cg.SPEC.compute_outcome(
        config, {}, {"type": "coins", "amount": 100}, 999.0)
    assert out["winners"] == []
    assert out["reason"] == "no_answers"
    assert out["payout"] is None


def test_outcome_ignores_malformed(config):
    acts = {
        "guess:1": "не число|1.0",
        "guess:2": "bad",
        "guess:3": "8000|notanumber",
        "other:4": "1|1.0",
        "guess:5": 12345,                      # не строка
        "guess:6": "8000|2.0",                 # единственный валидный
    }
    out = cg.SPEC.compute_outcome(
        config, acts, {"type": "coins", "amount": 100}, 999.0)
    assert out["winners"] == [6]


def test_outcome_item_prize_payout_none(config):
    out = cg.SPEC.compute_outcome(
        config, _actions((1, "8000", 1.0)),
        {"type": "item", "amount": 0, "item_id": "x"}, 999.0)
    assert out["winners"] == [1] and out["payout"] is None


def test_outcome_decimal_precision():
    entry = {
        "id": "cg_phys_t2", "enabled": True,
        "category": "physics_chem", "difficulty": "easy",
        "question": "Тест десятичной точности",
        "unit": "", "min": "0", "max": "1",
        "precision": 2, "answer": "0.3",
        "explanation": "test", "source": "test", "as_of": "2024",
        "conditions": "test",
    }
    cfg = cg.make_config({}, {}, random.Random(0), content=entry)
    # 0.1+0.2 float-проблема не возникает: Decimal
    out = cg.SPEC.compute_outcome(
        cfg, _actions((1, "0.1", 1.0), (2, "0.2", 2.0)),
        {"type": "coins", "amount": 1}, 9.0)
    assert out["winners"] == [2]  # |0.2-0.3|=0.1 < |0.1-0.3|=0.2


# ------------------------------------------------------------- каталог

def test_catalog_loads_and_valid(catalog):
    assert catalog is not None
    assert len(catalog["entries"]) >= 200
    assert cg.SPEC.catalog.validate(catalog) == []


def test_catalog_ids_unique(catalog):
    ids = [e["id"] for e in catalog["entries"]]
    assert len(ids) == len(set(ids))


def test_catalog_answer_in_range(catalog):
    for e in catalog["entries"]:
        assert cg.parse_number(e["min"]) <= \
            cg.parse_number(e["answer"]) <= \
            cg.parse_number(e["max"]), e["id"]


def test_catalog_quality_fields(catalog):
    for e in catalog["entries"]:
        assert e["unit"] and e["question"] and e["source"]
        assert e["as_of"] and e["conditions"] and e["explanation"]
        assert e["difficulty"] in cg.DIFFICULTIES


def test_catalog_difficulty_distribution(catalog):
    counts = {d: 0 for d in cg.DIFFICULTIES}
    for e in catalog["entries"]:
        counts[e["difficulty"]] += 1
    assert all(v >= 10 for v in counts.values())


def test_catalog_categories(catalog):
    cats = {e["category"] for e in catalog["entries"]}
    assert len(cats) >= 5
    # category — ключ таксона для весов/фильтров CC
    for e in catalog["entries"]:
        assert e["category"] in cg.CATEGORY_LABELS


def test_catalog_bundled_version(catalog):
    assert cg.bundled_version() == catalog["content_version"]


def test_invalid_catalog_rejected():
    bad = {"schema_version": 1, "content_version": "x",
           "locale": "ru", "game": "closest_guess",
           "entries": [{"id": "bad"}]}
    errs = cg.validate_catalog(bad)
    assert errs


def test_catalog_file_on_disk():
    p = Path(__file__).resolve().parents[1] / "content" / "events" \
        / "closest_guess.json"
    assert p.exists()
    raw = json.loads(p.read_text(encoding="utf-8"))
    assert raw["entries"] == cg.bundled_catalog()["entries"]


# ------------------------------------------------- engine dispatch (моки PG)

def _no_event_db(monkeypatch):
    from cogs import coin_drop
    monkeypatch.setattr(coin_drop.event_store, "get",
                        AsyncMock(return_value=None))

    def _fake_settle(eid, res):
        payload = res({}) if callable(res) else res
        outcome = (payload.get("outcome")
                   if isinstance(payload, dict)
                   and "outcome" in payload else payload)
        return {"event_id": eid, "state": "settling",
                "result": {"outcome": outcome}}
    monkeypatch.setattr(coin_drop.event_store, "settle",
                        AsyncMock(side_effect=_fake_settle))
    monkeypatch.setattr(coin_drop.event_store, "mark_card_edit",
                        AsyncMock())
    monkeypatch.setattr(coin_drop.event_store, "mark_started",
                        AsyncMock())
    monkeypatch.setattr(coin_drop.event_store,
                        "ensure_channel_state", AsyncMock())


def _cog():
    from cogs import coin_drop
    cog = coin_drop.CoinDropCog(bot=SimpleNamespace(
        loop=None, get_guild=lambda g: None))
    cog._content_store_obj = SimpleNamespace(
        release_event=AsyncMock(), pick=AsyncMock(return_value=None),
        ensure_schema=AsyncMock(), seed_bundled=AsyncMock())
    return cog


def _session(game, event_id="cg000001", prize=None, config=None,
             actions=None, end_in=30.0):
    from cogs import coin_drop
    now = time.time()
    return coin_drop._EventSession.from_row({
        "event_id": event_id, "guild_id": 1, "channel_id": 200,
        "game_type": game,
        "prize": prize or {"type": "coins", "amount": 100,
                           "item_id": None},
        "config": config if config is not None else
        {"started_ts": now - 1.0},
        "actions": actions or {}, "state": "active",
        "deadline_at": datetime.now(timezone.utc)
        + timedelta(seconds=end_in),
        "close_at": None, "message_id": 999})


def _interaction(uid=1):
    class _Resp:
        def __init__(self):
            self._done = False
            self.messages = []
            self.modals = []

        def is_done(self):
            return self._done

        async def defer(self, **kw):
            self._done = True

        async def send_message(self, msg, **kw):
            self.messages.append(msg)
            self._done = True

        async def send_modal(self, modal):
            self.modals.append(modal)
            self._done = True

    class _Followup:
        def __init__(self):
            self.sent = []

        async def send(self, msg=None, **kw):
            self.sent.append((msg, kw))

    return SimpleNamespace(
        guild_id=1, channel_id=200,
        user=SimpleNamespace(id=uid, bot=False,
                             mention=f"<@{uid}>",
                             display_name=f"u{uid}"),
        data={"custom_id": "se2:cg000001:answer"},
        response=_Resp(), followup=_Followup())


@pytest.mark.asyncio
async def test_modal_dispatch_real_spec(monkeypatch, config):
    """Сквозной путь: модалка → validate_action(kind='guess')
    → patch_actions с must_absent → ack; событие НЕ завершается
    (finish=None даже для точного ответа)."""
    _no_event_db(monkeypatch)
    cog = _cog()
    s = _session("closest_guess",
                 config={**config, "started_ts": time.time() - 1})
    s.message = SimpleNamespace(id=999, edit=AsyncMock(),
                                reply=AsyncMock())
    s.published_ts = time.time() - 1
    cog._register_session(s)
    i = _interaction(7)
    patch_mock = AsyncMock(return_value=True)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=patch_mock):
        await cog.handle_modal_answer(i, "cg000001",
                                      "closest_guess",
                                      config["answer"])
    assert patch_mock.await_count == 1
    args, kwargs = patch_mock.await_args
    assert args[0] == "cg000001"
    patch_body = args[1]
    assert list(patch_body) == ["guess:7"]
    assert patch_body["guess:7"].startswith(
        f"{Decimal(config['answer']).normalize()}|")
    assert kwargs.get("must_absent") == ["guess:7"] or \
        args[2] == ["guess:7"] or "must_absent" in str(
            patch_mock.await_args)
    assert s.actions.get("guess:7")
    assert s.finished is False          # точное попадание — не финиш
    assert i.followup.sent[-1][0] == "Ответ принят — ждите итог события."


@pytest.mark.asyncio
async def test_modal_second_guess_denied(monkeypatch, config):
    _no_event_db(monkeypatch)
    cog = _cog()
    key = "guess:8"
    s = _session("closest_guess",
                 config={**config, "started_ts": time.time() - 1},
                 actions={key: f"{config['answer']}|1.0"})
    s.message = SimpleNamespace(id=999, edit=AsyncMock(),
                                reply=AsyncMock())
    s.published_ts = time.time() - 1
    cog._register_session(s)
    i = _interaction(8)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as pm:
        await cog.handle_modal_answer(i, "cg000001",
                                      "closest_guess", "123")
    assert pm.await_count == 0
    assert "уже сделали" in i.followup.sent[-1][0]


@pytest.mark.asyncio
async def test_modal_invalid_format_no_patch(monkeypatch, config):
    _no_event_db(monkeypatch)
    cog = _cog()
    s = _session("closest_guess",
                 config={**config, "started_ts": time.time() - 1})
    s.message = SimpleNamespace(id=999, edit=AsyncMock(),
                                reply=AsyncMock())
    s.published_ts = time.time() - 1
    cog._register_session(s)
    i = _interaction(9)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as pm:
        await cog.handle_modal_answer(i, "cg000001",
                                      "closest_guess", "не число")
    assert pm.await_count == 0
    assert "Не понял число" in i.followup.sent[-1][0]
    assert not s.actions


def test_outcome_routing_through_engine(config):
    """coin_drop._compute_outcome маршрутизирует extension-id в
    spec.compute_outcome."""
    from cogs import coin_drop
    acts = _actions((1, config["answer"], 1.0), (2, "1", 2.0))
    out = coin_drop._compute_outcome(
        "closest_guess", config, acts,
        {"type": "coins", "amount": 100}, time.time())
    assert out["winners"] == [1]
    assert out["reason"] == "closest_answer"


def test_modal_game_and_action_allowed(config):
    from cogs import coin_drop
    assert coin_drop.CoinDropCog._modal_game("closest_guess") == \
        "closest_guess"
    assert coin_drop._action_allowed("closest_guess", "answer")
    assert not coin_drop._action_allowed("closest_guess", "evil")
    # private_guess — не чат-сессия
    from cogs import coin_drop as cd
    now = time.time()
    s = _session("closest_guess",
                 config={**config, "started_ts": now})
    assert cd._is_chat_session(s) is False


def test_card_ui_no_leak(config):
    """Сериализация активной карточки V2 не содержит ответ."""
    from cogs import coin_drop
    from services import event_card_ui
    now = time.time()
    s = _session("closest_guess",
                 config={**config, "started_ts": now})
    s.message = SimpleNamespace(id=999)
    view = event_card_ui.active_view(s, now=now)

    def texts(item, acc):
        for comp in getattr(item, "children", []) or []:
            for attr in ("content", "label"):
                c = getattr(comp, attr, None)
                if isinstance(c, str):
                    acc.append(c)
            texts(comp, acc)
        return acc

    blob = "\n".join(texts(view, []))
    assert config["prompt"] in blob
    assert config["answer"] not in blob
    assert "Ваш ответ" in blob
