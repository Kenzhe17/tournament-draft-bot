"""freefire_quiz — «Викторина Free Fire» (EVENT EXTENSION CONTRACT v1).

Чат-ивент: один вопрос из bundled-каталога, 35 секунд, slowmode
5 c, побеждает первый точный ответ сообщением в чат.

Каталог ``content/events/freefire_quiz.json`` — 416 проверенных
заданий по официальным данным Free Fire (персонажи, карты,
предметы/оружие, механики). Медиа нет — вопрос текстовый.

Все хуки — чистые функции без I/O. Секрет (answer/accepted)
живёт только в ``config`` и раскрывается через ``reveal`` после
завершения; ``public_payload`` показывает лишь вопрос/категорию.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

from services.event_types import (
    ActionContext,
    ActionVerdict,
    CatalogSpec,
    GameSpec,
    InputMode,
    UiSpec,
    register,
)

GAME_ID = "freefire_quiz"
TITLE = "Free Fire Quiz"
CATEGORY = "Кино и игры"
DURATION = 35.0
LOCALE = "ru"
CATALOG_FILE = "freefire_quiz.json"

DIFFICULTIES = ("easy", "medium", "hard")
CATEGORIES = ("characters", "maps", "items", "mechanics")
CATEGORY_LABELS = {
    "characters": "Персонажи и способности",
    "maps": "Карты и локации",
    "items": "Предметы и оружие",
    "mechanics": "Механики и обновления",
}
MIN_PER_CATEGORY = 40
MIN_ENTRIES = 250

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
DASHES = str.maketrans({"–": "-", "—": "-", "‑": "-", "−": "-", "‐": "-"})
UNSAFE = ("<@", "@everyone", "@here", "```")
ORIGINS = ("official_api", "official_article", "editorial")
REVIEW_STATUSES = ("official_source_reviewed", "editorial_reviewed")
_SOURCE_REF_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,120}$")


def normalize(value: Any) -> str:
    """Строгая нормализация ответа: NFKC + casefold + ё→е,
    канонизация тире/пробелов. Без fuzzy/substring/транслитерации —
    неоднозначные ответы обязаны быть явными aliases."""
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFKC", value).casefold().strip()
    s = s.replace("ё", "е").translate(DASHES)
    s = re.sub(r"\s+", " ", s)
    return re.sub(r" *- *", "-", s)


def answer_matches(text: str, accepted: Sequence[str]) -> bool:
    """Точное совпадение нормализованной формы с accepted."""
    n = normalize(text)
    return bool(n and any(n == normalize(a) for a in accepted))


def _clean_text(value: Any, lo: int, hi: int) -> str:
    if not isinstance(value, str):
        return ""
    s = value.strip()
    if not lo <= len(s) <= hi or any(x in s for x in UNSAFE):
        return ""
    return s


def _source_manifest(data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    sources = data.get("sources")
    if not isinstance(sources, dict):
        return {}
    return {str(k): v for k, v in sources.items() if isinstance(v, dict)}


def _validate_entry(entry: Any, sources: Mapping[str, dict[str, Any]],
                    tag: str, errors: list[str],
                    seen_ids: set[str], seen_questions: set[str]
                    ) -> None:
    if not isinstance(entry, dict):
        errors.append(tag + ": object required")
        return
    eid = entry.get("id")
    if not isinstance(eid, str) or not _ID_RE.match(eid):
        errors.append(tag + ": invalid id")
    elif eid in seen_ids:
        errors.append(tag + ": duplicate id")
    else:
        seen_ids.add(eid)
        tag = eid

    question = _clean_text(entry.get("question"), 10, 600)
    if not question:
        errors.append(tag + ": invalid question")
    else:
        nq = normalize(question)
        if nq in seen_questions:
            errors.append(tag + ": duplicate question")
        seen_questions.add(nq)
        # Публичный вопрос не должен раскрывать канонический ответ
        # или проверенный alias до завершения события.
        answer = entry.get("answer")
        accepted = entry.get("accepted")
        acc = accepted if isinstance(accepted, list) else []
        for candidate in [answer, *acc]:
            nc = normalize(candidate) if isinstance(candidate, str) else ""
            if nc and nc in nq:
                errors.append(tag + ": question contains answer")
                break

    answer = _clean_text(entry.get("answer"), 1, 120)
    if not answer:
        errors.append(tag + ": invalid answer")
    accepted = entry.get("accepted")
    if not isinstance(accepted, list) or not 1 <= len(accepted) <= 20 \
            or any(not isinstance(a, str) or not 1 <= len(a.strip()) <= 120
                   or any(x in a for x in UNSAFE) for a in accepted):
        errors.append(tag + ": invalid accepted")
    else:
        norms = [normalize(a) for a in accepted]
        if len(set(norms)) != len(norms):
            errors.append(tag + ": duplicate accepted")
        if norms and norms[0] != normalize(answer):
            errors.append(tag + ": accepted[0] must equal answer")

    category = entry.get("category")
    if category not in CATEGORIES:
        errors.append(tag + ": invalid category")
    if entry.get("difficulty") not in DIFFICULTIES:
        errors.append(tag + ": invalid difficulty")
    if type(entry.get("enabled")) is not bool:
        errors.append(tag + ": invalid enabled")

    refs = entry.get("source_refs")
    if sources or refs is not None:
        refs_ok = isinstance(refs, list) and refs and all(
            isinstance(r, str) and _SOURCE_REF_RE.match(r)
            for r in refs)
        if not refs_ok:
            errors.append(tag + ": invalid source_refs")
        elif sources:
            missing = [r for r in refs if r not in sources]
            if missing:
                errors.append(tag + ": unknown source_refs "
                              + ",".join(missing[:3]))
    if sources:
        version = entry.get("source_version")
        if not isinstance(version, str) \
                or not 1 <= len(version.strip()) <= 120:
            errors.append(tag + ": invalid source_version")
        if entry.get("origin") not in ORIGINS:
            errors.append(tag + ": invalid origin")
        if entry.get("review_status") not in REVIEW_STATUSES:
            errors.append(tag + ": invalid review_status")
    else:
        version = entry.get("source_version")
        if version is not None and (
                not isinstance(version, str)
                or not 1 <= len(version.strip()) <= 120):
            errors.append(tag + ": invalid source_version")
        origin = entry.get("origin")
        if origin is not None and origin not in ORIGINS:
            errors.append(tag + ": invalid origin")
        review = entry.get("review_status")
        if review is not None and review not in REVIEW_STATUSES:
            errors.append(tag + ": invalid review_status")
    explanation = entry.get("explanation")
    if explanation is not None and (
            not isinstance(explanation, str)
            or not 1 <= len(explanation.strip()) <= 600
            or any(x in explanation for x in UNSAFE)):
        errors.append(tag + ": invalid explanation")


def validate_catalog(data: Any) -> list[str]:
    """CatalogSpec.validate: pseudo-каталог из PG/Control Center.

    Не требует глобальный минимум (single-entry upsert/import
    валиден сам по себе); минимальный объём bundled-каталога
    проверяется отдельно в bundled_catalog().
    """
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    errors: list[str] = []
    if data.get("game") != GAME_ID or data.get("locale") != LOCALE \
            or data.get("schema_version") != 1:
        errors.append("catalog: invalid game/locale/schema_version")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"]:
        errors.append("catalog: invalid content_version")
    sources = _source_manifest(data)
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        return errors + ["catalog: entries must be non-empty list"]
    seen_ids: set[str] = set()
    seen_questions: set[str] = set()
    for i, entry in enumerate(entries):
        tag = f"entries[{i}]"
        if isinstance(entry, dict) and entry.get("id"):
            tag = f"entries[{i}]({entry.get('id')})"
        _validate_entry(entry, sources, tag, errors,
                        seen_ids, seen_questions)
    return errors


def _catalog_stats(data: Mapping[str, Any] | None) -> dict[str, Any]:
    entries = [e for e in (data or {}).get("entries") or []
               if isinstance(e, dict)]
    by_cat = {c: 0 for c in CATEGORIES}
    by_diff = {d: 0 for d in DIFFICULTIES}
    enabled = 0
    for e in entries:
        if e.get("enabled") is True:
            enabled += 1
        if e.get("category") in by_cat:
            by_cat[e["category"]] += 1
        if e.get("difficulty") in by_diff:
            by_diff[e["difficulty"]] += 1
    return {"entries": len(entries), "enabled": enabled,
            "by_category": by_cat, "by_difficulty": by_diff}


def _bundled_ready(data: Mapping[str, Any] | None) -> bool:
    """Bundled-каталог обязан сохранить исходный объём/покрытие."""
    if not isinstance(data, dict):
        return False
    stats = _catalog_stats(data)
    if stats["entries"] < MIN_ENTRIES or stats["enabled"] < MIN_ENTRIES:
        return False
    if not _source_manifest(data):
        return False
    return all(stats["by_category"][c] >= MIN_PER_CATEGORY
               for c in CATEGORIES)


@lru_cache(maxsize=1)
def _load_bundled() -> dict[str, Any] | None:
    try:
        from importlib import resources
        with resources.files("content.events").joinpath(
                CATALOG_FILE).open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (ImportError, OSError, ValueError):
        try:
            p = Path(__file__).resolve().parents[2] / "content" \
                / "events" / CATALOG_FILE
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    if not isinstance(data, dict):
        return None
    errors = validate_catalog(data)
    if errors:
        return None
    return data


def bundled_catalog() -> dict[str, Any] | None:
    data = _load_bundled()
    if data is None or not _bundled_ready(data):
        return None
    return data


def bundled_version() -> str:
    data = _load_bundled() or {}
    return str(data.get("content_version") or "")


def _payout(prize: Mapping[str, Any] | None) -> int | None:
    prize = prize or {}
    if prize.get("type") == "item":
        return None
    try:
        return int(prize.get("amount") or 0)
    except (TypeError, ValueError):
        return 0


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any]:
    """Зафиксировать выбранную запись каталога ДО публикации.

    Возвращает None при битой/неполной записи — тип исключается
    fail-closed до публикации карточки и резервация освобождается.
    """
    entry = dict(content or {})
    question = _clean_text(entry.get("question"), 10, 600)
    answer = _clean_text(entry.get("answer"), 1, 120)
    accepted = entry.get("accepted")
    if not question or not answer or not isinstance(accepted, list) \
            or not accepted:
        return None
    accepted = [str(a) for a in accepted if isinstance(a, str)]
    if not accepted or normalize(accepted[0]) != normalize(answer):
        return None
    cfg: dict[str, Any] = {
        "answer_mode": "chat",
        "kind": GAME_ID,
        "content_id": str(entry.get("id") or ""),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "question": question,
        "answer": answer,
        "accepted": accepted,
        "explanation": str(entry.get("explanation") or ""),
        "source_version": str(entry.get("source_version") or ""),
    }
    return cfg


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная карточка: только вопрос и категория.

    answer/accepted/source_refs/source_version сюда НЕ попадают.
    """
    cfg = config or {}
    question = str(cfg.get("question") or "").strip()
    if not question:
        return {}
    category = str(cfg.get("content_category") or "").strip()
    label = CATEGORY_LABELS.get(category, category)
    puzzle = question
    hint = f"Категория: {label}" if label else "Угадайте ответ по вопросу."
    return {
        "puzzle": puzzle,
        "hint": hint,
        "status": "Ответьте в чат — первый правильный побеждает!",
        "rows": [],
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый точный ответ завершает событие.

    Неверные/непохожие сообщения молча игнорируются (None);
    patch пуст — в PG ничего не пишется.
    """
    if ctx.kind != "chat":
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None
    cfg = ctx.config or {}
    accepted = cfg.get("accepted") or []
    if not isinstance(accepted, list) or not accepted:
        return None
    text = ctx.text or ""
    if not answer_matches(text, accepted):
        return None
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id), "winner_ts": float(ctx.now)},
        must_absent=("winner",),
        finish="correct_answer",
        refresh=False,
        ack="Верно! Вы победили — смотрите карточку.",
    )


def compute_outcome(config: Mapping[str, Any],
                    actions: Mapping[str, Any],
                    prize: Mapping[str, Any],
                    now: float) -> dict[str, Any]:
    """Итог: единственный победитель по actions['winner']."""
    none = {"winners": [], "reason": "no_winner",
            "payout": None, "detail": "никто не ответил правильно"}
    w = (actions or {}).get("winner")
    if w is None:
        return none
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return {"winners": [], "reason": "bad_winner",
                "payout": None, "detail": "некорректный победитель"}
    return {"winners": [uid], "reason": "correct_answer",
            "payout": _payout(prize),
            "detail": "первый правильный ответ"}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки — только после завершения."""
    answer = str((config or {}).get("answer") or "").strip()
    return answer or None


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финальной карточки (категория/сложность/пояснение)."""
    cfg = config or {}
    out: list[str] = []
    cat = str(cfg.get("content_category") or "").strip()
    if cat:
        out.append(f"Категория: {CATEGORY_LABELS.get(cat, cat)}")
    diff = str(cfg.get("content_difficulty") or "").strip()
    if diff:
        labels = {"easy": "лёгкий", "medium": "средний",
                  "hard": "сложный"}
        out.append(f"Сложность: {labels.get(diff, diff)}")
    expl = str(cfg.get("explanation") or "").strip()
    if expl:
        out.append(f"Пояснение: {expl}")
    return out[:4]


SPEC = GameSpec(
    game_id=GAME_ID,
    title=TITLE,
    category=CATEGORY,
    duration=DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    version=1,
    actions=(),
    ui=UiSpec(
        icon="🔥",
        title=TITLE,
        accent=0xF97316,
        rule="Угадайте ответ по вопросу Free Fire и напишите его в чат.",
        chat_hint="Напишите ответ сообщением. Slowmode 5 сек.",
    ),
    catalog=CatalogSpec(
        validate=validate_catalog,
        bundled=bundled_catalog,
        bundled_version=bundled_version,
        entry_fields=("question", "answer", "accepted", "explanation",
                      "source_refs", "source_version", "origin",
                      "review_status"),
        required_fields=("question", "answer", "accepted"),
        locale=LOCALE,
    ),
    item_prize=True,
    slowmode=True,
    make_config=make_config,
    public_payload=public_payload,
    validate_action=validate_action,
    compute_outcome=compute_outcome,
    reveal=reveal,
    result_extra=result_extra,
)

register(SPEC)
