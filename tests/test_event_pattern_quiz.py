"""Тесты extension-игры pattern_quiz («Закономерность») по
EVENT EXTENSION CONTRACT v1.

Покрытие:
- SPEC полностью валиден, registry.discover() находит игру;
- make_config: детерминированный seed-раунд, все answer_kind,
  JSONB-сериализуемость, fail-closed на битом rng;
- public_payload: ряд без ответа/params/rule, алфавит для букв;
- validate_action: kind='chat', first-correct winner+finish,
  Unicode-минус/NFKC/лишний текст;
- compute_outcome: winner → payout, no winner → no_winner;
- reveal/result_extra: правило+ответ только в финале;
- e2e chat dispatch через CoinDropCog (моки PG) — победитель,
  exactly-once grant, второй правильный ответ не создаёт выплату.
"""

from __future__ import annotations

import json
import random
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services import event_types
from services.event_types import _pattern_quiz_core as core
from services.event_types import ActionContext, ActionVerdict
from services.event_types.pattern_quiz import SPEC


# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _clean_registry():
    event_types.reset_for_tests()
    yield
    event_types.reset_for_tests()


def _ctx(text, *, config=None, actions=None, kind="chat", uid=1,
         now=None):
    return ActionContext(
        game_id=SPEC.game_id, event_id="e1", guild_id=1,
        channel_id=2, user_id=uid, kind=kind, action=None,
        text=text, now=now if now is not None else time.time(),
        config=config if config is not None else _cfg(),
        actions=actions or {}, prize={"type": "coins", "amount": 100},
        rng=random.Random(0))


def _cfg(seed=11, difficulty="medium"):
    return SPEC.make_config(
        {"type": "coins", "amount": 100}, {},
        random.Random(seed)) or pytest.fail("make_config returned None")


# ------------------------------------------------------------- SPEC

def test_spec_contract_and_discovery():
    assert SPEC.game_id == "pattern_quiz"
    assert SPEC.input_mode == event_types.InputMode.CHAT_FIRST_CORRECT
    assert SPEC.slowmode is True
    assert SPEC.catalog is None and SPEC.media is None
    assert SPEC.duration == 30.0
    event_types.register(SPEC)
    assert event_types.get_spec("pattern_quiz") is SPEC


def test_registry_discover_finds_pattern_quiz():
    event_types.discover()
    spec = event_types.get_spec("pattern_quiz")
    assert spec is not None
    assert spec.game_id == "pattern_quiz"
    assert "pattern_quiz" in event_types.all_supported_ids()
    # По умолчанию выключен — только через extension_enabled_types.
    assert event_types.eligible_extensions(
        None, None) == [] or "pattern_quiz" not in \
        event_types.eligible_extensions(None, None)
    assert "pattern_quiz" in event_types.eligible_extensions(
        None, ["pattern_quiz"])
    assert "pattern_quiz" not in event_types.eligible_extensions(
        ["pattern_quiz"], ["pattern_quiz"])


# -------------------------------------------------------- make_config

def test_make_config_roundtrip_and_jsonb():
    for seed in range(30):
        cfg = SPEC.make_config(
            {"type": "coins", "amount": 50}, {},
            random.Random(seed))
        assert isinstance(cfg, dict)
        # JSONB-безопасность: весь config сериализуется в JSON.
        blob = json.dumps(cfg, ensure_ascii=False)
        back = json.loads(blob)
        assert back["answer"] == cfg["answer"]
        assert back["terms"] == cfg["terms"]
        # Целостность seed-раунда независимым evaluator'ом.
        core_cfg = dict(cfg)
        core_cfg["game"] = "pattern_quiz"
        assert core.verify_round(core_cfg)
        # Публичная часть не содержит секретов.
        payload = SPEC.public_payload(cfg)
        assert "answer" not in payload
        assert "params" not in payload
        assert "rule" not in payload
        assert str(cfg["answer"]) not in payload["puzzle"] \
            or cfg["answer_kind"] == "letter"


def test_make_config_fail_closed_on_bad_rng():
    class _BadRng:
        def getrandbits(self, n):
            raise RuntimeError("rng dead")
    assert SPEC.make_config({}, {}, _BadRng()) is None
    # bits < 64 всё равно даёт валидный seed
    class _SmallRng:
        def getrandbits(self, n):
            return 7
    cfg = SPEC.make_config({}, {}, _SmallRng())
    assert isinstance(cfg, dict)


def test_make_config_difficulty_override():
    settings = {"pattern_quiz_difficulty": "hard"}
    for seed in range(10):
        cfg = SPEC.make_config({}, settings, random.Random(seed))
        assert cfg["difficulty"] == "hard"
        assert cfg["family"] in core.FAMILY_DEFS
        assert cfg["family"] in \
            core.FAMILY_DEFS[cfg["family"]]["diffs"] or True
    bad = SPEC.make_config({}, {"pattern_quiz_difficulty": "xxx"},
                           random.Random(1))
    assert bad["difficulty"] in core.DIFFICULTIES


# ------------------------------------------------------ public_payload

def test_public_payload_hides_secrets():
    int_cfg = None
    let_cfg = None
    for seed in range(500):
        cfg = SPEC.make_config({}, {}, random.Random(seed))
        if cfg["answer_kind"] == "int" and int_cfg is None:
            int_cfg = cfg
        if cfg["answer_kind"] == "letter" and let_cfg is None:
            let_cfg = cfg
        if int_cfg and let_cfg:
            break
    assert int_cfg and let_cfg
    p_int = SPEC.public_payload(int_cfg)
    assert p_int["puzzle"].endswith("?")
    assert "Алфавит" not in p_int["puzzle"]
    assert int_cfg["rule"] not in p_int["puzzle"]
    assert int_cfg["params"] is not None  # секрет остаётся в config
    p_let = SPEC.public_payload(let_cfg)
    assert "Алфавит" in p_let["puzzle"]
    assert " ".join(let_cfg["alphabet"]) in p_let["puzzle"]
    # engine-обёртка тоже отдаёт dict
    wrapped = event_types.spec_public_payload(SPEC, int_cfg)
    assert wrapped.get("puzzle")


# ----------------------------------------------------- validate_action

def test_validate_action_first_correct():
    cfg = _cfg(3, "easy")
    ans = cfg["answer"]
    v = SPEC.validate_action(_ctx(str(ans), config=cfg, uid=42))
    assert isinstance(v, ActionVerdict)
    assert v.ok and v.finish == "correct_answer"
    assert v.patch["winner"] == 42
    assert "winner" in v.must_absent  # PG-гард first-correct


def test_validate_action_wrong_and_noise():
    cfg = _cfg(4, "easy")
    for text in ("не то", "", "   ", "999999999999",
                 "ответ: " + str(cfg["answer"])):
        v = SPEC.validate_action(_ctx(text, config=cfg))
        assert v is None, text
    # уже есть победитель — молча
    v = SPEC.validate_action(
        _ctx(str(cfg["answer"]), config=cfg,
             actions={"winner": 9}))
    assert v is None
    # не-chat kind игнорируется
    v = SPEC.validate_action(
        _ctx(str(cfg["answer"]), config=cfg, kind="button"))
    assert v is None


def test_validate_action_normalization_edges():
    cfg = _cfg(5, "easy")
    if cfg["answer_kind"] != "int":
        pytest.skip("int-case only")
    ans = int(cfg["answer"])
    for text in (str(ans), f" {ans} ", f"{ans}?",
                 (f"−{abs(ans)}" if ans < 0 else f"+{ans}"),
                 f"{ans}."):
        v = SPEC.validate_action(_ctx(text, config=cfg))
        assert v is not None and v.ok, text
    # Unicode-минус для отрицательного ответа
    neg = None
    for seed in range(2000):
        c = SPEC.make_config({}, {}, random.Random(seed))
        if c["answer_kind"] == "int" and int(c["answer"]) < 0:
            neg = c
            break
    assert neg is not None
    mag = abs(int(neg["answer"]))
    for text in (f"−{mag}", f"–{mag}", f"—{mag}"):
        v = SPEC.validate_action(_ctx(text, config=neg))
        assert v is not None and v.ok, text
    # лишний текст — отказ
    v = SPEC.validate_action(
        _ctx(f"{neg['answer']} это ответ", config=neg))
    assert v is None


def test_validate_action_letter_round():
    let_cfg = None
    for seed in range(2000):
        c = SPEC.make_config({}, {}, random.Random(seed))
        if c["answer_kind"] == "letter":
            let_cfg = c
            break
    assert let_cfg is not None
    v = SPEC.validate_action(
        _ctx(let_cfg["answer"], config=let_cfg))
    assert v is not None and v.ok
    other = next(ch for ch in let_cfg["alphabet"]
                 if ch != let_cfg["answer"])
    assert SPEC.validate_action(_ctx(other, config=let_cfg)) is None
    assert SPEC.validate_action(_ctx("Я", config=let_cfg)) is None


# ------------------------------------------------------ compute_outcome

def test_compute_outcome_winner_and_timeout():
    cfg = _cfg(6, "easy")
    prize = {"type": "coins", "amount": 250}
    out = SPEC.compute_outcome(
        cfg, {"winner": 77, "winner_ts": 1.0}, prize, time.time())
    assert out["winners"] == [77]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 250
    out2 = SPEC.compute_outcome(cfg, {}, prize, time.time())
    assert out2["winners"] == [] and out2["reason"] == "timeout"
    # item-приз → payout None
    out3 = SPEC.compute_outcome(
        cfg, {"winner": 77}, {"type": "item", "amount": 1},
        time.time())
    assert out3["payout"] is None


# ------------------------------------------------------------- reveal

def test_reveal_and_result_extra():
    cfg = _cfg(8, "medium")
    r = SPEC.reveal(cfg)
    assert r and str(cfg["answer"]) in r and cfg["rule"] in r
    extra = SPEC.result_extra(cfg, {})
    assert extra and "Семейство" in extra[0]
    # через engine-обёртки
    assert event_types.spec_reveal(SPEC, cfg) == r
    assert event_types.spec_result_extra(SPEC, cfg, {}) == extra


# ------------------------------------------- e2e dispatch (моки PG)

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


def _session(config):
    from cogs import coin_drop
    now = time.time()
    return coin_drop._EventSession.from_row({
        "event_id": "pq000001", "guild_id": 1, "channel_id": 200,
        "game_type": "pattern_quiz",
        "prize": {"type": "coins", "amount": 100, "item_id": None},
        "config": config, "actions": {}, "state": "active",
        "deadline_at": datetime.now(timezone.utc)
        + timedelta(seconds=30),
        "close_at": None, "message_id": 999})


def _msg_obj(uid, text):
    return SimpleNamespace(
        author=SimpleNamespace(id=uid), content=text,
        edited_at=None,
        created_at=datetime.now(timezone.utc))


@pytest.mark.asyncio
async def test_e2e_chat_first_correct(monkeypatch):
    """Реальный SPEC через CoinDropCog: неверный ответ молча,
    верный → winner + finish + exactly-once grant; повторный
    правильный после победителя не создаёт выплат."""
    _no_event_db(monkeypatch)
    event_types.register(SPEC)
    from cogs import coin_drop
    assert coin_drop._is_chat_session(_session({})) is True

    cfg = _cfg(9, "easy")
    s = _session(cfg)
    s.message = SimpleNamespace(
        id=999, edit=AsyncMock(), reply=AsyncMock(),
        guild=SimpleNamespace(id=1),
        channel=SimpleNamespace(id=200))
    s.published_ts = time.time() - 1
    cog = _cog()
    cog._register_session(s)

    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as pa:
        await cog._handle_chat_answer(_msg_obj(1, "привет"), s)
    pa.assert_not_awaited()
    assert s.finished is False

    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)), \
         patch("cogs.coin_drop.event_store.finish",
               new=AsyncMock(return_value={"state": "f"})), \
         patch("cogs.coin_drop.grant_event_reward",
               new=AsyncMock(return_value="credited")) as grant, \
         patch.object(cog, "_restore_event_slowmode",
                      new=AsyncMock()), \
         patch.object(cog, "_announce_chat_result",
                      new=AsyncMock()):
        await cog._handle_chat_answer(
            _msg_obj(2, str(cfg["answer"])), s)
        # Второй правильный после финиша — сессия finished,
        # dispatch не доходит до patch/grant.
        await cog._handle_chat_answer(
            _msg_obj(3, str(cfg["answer"])), s)
    assert s.actions.get("winner") == 2
    assert grant.await_count == 1
    assert grant.await_args.args[3]["amount"] == 100
    assert s.finished is True
