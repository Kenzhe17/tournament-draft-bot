"""riddle_quiz — «Загадки» (Логика/слова, 40 с, chat_first_correct).

Extension-игра по EVENT EXTENSION CONTRACT v1. Автономна: без
Discord/PG/сети на верхнем уровне; все хуки — чистые функции.
Ответ обычным сообщением в чат, slowmode 5 c; первый точный
ответ после нормализации завершает событие.

Каталог ``content/events/riddle_quiz.json`` — 250 оригинальных
записей (ru): логика, математика, слова, быт, природа, время,
география, здравый смысл. Медиа-ассетов нет (text-only).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from functools import cache
from pathlib import Path
from typing import Any, Mapping

from services.event_types import (
    ActionContext,
    ActionVerdict,
    CatalogSpec,
    GameSpec,
    InputMode,
    UiSpec,
    register,
)

logger = logging.getLogger(__name__)

GAME_ID = "riddle_quiz"
TITLE = "Загадки"
SPEC_CATEGORY = "Логика / слова"
DURATION = 40.0
CONTRACT_VERSION = 1
CATALOG_FILENAME = "riddle_quiz.json"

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

_UNSAFE_TOKENS = ("<@", "@everyone", "@here", "```")
_ATTEMPT_RE = re.compile(
    r"^[^\W_]+(?:[ .\-–—/,]+[^\W_]+)*\.?$")
_WORD_CHARS = "0-9A-Za-zА-Яа-яЁё"


# ------------------------------------------------------------ normalize

def normalize(value: str) -> str:
    """NFKC + casefold, ё→е; вся пунктуация — разделитель.

    Пробелы схлопываются; цифры не склеиваются через '/', '.', ','.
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
    загадки. Чисто числовые ответы пропускаем: они часто часть
    условия, а не спойлер."""
    errors: list[str] = []
    candidates = {answer_norm, *accepted_norms}
    for cand in sorted(candidates):
        if not cand or cand.isdigit():
            continue
        if any(ch.isalpha() for ch in cand) and len(cand) >= 3 \
                and _contains_token(riddle_norm, cand):
            errors.append(f"riddle contains answer token {cand!r}")
    return errors


# ------------------------------------------------------------- catalog

def validate_catalog(data: Any) -> list[str]:
    """CatalogSpec.validate: структура + анти-спойлер.

    Категория — произвольная непустая строка (Control Center может
    добавлять новые); difficulty — только easy/medium/hard.
    ``origin``/``source_refs``/``review_status`` опциональны, но
    если заданы — проверяются на безопасный текст.
    """
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    errors: list[str] = []
    for key in ("schema_version", "content_version", "locale",
                "game", "entries"):
        if key not in data:
            errors.append(f"missing root key {key!r}")
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"].strip():
        errors.append("content_version must be non-empty str")
    if data.get("locale") != "ru":
        errors.append("locale must be 'ru'")
    if data.get("game") != GAME_ID:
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
        if isinstance(eid, str) and eid.strip():
            tag = f"entries[{idx}]({eid})"
            if eid in seen_ids:
                errors.append(f"{tag}: duplicate id {eid!r}")
            seen_ids.add(eid)
        else:
            errors.append(f"{tag}: missing id")

        if type(entry.get("enabled")) is not bool:
            errors.append(f"{tag}: enabled must be bool")
        if entry.get("difficulty") not in DIFFICULTIES:
            errors.append(
                f"{tag}: bad difficulty {entry.get('difficulty')!r}")
        category = entry.get("category")
        if not isinstance(category, str) or not category.strip():
            errors.append(f"{tag}: category must be non-empty str")
        elif not _safe_text(category):
            errors.append(f"{tag}: unsafe category")

        riddle = entry.get("riddle")
        answer = entry.get("answer")
        accepted = entry.get("accepted")
        explanation = entry.get("explanation")

        riddle_norm = ""
        if not isinstance(riddle, str) \
                or not 15 <= len(riddle.strip()) <= 500:
            errors.append(f"{tag}: invalid riddle length")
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

        answer_norm = ""
        if not isinstance(answer, str) \
                or not 1 <= len(answer.strip()) <= 100:
            errors.append(f"{tag}: invalid answer")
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
                    continue
                accepted_norms.append(na)
                if not _safe_text(a):
                    errors.append(f"{tag}: unsafe accepted {a!r}")
            if answer_norm and accepted_norms \
                    and answer_norm not in accepted_norms:
                errors.append(f"{tag}: answer not in accepted")

        if not isinstance(explanation, str) \
                or not 10 <= len(explanation.strip()) <= 600:
            errors.append(f"{tag}: invalid explanation")
        elif not _safe_text(explanation):
            errors.append(f"{tag}: unsafe explanation")

        source_refs = entry.get("source_refs")
        if source_refs is not None:
            if not isinstance(source_refs, list) or not source_refs \
                    or not all(isinstance(r, str) and r.strip()
                               for r in source_refs):
                errors.append(f"{tag}: bad source_refs")
            elif not all(_safe_text(r) for r in source_refs):
                errors.append(f"{tag}: unsafe source_refs")
        for opt in ("origin", "review_status"):
            v = entry.get(opt)
            if v is not None and (not isinstance(v, str)
                                  or not _safe_text(v)):
                errors.append(f"{tag}: unsafe {opt}")

        if riddle_norm and answer_norm:
            errors.extend(_check_answer_leak(
                riddle_norm, answer_norm, accepted_norms))
    return errors


def _import_catalog_file():
    from importlib import resources
    try:
        return resources.files("content.events") \
            .joinpath(CATALOG_FILENAME).open("r", encoding="utf-8")
    except (ModuleNotFoundError, FileNotFoundError, TypeError):
        base = Path(__file__).resolve().parents[2] \
            / "content" / "events" / CATALOG_FILENAME
        return base.open("r", encoding="utf-8")


@cache
def _load_bundled() -> dict[str, Any] | None:
    try:
        with _import_catalog_file() as fh:
            data = json.load(fh)
    except Exception:
        logger.exception("riddle_quiz catalog load failed")
        return None
    if not isinstance(data, dict):
        return None
    errors = validate_catalog(data)
    if errors:
        logger.error("riddle_quiz catalog invalid: %s", errors[:10])
        return None
    return data


def bundled_catalog() -> dict[str, Any] | None:
    return _load_bundled()


def bundled_version() -> str:
    data = bundled_catalog() or {}
    return str(data.get("content_version") or "")


def bundled_entries() -> list[dict[str, Any]]:
    data = bundled_catalog() or {}
    return [dict(e) for e in data.get("entries") or []
            if isinstance(e, dict)]


def stable_id(riddle: str) -> str:
    digest = hashlib.sha256(normalize(riddle).encode("utf-8")) \
        .hexdigest()[:16]
    return f"riddle_{digest}"


_CATALOG = CatalogSpec(
    validate=validate_catalog,
    bundled=bundled_catalog,
    bundled_version=bundled_version,
    entry_fields=("riddle", "answer", "accepted", "explanation"),
    required_fields=("riddle", "answer", "accepted", "explanation"),
    locale="ru",
)


# ------------------------------------------------------------- answers

def answer_matches(text: str, accepted: Any) -> bool:
    norm = normalize(text)
    if not norm or not isinstance(accepted, (list, tuple)):
        return False
    return any(norm == normalize(a) for a in accepted)


def attempt_shaped(text: str) -> bool:
    """Попытко-образное сообщение: короткая фраза из букв/цифр,
    пробелов, дефисов, дробей и запятых."""
    t = (text or "").strip()
    return 0 < len(t) <= 200 and bool(_ATTEMPT_RE.match(t))


# ------------------------------------------------------------- hooks

def _make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                 rng, *, content: Mapping[str, Any] | None = None
                 ) -> dict[str, Any] | None:
    """Скрытая конфигурация до публикации карточки.

    Секреты (answer/accepted/explanation) живут только здесь;
    ``public_payload`` их не раскрывает."""
    if not isinstance(content, dict):
        return None
    riddle = content.get("riddle")
    answer = content.get("answer")
    accepted = content.get("accepted")
    if not isinstance(riddle, str) \
            or not 15 <= len(riddle.strip()) <= 500 \
            or not isinstance(answer, str) \
            or not 1 <= len(answer.strip()) <= 100:
        return None
    if accepted is None:
        accepted = [answer]
    if not isinstance(accepted, list) or not accepted \
            or len(accepted) > 12 \
            or not all(isinstance(a, str) and a.strip()
                       and len(a) <= 100 for a in accepted):
        return None
    keys = {normalize(a) for a in accepted}
    keys.add(normalize(answer))
    keys.discard("")
    if not keys:
        return None
    return {
        "content_id": str(content.get("id") or ""),
        "content_category": str(content.get("category") or ""),
        "content_difficulty": str(content.get("difficulty") or ""),
        "riddle": riddle.strip(),
        "answer": answer.strip(),
        "answer_keys": sorted(keys),
        "explanation": str(content.get("explanation") or ""),
    }


def _public_payload(config: Mapping[str, Any], *, now: float | None = None,
                    start_ts: float | None = None) -> dict[str, Any]:
    """Публичная карточка: только текст загадки и подсказка."""
    category = str(config.get("content_category") or "").strip()
    difficulty = str(config.get("content_difficulty") or "")
    label = DIFFICULTY_LABELS.get(difficulty, difficulty)
    hint_parts = [p for p in (category, label) if p]
    return {
        "puzzle": str(config.get("riddle") or ""),
        "hint": " · ".join(hint_parts) if hint_parts else None,
        "status": "Первый правильный ответ в чат",
        "chat_hint": "Отправьте ответ обычным сообщением в этот канал.",
    }


def _validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: точное совпадение с accepted-ключами."""
    if ctx.kind != "chat":
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None
    n = normalize(ctx.text)
    if not n:
        return None
    keys = ctx.config.get("answer_keys")
    if not isinstance(keys, (list, tuple, set)):
        return None
    if n not in set(keys):
        return None
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id), "winner_ts": ctx.now},
        finish="correct_answer",
        ack="Верно!")


def _compute_outcome(config: Mapping[str, Any],
                     actions: Mapping[str, Any],
                     prize: Mapping[str, Any], now: float) -> dict[str, Any]:
    winner = (actions or {}).get("winner")
    if winner is None:
        return {"winners": [], "reason": "timeout", "payout": None,
                "detail": "никто не решил"}
    try:
        uid = int(winner)
    except (TypeError, ValueError):
        return {"winners": [], "reason": "timeout", "payout": None,
                "detail": "никто не решил"}
    payout = None
    if str((prize or {}).get("type") or "") != "item":
        try:
            payout = int((prize or {}).get("amount") or 0)
        except (TypeError, ValueError):
            payout = None
    answer = str(config.get("answer") or "").strip()
    return {"winners": [uid], "reason": "correct_answer",
            "payout": payout,
            "detail": f"загадка: {answer}" if answer
            else "первая верная загадка"}


def _reveal(config: Mapping[str, Any]) -> str | None:
    answer = str((config or {}).get("answer") or "").strip()
    return answer or None


def _result_extra(config: Mapping[str, Any],
                  outcome: Mapping[str, Any] | None = None
                  ) -> list[str]:
    explanation = str((config or {}).get("explanation") or "").strip()
    return [f"Пояснение: {explanation}"] if explanation else []


SPEC = GameSpec(
    game_id=GAME_ID,
    title=TITLE,
    category=SPEC_CATEGORY,
    duration=DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    version=CONTRACT_VERSION,
    actions=(),
    ui=UiSpec(
        icon="🧩",
        title=TITLE,
        accent=0x8E44AD,
        rule="Первый верный ответ в чате забирает приз.",
        chat_hint="Отправьте ответ обычным сообщением в этот канал."),
    catalog=_CATALOG,
    media=None,
    item_prize=True,
    slowmode=True,
    make_config=_make_config,
    public_payload=_public_payload,
    validate_action=_validate_action,
    compute_outcome=_compute_outcome,
    reveal=_reveal,
    attempt_shaped=attempt_shaped,
    result_extra=_result_extra,
)

register(SPEC)
