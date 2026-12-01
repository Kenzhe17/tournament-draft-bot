"""missing_letters — «Пропущенные буквы» (Слова, 25 с, чат).

Extension-модуль EVENT EXTENSION CONTRACT v1. Автономен:
без Discord/PG/сети на верхнем уровне; вся проверка — чистые
функции. Ответ — целое русское слово по маске вида ``К_МП_ЮТ_Р``;
побеждает первый корректный ответ в чате (slowmode 5 c —
контракт chat_first_correct).

Каталог ``content/events/missing_letters.json`` хранит для
каждой записи каноническое ``word`` и готовую ``mask`` нужной
сложности. Маска фиксируется в ``config`` при подготовке и НЕ
пересчитывается после рестарта — reveal/итог читают config.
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

from services.event_types import register
from services.event_types.spec import (
    ActionContext,
    ActionVerdict,
    CatalogSpec,
    GameSpec,
    InputMode,
    UiSpec,
)

logger = logging.getLogger(__name__)

GAME_ID = "missing_letters"
TITLE = "Пропущенные буквы"
CATEGORY = "Слова"
DURATION = 25.0
LOCALE = "ru"
CATALOG_FILENAME = "missing_letters.json"

DIFFICULTIES = ("easy", "medium", "hard")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_WORD_RE = re.compile(r"^[а-яё]+$")
_MASK_RE = re.compile(r"^[а-яё_]+$")
_ATTEMPT_RE = re.compile(r"^[а-яё]{3,30}$")
MAX_MASK_RUN = 3
MIN_PRESERVED = 3


# ------------------------------------------------------------ нормализация

def _norm(text: Any) -> str:
    """NFKC + casefold, ё→е, внешние пробелы. Внутренние
    пробелы/пунктуация НЕ удаляются — «комп ьютер» не ответ."""
    t = unicodedata.normalize("NFKC", str(text or ""))
    t = t.strip().casefold().replace("ё", "е")
    return t


def _word_key(word: Any) -> str:
    """Ключ слова: только нормализованные буквы (без пробелов)."""
    return _norm(word).replace(" ", "")


def _display_key(word: Any) -> str:
    """Ключ для маски: NFKC/casefold, но ё НЕ сводится к е —
    видимая маска обязана показывать настоящую букву слова."""
    return unicodedata.normalize("NFKC", str(word or "")) \
        .strip().casefold()


def _answer_matches(text: str, accepted: list[str] | tuple[str, ...]
                    ) -> bool:
    """Строгое совпадение целого слова после нормализации."""
    norm = _norm(text)
    if not norm:
        return False
    return any(norm == _norm(a) for a in accepted)


def attempt_shaped(text: str) -> bool:
    """Сообщение похоже на попытку-слово: только кириллица,
    3–30 букв. Цифры/эмодзи/пунктуация — обычный чат."""
    t = _norm(text)
    return bool(_ATTEMPT_RE.match(t))


# ------------------------------------------------------------- маски/каталог

def _mask_consistent(mask: str, display_key: str) -> bool:
    """Маска той же длины; '_' — пропуск, буква — совпадает
    с отображаемым словом (ё/е различаются) на этой позиции."""
    if len(mask) != len(display_key):
        return False
    for ch, wch in zip(mask, display_key):
        if ch != "_" and ch != wch:
            return False
    return True


def _mask_shape_ok(mask: str) -> bool:
    """Структурные ограничения маски: не пустая, есть пропуски
    и достаточно сохранённых букв, нет длинных серий '_'"""
    if not mask or "_" not in mask:
        return False
    preserved = sum(1 for ch in mask if ch != "_")
    if preserved < MIN_PRESERVED:
        return False
    hidden = len(mask) - preserved
    if hidden < 1:
        return False
    # Слишком лёгкая/тяжёлая маска вне рабочих границ.
    if not (0.15 <= hidden / len(mask) <= 0.80):
        return False
    run = 0
    for ch in mask:
        if ch == "_":
            run += 1
            if run > MAX_MASK_RUN:
                return False
        else:
            run = 0
    return True


def _hidden_ratio(mask: str) -> float:
    return sum(1 for ch in mask if ch == "_") / max(1, len(mask))


def _difficulty_ratio_ok(difficulty: Any, mask: str) -> bool:
    """Грубая проверка соответствия маски сложности: отсекает
    явные перекосы (hard с 1–2 буквами, easy с половиной скрытых).
    Точные квоты/вариативность обеспечивает генератор каталога."""
    r = _hidden_ratio(mask)
    if difficulty == "easy":
        return 0.15 <= r <= 0.50
    if difficulty == "medium":
        return 0.30 <= r <= 0.70
    if difficulty == "hard":
        return 0.55 <= r <= 0.85
    return False


def validate_catalog(data: Any) -> list[str]:
    """Структурная валидация каталога missing_letters. [] = ок."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if data.get("game") != GAME_ID:
        errors.append(f"game mismatch: {data.get('game')!r}")
    if data.get("locale") != LOCALE:
        errors.append("locale must be 'ru'")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"].strip():
        errors.append("content_version must be non-empty str")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["entries is not a list"]

    seen_ids: set[str] = set()
    seen_words: set[str] = set()
    seen_masks: set[str] = set()
    parsed: list[tuple[str, str, str]] = []  # (tag, word_key, mask)

    for idx, e in enumerate(entries):
        if isinstance(e, dict) and e.get("id"):
            tag = f"entries[{idx}]({e['id']})"
        else:
            tag = f"entries[{idx}]"
        if not isinstance(e, dict):
            errors.append(f"{tag}: not an object")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not _ID_RE.match(eid):
            errors.append(f"{tag}: missing/invalid id")
        elif eid in seen_ids:
            errors.append(f"{tag}: duplicate id {eid}")
        else:
            seen_ids.add(eid)

        if type(e.get("enabled")) is not bool:
            errors.append(f"{tag}: enabled must be bool")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(f"{tag}: bad difficulty {e.get('difficulty')!r}")
        cat = e.get("category")
        if not isinstance(cat, str) or not cat.strip():
            errors.append(f"{tag}: category must be non-empty str")

        word = e.get("word")
        if not isinstance(word, str) or not _WORD_RE.match(word):
            errors.append(f"{tag}: word must be lowercase cyrillic")
            continue
        wkey = _word_key(word)
        dkey = _display_key(word).replace(" ", "")
        if not (5 <= len(wkey) <= 15):
            errors.append(f"{tag}: word length {len(wkey)}")
        if wkey != _norm(word).replace(" ", "") or " " in word \
                or "-" in word or len(dkey) != len(wkey):
            errors.append(f"{tag}: word not normalized {word!r}")
        if "accepted" in e:
            errors.append(f"{tag}: 'accepted' is forbidden "
                          "(strict single word)")
        # Provenance необязательна для CC-записей, но если поля
        # есть — они обязаны быть корректного типа (аудит P1).
        src_refs = e.get("source_refs")
        if src_refs is not None and (
                not isinstance(src_refs, list) or not all(
                    isinstance(s, str) and s.strip()
                    for s in src_refs)):
            errors.append(f"{tag}: source_refs must be non-empty "
                          "string list")
        for pf in ("origin", "review_status", "source"):
            if e.get(pf) is not None and not isinstance(e[pf], str):
                errors.append(f"{tag}: {pf} must be str")
        if wkey in seen_words:
            errors.append(f"{tag}: duplicate word {word!r}")
        seen_words.add(wkey)

        mask = e.get("mask")
        if not isinstance(mask, str) or not _MASK_RE.match(mask):
            errors.append(f"{tag}: mask must be cyrillic/_ string")
            continue
        if not _mask_shape_ok(mask):
            errors.append(f"{tag}: bad mask shape {mask!r}")
        if not _mask_consistent(mask, dkey):
            errors.append(f"{tag}: mask does not match word {word!r}")
        if not _difficulty_ratio_ok(e.get("difficulty"), mask):
            errors.append(f"{tag}: mask ratio not for difficulty "
                          f"{e.get('difficulty')!r}: {mask!r}")
        mask_ok = isinstance(mask, str) and bool(_MASK_RE.match(mask)) \
            and _mask_shape_ok(mask) and _mask_consistent(mask, dkey) \
            and _difficulty_ratio_ok(e.get("difficulty"), mask)
        if mask_ok:
            if mask in seen_masks:
                errors.append(f"{tag}: duplicate mask {mask!r}")
            seen_masks.add(mask)
            parsed.append((tag, dkey, mask))

    # Уникальность в контексте каталога: маска не должна
    # подходить больше чем одному слову набора.
    by_len: dict[int, list[tuple[str, str, str]]] = {}
    for tag, dkey, mask in parsed:
        by_len.setdefault(len(mask), []).append((tag, dkey, mask))
    for length, items in by_len.items():
        for tag, dkey, mask in items:
            hits = [tk for _t, tk, _m in items
                    if all(ch == "_" or tk[i] == ch
                           for i, ch in enumerate(mask))]
            if len(hits) != 1 or hits[0] != dkey:
                errors.append(
                    f"{tag}: ambiguous mask {mask!r} "
                    f"matches {len(hits)} catalog words")
    return errors


# ------------------------------------------------------------- bundled

def _import_catalog_file():
    """importlib.resources → filesystem fallback (как
    services/event_content._import_file)."""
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
        logger.exception("missing_letters catalog load failed")
        return None
    errors = validate_catalog(data)
    if errors:
        logger.error("missing_letters catalog invalid: %s",
                     errors[:10])
        return None
    return data


def bundled_catalog() -> dict[str, Any] | None:
    return _load_bundled()


def bundled_version() -> str:
    data = bundled_catalog()
    return str((data or {}).get("content_version") or "")


# ------------------------------------------------------------- config/UI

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

    Маска и слово берутся из записи как есть — после restart
    ничего не пересчитывается (config — единственный источник).
    """
    entry = dict(content or {})
    word = str(entry.get("word") or "").strip()
    mask = str(entry.get("mask") or "").strip()
    if not word or not mask:
        raise ValueError("missing_letters requires catalog entry")
    dkey = _display_key(word).replace(" ", "")
    if not _mask_consistent(mask, dkey):
        raise ValueError("missing_letters mask/word mismatch")
    cfg: dict[str, Any] = {
        "answer_mode": "chat",
        "kind": "missing_letters",
        "content_id": str(entry.get("id") or ""),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "word": word,
        "accepted": [word],
        "mask": mask,
    }
    return cfg


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная часть карточки: маска и категория. Ответ,
    accepted и content_id сюда НЕ попадают."""
    cfg = config or {}
    mask = str(cfg.get("mask") or "").strip()
    category = str(cfg.get("content_category") or "").strip()
    puzzle = f"## {mask}" if mask else ""
    hint = f"Категория: {category}" if category else \
        "Впишите слово целиком"
    return {
        "puzzle": puzzle,
        "hint": hint,
        "status": "Приём ответов",
        "counter": "",
        "rows": [],
        "hide_rule": False,
    }


def validate_action(ctx: ActionContext) -> ActionVerdict:
    """chat_first_correct: первый верный ответ побеждает.

    Неверные/непохожие сообщения молча игнорируются (ok=False,
    deny=None); patch пуст — в PG ничего не пишется."""
    if ctx.kind != "chat":
        return ActionVerdict(ok=False)
    if "winner" in (ctx.actions or {}):
        return ActionVerdict(ok=False)
    text = ctx.text or ""
    if not attempt_shaped(text):
        return ActionVerdict(ok=False)
    cfg = ctx.config or {}
    word = str(cfg.get("word") or "")
    accepted = cfg.get("accepted") or ([word] if word else [])
    if not word or not _answer_matches(text, accepted):
        return ActionVerdict(ok=False)
    now = float(ctx.now)
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id), "winner_ts": now},
        must_absent=("winner",),
        finish="correct_answer",
        refresh=False,
        ack=None,
    )


def compute_outcome(config: Mapping[str, Any],
                    actions: Mapping[str, Any],
                    prize: Mapping[str, Any],
                    now: float) -> dict[str, Any]:
    """Итог: единственный победитель по actions['winner']."""
    none = {"winners": [], "reason": "no_winner",
            "payout": None, "detail": ""}
    w = (actions or {}).get("winner")
    if w is None:
        return none
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return none
    return {"winners": [uid], "reason": "correct_answer",
            "payout": _payout(prize),
            "detail": str((config or {}).get("mask") or "")}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки — только после финиша."""
    word = str((config or {}).get("word") or "").strip()
    return word or None


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финальной карточки (категория/сложность)."""
    cfg = config or {}
    out: list[str] = []
    cat = str(cfg.get("content_category") or "").strip()
    diff = str(cfg.get("content_difficulty") or "").strip()
    if cat:
        out.append(f"Категория: {cat}")
    if diff:
        out.append(f"Сложность: {diff}")
    return out[:8]


def seed_fingerprint(entry: Mapping[str, Any]) -> str:
    """Стабильный fingerprint записи (id+word+mask+difficulty)."""
    raw = "|".join(str(entry.get(k) or "") for k in
                   ("id", "word", "mask", "difficulty"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


SPEC = GameSpec(
    game_id=GAME_ID,
    title=TITLE,
    category=CATEGORY,
    duration=DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    ui=UiSpec(
        icon="🔤",
        title=TITLE,
        accent=0x3498DB,
        rule="Угадайте слово по маске и напишите его в чат.",
        chat_hint="Напишите целое слово в чат. Slowmode 5 сек.",
    ),
    catalog=CatalogSpec(
        validate=validate_catalog,
        bundled=bundled_catalog,
        bundled_version=bundled_version,
        entry_fields=("word", "mask", "category", "source_refs"),
        required_fields=("word", "mask", "category"),
        locale=LOCALE,
    ),
    make_config=make_config,
    public_payload=public_payload,
    validate_action=validate_action,
    compute_outcome=compute_outcome,
    reveal=reveal,
    attempt_shaped=attempt_shaped,
    result_extra=result_extra,
    seed_fingerprint=seed_fingerprint,
)

register(SPEC)
