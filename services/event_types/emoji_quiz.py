"""emoji_quiz — «Угадай название по эмодзи» (EVENT EXTENSION CONTRACT v1).

Чат-ивент категории «Кино/аниме/мультфильмы/игры»: движок
показывает emoji-ребус, игроки 30 секунд называют произведение
в чат, побеждает первый точный ответ. Slowmode 5 c — обязательная
часть chat_first_correct.

Каталог ``content/events/emoji_quiz.json`` — 250 оригинальных
ребусов (bundled, CatalogSpec). Медиа нет: ребус — это сам
текст из эмодзи, MediaSpec не требуется.

Все хуки — чистые функции без I/O. Секрет (answer/accepted/
explanation/content_id) живёт только в ``config`` и раскрывается
через ``reveal``/``result_extra`` после завершения;
``public_payload`` показывает лишь последовательность эмодзи
и категорию.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from collections.abc import Mapping
from functools import cache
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

logger = logging.getLogger(__name__)

GAME_ID = "emoji_quiz"
TITLE = "Эмодзи-квиз"
CATEGORY = "Кино и игры"
DURATION = 30.0
LOCALE = "ru"
CATALOG_FILENAME = "emoji_quiz.json"

DIFFICULTIES = ("easy", "medium", "hard")
CATEGORIES = ("Кино", "Аниме", "Мультфильмы", "Игры")
# Canonical work_id: "<kind>:<slug>" — стабильный идентификатор
# произведения для Auto Content Engine и дедупликации.
# Префикс обязан соответствовать категории записи.
WORK_PREFIX = {"Кино": "film", "Аниме": "anime",
               "Мультфильмы": "cartoon", "Игры": "game"}
_WORK_ID_RE = re.compile(r"^[a-z]+:[a-z0-9][a-z0-9_-]{1,60}$")

_ID_RE = re.compile(r"^emoji_[a-z0-9_]{3,64}$")
_TAG_RE = re.compile(r"[<@`]")
_EMOJI_RANGES = (
    (0x1F000, 0x1FAFF),
    (0x2600, 0x27BF),
    (0x2300, 0x23FF),
    (0x2B00, 0x2BFF),
    (0x2190, 0x21FF),
)
_KEYCAP_BASES = "0123456789#*"

# «Попытко-образный» ответ: название произведения/игры —
# слова буквами и цифрами через пробелы и типичную пунктуацию
# названий (Re:Zero, Steins;Gate, KonoSuba: God's Blessing…,
# Ranma 1/2, Aaahh!!! Real Monsters). Эмодзи и служебные
# символы отсекаются — обычный чат не считается попыткой.
_ATTEMPT_RE = re.compile(
    r"^[^\W_]+(?:[ .,!?;:'’()\-–—&/]+[^\W_]+)*[.!?…]*$",
    re.UNICODE)


def _is_emoji_char(ch: str) -> bool:
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _EMOJI_RANGES)


def _emoji_units(puzzle: str) -> int | None:
    """Число emoji-юнитов; None — есть не-emoji символ.

    Учитывает ZWJ/variation selectors/skin tones/keycaps и
    парные флаги как один юнит; 3–7 юнитов — требование ТЗ.
    """
    if not isinstance(puzzle, str) or not puzzle.strip():
        return None
    count = 0
    i = 0
    n = len(puzzle)
    pending_regional = False
    in_zwj = False
    while i < n:
        ch = puzzle[i]
        cp = ord(ch)
        if ch.isspace():
            i += 1
            continue
        if ch == "\u200d":  # ZWJ: следующий emoji — часть юнита
            in_zwj = True
            i += 1
            continue
        if cp == 0xFE0F or 0x1F3FB <= cp <= 0x1F3FF:
            i += 1
            continue
        if 0x1F1E6 <= cp <= 0x1F1FF:
            # Два regional indicators = один флаг.
            if pending_regional:
                pending_regional = False
            else:
                pending_regional = True
                count += 1
            in_zwj = False
            i += 1
            continue
        pending_regional = False
        if ch in _KEYCAP_BASES and i + 2 < n and \
                puzzle[i + 1] == "\ufe0f" and \
                puzzle[i + 2] == "\u20e3":
            count += 1
            in_zwj = False
            i += 3
            continue
        if not _is_emoji_char(ch):
            return None
        if not in_zwj:
            count += 1
        in_zwj = False
        i += 1
    if pending_regional or in_zwj:
        return None
    return count


# ------------------------------------------------------------ нормализация

def normalize(value: Any) -> str:
    """NFKC/casefold, ё→е; только буквы/цифры через один пробел.

    Дефисы/пробелы/апострофы схлопываются в пробел, остальная
    пунктуация отбрасывается — «Re:Zero» ≡ «rezero», но
    «Немо» ≠ «В поисках Немо» (substring не засчитывается).
    """
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFKC", value).casefold().strip()
    s = s.replace("ё", "е")
    out: list[str] = []
    for ch in s:
        if ch.isalnum():
            out.append(ch)
        elif ch.isspace() or ch in "-–—_" or ch == "'":
            out.append(" ")
    return " ".join("".join(out).split())


_norm = normalize


def answer_matches(text: str, accepted: Any) -> bool:
    """Строгое равенство нормализованного ответа. Без substring,
    fuzzy и смешения кириллицы/латиницы."""
    n = normalize(text)
    if not n or not isinstance(accepted, (list, tuple, set)):
        return False
    return any(n == normalize(a) for a in accepted)


def attempt_shaped(text: str) -> bool:
    """Сообщение похоже на попытку-название: слова/цифры
    с типичной пунктуацией названий, ≤120 символов, без эмодзи
    и хотя бы одна буква."""
    t = (text or "").strip()
    if not (0 < len(t) <= 120):
        return False
    if not any(ch.isalpha() for ch in t):
        return False
    return bool(_ATTEMPT_RE.match(t))


# ------------------------------------------------------------- каталог

def _entry_tag(entry: Any, idx: int) -> str:
    if isinstance(entry, dict) and entry.get("id"):
        return f"entries[{idx}]({entry['id']})"
    return f"entries[{idx}]"


def validate_catalog(data: Any) -> list[str]:
    """Структурная валидация каталога emoji_quiz. [] = ок.

    Проверяются схема, отдельные записи и кросс-записные
    коллизии (id/puzzle/answer/accepted-алиасы). Глобальные
    минимумы покрытия каталога здесь НЕ проверяются: панель
    валидирует patch/import частичных наборов, а bundled-файл
    дополнительно проходит ``_coverage_errors`` при загрузке.
    """
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["catalog: object required"]
    expected_keys = {
        "schema_version", "content_version", "locale", "game",
        "entries",
    }
    missing = expected_keys - set(data)
    if missing:
        errors.append(f"catalog: missing keys {sorted(missing)}")
    if data.get("game") != GAME_ID:
        errors.append(f"catalog: game must be {GAME_ID!r}")
    if data.get("locale") != LOCALE:
        errors.append("catalog: locale must be 'ru'")
    if data.get("schema_version") != 1:
        errors.append("catalog: schema_version must be 1")
    if not isinstance(data.get("content_version"), str) or \
            not data["content_version"].strip():
        errors.append("catalog: invalid content_version")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["catalog: entries must be list"]

    seen_ids: set[str] = set()
    seen_puzzles: set[str] = set()
    seen_answers: set[str] = set()
    seen_sequences: dict[str, str] = {}
    seen_work_ids: set[str] = set()
    global_acc: dict[str, str] = {}

    for idx, entry in enumerate(entries):
        tag = _entry_tag(entry, idx)
        if not isinstance(entry, dict):
            errors.append(f"{tag}: object required")
            continue
        eid = entry.get("id")
        if not isinstance(eid, str) or not _ID_RE.fullmatch(eid):
            errors.append(f"{tag}: invalid id {eid!r}")
        elif eid in seen_ids:
            errors.append(f"{tag}: duplicate id {eid}")
        else:
            seen_ids.add(eid)
            tag = eid

        puzzle = entry.get("puzzle")
        units = _emoji_units(puzzle) if isinstance(puzzle, str) else None
        if units is None or not (3 <= units <= 7):
            errors.append(
                f"{tag}: puzzle must contain 3-7 emoji units")
        else:
            canonical = "".join(
                ch for ch in unicodedata.normalize("NFC", puzzle)
                if not ch.isspace())
            if canonical in seen_puzzles:
                errors.append(f"{tag}: duplicate puzzle")
            seen_puzzles.add(canonical)
            # Одинаковый набор emoji в другом порядке — другой
            # ребус, но точная перестановка без смысла запрещена.
            seq_key = "".join(sorted(canonical))
            if seq_key in seen_sequences and \
                    seen_sequences[seq_key] != canonical:
                errors.append(
                    f"{tag}: suspicious emoji permutation of "
                    f"{seen_sequences[seq_key]!r}")
            elif seq_key not in seen_sequences:
                seen_sequences[seq_key] = canonical

        category = entry.get("category")
        if category not in CATEGORIES:
            errors.append(f"{tag}: invalid category {category!r}")
        work_id = entry.get("work_id")
        if not isinstance(work_id, str) or \
                not _WORK_ID_RE.match(work_id):
            errors.append(f"{tag}: invalid work_id {work_id!r}")
        elif category in WORK_PREFIX and \
                not work_id.startswith(WORK_PREFIX[category] + ":"):
            errors.append(
                f"{tag}: work_id {work_id!r} prefix != category")
        elif work_id in seen_work_ids:
            errors.append(f"{tag}: duplicate work_id {work_id!r}")
        else:
            seen_work_ids.add(work_id)
        difficulty = entry.get("difficulty")
        if difficulty not in DIFFICULTIES:
            errors.append(f"{tag}: invalid difficulty {difficulty!r}")
        if type(entry.get("enabled")) is not bool:
            errors.append(f"{tag}: enabled must be bool")

        answer = entry.get("answer")
        accepted = entry.get("accepted")
        answer_norm = ""
        if not isinstance(answer, str) or not answer.strip():
            errors.append(f"{tag}: missing answer")
        else:
            answer_norm = normalize(answer)
            if not answer_norm:
                errors.append(f"{tag}: answer has no letters/digits")
            elif len(answer_norm) > 120:
                errors.append(f"{tag}: answer too long")
        if answer_norm:
            if answer_norm in seen_answers:
                errors.append(f"{tag}: duplicate answer {answer!r}")
            seen_answers.add(answer_norm)
        if not isinstance(accepted, list) or not accepted or \
                len(accepted) > 24 or any(
                    not isinstance(a, str) or not a.strip()
                    for a in accepted):
            errors.append(f"{tag}: accepted must be non-empty "
                          "string list")
        else:
            norms = [normalize(a) for a in accepted]
            if any(not n for n in norms):
                errors.append(f"{tag}: empty normalized accepted")
            if len(set(norms)) != len(norms):
                errors.append(f"{tag}: duplicate normalized accepted")
            if answer_norm and answer_norm not in norms:
                errors.append(f"{tag}: answer not in accepted")
            for a, n in zip(accepted, norms):
                if not n:
                    continue
                if n in global_acc and global_acc[n] != str(eid):
                    errors.append(
                        f"{tag}: accepted {a!r} shared with "
                        f"{global_acc[n]!r}")
                else:
                    global_acc[n] = str(eid)

        for field, value in (("answer", answer),
                             ("puzzle", puzzle),
                             ("explanation",
                              entry.get("explanation"))):
            if isinstance(value, str) and _TAG_RE.search(value):
                errors.append(f"{tag}: unsafe {field}")
        if isinstance(accepted, list):
            for a in accepted:
                if isinstance(a, str) and _TAG_RE.search(a):
                    errors.append(f"{tag}: unsafe accepted alias")

        expl = entry.get("explanation")
        if not isinstance(expl, str) or not expl.strip():
            errors.append(f"{tag}: missing explanation")
        elif len(expl.strip()) > 500 or _TAG_RE.search(expl):
            errors.append(f"{tag}: invalid explanation")

        refs = entry.get("source_refs")
        if not isinstance(refs, list) or not refs or any(
                not isinstance(r, str) or not r.strip()
                for r in refs):
            errors.append(f"{tag}: missing source_refs")
        if entry.get("origin") != "original_rebus":
            errors.append(f"{tag}: origin must be 'original_rebus'")
        if entry.get("review_status") != "editorial_reviewed":
            errors.append(f"{tag}: review_status must be "
                          "'editorial_reviewed'")
    return errors


def _coverage_errors(data: Any) -> list[str]:
    """Редакционные минимумы ПОЛНОГО bundled-каталога.

    Применяется только при загрузке shipped-файла — Control
    Center может легально держать частичный/отключённый
    рабочий каталог, поэтому в ``validate_catalog`` не входит.
    """
    entries = (data or {}).get("entries")
    if not isinstance(entries, list):
        return []
    counts = {d: 0 for d in DIFFICULTIES}
    cat_counts = {c: 0 for c in CATEGORIES}
    for e in entries:
        if not isinstance(e, dict):
            continue
        if e.get("difficulty") in counts:
            counts[e["difficulty"]] += 1
        if e.get("category") in cat_counts:
            cat_counts[e["category"]] += 1
    errors: list[str] = []
    # Floors для bundled-файла (~30 записей, KZ-reset редакция):
    # фактическое распределение 18/9/3 и ≥7 на категорию.
    if counts["easy"] < 15 or counts["medium"] < 8 or \
            counts["hard"] < 2:
        errors.append(f"catalog: difficulty coverage {counts}")
    if min(cat_counts.values()) < 5:
        errors.append(f"catalog: category coverage {cat_counts}")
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
        logger.exception("emoji_quiz catalog load failed")
        return None
    if not isinstance(data, dict):
        return None
    errors = validate_catalog(data) + _coverage_errors(data)
    if errors:
        logger.error("emoji_quiz catalog invalid: %s", errors[:10])
        return None
    return data


def bundled_catalog() -> dict[str, Any] | None:
    return _load_bundled()


def bundled_version() -> str:
    data = bundled_catalog()
    return str((data or {}).get("content_version") or "")


def load_catalog() -> dict[str, Any]:
    """Bundled-каталог для тестов/генератора; ValueError при
    невалидности (включая coverage)."""
    data = bundled_catalog()
    if data is None:
        raise ValueError("emoji_quiz bundled catalog unavailable")
    return data


def stable_id(puzzle: str) -> str:
    canon = "".join(ch for ch in unicodedata.normalize("NFC", puzzle)
                    if not ch.isspace())
    return "emoji_" + hashlib.sha256(canon.encode("utf-8")) \
        .hexdigest()[:12]


# ------------------------------------------------------------- хуки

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
                ) -> dict[str, Any] | None:
    """Скрытая конфигурация: ребус + ответ + алиасы + объяснение.

    Возвращает None при битой/неполной записи — тип пропускается
    fail-closed до публикации карточки. ``answer_keys`` —
    нормализованные ключи для O(1)-сравнения в validate_action.
    """
    entry = content or {}
    puzzle = str(entry.get("puzzle") or "").strip()
    answer = str(entry.get("answer") or "").strip()
    accepted = entry.get("accepted")
    if not puzzle or not answer or \
            not isinstance(accepted, list) or not accepted:
        return None
    keys = sorted({normalize(a) for a in accepted if normalize(a)} |
                  {normalize(answer)})
    keys = [k for k in keys if k]
    if not keys:
        return None
    return {
        "game": GAME_ID,
        "answer_mode": "chat",
        "content_id": str(entry.get("id") or ""),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "work_id": str(entry.get("work_id") or ""),
        "puzzle": puzzle,
        "answer": answer,
        "accepted": [str(a) for a in accepted],
        "answer_keys": keys,
        "explanation": str(entry.get("explanation") or ""),
    }


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная часть карточки: только ребус и категория.
    Ответ, accepted, answer_keys и content_id сюда НЕ попадают."""
    cfg = config or {}
    puzzle = str(cfg.get("puzzle") or "").strip()
    category = str(cfg.get("content_category") or "").strip()
    return {
        "puzzle": puzzle or "Угадайте название по эмодзи!",
        "hint": (f"Категория: {category}" if category
                 else "Угадайте название по эмодзи!"),
        "status": "Приём ответов",
        "counter": "",
        "rows": [],
        "hide_rule": False,
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый точный ответ побеждает.

    Неверные/непохожие сообщения молча игнорируются (None);
    winner-guard в ActionVerdict + must_absent гарантируют
    единственного победителя при гонке."""
    if ctx.kind != "chat":
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None
    keys = (ctx.config or {}).get("answer_keys")
    if not isinstance(keys, (list, tuple, set)) or not keys:
        return None
    n = normalize(ctx.text)
    if not n or n not in set(keys):
        return None
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id), "winner_ts": ctx.now},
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
    none = {"winners": [], "reason": "timeout",
            "payout": None, "detail": "никто не угадал"}
    w = (actions or {}).get("winner")
    if w is None:
        return none
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return none
    answer = str((config or {}).get("answer") or "")
    return {"winners": [uid], "reason": "correct_answer",
            "payout": _payout(prize),
            "detail": f"ответ: {answer}" if answer else ""}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки — только после финиша."""
    answer = str((config or {}).get("answer") or "").strip()
    return answer or None


_DIFFICULTY_RU = {"easy": "лёгкая", "medium": "средняя",
                  "hard": "сложная"}


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финала: категория/сложность и объяснение
    ребуса — «почему эмодзи значат именно это»."""
    cfg = config or {}
    out: list[str] = []
    cat = str(cfg.get("content_category") or "").strip()
    diff = _DIFFICULTY_RU.get(
        str(cfg.get("content_difficulty") or ""), "")
    meta = " · ".join(p for p in (cat, diff) if p)
    if meta:
        out.append(meta)
    expl = str(cfg.get("explanation") or "").strip()
    if expl:
        out.append(expl)
    return out[:8]


def seed_fingerprint(entry: Mapping[str, Any]) -> str:
    """Стабильный fingerprint записи (id+puzzle+answer+difficulty)."""
    raw = "|".join(str(entry.get(k) or "") for k in
                   ("id", "puzzle", "answer", "difficulty"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ------------------------------------------------------------- SPEC

_CATALOG = CatalogSpec(
    validate=validate_catalog,
    bundled=bundled_catalog,
    bundled_version=bundled_version,
    entry_fields=("puzzle", "answer", "accepted", "explanation",
                  "source_refs", "work_id"),
    required_fields=("puzzle", "answer", "accepted", "explanation",
                     "work_id"),
    locale=LOCALE,
)

SPEC = GameSpec(
    game_id=GAME_ID,
    title=TITLE,
    category=CATEGORY,
    duration=DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    ui=UiSpec(
        icon="🧩",
        title=TITLE,
        accent=0xE67E22,
        rule="Угадайте название по эмодзи-ребусу и напишите "
             "его в чат.",
        chat_hint="Напишите название (RU / EN / оригинал). "
                  "Slowmode 5 сек.",
    ),
    catalog=_CATALOG,
    item_prize=True,
    slowmode=True,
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
