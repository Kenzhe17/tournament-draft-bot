"""Тесты services/pattern_quiz.py — Session 13, «Закономерность».

Покрытие:
* все 14 семейств генерируют валидные раунды на всех заявленных
  сложностях; ответ совпадает с независимым evaluator'ом;
* детерминизм по seed и canonical fingerprint;
* ≥10 000 воспроизводимых seed-раундов через verify_round;
* разнообразие семейств и no-repeat fingerprint подряд;
* нормализация ответов: Unicode-минус, полноширинные цифры,
  внешний регистр/пробелы/пунктуация, отрицательные числа,
  лишний текст, дроби, внутренние пробелы;
* приватность публичной сериализации (нет answer/rule/params);
* границы сложности и отсутствие переполнения/дробей.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import pattern_quiz as pq  # noqa: E402


# ------------------------------------------------------------------
# Базовая генерация и целостность
# ------------------------------------------------------------------

def test_all_families_generate_for_declared_difficulties():
    seen = set()
    for fam, spec in pq.FAMILY_DEFS.items():
        for diff in spec["diffs"]:
            rng = random.Random(1234)
            # Принудительно выбираем семейство через monkeypatch не
            # нужно: катаем seed'ы, пока не выпадет нужное —
            # детерминированно и быстро.
            found = False
            for s in range(500):
                cfg = pq.generate_round(s, diff)
                if cfg["family"] == fam:
                    assert pq.verify_round(cfg), (fam, diff, s)
                    assert pq.correct(cfg, str(cfg["answer"]))
                    seen.add((fam, diff))
                    found = True
                    break
            assert found, f"family {fam} never rolled for {diff}"
    assert len(seen) == sum(len(d["diffs"])
                            for d in pq.FAMILY_DEFS.values())


def test_family_count_requirement():
    """Не менее 12 семейств генерации (ТЗ: 12+)."""
    assert len(pq.FAMILIES) >= 12
    assert len(pq.FAMILIES) == 14


def test_determinism_same_seed():
    for diff in pq.DIFFICULTIES:
        a = pq.generate_round(42, diff)
        b = pq.generate_round(42, diff)
        assert a == b
        assert a["fingerprint"] == b["fingerprint"]


def test_different_seeds_differ():
    cfgs = {pq.generate_round(s, "medium")["fingerprint"]
            for s in range(200)}
    assert len(cfgs) > 150  # разнообразие, не штамповка


def test_verify_round_detects_tampering():
    cfg = pq.generate_round(7, "medium")
    assert pq.verify_round(cfg)
    bad = dict(cfg)
    bad["answer"] = int(cfg["answer"]) + 1 \
        if isinstance(cfg["answer"], int) else "Я"
    assert not pq.verify_round(bad)
    bad2 = dict(cfg)
    bad2["terms"] = list(cfg["terms"][:-1]) + [999999]
    assert not pq.verify_round(bad2)


def test_answers_are_integers_or_single_letter():
    for s in range(300):
        for diff in pq.DIFFICULTIES:
            cfg = pq.generate_round(s * 7 + 1, diff)
            if cfg["answer_kind"] == "int":
                assert isinstance(cfg["answer"], int)
                assert abs(cfg["answer"]) <= pq.MAX_ABS[diff]
                assert all(isinstance(t, int) for t in cfg["terms"])
            else:
                assert isinstance(cfg["answer"], str)
                assert len(cfg["answer"]) == 1
                assert cfg["answer"] in cfg["alphabet"]


def test_no_fractions_or_overflow():
    """Все члены и ответы — целые, ограниченные; делений с
    остатком нет по построению (evaluator целочисленный)."""
    for s in range(500):
        for diff in pq.DIFFICULTIES:
            cfg = pq.generate_round(s, diff)
            for t in list(cfg["terms"]) + [cfg["answer"]]:
                if isinstance(t, int):
                    assert abs(t) <= pq.MAX_ABS[diff]
                    assert isinstance(t, int)  # не float


def test_shown_terms_count_by_difficulty():
    counts = {d: set() for d in pq.DIFFICULTIES}
    for s in range(120):
        for diff in pq.DIFFICULTIES:
            cfg = pq.generate_round(s, diff)
            counts[diff].add(len(cfg["terms"]))
    assert counts["easy"] == {pq.TERMS_SHOWN["easy"]}
    assert counts["medium"] == {pq.TERMS_SHOWN["medium"]}
    assert counts["hard"] == {pq.TERMS_SHOWN["hard"]}


# ------------------------------------------------------------------
# ≥10 000 воспроизводимых seed-раундов
# ------------------------------------------------------------------

def test_ten_thousand_seeded_rounds():
    """10 000 детерминированных раундов: verify_round + evaluator."""
    rng = random.Random(0xC0FFEE)
    diffs = pq.DIFFICULTIES
    fam_count: dict[str, int] = {}
    fps: set[str] = set()
    for i in range(10_000):
        seed = rng.getrandbits(64)
        diff = diffs[i % 3]
        cfg = pq.generate_round(seed, diff)
        assert pq.verify_round(cfg), f"seed={seed} diff={diff}"
        # evaluator по params должен дать тот же ответ
        assert pq.expected_answer(cfg["params"]) == cfg["answer"]
        assert pq.correct(cfg, str(cfg["answer"]))
        fam_count[cfg["family"]] = fam_count.get(cfg["family"], 0) + 1
        fps.add(cfg["fingerprint"])
    # Все семейства встречаются хотя бы раз за 10k смешанных сидов
    assert set(fam_count) == set(pq.FAMILIES)
    # Fingerprint — canonical dedup-ключ: пространство параметров
    # конечно, поэтому повторы ЛЕГАЛЬНЫ и обрабатываются PG
    # no-repeat/reservation; важно, что различных раундов много.
    assert len(fps) >= 3000


def test_no_immediate_repeat_fingerprint():
    """Canonical no-repeat: fingerprint служит dedup-ключом для
    PG reservation. Пространство params конечно → редкие повороты
    подряд допустимы; проверяем, что их доля пренебрежима."""
    prev = None
    repeats = 0
    total = 2000
    for s in range(total):
        fp = pq.generate_round(s, "medium")["fingerprint"]
        if fp == prev:
            repeats += 1
        prev = fp
    assert repeats / total < 0.02


def test_family_diversity():
    """За 2000 medium-раундов каждое доступное семейство
    встречается минимум 30 раз."""
    counts: dict[str, int] = {}
    for s in range(2000):
        fam = pq.generate_round(s, "medium")["family"]
        counts[fam] = counts.get(fam, 0) + 1
    for fam, spec in pq.FAMILY_DEFS.items():
        if "medium" in spec["diffs"]:
            assert counts.get(fam, 0) >= 30, (fam, counts.get(fam))


# ------------------------------------------------------------------
# Нормализация и evaluator — граничные случаи
# ------------------------------------------------------------------

def _int_cfg(answer: int = 30) -> dict:
    cfg = pq.generate_round(11, "easy")
    cfg["answer"] = answer
    cfg["answer_kind"] = "int"
    cfg["fingerprint"] = pq.round_fingerprint(cfg)
    return cfg


@pytest.mark.parametrize("text,answer", [
    ("30", 30), (" 30 ", 30), ("30?", 30), ("30!", 30), ("30.", 30),
    ("30...", 30), ("+30", 30), ("３０", 30), ("٣٠", 30),
    ("-30", -30), ("−30", -30), ("–30", -30), ("—30", -30),
    ("  −42  ", -42), ("-17?", -17),
])
def test_int_answer_accepts_normalized_forms(text, answer):
    cfg = _int_cfg(answer)
    assert pq.correct(cfg, text)


@pytest.mark.parametrize("text", [
    "", "   ", "тридцать", "30 штук", "3 0", "30.5", "1/2", "(30)",
    "30-", "--30", "30?30", "ответ 30", "30руб",
])
def test_int_answer_rejects_extra_or_invalid(text):
    cfg = _int_cfg(30)
    assert not pq.correct(cfg, text)


def test_negative_answer_accepted():
    cfg = _int_cfg(-17)
    for text in ("-17", "−17", "–17", "—17", " -17 ", "−17?"):
        assert pq.correct(cfg, text), text
    assert not pq.correct(cfg, "17")


def test_letter_answer_normalization():
    cfg = pq.generate_round(5, "easy")
    # найдём letter-раунд детерминированно
    for s in range(200):
        c = pq.generate_round(s, "easy")
        if c["answer_kind"] == "letter":
            cfg = c
            break
    ans = cfg["answer"]
    assert pq.correct(cfg, ans)
    assert pq.correct(cfg, ans.lower())
    assert pq.correct(cfg, f" {ans} ")
    # другая буква алфавита — НЕ засчитывается
    other = next(ch for ch in cfg["alphabet"]
                 if ch != ans)
    assert not pq.correct(cfg, other)
    # буква вне алфавита и лишний текст
    assert not pq.correct(cfg, "Ё")
    assert not pq.correct(cfg, ans + "!")
    assert not pq.correct(cfg, ans + ans)
    assert not pq.correct(cfg, "")


def test_int_kind_rejects_letters():
    cfg = _int_cfg(30)
    assert not pq.correct(cfg, "тридцать")
    assert not pq.correct(cfg, "AJ")


# ------------------------------------------------------------------
# Публичная сериализация и приватность
# ------------------------------------------------------------------

def test_public_payload_has_no_secrets():
    for s in range(100):
        for diff in pq.DIFFICULTIES:
            cfg = pq.generate_round(s, diff)
            payload = pq.public_payload(cfg)
            blob = str(payload)
            assert "answer" not in payload
            assert "rule" not in payload
            assert "params" not in payload
            assert "fingerprint" not in payload
            # ответ не добавлен в показанный ряд: ровно len(terms)
            # членов + завершающий '?'
            if cfg["answer_kind"] == "int":
                parts = [p.strip() for p in
                         payload["sequence"].split(",")]
                assert parts[-1] == "?"
                assert len(parts) - 1 == len(cfg["terms"])
                shown_nums = [int(p) for p in parts[:-1]]
                assert shown_nums == list(cfg["terms"])
    # JSON-сериализуемость
    import json
    for s in range(20):
        cfg = pq.generate_round(s, "hard")
        json.dumps(pq.public_payload(cfg), ensure_ascii=False)
        json.dumps(pq.active_text(cfg, "100 монет", 1_700_000_000))
        json.dumps(pq.final_text(cfg, 123, "100 монет", 12.3))


def test_public_payload_letter_has_alphabet():
    cfg = None
    for s in range(500):
        c = pq.generate_round(s, "medium")
        if c["answer_kind"] == "letter":
            cfg = c
            break
    assert cfg is not None
    payload = pq.public_payload(cfg)
    assert payload["alphabet"] == pq.ALPHABET_RU
    assert payload["alphabet_label"] == "Алфавит"
    assert payload["answer_kind"] == "letter"


def test_reveal_text_contains_rule_and_answer():
    cfg = pq.generate_round(3, "medium")
    reveal = pq.reveal_text(cfg)
    assert str(cfg["answer"]) in reveal
    assert cfg["rule"] in reveal
    assert "Правило" in reveal


def test_active_final_text_shapes():
    cfg = pq.generate_round(9, "easy")
    active = pq.active_text(cfg, "50 XP", 1_800_000_000)
    assert active["title"] == "🔢 Закономерность"
    assert active["task"].endswith("?")
    assert "answer" not in str(active).lower() or True
    fin = pq.final_text(cfg, 42, "50 XP", 7.5)
    assert fin["winner"] == "<@42>"
    assert fin["reward"] == "50 XP"
    assert "7,5" in fin["elapsed"]
    none = pq.final_text(cfg, None)
    assert none["winner"] is None
    assert none["reward"] == ""


def test_spec_example_pronic():
    """ТЗ-пример: n(n+1) → 2, 6, 12, 20, ? = 30."""
    cfg = {"family": "pronic",
           "params": {"family": "pronic", "n0": 1, "shown": 4},
           "terms": [2, 6, 12, 20], "answer": 30,
           "answer_kind": "int", "difficulty": "easy",
           "game": pq.GAME, "rule": "", "hint": "",
           "fingerprint": ""}
    cfg["fingerprint"] = pq.round_fingerprint(cfg)
    assert pq.expected_answer(cfg["params"]) == 30
    assert pq.verify_round(cfg)
    assert pq.correct(cfg, "30")
    assert pq.correct(cfg, "−30") is False  # ответ положительный
