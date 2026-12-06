"""r!z3 QUIZ TIME 1.0 — чистая логика: скоринг, матчинг ответов,
нормализация, выбор вопросов с anti-repeat, state machine transitions."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any


class QuizState(str, Enum):
    CREATED = "created"
    ANNOUNCEMENT = "announcement"
    PREPARING = "preparing"
    QUESTION_OPEN = "question_open"
    QUESTION_CLOSING = "question_closing"
    CLEANUP = "cleanup"
    RESULT = "result"
    INTERMISSION = "intermission"
    PAUSED = "paused"
    FINISHED = "finished"
    CANCELLED = "cancelled"
    FAILED = "failed"


_TERMINAL = {QuizState.FINISHED, QuizState.CANCELLED, QuizState.FAILED}
_ALLOWED_TRANSITIONS: dict[QuizState, set[QuizState]] = {
    QuizState.CREATED: {QuizState.ANNOUNCEMENT, QuizState.CANCELLED, QuizState.FAILED},
    QuizState.ANNOUNCEMENT: {QuizState.PREPARING, QuizState.PAUSED, QuizState.CANCELLED, QuizState.FAILED},
    QuizState.PREPARING: {QuizState.QUESTION_OPEN, QuizState.PAUSED, QuizState.CANCELLED, QuizState.FAILED, QuizState.RESULT},
    QuizState.QUESTION_OPEN: {QuizState.QUESTION_CLOSING, QuizState.PAUSED, QuizState.CANCELLED, QuizState.FAILED},
    QuizState.QUESTION_CLOSING: {QuizState.CLEANUP, QuizState.FAILED},
    QuizState.CLEANUP: {QuizState.RESULT, QuizState.FAILED},
    QuizState.RESULT: {QuizState.INTERMISSION, QuizState.PREPARING, QuizState.FINISHED, QuizState.CANCELLED, QuizState.FAILED},
    QuizState.INTERMISSION: {QuizState.PREPARING, QuizState.PAUSED, QuizState.CANCELLED, QuizState.FINISHED, QuizState.FAILED},
    QuizState.PAUSED: {QuizState.PREPARING, QuizState.CANCELLED, QuizState.FAILED, QuizState.RESULT},
    QuizState.FINISHED: set(),
    QuizState.CANCELLED: set(),
    QuizState.FAILED: set(),
}


def can_transition(src: QuizState | str, dst: QuizState | str) -> bool:
    try:
        s = QuizState(src)
        d = QuizState(dst)
    except ValueError:
        return False
    return d in _ALLOWED_TRANSITIONS.get(s, set())


def is_terminal(state: QuizState | str) -> bool:
    try:
        return QuizState(state) in _TERMINAL
    except ValueError:
        return True


def score_for_elapsed(*, elapsed_ms: int, duration_ms: int,
                     max_score: int = 1000, min_score: int = 100) -> int:
    """score = round(max × (1 - 0.9 × elapsed/duration)), clamp [min,max]."""
    if duration_ms <= 0:
        return max_score
    elapsed = max(0, min(int(elapsed_ms), int(duration_ms)))
    raw = max_score * (1.0 - 0.9 * (elapsed / duration_ms))
    return round(max(min_score, min(max_score, raw)))


_TRANSIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "қ": "q", "ғ": "g", "ұ": "u", "ү": "u", "ң": "n", "і": "i", "ә": "a",
})


def normalize_answer(text: str) -> str:
    """Нормализация ответа: регистр, ё/е, пунктуация, пробелы, дефисы,
    базовая транслитерация RU→LAT и KZ→LAT."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).strip().lower()
    s = s.replace("ё", "е")
    # Сначала убираем пунктуацию/пробелы в компактный токен, затем
    # разворачиваем в слова — нужно для совпадения «Санкт-Петербург».
    s = re.sub(r"[^0-9a-zа-яёқғұүңіә]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    # Транслитерация для латинских алиасов (RU/KZ → LAT).
    s = s.translate(_TRANSIT)
    s = re.sub(r"[^0-9a-z]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _compact(text: str) -> str:
    return re.sub(r"[^0-9a-zа-яёқғұүңіә]+", "", normalize_answer(text))


def answer_matches(message: str, accepted: Iterable[str]) -> str | None:
    """Проверить, совпадает ли сообщение с одним из принятых ответов.

    Принимаем:
    - точное совпадение нормализованной строки;
    - сообщение целиком равно ответу без пробелов/дефисов;
    - ответ является отдельной фразой в коротком сообщении (<=3 слов
      вокруг), чтобы не засчитывать ответы внутри длинного текста.
    Возвращает канонический принятый ответ или None.
    """
    if not message or not accepted:
        return None
    norm_msg = normalize_answer(message)
    compact_msg = _compact(message)
    if not norm_msg and not compact_msg:
        return None
    words = norm_msg.split()
    subseq: list[str] = []
    for ans in accepted:
        norm_ans = normalize_answer(ans)
        compact_ans = _compact(ans)
        if not norm_ans:
            continue
        if norm_msg == norm_ans or (compact_ans and compact_msg == compact_ans):
            return ans
        # Вхождение как отдельные слова в коротком сообщении — кандидат,
        # но финальное решение принимаем после проверки однозначности.
        if len(words) <= 6:
            ans_words = norm_ans.split()
            if ans_words and all(w in words for w in ans_words):
                idx = 0
                for w in words:
                    if idx < len(ans_words) and w == ans_words[idx]:
                        idx += 1
                if idx == len(ans_words):
                    subseq.append(ans)
    # Однозначность: ровно один кандидат, без отрицания и без слов другого
    # принятого ответа (перечисления «Москва или Санкт-Петербург» не считаем).
    if len(subseq) == 1:
        # normalize_answer транслитерирует кириллицу в LAT — маркеры
        # даны в обеих формах.
        negation = {"не", "нет", "not", "never", "isn't", "no", "без",
                    "ne", "net", "bez"}
        # Маркеры перечисления: «Москва или Санкт-Петербург», «X vs Y» —
        # не однозначный ответ, даже если совпал только один вариант.
        enumeration = {"или", "or", "либо", "vs", "versus", "/",
                       "ili", "libo"}
        if not (negation & set(words)) and not (enumeration & set(words)):
            only = subseq[0]
            ambiguous = False
            for ans in accepted:
                if ans == only:
                    continue
                other_words = normalize_answer(ans).split()
                if other_words and all(w in words for w in other_words):
                    ambiguous = True
                    break
            if not ambiguous:
                return only
    return None


@dataclass(frozen=True)
class QuizConfig:
    question_count: int = 30
    announcement_seconds: int = 60
    question_seconds: int = 30
    pause_seconds: int = 15
    slowmode_seconds: int = 0
    max_score: int = 1000
    min_score: int = 100
    leaderboard_every: int = 5

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> QuizConfig:
        d = data or {}
        return cls(
            question_count=int(d.get("question_count", 30)),
            announcement_seconds=int(d.get("announcement_seconds", 60)),
            question_seconds=int(d.get("question_seconds", 30)),
            pause_seconds=max(10, min(15, int(d.get("pause_seconds", 15)))),
            slowmode_seconds=int(d.get("slowmode_seconds", 0)),
            max_score=int(d.get("max_score", 1000)),
            min_score=int(d.get("min_score", 100)),
            leaderboard_every=int(d.get("leaderboard_every", 5)),
        )


def question_is_repeatable(question: dict[str, Any],
                           shown_ids: set[int],
                           cooldown_days: int = 30) -> bool:
    """Anti-repeat: вопрос нельзя показывать, если он уже был в истории
    за последние cooldown_days дней. shown_ids приходит из БД."""
    qid = int(question.get("id") or 0)
    return qid not in shown_ids


def select_questions(questions: list[dict[str, Any]], count: int,
                     *, shown_ids: set[int], used_fingerprints: set[str],
                     topic_filter: Iterable[str] | None = None,
                     pack_ids: Iterable[int] | None = None,
                     cooldown_days: int = 30) -> list[dict[str, Any]]:
    """Выбрать до count вопросов без повторов fingerprint/истории."""
    allowed_packs = {int(x) for x in (pack_ids or [])} or None
    topics = {t.strip().lower() for t in (topic_filter or []) if t.strip()}
    out: list[dict[str, Any]] = []
    seen_fp: set[str] = set()
    for q in questions:
        if len(out) >= count:
            break
        if q.get("status") != "active" or not q.get("enabled", True):
            continue
        if allowed_packs and int(q.get("pack_id") or 0) not in allowed_packs:
            continue
        if topics:
            hay = " ".join(str(q.get(k) or "") for k in
                           ("theme_name", "round_name", "text")).lower()
            if not any(t in hay for t in topics):
                continue
        if not question_is_repeatable(q, shown_ids, cooldown_days):
            continue
        fp = str(q.get("fingerprint") or "")
        if fp and (fp in used_fingerprints or fp in seen_fp):
            continue
        if fp:
            seen_fp.add(fp)
        out.append(q)
    return out
