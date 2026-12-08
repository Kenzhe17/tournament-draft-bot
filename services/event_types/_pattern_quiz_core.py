"""«Закономерность» (pattern_quiz) — процедурная логическая игра.

Autonomous module prepared by Session 13 ahead of the foundation contract.
Integration into the shared engine (GAME_DEFS / chat-answer dispatch /
card UI / event_content store) is intentionally NOT done here — it
requires the agreed foundation API (see handoff / contract request).

Дизайн под будущий контракт:

* ``generate_round(seed, difficulty)`` — детерминированный генератор.
  Один и тот же ``seed`` всегда даёт одинаковый раунд (pure function,
  без I/O, без глобального состояния). ``seed`` может быть int/str —
  внутри ``random.Random(seed)``.
* Раунд — чистая функция от явно заданного класса правила
  (``family``). Для каждого семейства ответ однозначен: независимый
  evaluator ``expected_answer(params)`` пересчитывает ответ ТОЛЬКО из
  сохранённых параметров правила, не из показанного ряда, а
  ``verify_round`` сверяет params-ряд с ``config['terms']`` и
  ``config['answer']``.
* Ответ — всегда целое число (``answer_kind='int'``) либо одна буква
  явно заданного алфавита (``answer_kind='letter'``). Дробей,
  переполнения и невалидных делений нет: все семейства целочисленные,
  |значения| ограничены по сложности.
* Публичная сериализация ``public_payload`` НЕ содержит ``answer``,
  ``rule``, ``params`` — только ряд, вид ответа, алфавит (для
  буквенных) и текстовое описание класса правила
  (``rule_class_hint``).
* ``correct(config, text)`` — чистый evaluator: нормализация
  (NFKC/casefold, Unicode-минусы → '-', внешние пробелы, один
  завершающий блок ?!.,;:) и строгое сравнение. Лишний текст,
  внутренние пробелы в числе, дроби и буквы-не-из-алфавита
  отклоняются. Никакого fuzzy/substring.
* ``reveal_text(config)`` — правило и ответ ПОСЛЕ завершения.
* ``active_text`` / ``final_text`` — presentation helpers в стиле
  services/plot_guess.py; награда подставляется только из
  settlement-результата.

Предполагаемая интеграция (для foundation/agent 24):
    GAME_DEFS['pattern_quiz'] = {'title': TITLE, 'duration': 30,
                                 'kind': 'chat_answer'}
    make_config → generate_round(seed из PG reservation, difficulty)
    chat dispatch → correct(config, message.content)
    compute_outcome → ветка correct_answer как у history_kz
    публичная карточка → public_payload + active_text
    финальная карточка → final_text с reveal_text
    disabled_types/type_weights работают штатно; тип по умолчанию
    выключен до rollout.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import unicodedata
from typing import Any, Callable

GAME = "pattern_quiz"
TITLE = "Закономерность"
DURATION = 30
SLOWMODE = 5
DIFFICULTIES = ("easy", "medium", "hard")
ANSWER_KINDS = ("int", "letter")

# Показано членов ряда + 1 скрытый ответ.
TERMS_SHOWN = {"easy": 4, "medium": 5, "hard": 6}
# Верхняя граница модуля значений по сложности (защита от переполнения).
MAX_ABS = {"easy": 10_000, "medium": 100_000, "hard": 1_000_000}

# Явно заданные алфавиты для буквенных рядов. Алфавит всегда
# показывается игрокам в публичном payload — неоднозначности нет.
ALPHABET_RU = "АБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ"  # без Ё, 32 буквы
ALPHABET_EN = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

DASHES = str.maketrans({"−": "-", "–": "-", "—": "-", "‑": "-",
                        "‐": "-"})
_TRAIL_PUNCT = ".?!…,;:"


# ------------------------------------------------------------------
# Нормализация и evaluator (чистые функции)
# ------------------------------------------------------------------

def normalize_int(text: Any) -> str | None:
    """Нормализовать ответ-число. Возвращает строку '[+-]?\\d+' или None.

    NFKC сводит полноширинные цифры к ASCII, Unicode-минусы
    и тире → '-', casefold. Снимаются только внешние пробелы и один
    завершающий блок пунктуации ?!.,;:. Внутренние пробелы,
    слова, дроби, скобки и любой другой текст → None.
    """
    if not isinstance(text, str):
        return None
    s = unicodedata.normalize("NFKC", text).casefold().strip()
    s = s.translate(DASHES).strip()
    while s and s[-1] in _TRAIL_PUNCT:
        s = s[:-1].rstrip()
    if not re.fullmatch(r"[+-]?\d+", s):
        return None
    return s


def normalize_letter(text: Any) -> str | None:
    """Нормализовать ответ-букву: одна буква после NFKC/casefold."""
    if not isinstance(text, str):
        return None
    s = unicodedata.normalize("NFKC", text).casefold().strip()
    s = s.translate(DASHES)
    if len(s) == 1 and s.isalpha():
        return s
    return None


def correct(config: dict[str, Any], text: str) -> bool:
    """Серверная проверка ответа. Чистая функция: только config + text.

    Для answer_kind='letter' буква должна быть ровно ответом раунда
    (сравнение после casefold) и входить в алфавит раунда.
    """
    answer = config.get("answer")
    if answer is None:
        return False
    if config.get("answer_kind", "int") == "letter":
        n = normalize_letter(text)
        if n is None:
            return False
        alphabet = str(config.get("alphabet") or "")
        if n not in alphabet.casefold():
            return False
        return n == str(answer).casefold()
    n = normalize_int(text)
    return n is not None and int(n) == int(answer)


# ------------------------------------------------------------------
# Генераторы семейств. Каждый возвращает dict:
#   terms  — показанные члены ряда (int или однобуквенные str)
#   answer — следующий член (int или str)
#   params — параметры правила для независимого evaluator'а;
#            params['family'] и params['shown'] проставляются
#            в generate_round для всех семейств
#   rule   — текст правила для reveal (содержит params, приватно)
#   hint   — публичная подсказка класса правила (ответ не раскрывает)
#   alphabet — только для буквенных семейств
# ------------------------------------------------------------------

def _bound(diff: str) -> int:
    return MAX_ABS[diff]


def _ok_int(v: int, diff: str) -> bool:
    return isinstance(v, int) and abs(v) <= _bound(diff)


def _retry(rng: random.Random, fn: Callable[[], dict | None],
           tries: int = 300) -> dict:
    for _ in range(tries):
        r = fn()
        if r is not None:
            return r
    raise RuntimeError("pattern_quiz: generator exhausted retries")


def _shown(diff: str) -> int:
    return TERMS_SHOWN[diff]


def _gen_arith(rng: random.Random, diff: str) -> dict | None:
    k = _shown(diff)
    if diff == "easy":
        a = rng.randint(1, 20)
        d = rng.choice([-1, 1]) * rng.randint(1, 9)
    elif diff == "medium":
        a = rng.randint(-50, 99)
        d = rng.choice([-1, 1]) * rng.randint(1, 30)
    else:
        a = rng.randint(-500, 500)
        d = rng.choice([-1, 1]) * rng.randint(1, 150)
    terms = [a + d * i for i in range(k)]
    ans = a + d * k
    if not all(_ok_int(t, diff) for t in terms + [ans]):
        return None
    step = "больше" if d > 0 else "меньше"
    return {
        "terms": terms, "answer": ans,
        "params": {"a": a, "d": d},
        "rule": f"арифметическая прогрессия: первый член {a}, "
                f"разность {d} (каждый следующий на {abs(d)} {step})",
        "hint": "Каждый следующий член ряда получается из "
                "предыдущего прибавлением одного и того же числа.",
    }


def _gen_geom(rng: random.Random, diff: str) -> dict | None:
    k = _shown(diff)
    if diff == "easy":
        a = rng.randint(1, 5)
        r = rng.choice([2, 3])
    elif diff == "medium":
        a = rng.randint(1, 9)
        r = rng.choice([2, 3, 4])
    else:
        a = rng.randint(1, 6)
        r = rng.choice([-3, -2, 2, 3, 4])
    terms = []
    v = a
    for _ in range(k):
        terms.append(v)
        v *= r
    ans = v
    if not all(_ok_int(t, diff) for t in terms + [ans]):
        return None
    how = ("умножением на одно и то же положительное число"
           if r > 0 else "умножением на одно и то же "
           "отрицательное число")
    return {
        "terms": terms, "answer": ans,
        "params": {"a": a, "r": r},
        "rule": f"геометрическая прогрессия: первый член {a}, "
                f"каждый следующий = предыдущий × {r}",
        "hint": f"Каждый следующий член ряда получается {how}.",
    }


def _gen_squares(rng: random.Random, diff: str) -> dict | None:
    k = _shown(diff)
    if diff == "easy":
        n0, step = rng.randint(0, 2), 1
    elif diff == "medium":
        n0, step = rng.randint(0, 6), rng.choice([1, 2])
    else:
        n0, step = rng.randint(0, 12), rng.choice([1, 2, 3])
    terms = [(n0 + step * i) ** 2 for i in range(k)]
    ans = (n0 + step * k) ** 2
    if not all(_ok_int(t, diff) for t in terms + [ans]):
        return None
    if step == 1:
        rule = (f"квадраты последовательных натуральных чисел, "
                f"начиная с {n0}: {n0}², {n0 + 1}², …")
        hint = "Каждый член ряда — квадрат целого числа."
    else:
        rule = (f"квадраты чисел {n0}, {n0 + step}, "
                f"{n0 + 2 * step}, … (арифметическая прогрессия "
                f"оснований с шагом {step})")
        hint = ("Каждый член ряда — квадрат целого числа, "
                "причём основания идут с постоянным шагом.")
    return {"terms": terms, "answer": ans,
            "params": {"n0": n0, "step": step},
            "rule": rule, "hint": hint}


def _gen_cubes(rng: random.Random, diff: str) -> dict | None:
    k = _shown(diff)
    if diff == "easy":
        n0 = rng.randint(0, 3)
    elif diff == "medium":
        n0 = rng.randint(0, 6)
    else:
        n0 = rng.randint(0, 10)
    terms = [(n0 + i) ** 3 for i in range(k)]
    ans = (n0 + k) ** 3
    if not all(_ok_int(t, diff) for t in terms + [ans]):
        return None
    return {"terms": terms, "answer": ans,
            "params": {"n0": n0},
            "rule": f"кубы последовательных натуральных чисел, "
                    f"начиная с {n0}: {n0}³, {n0 + 1}³, …",
            "hint": "Каждый член ряда — куб целого числа."}


def _gen_triangular(rng: random.Random, diff: str) -> dict | None:
    k = _shown(diff)
    if diff == "easy":
        n0 = rng.randint(0, 3)
    elif diff == "medium":
        n0 = rng.randint(0, 8)
    else:
        n0 = rng.randint(0, 15)
    terms = [(n0 + i) * (n0 + i + 1) // 2 for i in range(k)]
    n = n0 + k
    ans = n * (n + 1) // 2
    if not all(_ok_int(t, diff) for t in terms + [ans]):
        return None
    return {"terms": terms, "answer": ans,
            "params": {"n0": n0},
            "rule": f"треугольные числа T(n)=n(n+1)/2 для "
                    f"n = {n0}, {n0 + 1}, …",
            "hint": "Члены ряда — суммы 1+2+…+n (треугольные числа)."}


def _gen_pronic(rng: random.Random, diff: str) -> dict | None:
    k = _shown(diff)
    if diff == "easy":
        n0 = rng.randint(0, 2)
    elif diff == "medium":
        n0 = rng.randint(0, 5)
    else:
        n0 = rng.randint(0, 9)
    terms = [(n0 + i) * (n0 + i + 1) for i in range(k)]
    n = n0 + k
    ans = n * (n + 1)
    if not all(_ok_int(t, diff) for t in terms + [ans]):
        return None
    return {"terms": terms, "answer": ans,
            "params": {"n0": n0},
            "rule": f"произведения последовательных чисел "
                    f"n(n+1) для n = {n0}, {n0 + 1}, …",
            "hint": "Каждый член ряда — произведение двух "
                    "последовательных натуральных чисел."}


def _gen_fib(rng: random.Random, diff: str) -> dict | None:
    k = _shown(diff)
    if diff == "easy":
        a, b = rng.choice([(1, 1), (1, 2), (2, 1), (2, 3)])
    elif diff == "medium":
        a, b = rng.randint(1, 15), rng.randint(1, 15)
    else:
        a, b = rng.randint(1, 60), rng.randint(1, 60)
    terms = [a, b]
    for _ in range(k - 2):
        terms.append(terms[-1] + terms[-2])
    ans = terms[-1] + terms[-2]
    if not all(_ok_int(t, diff) for t in terms + [ans]):
        return None
    return {"terms": terms, "answer": ans,
            "params": {"a": a, "b": b},
            "rule": f"последовательность Фибоначчи-подобная: "
                    f"каждый член = сумма двух предыдущих "
                    f"(начальные члены {a}, {b})",
            "hint": "Каждый следующий член — сумма двух "
                    "предыдущих."}


def _gen_second_diff(rng: random.Random, diff: str) -> dict | None:
    """Квадратичная прогрессия: вторые разности постоянны (= c).

    Член i (0-based): t_i = t0 + d0·i + c·i(i-1)/2 — всегда целое.
    """
    k = _shown(diff)
    if diff == "easy":
        c = rng.choice([-2, -1, 1, 2, 3])
        t0, d0 = rng.randint(-10, 20), rng.randint(-10, 20)
    elif diff == "medium":
        c = rng.choice([-4, -3, -2, -1, 1, 2, 3, 4])
        t0, d0 = rng.randint(-60, 80), rng.randint(-40, 40)
    else:
        c = rng.choice([-9, -7, -5, -3, -2, -1, 1, 2, 3, 5, 7, 9])
        t0, d0 = rng.randint(-400, 500), rng.randint(-200, 200)
    terms = [t0 + d0 * i + c * i * (i - 1) // 2
             for i in range(k)]
    ans = t0 + d0 * k + c * k * (k - 1) // 2
    if not all(_ok_int(t, diff) for t in terms + [ans]):
        return None
    return {"terms": terms, "answer": ans,
            "params": {"t0": t0, "d0": d0, "c": c},
            "rule": f"вторые разности постоянны и равны {c}: "
                    f"первый член ряда {t0}, первая разность {d0}, "
                    f"шаг разности {c}",
            "hint": "Разности между соседними членами сами "
                    "образуют арифметическую прогрессию."}


def _gen_alt_arith(rng: random.Random, diff: str) -> dict | None:
    """Две перемежающиеся арифметические прогрессии
    (нечётные и чётные позиции)."""
    k = _shown(diff)
    if diff == "easy":
        a1 = rng.randint(1, 15)
        d1 = rng.choice([-1, 1]) * rng.randint(1, 6)
        a2 = rng.randint(1, 15)
        d2 = rng.choice([-1, 1]) * rng.randint(1, 6)
    elif diff == "medium":
        a1, d1 = (rng.randint(-30, 50),
                  rng.choice([-1, 1]) * rng.randint(1, 15))
        a2, d2 = (rng.randint(-30, 50),
                  rng.choice([-1, 1]) * rng.randint(1, 15))
    else:
        a1, d1 = (rng.randint(-200, 300),
                  rng.choice([-1, 1]) * rng.randint(1, 60))
        a2, d2 = (rng.randint(-200, 300),
                  rng.choice([-1, 1]) * rng.randint(1, 60))
    terms = []
    for i in range(k):
        terms.append((a1 + d1 * (i // 2)) if i % 2 == 0
                     else (a2 + d2 * (i // 2)))
    ans = ((a1 + d1 * (k // 2)) if k % 2 == 0
           else (a2 + d2 * (k // 2)))
    if not all(_ok_int(t, diff) for t in terms + [ans]):
        return None
    return {"terms": terms, "answer": ans,
            "params": {"a1": a1, "d1": d1, "a2": a2, "d2": d2},
            "rule": f"нечётные позиции — прогрессия {a1} + {d1}·j, "
                    f"чётные — {a2} + {d2}·j (j с нуля)",
            "hint": "Разбей ряд на два: члены на нечётных и чётных "
                    "позициях — каждая половина идёт с постоянной "
                    "разностью."}


def _gen_alt_ops(rng: random.Random, diff: str) -> dict | None:
    """Поочерёдное прибавление p и вычитание q, старт x0."""
    k = _shown(diff)
    if diff == "easy":
        x0 = rng.randint(5, 30)
        p = rng.randint(2, 9)
        q = rng.randint(1, p + 4)
    elif diff == "medium":
        x0 = rng.randint(-40, 80)
        p = rng.randint(2, 30)
        q = rng.randint(1, 35)
    else:
        x0 = rng.randint(-300, 500)
        p = rng.randint(3, 120)
        q = rng.randint(1, 140)
    terms = [x0]
    v = x0
    for i in range(1, k + 1):
        v = v + p if i % 2 == 1 else v - q
        terms.append(v)
    ans = terms[-1]
    shown = terms[:-1]
    if not all(_ok_int(t, diff) for t in shown + [ans]):
        return None
    return {"terms": shown, "answer": ans,
            "params": {"x0": x0, "p": p, "q": q},
            "rule": f"старт {x0}; шаги поочерёдно +{p} и -{q}",
            "hint": "Шаги чередуются: плюс и минус в "
                    "определённом порядке — восстанови его по ряду."}


def _gen_diff_grow(rng: random.Random, diff: str) -> dict | None:
    """Разности растут на постоянную величину:
    член i: t_i = t0 + d0·i + s·i(i-1)/2."""
    k = _shown(diff)
    if diff == "easy":
        d0 = rng.randint(1, 8)
        s = rng.choice([-1, 1])
        t0 = rng.randint(0, 15)
    elif diff == "medium":
        d0 = rng.randint(-10, 30)
        s = rng.choice([-1, 1]) * rng.randint(1, 6)
        t0 = rng.randint(-30, 60)
    else:
        d0 = rng.randint(-50, 100)
        s = rng.choice([-1, 1]) * rng.randint(1, 25)
        t0 = rng.randint(-300, 500)
    terms = [t0 + d0 * i + s * i * (i - 1) // 2
             for i in range(k)]
    ans = t0 + d0 * k + s * k * (k - 1) // 2
    if not all(_ok_int(t, diff) for t in terms + [ans]):
        return None
    return {"terms": terms, "answer": ans,
            "params": {"t0": t0, "d0": d0, "s": s},
            "rule": f"первая разность {d0}, каждая следующая "
                    f"разность изменяется на {s}",
            "hint": "Разности между соседними членами меняются "
                    "по своему закону — посмотри на сами "
                    "разности."}


def _gen_recurrence(rng: random.Random, diff: str) -> dict | None:
    """Линейное рекуррентное правило x' = a·x + b, только hard."""
    k = _shown(diff)
    a = rng.choice([2, 3])
    if diff == "hard":
        b = rng.randint(-40, 60)
        x0 = rng.randint(-60, 80)
    terms = [x0]
    v = x0
    for _ in range(k):
        v = a * v + b
        terms.append(v)
    ans = terms[-1]
    shown = terms[:-1]
    if not all(_ok_int(t, diff) for t in shown + [ans]):
        return None
    return {"terms": shown, "answer": ans,
            "params": {"a": a, "b": b, "x0": x0},
            "rule": f"каждый следующий член = {a} × предыдущий "
                    f"+ {b} (старт {x0})",
            "hint": "Каждый член ряда выражается через "
                    "предыдущий: умножение и сложение."}


def _letters_terms(params: dict, alphabet: str,
                   count: int) -> list[str]:
    """Построить count букв по params (используется evaluator'ом)."""
    n = len(alphabet)
    fam = params["family"]
    if fam == "letters_step":
        s, st = int(params["s"]), int(params["st"])
        return [alphabet[(s + st * i) % n] for i in range(count)]
    if fam == "letters_alt":
        s1, st1 = int(params["s1"]), int(params["st1"])
        s2, st2 = int(params["s2"]), int(params["st2"])
        out = []
        for i in range(count):
            if i % 2 == 0:
                out.append(alphabet[(s1 + st1 * (i // 2)) % n])
            else:
                out.append(alphabet[(s2 + st2 * (i // 2)) % n])
        return out
    raise ValueError(f"unknown letter family {fam!r}")


def _gen_letters_step(rng: random.Random, diff: str) -> dict | None:
    k = _shown(diff)
    alphabet = ALPHABET_RU
    n = len(alphabet)
    s = rng.randrange(n)
    if diff == "easy":
        st = rng.choice([1, 2, 3])
    elif diff == "medium":
        st = rng.choice([1, 2, 3, 5, 7])
    else:
        st = rng.choice([2, 3, 5, 7, 11])
    params = {"family": "letters_step", "alphabet": alphabet,
              "s": s, "st": st}
    letters = _letters_terms(params, alphabet, k + 1)
    return {"terms": letters[:k], "answer": letters[k],
            "params": params,
            "rule": f"буквы алфавита (без Ё) идут с шагом {st} "
                    f"по кругу, старт с «{alphabet[s]}»",
            "hint": "Буквы идут по алфавиту с постоянным шагом; "
                    "алфавит указан в задании.",
            "alphabet": alphabet}


def _gen_letters_alt(rng: random.Random, diff: str) -> dict | None:
    k = _shown(diff)
    alphabet = ALPHABET_RU
    n = len(alphabet)
    s1, s2 = rng.randrange(n), rng.randrange(n)
    if diff == "easy":
        st1 = rng.choice([1, 2])
        st2 = rng.choice([1, 2])
    elif diff == "medium":
        st1 = rng.choice([1, 2, 3])
        st2 = rng.choice([1, 2, 3])
    else:
        st1 = rng.choice([1, 3, 5])
        st2 = rng.choice([1, 3, 5])
    params = {"family": "letters_alt", "alphabet": alphabet,
              "s1": s1, "st1": st1, "s2": s2, "st2": st2}
    letters = _letters_terms(params, alphabet, k + 1)
    return {"terms": letters[:k], "answer": letters[k],
            "params": params,
            "rule": f"нечётные позиции — буквы с шагом {st1}, "
                    f"чётные — с шагом {st2} по алфавиту без Ё",
            "hint": "Разбей ряд на два: члены на нечётных и чётных "
                    "позициях идут по буквам с постоянными шагами; "
                    "алфавит указан в задании.",
            "alphabet": alphabet}


# ------------------------------------------------------------------
# Реестр семейств
# ------------------------------------------------------------------

FAMILY_DEFS: dict[str, dict[str, Any]] = {
    "arith":         {"gen": _gen_arith,         "kind": "int",
                      "diffs": ("easy", "medium", "hard")},
    "geom":          {"gen": _gen_geom,          "kind": "int",
                      "diffs": ("easy", "medium", "hard")},
    "squares":       {"gen": _gen_squares,       "kind": "int",
                      "diffs": ("easy", "medium", "hard")},
    "cubes":         {"gen": _gen_cubes,         "kind": "int",
                      "diffs": ("easy", "medium", "hard")},
    "triangular":    {"gen": _gen_triangular,    "kind": "int",
                      "diffs": ("easy", "medium", "hard")},
    "pronic":        {"gen": _gen_pronic,        "kind": "int",
                      "diffs": ("easy", "medium", "hard")},
    "fib":           {"gen": _gen_fib,           "kind": "int",
                      "diffs": ("easy", "medium", "hard")},
    "second_diff":   {"gen": _gen_second_diff,   "kind": "int",
                      "diffs": ("medium", "hard")},
    "alt_arith":     {"gen": _gen_alt_arith,     "kind": "int",
                      "diffs": ("medium", "hard")},
    "alt_ops":       {"gen": _gen_alt_ops,       "kind": "int",
                      "diffs": ("medium", "hard")},
    "diff_grow":     {"gen": _gen_diff_grow,     "kind": "int",
                      "diffs": ("medium", "hard")},
    "recurrence":    {"gen": _gen_recurrence,    "kind": "int",
                      "diffs": ("hard",)},
    "letters_step":  {"gen": _gen_letters_step,  "kind": "letter",
                      "diffs": ("easy", "medium", "hard")},
    "letters_alt":   {"gen": _gen_letters_alt,   "kind": "letter",
                      "diffs": ("medium", "hard")},
}

FAMILIES = tuple(FAMILY_DEFS)
LETTER_FAMILIES = ("letters_step", "letters_alt")


def _int_family_of(params: dict) -> str:
    fam = params.get("family")
    if fam in FAMILY_DEFS and FAMILY_DEFS[fam]["kind"] == "int":
        return fam
    raise ValueError(f"unknown int family in params: {fam!r}")


def _rebuild_terms(family: str, params: dict, total: int) -> list:
    """Полный ряд из ``total`` членов (показанные + ответ),
    пересчитанный ТОЛЬКО из params — независимый evaluator."""
    p = {k: int(v) for k, v in params.items()
         if k not in ("family", "alphabet") and isinstance(v, int)}
    if family == "arith":
        return [p["a"] + p["d"] * i for i in range(total)]
    if family == "geom":
        out, v = [], p["a"]
        for _ in range(total):
            out.append(v)
            v *= p["r"]
        return out
    if family == "squares":
        return [(p["n0"] + p["step"] * i) ** 2 for i in range(total)]
    if family == "cubes":
        return [(p["n0"] + i) ** 3 for i in range(total)]
    if family == "triangular":
        return [(p["n0"] + i) * (p["n0"] + i + 1) // 2
                for i in range(total)]
    if family == "pronic":
        return [(p["n0"] + i) * (p["n0"] + i + 1)
                for i in range(total)]
    if family == "fib":
        out = [p["a"], p["b"]]
        while len(out) < total:
            out.append(out[-1] + out[-2])
        return out
    if family == "second_diff":
        t0, d0, c = p["t0"], p["d0"], p["c"]
        return [t0 + d0 * i + c * i * (i - 1) // 2
                for i in range(total)]
    if family == "alt_arith":
        out = []
        for i in range(total):
            out.append((p["a1"] + p["d1"] * (i // 2)) if i % 2 == 0
                       else (p["a2"] + p["d2"] * (i // 2)))
        return out
    if family == "alt_ops":
        out, v = [p["x0"]], p["x0"]
        for i in range(1, total):
            v = v + p["p"] if i % 2 == 1 else v - p["q"]
            out.append(v)
        return out
    if family == "diff_grow":
        t0, d0, s = p["t0"], p["d0"], p["s"]
        return [t0 + d0 * i + s * i * (i - 1) // 2
                for i in range(total)]
    if family == "recurrence":
        out, v = [p["x0"]], p["x0"]
        for _ in range(total - 1):
            v = p["a"] * v + p["b"]
            out.append(v)
        return out
    raise ValueError(f"unknown int family {family!r}")


def expected_answer(params: dict[str, Any]) -> int | str:
    """Независимый evaluator ответа по сохранённым параметрам.

    ``params`` обязан содержать ``family`` и ``shown`` (число
    показанных членов). Ответ — член с индексом ``shown``.
    """
    family = params.get("family")
    shown = int(params.get("shown", 0))
    if family in LETTER_FAMILIES:
        alphabet = str(params.get("alphabet") or ALPHABET_RU)
        return _letters_terms(params, alphabet, shown + 1)[-1]
    rebuilt = _rebuild_terms(_int_family_of(params), params,
                             shown + 1)
    return rebuilt[-1]


def verify_round(config: dict[str, Any]) -> bool:
    """Независимая проверка целостности раунда.

    Пересчитывает показанный ряд и ответ из params и сверяет с
    config['terms']/config['answer'] — не доверяет сгенерированным
    terms, ловит рассинхрон генератора и evaluator'а. Также
    проверяет answer_kind и fingerprint.
    """
    try:
        params = dict(config["params"])
        params["shown"] = len(config["terms"])
        family = config.get("family")
        if family in LETTER_FAMILIES:
            alphabet = str(params.get("alphabet") or ALPHABET_RU)
            letters = _letters_terms(params, alphabet,
                                     len(config["terms"]) + 1)
            if letters[:-1] != list(config["terms"]):
                return False
            if letters[-1] != config["answer"]:
                return False
        else:
            rebuilt = _rebuild_terms(family, params,
                                     len(config["terms"]) + 1)
            if rebuilt[:-1] != list(config["terms"]):
                return False
            if rebuilt[-1] != config["answer"]:
                return False
        spec = FAMILY_DEFS.get(family or "")
        if spec is None:
            return False
        if config.get("answer_kind") != spec["kind"]:
            return False
        if config.get("difficulty") not in spec["diffs"]:
            return False
        return round_fingerprint(config) == config.get("fingerprint")
    except Exception:
        return False


def round_fingerprint(config: dict[str, Any]) -> str:
    """Canonical no-repeat fingerprint раунда (sha256)."""
    canon = {
        "game": GAME,
        "family": config.get("family"),
        "difficulty": config.get("difficulty"),
        "terms": config.get("terms"),
        "answer": config.get("answer"),
        "params": config.get("params"),
    }
    blob = json.dumps(canon, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------
# Публичный API
# ------------------------------------------------------------------

def _pick_family(rng: random.Random, difficulty: str) -> str:
    pool = [f for f, d in FAMILY_DEFS.items()
            if difficulty in d["diffs"]]
    return rng.choice(pool)


def generate_round(seed: Any, difficulty: str = "medium"
                   ) -> dict[str, Any]:
    """Сгенерировать раунд. Детерминировано по seed.

    Возвращает config (privately stored): game, family, difficulty,
    terms, answer, answer_kind, params, rule, hint, alphabet?,
    fingerprint. Чистая функция — без I/O и глобального состояния.
    """
    if difficulty not in DIFFICULTIES:
        difficulty = "medium"
    rng = random.Random(seed)
    family = _pick_family(rng, difficulty)
    spec = FAMILY_DEFS[family]
    kind = spec["kind"]
    gen = _retry(rng, lambda: spec["gen"](rng, difficulty))
    params = dict(gen["params"])
    params["family"] = family
    params["shown"] = len(gen["terms"])
    config = {
        "game": GAME,
        "family": family,
        "difficulty": difficulty,
        "answer_kind": kind,
        "terms": list(gen["terms"]),
        "answer": gen["answer"],
        "params": params,
        "rule": gen["rule"],
        "hint": gen["hint"],
        "fingerprint": "",
    }
    if gen.get("alphabet"):
        config["alphabet"] = gen["alphabet"]
    config["fingerprint"] = round_fingerprint(config)
    return config


def public_payload(config: dict[str, Any]) -> dict[str, Any]:
    """Публичная часть раунда для карточки. Приватные поля
    (answer, rule, params) сюда НЕ попадают."""
    kind = config.get("answer_kind", "int")
    terms = config.get("terms") or []
    shown = ", ".join(str(t) for t in terms) + ", ?"
    payload = {
        "game": GAME,
        "title": TITLE,
        "answer_kind": kind,
        "sequence": shown,
        "rule_class_hint": str(config.get("hint") or ""),
        "instruction": ("Напиши следующий член ряда в чат — "
                        "первый правильный побеждает!"),
    }
    if kind == "letter":
        payload["alphabet"] = str(config.get("alphabet") or "")
        payload["alphabet_label"] = "Алфавит"
    return payload


def sequence_text(config: dict[str, Any]) -> str:
    """Строка ряда для карточки: '2, 6, 12, 20, ?'."""
    return public_payload(config)["sequence"]


def reveal_text(config: dict[str, Any]) -> str:
    """Текст для финальной карточки: правило + ответ. Только после
    завершения раунда."""
    ans = config.get("answer")
    ans_s = str(ans) if config.get("answer_kind") == "letter" \
        else str(int(ans))
    rule = str(config.get("rule") or "")
    return f"Правило: {rule}. Ответ: {ans_s}"


def active_text(config: dict[str, Any], reward_label: str,
                deadline: int, *, slowmode_applied: bool = False
                ) -> dict[str, Any]:
    """Presentation only. Никогда не возвращает answer/rule/params."""
    payload = public_payload(config)
    return {
        "title": "🔢 Закономерность",
        "accent": 0x3498DB,
        "task": payload["sequence"],
        "hint": payload["rule_class_hint"],
        "alphabet": payload.get("alphabet"),
        "instruction": payload["instruction"],
        "reward": reward_label,
        "deadline": f"<t:{int(deadline)}:R>",
        "meta": "Ответов сколько угодно · Баяу режим: 5 сек."
                if slowmode_applied else "Ответов сколько угодно",
    }


def final_text(config: dict[str, Any], winner_id: int | None,
               actual_reward: str = "",
               elapsed: float | None = None) -> dict[str, Any]:
    """Presentation only. actual_reward — только из grant
    settlement."""
    reveal = reveal_text(config)
    if winner_id is None:
        return {"title": TITLE,
                "status": "Время вышло — никто не нашёл "
                          "следующий член",
                "reveal": reveal, "winner": None, "reward": "",
                "accent": 0x747F8D}
    return {"title": "🏆 Победитель найден", "game": TITLE,
            "winner": f"<@{int(winner_id)}>", "reveal": reveal,
            "reward": actual_reward,
            "elapsed": (f"{max(0, elapsed):.1f}".replace(".", ",")
                        + " сек." if elapsed is not None else ""),
            "accent": 0xF1C40F}
