"""Тесты memory_quiz — EVENT EXTENSION CONTRACT v1.

Покрытие: GameSpec/registry discovery, seeded-генератор
(10k+ прогонов), фазовый гейт show→answer, conceal-контракт,
validate_action (все ветки), compute_outcome, reveal,
attempt_shaped, приватность public_payload, restart-семантика
(фаза — чистая функция started_ts).
"""
from __future__ import annotations

import random
import time

import pytest

from services import event_types
from services.event_types import ActionContext, ActionVerdict
from services.event_types import memory_quiz as mq

START = 1_700_000_000.0
SHOW_END = START + mq.SHOW_SECONDS
DEADLINE = START + mq.DURATION


def _cfg(now_offset=0.0, seed=42, settings=None):
    """make_config + engine-аналог: started_ts ставится до
    публикации (как cfg['started_ts'] = start_ts в coin_drop)."""
    rng = random.Random(seed)
    cfg = mq.make_config({"type": "coins", "amount": 350},
                         settings or {}, rng)
    cfg["started_ts"] = START
    return cfg


def _ctx(cfg, text, *, now, user_id=777, kind="chat", actions=None):
    return ActionContext(
        game_id=mq.GAME_ID, event_id="ev1", guild_id=1,
        channel_id=2, user_id=user_id, kind=kind, action=None,
        text=text, now=now, config=cfg,
        # phase_edit_ok:* — durable-маркер успешной conceal-правки
        # (engine пишет его в actions после Discord edit); без
        # маркера ответы/выплата закрыты (fail-closed).
        actions={"phase_edit_ok:20": 1, **(actions or {})},
        prize={"type": "coins",
                                      "amount": 350},
        rng=random.Random(0))


def _answer_text(cfg):
    """Канонический ответ в «печатном» виде (lowercase +
    разделители для alnum; сырые emoji для emoji)."""
    ans = cfg["answer"]
    if cfg["style"] == "alnum":
        return " ".join(ans.lower())
    return " ".join(ans)


# ------------------------------------------------------------- spec/registry

def test_registered_and_discoverable():
    event_types.discover()
    spec = event_types.get_spec(mq.GAME_ID)
    assert spec is not None
    assert spec.game_id == "memory_quiz"
    assert spec.input_mode == event_types.InputMode.CHAT_FIRST_CORRECT
    assert spec.slowmode is True
    assert spec.duration == mq.DURATION
    assert spec.catalog is None and spec.media is None
    assert mq.SPEC is spec or mq.SPEC.game_id == spec.game_id


def test_spec_hooks_present():
    for name in ("make_config", "public_payload",
                 "validate_action", "compute_outcome", "reveal"):
        assert getattr(mq.SPEC, name) is not None, name


# ------------------------------------------------------------- генератор

def test_alphabet_no_ambiguous():
    forbidden = set("O0I1LlBGSVZUV")
    assert not (set(mq.ALNUM_ALPHABET) & forbidden)
    assert set(mq.ALNUM_ALPHABET) <= set(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ23456789")


def test_emoji_pool_valid():
    assert len(mq.EMOJI_POOL) >= 24
    assert len(set(mq.EMOJI_POOL)) == len(mq.EMOJI_POOL)
    for e in mq.EMOJI_POOL:
        assert "️" not in e and "‍" not in e
        assert len(e) == 1


def test_10000_generations():
    rng = random.Random(20261201)
    seen = set()
    counts = {"alnum": 0, "emoji": 0}
    lengths = set()
    for _ in range(10_000):
        style, tokens = mq.generate_sequence(rng, settings={})
        assert style in mq.STYLES
        assert mq.MIN_LENGTH <= len(tokens) <= mq.MAX_LENGTH
        lengths.add(len(tokens))
        counts[style] += 1
        pool = (set(mq.ALNUM_ALPHABET) if style == "alnum"
                else set(mq.EMOJI_POOL))
        for t in tokens:
            assert t in pool
        seen.add((style, tuple(tokens)))
    assert lengths == {4, 5, 6, 7, 8}
    assert counts["alnum"] > 0 and counts["emoji"] > 0
    assert len(seen) > 5_000


def test_seed_determinism():
    a = mq.make_config({}, {}, random.Random(777))
    b = mq.make_config({}, {}, random.Random(777))
    c = mq.make_config({}, {}, random.Random(778))
    assert a["sequence"] == b["sequence"]
    assert a["answer"] == b["answer"]
    assert a["sequence"] != c["sequence"]


def test_style_weights_settings():
    s = {"memory_style_weights": {"alnum": 1.0, "emoji": 0.0}}
    for seed in range(30):
        cfg = mq.make_config({}, s, random.Random(seed))
        assert cfg["style"] == "alnum"
    s = {"memory_style_weights": {"alnum": 0.0, "emoji": 1.0}}
    for seed in range(30):
        cfg = mq.make_config({}, s, random.Random(seed))
        assert cfg["style"] == "emoji"


def test_length_bounds_settings():
    s = {"memory_length_min": 6, "memory_length_max": 6}
    for seed in range(30):
        cfg = mq.make_config({}, s, random.Random(seed))
        assert cfg["length"] == 6


def test_make_config_json_safe_and_private_fields():
    import json
    cfg = mq.make_config({"type": "coins", "amount": 1},
                         {}, random.Random(1))
    json.dumps(cfg)
    assert cfg["answer_mode"] == "chat"
    assert cfg["show_seconds"] == mq.SHOW_SECONDS
    assert cfg["conceal_status"] == "pending"
    assert len(cfg["sequence"]) == cfg["length"]
    assert mq._canonical_answer(cfg["style"],
                                cfg["sequence"]) == cfg["answer"]


# ------------------------------------------------------------- нормализация

def test_normalize_separators_and_case():
    assert mq.normalize_answer("k 7-q 2", "alnum") == "K7Q2"
    assert mq.normalize_answer(" K.7, Q;2! ", "alnum") == "K7Q2"
    assert mq.normalize_answer("Ｋ７Ｑ２", "alnum") == "K7Q2"


def test_cyrillic_homoglyph_rejected():
    assert mq.normalize_answer("К7Q2", "alnum") != "K7Q2"
    # normalize keeps Cyrillic К — canonical is Latin K
    assert mq.normalize_answer("К7Q2", "alnum") == "К7Q2"


def test_emoji_normalize():
    assert mq.normalize_answer("😀 🎯", "emoji") == "😀🎯"
    assert mq.normalize_answer("😀️🎯️", "emoji") == "😀🎯"


# ------------------------------------------------------------- фазы/public_payload

def test_phase_boundaries_conceal_plus_retry():
    cfg = _cfg()
    bounds = mq.phase_boundaries(cfg)
    assert bounds[0] == mq.SHOW_SECONDS
    assert len(bounds) == 2  # conceal + один retry, не per-second
    assert all(b < mq.DURATION for b in bounds)


def test_public_payload_show_phase():
    cfg = _cfg()
    p = mq.public_payload(cfg, now=START + 1.0, start_ts=START)
    assert mq.display_sequence(cfg) in p["puzzle"]
    assert "❓" not in p["puzzle"]
    assert p.get("hide_rule") is False


def test_public_payload_answer_phase_hides():
    cfg = _cfg()
    p = mq.public_payload(cfg, now=SHOW_END + 0.01, start_ts=START)
    blob = str(p)
    assert mq.display_sequence(cfg) not in blob
    assert cfg["answer"] not in blob
    assert "❓" in p["puzzle"]
    for k in ("answer", "accepted", "sequence", "source_refs"):
        assert k not in p


def test_public_payload_never_resows_after_show_until():
    """После show_until последовательность не показывается
    повторно — ни в answer-фазе, ни после дедлайна, ни при
    рестарте (now — просто поздний timestamp)."""
    cfg = _cfg()
    for now in (SHOW_END, SHOW_END + 10, DEADLINE, DEADLINE + 999):
        p = mq.public_payload(cfg, now=now, start_ts=START)
        assert mq.display_sequence(cfg) not in str(p), now


def test_public_payload_fail_closed_without_anchor():
    """Нет start_ts/started_ts → conceal (не показываем
    последовательность наугад)."""
    cfg = mq.make_config({}, {}, random.Random(5))
    p = mq.public_payload(cfg, now=123.0, start_ts=None)
    assert mq.display_sequence(cfg) not in str(p)


def test_restart_during_answer_phase_reconceals():
    """Рестарт в answer-фазе: карточка рендерится скрытым
    payload (started_ts сохранён в config → фаза по времени)."""
    cfg = _cfg()
    # имитация восстановления: config перечитан из JSONB
    import json
    cfg2 = json.loads(json.dumps(cfg))
    p = mq.public_payload(cfg2, now=SHOW_END + 3.0,
                          start_ts=cfg2["started_ts"])
    assert "❓" in p["puzzle"]


def test_reveal_only_after_finish():
    cfg = _cfg()
    assert mq.reveal(cfg) == mq.display_sequence(cfg)


# ------------------------------------------------------------- validate_action

def _verdict(cfg, text, now):
    return mq.validate_action(_ctx(cfg, text, now=now))


def test_validate_rejects_during_show():
    cfg = _cfg()
    text = _answer_text(cfg)
    for now in (START, START + 1.0, SHOW_END - 0.001):
        assert _verdict(cfg, text, now) is None, now


def test_validate_rejects_wrong_and_malformed():
    cfg = _cfg()
    now = SHOW_END + 1.0
    for text in ("", "   ", "wrong", "x" * 500, None):
        assert _verdict(cfg, text, now) is None, text


def test_validate_accepts_correct_in_answer_phase():
    cfg = _cfg()
    now = SHOW_END + 0.5
    v = _verdict(cfg, _answer_text(cfg), now)
    assert isinstance(v, ActionVerdict) and v.ok
    assert v.finish == "correct_answer"
    assert v.patch["winner"] == 777
    assert "winner" in v.must_absent


def test_validate_rejects_when_winner_exists():
    cfg = _cfg()
    ctx = _ctx(cfg, _answer_text(cfg), now=SHOW_END + 1,
               actions={"winner": 1})
    assert mq.validate_action(ctx) is None


def test_validate_rejects_non_chat_kind():
    cfg = _cfg()
    ctx = _ctx(cfg, _answer_text(cfg), now=SHOW_END + 1,
               kind="button")
    assert mq.validate_action(ctx) is None


def test_validate_rejects_conceal_failed():
    cfg = _cfg()
    cfg["conceal_status"] = "failed"
    assert _verdict(cfg, _answer_text(cfg),
                    SHOW_END + 1) is None
    cfg2 = _cfg()
    ctx = _ctx(cfg2, _answer_text(cfg2), now=SHOW_END + 1,
               actions={"conceal_failed": 1})
    assert mq.validate_action(ctx) is None


def test_validate_rejects_without_started_ts():
    cfg = mq.make_config({}, {}, random.Random(3))
    # started_ts отсутствует → fail-closed
    assert _verdict(cfg, "anything", SHOW_END + 1) is None


def test_answer_normalization_strictness():
    cfg = _cfg()
    now = SHOW_END + 1
    if cfg["style"] == "alnum":
        ans = cfg["answer"]
        assert _verdict(cfg, ans[::-1], now) is None  # порядок важен
        assert _verdict(cfg, ans[:-1], now) is None   # пропуск
        assert _verdict(cfg, ans + "X", now) is None  # лишний символ
        assert _verdict(cfg, ans.lower(), now) is not None
    else:
        ans = "".join(cfg["sequence"])
        assert _verdict(cfg, " ".join(reversed(cfg["sequence"])),
                        now) is None
        assert _verdict(cfg, ans + "😀", now) is None


# ------------------------------------------------------------- outcome

def test_compute_outcome_winner_and_prize():
    cfg = _cfg()
    out = mq.compute_outcome(cfg, {"winner": 42, "phase_edit_ok:20": 1},
                             {"type": "coins", "amount": 350},
                             SHOW_END + 5)
    assert out["winners"] == [42]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 350


def test_compute_outcome_no_winner():
    cfg = _cfg()
    out = mq.compute_outcome(cfg, {"phase_edit_ok:20": 1},
                             {"type": "coins",
                                       "amount": 350}, SHOW_END + 5)
    assert out["winners"] == [] and out["reason"] == "no_winner"


def test_compute_outcome_conceal_failed():
    cfg = _cfg()
    out = mq.compute_outcome(cfg, {"winner": 42, "conceal_failed": 1},
                             {"type": "coins", "amount": 350},
                             SHOW_END + 5)
    assert out["winners"] == []
    assert out["reason"] == "conceal_failed"
    assert out["payout"] is None


def test_compute_outcome_payout_blocked_until_conceal_done():
    """KNOWN_DEFECTS: payout blocked unless conceal done.
    Winner в actions + settle во время show-фазы (now < show_until)
    → conceal_pending, без выплаты."""
    cfg = _cfg()
    out = mq.compute_outcome(cfg, {"winner": 42},
                             {"type": "coins", "amount": 350},
                             START + 2.0)  # ещё show-фаза
    assert out["winners"] == []
    assert out["reason"] == "conceal_pending"
    assert out["payout"] is None
    # Конец answer-фазы → conceal 'done' → выплата проходит.
    out2 = mq.compute_outcome(cfg, {"winner": 42, "phase_edit_ok:20": 1},
                              {"type": "coins", "amount": 350},
                              SHOW_END + 5)
    assert out2["winners"] == [42] and out2["payout"] == 350


def test_conceal_status_effective_transitions():
    cfg = _cfg()
    assert mq.conceal_status_effective(cfg, START + 1) == "pending"
    assert mq.conceal_status_effective(
        cfg, SHOW_END + 0.1, actions={"phase_edit_ok:20": 1})         == "done"
    # Без маркера успешной правки — conceal НЕ подтверждён.
    assert mq.conceal_status_effective(
        cfg, SHOW_END + 0.1) == "pending"
    failed = dict(cfg)
    failed["conceal_status"] = "failed"
    assert mq.conceal_status_effective(
        failed, SHOW_END + 0.1) == "failed"
    assert mq.conceal_status_effective(
        cfg, SHOW_END + 0.1, actions={"conceal_failed": 1}) \
        == "failed"


def test_compute_outcome_item_prize():
    cfg = _cfg()
    out = mq.compute_outcome(cfg, {"winner": 7, "phase_edit_ok:20": 1},
                             {"type": "item"}, SHOW_END + 5)
    assert out["winners"] == [7] and out["payout"] is None


def test_answers_open_helper():
    cfg = _cfg()
    assert not mq.answers_open(cfg, START + 1)
    assert mq.answers_open(cfg, SHOW_END + 0.1,
                           actions={"phase_edit_ok:20": 1})
    assert not mq.answers_open(cfg, START + 1,
                               actions={"conceal_failed": 1})


# ------------------------------------------------------------- misc hooks

def test_attempt_shaped():
    assert mq.attempt_shaped("K7Q2")
    assert mq.attempt_shaped("k 7 - q 2")
    assert mq.attempt_shaped("😀🎯🔥")
    assert not mq.attempt_shaped("")
    assert not mq.attempt_shaped("x" * 500)
    assert not mq.attempt_shaped("!!! ???")
    # Узкая эвристика (KNOWN_DEFECTS): обычная реплика — не попытка
    assert not mq.attempt_shaped(
        "всем привет как дела что нового сегодня")
    assert not mq.attempt_shaped("K" * 20)


def test_result_extra_and_fingerprint():
    cfg = _cfg()
    extra = mq.result_extra(cfg, {})
    assert any("Длина" in x for x in extra)
    fp = mq.seed_fingerprint(cfg)
    assert len(fp) == 64
    assert fp == mq.seed_fingerprint(dict(cfg))


def test_evaluate_determinism_across_styles():
    """Для обоих стилей seeded-генератор даёт валидные ответы."""
    for seed in range(60):
        rng = random.Random(seed)
        cfg = mq.make_config({}, {"memory_style_weights":
                                  {"alnum": 0.5, "emoji": 0.5}}, rng)
        cfg["started_ts"] = START
        v = _verdict(cfg, _answer_text(cfg), SHOW_END + 1)
        assert v is not None and v.ok, (seed, cfg["style"])
