"""Игра ``riddle_quiz`` — логические загадки, первый верный ответ в чат.

Независимый модуль механики/контента (Events Expansion, agent 22).
Не импортирует Discord/PG и не выполняет I/O при импорте. До
утверждения Foundation contract используется как чистая библиотека;
после него подключается тонким адаптером ``services/event_types/
riddle_quiz.py`` без изменения этого файла.

Каталог: ``content/events/riddle_quiz.json`` (ru). Все записи —
оригинальные формулировки; копирование защищённых подборок не
выполняется. Ответ проверяется только точным совпадением после
нормализации Unicode NFKC/casefold, ё→е, пробелов и безопасной
пунктуации; fuzzy/substring matching не используется.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger(__name__)

GAME = "riddle_quiz"
TITLE = "Загадки"
CATEGORY = "Логика / слова"
DURATION = 40.0
SLOWMODE_SECONDS = 5
CONTRACT_VERSION = 1

DIFFICULTIES = ("easy", "medium", "hard")
CATEGORIES = (
    "Логика и закономерности",
    "Математика и числа",
    "Слова и язык",
    "Быт и предметы",
    "Природа и животные",
    "Время и календари",
    "География и места",
    "Здравый смысл и парадоксы",
)
DIFFICULTY_LABELS = {
    "easy": "лёгкая",
    "medium": "средняя",
    "hard": "сложная",
}

CATALOG_PATH = (
    Path(__file__).resolve().parents[1]
    / "content" / "events" / "riddle_quiz.json"
)

_UNSAFE_TOKENS = ("<@", "@everyone", "@here", "```")
_ATTEMPT_RE = re.compile(
    r"^[^\W_]+(?:[ .\-–—/,]+[^\W_]+)*\.?$")
_WORD_CHARS = "0-9A-Za-zА-Яа-яЁё"


def normalize(value: str) -> str:
    """Нормализация ответа/ключа: NFKC, casefold, ё→е,
    только буквы/цифры/пробелы, дефисы и пунктуация → пробел.

    Не удаляет значимые числа, отрицания и диакритику (NFKC
    сохраняет composed-формы; casefold унифицирует регистр).
    """
    if not isinstance(value, str):
        return ""
    t = unicodedata.normalize("NFKC", value).casefold()
    t = t.replace("ё", "е")
    out: list[str] = []
    for ch in t:
        if ch.isalnum():
            out.append(ch)
        else:
            out.append(" ")
    return " ".join("".join(out).split())


def _contains_token(text: str, needle: str) -> bool:
    """Проверка вхождения токена/фразы с границами слов."""
    if not needle:
        return False
    pat = re.compile(
        rf"(?<![{_WORD_CHARS}]){re.escape(needle)}"
        rf"(?![{_WORD_CHARS}])")
    return bool(pat.search(text))


def _safe_text(value: str) -> bool:
    return not any(tok in value for tok in _UNSAFE_TOKENS)


def _check_answer_leak(riddle_norm: str, answer_norm: str,
                       accepted_norms: list[str]) -> list[str]:
    """Ответ/алиасы не должны дословно встречаться в тексте
    загадки. Числовые ответы пропускаем: они часто являются
    частью условия (например, «из 10 карандашей»), а не спойлером.
    """
    errors: list[str] = []
    candidates = {answer_norm, *accepted_norms}
    for cand in sorted(candidates):
        if not cand or cand.isdigit():
            continue
        if any(ch.isalpha() for ch in cand) and len(cand) >= 3 \
                and _contains_token(riddle_norm, cand):
            errors.append(f"riddle contains answer token {cand!r}")
    return errors


def validate_catalog(data: Any) -> list[str]:
    """Структурная и анти-спойлерная валидация каталога.

    Возвращает список ошибок; пустой список = каталог валиден.
    Проверяет стабильные ID, уникальность формулировок, приватные
    поля ответа, нормализованные алиасы и отсутствие ответа в
    публичном тексте загадки.
    """
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    errors: list[str] = []
    required_root = {"schema_version", "content_version", "locale",
                     "game", "entries"}
    if not required_root <= set(data):
        errors.append("missing root keys")
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"].strip():
        errors.append("content_version must be non-empty str")
    if data.get("locale") != "ru":
        errors.append("locale must be 'ru'")
    if data.get("game") != GAME:
        errors.append(f"game mismatch: {data.get('game')!r}")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["entries is not a list"]

    seen_ids: set[str] = set()
    seen_riddles: set[str] = set()

    for idx, entry in enumerate(entries):
        tag = f"entries[{idx}]"
        if not isinstance(entry, dict):
            errors.append(f"{tag}: not an object")
            continue
        eid = entry.get("id")
        if isinstance(eid, str) and eid:
            tag = f"entries[{idx}]({eid})"
            if eid in seen_ids:
                errors.append(f"{tag}: duplicate id {eid!r}")
            seen_ids.add(eid)
        else:
            errors.append(f"{tag}: missing id")

        if entry.get("enabled") is not True \
                and entry.get("enabled") is not False:
            errors.append(f"{tag}: enabled must be bool")
        if entry.get("difficulty") not in DIFFICULTIES:
            errors.append(
                f"{tag}: bad difficulty {entry.get('difficulty')!r}")
        category = entry.get("category")
        if category not in CATEGORIES:
            errors.append(
                f"{tag}: bad category {category!r}")

        riddle = entry.get("riddle")
        answer = entry.get("answer")
        accepted = entry.get("accepted")
        explanation = entry.get("explanation")
        source_refs = entry.get("source_refs")

        if not isinstance(riddle, str) \
                or not 15 <= len(riddle.strip()) <= 500:
            errors.append(f"{tag}: invalid riddle length")
            riddle_norm = ""
        else:
            riddle_norm = normalize(riddle)
            if not riddle_norm:
                errors.append(f"{tag}: riddle normalizes empty")
            elif riddle_norm in seen_riddles:
                errors.append(f"{tag}: duplicate riddle")
            else:
                seen_riddles.add(riddle_norm)
            if not _safe_text(riddle):
                errors.append(f"{tag}: unsafe riddle text")

        if not isinstance(answer, str) \
                or not 1 <= len(answer.strip()) <= 100:
            errors.append(f"{tag}: invalid answer")
            answer_norm = ""
        else:
            answer_norm = normalize(answer)
            if not answer_norm:
                errors.append(f"{tag}: answer normalizes empty")
            if not _safe_text(answer):
                errors.append(f"{tag}: unsafe answer text")

        accepted_norms: list[str] = []
        if not isinstance(accepted, list) or not accepted \
                or len(accepted) > 12:
            errors.append(f"{tag}: accepted must be 1..12 strings")
        else:
            for ai, a in enumerate(accepted):
                if not isinstance(a, str) or not a.strip() \
                        or len(a) > 100:
                    errors.append(f"{tag}: bad accepted[{ai}]")
                    continue
                na = normalize(a)
                if not na:
                    errors.append(f"{tag}: accepted[{ai}] empty")
                    continue
                if na in accepted_norms:
                    errors.append(f"{tag}: duplicate accepted {a!r}")
                accepted_norms.append(na)
                if not _safe_text(a):
                    errors.append(f"{tag}: unsafe accepted {a!r}")
            if answer_norm and accepted_norms \
                    and accepted_norms[0] != answer_norm:
                errors.append(f"{tag}: accepted[0] != answer")

        if not isinstance(explanation, str) \
                or not 10 <= len(explanation.strip()) <= 600:
            errors.append(f"{tag}: invalid explanation")
        elif not _safe_text(explanation):
            errors.append(f"{tag}: unsafe explanation")

        if not isinstance(source_refs, list) or not source_refs \
                or not all(isinstance(r, str) and r.strip()
                           for r in source_refs):
            errors.append(f"{tag}: source_refs must be non-empty")
        elif not all(_safe_text(r) for r in source_refs):
            errors.append(f"{tag}: unsafe source_refs")

        if riddle_norm and answer_norm:
            errors.extend(_check_answer_leak(
                riddle_norm, answer_norm, accepted_norms))

    return errors


@lru_cache(maxsize=1)
def load_catalog() -> dict[str, Any]:
    """Загрузить и провалидировать bundled-каталог."""
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    errors = validate_catalog(data)
    if errors:
        raise ValueError("; ".join(errors[:20]))
    return data


def bundled_catalog() -> dict[str, Any] | None:
    """Bundled-каталог для будущего CatalogSpec (без аргументов)."""
    try:
        return load_catalog()
    except Exception:
        logger.exception("riddle_quiz bundled catalog load failed")
        return None


def bundled_version() -> str:
    data = bundled_catalog()
    return str((data or {}).get("content_version") or "")


def bundled_entries() -> list[dict[str, Any]]:
    data = bundled_catalog() or {}
    return [dict(e) for e in data.get("entries") or []
            if isinstance(e, dict)]


def stable_id(riddle: str) -> str:
    """Детерминированный ID для новых записей панели."""
    digest = hashlib.sha256(normalize(riddle).encode("utf-8")) \
        .hexdigest()[:16]
    return f"riddle_{digest}"


# ------------------------------------------------------------- runtime

def make_config(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Зафиксировать выбранную запись до публикации карточки.

    Возвращает приватный config: публичная карточка строится
    только через ``public_payload`` и не содержит answer/accepted/
    explanation/source_refs.
    """
    accepted = [str(a) for a in entry.get("accepted") or []]
    answer = str(entry.get("answer") or "")
    if not accepted:
        accepted = [answer]
    return {
        "answer_mode": "chat",
        "input_mode": "chat_first_correct",
        "content_id": str(entry.get("id") or ""),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "riddle": str(entry.get("riddle") or ""),
        "answer": answer,
        "accepted": accepted,
        "explanation": str(entry.get("explanation") or ""),
    }


def public_payload(config: Mapping[str, Any], *,
                   now: float | None = None,
                   start_ts: float | None = None) -> dict[str, Any]:
    """Публичная часть карточки. Никогда не раскрывает ответ."""
    category = str(config.get("content_category") or "")
    difficulty = str(config.get("content_difficulty") or "")
    label = DIFFICULTY_LABELS.get(difficulty, difficulty)
    hint_parts = []
    if category:
        hint_parts.append(category)
    if label:
        hint_parts.append(label)
    return {
        "puzzle": str(config.get("riddle") or ""),
        "hint": " · ".join(hint_parts),
        "status": "Первый правильный ответ в чат",
        "chat_hint": "Отправьте ответ обычным сообщением в этот канал.",
    }


def is_correct(config: Mapping[str, Any], text: str) -> bool:
    """Точная проверка ответа после нормализации (без fuzzy)."""
    return answer_matches(text, config.get("accepted") or [])


def answer_matches(text: str, accepted: Any) -> bool:
    norm = normalize(text)
    if not norm or not isinstance(accepted, (list, tuple)):
        return False
    return any(norm == normalize(a) for a in accepted)


def attempt_shaped(text: str) -> bool:
    """Консервативная попытко-образность для activity-gate:
    короткая фраза из букв/цифр/пробелов/дефисов."""
    t = (text or "").strip()
    return 0 < len(t) <= 200 and bool(_ATTEMPT_RE.match(t))


def compute_outcome(config: Mapping[str, Any],
                    actions: Mapping[str, Any],
                    prize: Mapping[str, Any],
                    now: float) -> dict[str, Any]:
    """Чистый итог события: первый записанный ``winner``.

    Детерминирован, без I/O/RNG; payout соответствует существующему
    контракту призов (item → None, числовые → amount).
    """
    none = {"winners": [], "reason": "no_winner", "payout": None,
            "detail": ""}
    winner = actions.get("winner")
    if winner is None:
        return none
    try:
        uid = int(winner)
    except (TypeError, ValueError):
        return none
    if prize.get("type") == "item":
        payout = None
    else:
        try:
            payout = int(prize.get("amount") or 0)
        except (TypeError, ValueError):
            payout = 0
    return {"winners": [uid], "reason": "correct_answer",
            "payout": payout,
            "detail": "первая верная загадка"}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки — только после завершения."""
    answer = str(config.get("answer") or "").strip()
    return answer or None


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any] | None = None
                 ) -> list[str]:
    """Дополнительные строки результата (пояснение к ответу)."""
    explanation = str(config.get("explanation") or "").strip()
    return [f"Пояснение: {explanation}"] if explanation else []
