"""odd_one_out — «Лишний элемент» (EVENTS EXPANSION, contract v1).

Extension-игра по ``docs/EVENT_EXTENSION_CONTRACT.md``:
- ``input_mode`` = ``chat_first_correct``: ответ обычным сообщением
  в чат, slowmode 5 c, первый верный ответ завершает событие;
- ``duration`` = 25 c;
- каталог ``content/events/odd_one_out.json`` — 238 own-authored
  заданий (science/language/logic/geography/games/everyday,
  включая emoji-наборы). Медиа нет — игра текстовая.

Механика: публичный критерий сравнения + 4–5 перемешанных
объектов; ответ — название объекта или его номер (номер
принимается только при ``numbered: true`` — соответствие
номер→объект зафиксировано в ``config`` при подготовке).

Все хуки — чистые функции без I/O. Секрет (какой объект лишний,
accepted-ключи, позиция) живёт только в ``config``; раскрытие —
через ``reveal``/``result_extra`` после завершения.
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

from services.event_types.spec import (
    ActionContext,
    ActionVerdict,
    CatalogSpec,
    GameSpec,
    InputMode,
    UiSpec,
)
from services.event_types import register

logger = logging.getLogger(__name__)

GAME_ID = "odd_one_out"
TITLE = "Лишний элемент"
CATEGORY = "Логика"
DURATION = 25.0
LOCALE = "ru"
CATALOG_FILENAME = "odd_one_out.json"

DIFFICULTIES = ("easy", "medium", "hard")
CATEGORIES = ("science", "language", "logic", "geography",
              "games", "everyday")
CATEGORY_LABELS = {
    "science": "Наука",
    "language": "Язык",
    "logic": "Логика",
    "geography": "География",
    "games": "Игры и развлечения",
    "everyday": "Быт",
}
DIFFICULTY_LABELS = {"easy": "лёгкий", "medium": "средний",
                     "hard": "сложный"}

_ID_RE = re.compile(r"^ooo_\d{4,}$")
_UNSAFE = ("<@", "@everyone", "@here", "```")
_ATTEMPT_MAX = 120


# ------------------------------------------------------------ normalize

def _norm(text: Any) -> str:
    """Текстовая нормализация: NFC, casefold, ё→е, буквы/цифры/
    пробелы; дефисы/подчёркивания → пробел (как
    event_content.normalize_answer)."""
    t = unicodedata.normalize("NFC", str(text or ""))
    t = t.strip().lower().replace("ё", "е")
    out = []
    for ch in t:
        if ch.isalnum() or ch.isspace():
            out.append(ch)
        elif ch in "-–—_":
            out.append(" ")
    return " ".join("".join(out).split())


def _norm_raw(text: Any) -> str:
    """Сырая форма для emoji/символьных ответов: NFC, без пробелов
    и variation selector U+FE0F."""
    t = unicodedata.normalize("NFC", str(text or ""))
    return "".join(t.split()).replace("️", "")


def _is_symbol(item: Any) -> bool:
    """Emoji/символьный объект: нет ни одной буквы. Цифры без
    букв (включая keycap-эмодзи 1️⃣) считаются символами —
    текстовые числовые задания используют numbered=False."""
    return not any(ch.isalpha() for ch in unicodedata.normalize(
        "NFC", str(item or "")))


def _item_key(item: Any) -> str:
    """Ключ уникальности объекта: текст — _norm, символ — raw."""
    if _is_symbol(item):
        return "S:" + _norm_raw(item)
    return "T:" + _norm(item)


def _plain_number(text: Any) -> bool:
    """«Чистое» число-позиция: только цифры, без emoji-обёртки."""
    t = str(text or "").strip()
    return bool(t.isdigit()) and _norm(t) == t


def attempt_shaped(text: str) -> bool:
    """Попытко-образность: короткое сообщение без переносов —
    слова, цифры (номер объекта), emoji-ответы."""
    t = (text or "").strip()
    return 0 < len(t) <= _ATTEMPT_MAX and "\n" not in t \
        and "\r" not in t


# ------------------------------------------------------------- catalog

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
        logger.exception("odd_one_out catalog load failed")
        return None
    errors = validate_catalog(data)
    if errors:
        logger.error("odd_one_out catalog invalid: %s", errors[:10])
        return None
    return data


def bundled_catalog() -> dict[str, Any] | None:
    return _load_bundled()


def bundled_version() -> str:
    data = bundled_catalog()
    return str((data or {}).get("content_version") or "")


def validate_catalog(data: Any) -> list[str]:
    """Структурная валидация pseudo-каталога (CatalogSpec.validate).

    Принимает и bundled-формат (с answer_index), и записи панели
    без answer_index — индекс выводится по значению answer."""
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    errors: list[str] = []
    if data.get("game") != GAME_ID:
        errors.append(f"game mismatch: {data.get('game')!r}")
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if data.get("locale") != LOCALE:
        errors.append("locale must be 'ru'")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"].strip():
        errors.append("content_version must be non-empty str")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["entries must be a list"]

    seen_ids: set[str] = set()
    seen_sigs: set[str] = set()
    for idx, e in enumerate(entries):
        tag = f"entries[{idx}]"
        if not isinstance(e, dict):
            errors.append(f"{tag}: not an object")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not _ID_RE.match(eid):
            errors.append(f"{tag}: missing/invalid id")
        elif eid in seen_ids:
            errors.append(f"{tag}: duplicate id {eid!r}")
        else:
            seen_ids.add(eid)
            tag = f"entries[{idx}]({eid})"

        if type(e.get("enabled")) is not bool:
            errors.append(f"{tag}: enabled must be bool")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(f"{tag}: bad difficulty {e.get('difficulty')!r}")
        if e.get("category") not in CATEGORIES:
            errors.append(f"{tag}: bad category {e.get('category')!r}")

        crit = e.get("criterion")
        if not isinstance(crit, str) or not 3 <= len(crit.strip()) <= 160:
            errors.append(f"{tag}: invalid criterion")
        elif any(x in crit for x in _UNSAFE):
            errors.append(f"{tag}: unsafe criterion")

        items = e.get("items")
        items_ok = isinstance(items, list) and 4 <= len(items) <= 5
        if not items_ok:
            errors.append(f"{tag}: items must be list of 4-5")
            items = []
        else:
            keys = []
            for it in items:
                if not isinstance(it, str) or not 1 <= len(it.strip()) <= 80:
                    errors.append(f"{tag}: invalid item {it!r}")
                elif any(x in it for x in _UNSAFE):
                    errors.append(f"{tag}: unsafe item {it!r}")
                keys.append(_item_key(it) if isinstance(it, str) else "?")
            if len(set(keys)) != len(keys):
                errors.append(f"{tag}: duplicate/ambiguous items "
                              f"{items!r}")

        answer = e.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            errors.append(f"{tag}: missing answer")
        elif items:
            try:
                idx_answer = items.index(answer)
            except ValueError:
                idx_answer = -1
            ai = e.get("answer_index")
            if ai is not None:
                if not isinstance(ai, int) or isinstance(ai, bool) \
                        or not 0 <= ai < len(items) \
                        or items[ai] != answer:
                    errors.append(
                        f"{tag}: answer_index/answer mismatch")
            elif idx_answer < 0:
                errors.append(f"{tag}: answer not in items")

        acc = e.get("accepted")
        acc_ok = isinstance(acc, list) and 1 <= len(acc) <= 10 \
            and all(isinstance(a, str) and a.strip() for a in acc)
        if not acc_ok:
            errors.append(f"{tag}: accepted must be non-empty str list")
        else:
            if isinstance(answer, str):
                a0 = acc[0]
                same = (_norm(a0) == _norm(answer)) or \
                    (_norm_raw(a0) == _norm_raw(answer))
                if not same:
                    errors.append(f"{tag}: accepted[0] != answer")
            seen_acc: set[str] = set()
            for a in acc:
                k = ("S:" + _norm_raw(a)) if _is_symbol(a) \
                    else ("T:" + _norm(a))
                if not k[2:]:
                    errors.append(f"{tag}: empty alias {a!r}")
                elif k in seen_acc:
                    errors.append(f"{tag}: duplicate alias {a!r}")
                seen_acc.add(k)
                # алиас не должен совпадать с другим объектом
                ak = k
                for it in items:
                    if it == answer:
                        continue
                    if _item_key(it) == ak:
                        errors.append(
                            f"{tag}: alias {a!r} collides with "
                            f"item {it!r}")

        numbered = e.get("numbered", True)
        if type(numbered) is not bool:
            errors.append(f"{tag}: numbered must be bool")
        if numbered is True and items:
            pos = {str(i + 1) for i in range(len(items))}

            def _plain(s: Any) -> bool:
                return _plain_number(s) and _norm(s) in pos

            for it in items:
                # конфликт только у «чистого» числа; emoji-варианты
                # (1️⃣) не считаются
                if isinstance(it, str) and _plain(it):
                    errors.append(
                        f"{tag}: item {it!r} collides with "
                        "position number")
            for a in acc if acc_ok else []:
                if _plain(a):
                    errors.append(
                        f"{tag}: alias {a!r} collides with "
                        "position number")

        expl = e.get("explanation")
        if not isinstance(expl, str) or not 10 <= len(expl.strip()) <= 400:
            errors.append(f"{tag}: invalid explanation")
        elif any(x in expl for x in _UNSAFE):
            errors.append(f"{tag}: unsafe explanation")
        elif isinstance(answer, str) and isinstance(crit, str) \
                and not _is_symbol(answer):
            na = _norm(answer)
            if na and len(na) >= 3 and na in _norm(crit):
                errors.append(f"{tag}: criterion contains answer")

        for f in ("source", "license"):
            v = e.get(f)
            if not isinstance(v, str) or not v.strip():
                errors.append(f"{tag}: missing {f}")
        refs = e.get("source_refs")
        if not isinstance(refs, list) or not refs \
                or any(not isinstance(r, str) or not r.strip()
                       for r in refs):
            errors.append(f"{tag}: missing source_refs")

        # дубликат вопроса = тот же критерий И тот же набор объектов
        if items_ok:
            sig = _norm(crit or "") + "|" + "|".join(
                sorted(_item_key(i) for i in items))
            if sig in seen_sigs:
                errors.append(f"{tag}: duplicate question")
            seen_sigs.add(sig)
    return errors


_CATALOG = CatalogSpec(
    validate=validate_catalog,
    bundled=bundled_catalog,
    bundled_version=bundled_version,
    entry_fields=("criterion", "items", "answer", "accepted",
                  "explanation", "numbered"),
    required_fields=("criterion", "items", "answer", "accepted"),
    locale=LOCALE,
)


# ------------------------------------------------------------- config/UI

def _payout(prize: Mapping[str, Any] | None) -> int | None:
    prize = prize or {}
    if prize.get("type") == "item":
        return None
    try:
        return int(prize.get("amount") or 0)
    except (TypeError, ValueError):
        return 0


def _entry_index(entry: Mapping[str, Any]) -> int:
    """Позиция правильного объекта в исходном items: по
    answer_index (сверено со значением) или по значению answer."""
    items = [str(i) for i in entry.get("items") or []]
    answer = str(entry.get("answer") or "")
    ai = entry.get("answer_index")
    if isinstance(ai, int) and not isinstance(ai, bool) \
            and 0 <= ai < len(items) and items[ai] == answer:
        return ai
    try:
        return items.index(answer)
    except ValueError:
        return -1


def _answer_keys(entry: Mapping[str, Any]) -> tuple[list[str],
                                                   list[str]]:
    """(нормализованные текстовые ключи, сырые символные ключи)."""
    answer = str(entry.get("answer") or "")
    acc = [str(a) for a in entry.get("accepted") or [answer]]
    text_keys: set[str] = set()
    raw_keys: set[str] = set()
    for a in acc:
        if _is_symbol(a):
            r = _norm_raw(a)
            if r:
                raw_keys.add(r)
        else:
            n = _norm(a)
            if n:
                text_keys.add(n)
    # ответ-символ тоже должен матчиться по raw
    if _is_symbol(answer):
        r = _norm_raw(answer)
        if r:
            raw_keys.add(r)
    else:
        n = _norm(answer)
        if n:
            text_keys.add(n)
    return sorted(text_keys), sorted(raw_keys)


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any]:
    """Скрытая конфигурация ДО публикации карточки.

    Перемешивает позиции объектов и фиксирует соответствие
    номер→объект (``items`` в показанном порядке +
    ``answer_position``). Fail-closed: неполная/битая запись →
    ValueError (тип пропускается до публикации)."""
    if not isinstance(content, dict):
        raise ValueError("odd_one_out requires catalog entry")
    entry = dict(content)
    items = [str(i) for i in entry.get("items") or []]
    answer = str(entry.get("answer") or "")
    if not 4 <= len(items) <= 5 or not answer.strip():
        raise ValueError("odd_one_out bad entry")
    if _entry_index(entry) < 0:
        raise ValueError("odd_one_out answer not in items")
    shown = list(items)
    rng.shuffle(shown)
    try:
        shown_pos = shown.index(answer)
    except ValueError:
        raise ValueError("odd_one_out answer not in items")
    text_keys, raw_keys = _answer_keys(entry)
    if not text_keys and not raw_keys:
        raise ValueError("odd_one_out empty answer keys")
    return {
        "answer_mode": "chat",
        "kind": GAME_ID,
        "content_id": str(entry.get("id") or ""),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "criterion": str(entry.get("criterion") or ""),
        "items": shown,
        "answer_position": shown_pos,
        "answer": answer,
        "answer_keys": text_keys,
        "answer_raw_keys": raw_keys,
        "explanation": str(entry.get("explanation") or ""),
        "numbered": bool(entry.get("numbered", True)),
    }


def _items_text(config: Mapping[str, Any]) -> str:
    items = [str(i) for i in (config.get("items") or [])]
    numbered = bool(config.get("numbered", True))
    lines = []
    for i, it in enumerate(items, 1):
        lines.append(f"{i}. {it}" if numbered else f"• {it}")
    return "\n".join(lines)


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная карточка: критерий + объекты. Секреты
    (answer/keys/position) сюда НЕ попадают."""
    cfg = config or {}
    crit = str(cfg.get("criterion") or "").strip()
    items_text = _items_text(cfg)
    puzzle = (f"## {crit}\n{items_text}" if crit
              else items_text)
    cat = str(cfg.get("content_category") or "").strip()
    hint = (f"Категория: {CATEGORY_LABELS.get(cat, cat)}"
            if cat else None)
    instruction = ("Напиши название или номер лишнего элемента!"
                   if cfg.get("numbered", True)
                   else "Напиши название лишнего элемента!")
    return {
        "puzzle": puzzle or "Найди лишний элемент.",
        "hint": hint,
        "status": "Приём ответов",
        "rule": instruction,
        "rows": [],
        "hide_rule": False,
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый верный ответ побеждает.

    Принимается: название объекта/алиас (нормализованное
    сравнение), emoji-ответ (raw), номер позиции (только при
    numbered). Неверные/непохожие сообщения — молча None."""
    if ctx.kind != "chat":
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None
    cfg = ctx.config or {}
    text = (ctx.text or "").strip()
    if not text:
        return None
    items = [str(i) for i in (cfg.get("items") or [])]
    n = len(items)
    correct = False
    if cfg.get("numbered", True) and _plain_number(text):
        pos = int(text)
        correct = 1 <= pos <= n and \
            pos - 1 == int(cfg.get("answer_position", -1))
    if not correct:
        norm = _norm(text)
        if norm:
            correct = norm in set(cfg.get("answer_keys") or [])
        if not correct:
            raw = _norm_raw(text)
            if raw:
                correct = raw in set(
                    cfg.get("answer_raw_keys") or [])
    if not correct:
        return None
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id),
               "winner_ts": float(ctx.now)},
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
    w = (actions or {}).get("winner")
    if w is None:
        return {"winners": [], "reason": "no_winner",
                "payout": None, "detail": "никто не нашёл "
                "лишний элемент"}
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return {"winners": [], "reason": "no_winner",
                "payout": None, "detail": ""}
    return {"winners": [uid], "reason": "correct_answer",
            "payout": _payout(prize),
            "detail": f"лишний: {config.get('answer')}"}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Правильный объект для финальной карточки — только
    после завершения."""
    answer = str((config or {}).get("answer") or "").strip()
    return answer or None


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финальной карточки: критерий, категория,
    сложность, объяснение."""
    cfg = config or {}
    out: list[str] = []
    crit = str(cfg.get("criterion") or "").strip()
    if crit:
        out.append(f"Критерий: {crit}")
    cat = str(cfg.get("content_category") or "").strip()
    diff = str(cfg.get("content_difficulty") or "").strip()
    if cat:
        out.append("Категория: "
                   + CATEGORY_LABELS.get(cat, cat))
    if diff:
        out.append(f"Сложность: {DIFFICULTY_LABELS.get(diff, diff)}")
    expl = str(cfg.get("explanation") or "").strip()
    if expl:
        out.append(expl)
    return out[:8]


def seed_fingerprint(entry: Mapping[str, Any]) -> str:
    """Стабильный fingerprint записи каталога."""
    raw = "|".join(str(entry.get(k) or "") for k in
                   ("id", "criterion", "answer", "difficulty")) \
        + "|" + "|".join(str(i) for i in
                         (entry.get("items") or []))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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
        icon="🎯",
        title=TITLE,
        accent=0x9B59B6,
        rule="Найдите лишний элемент и напишите его в чат.",
        chat_hint="Напишите название или номер лишнего "
                  "элемента. Slowmode 5 сек."),
    catalog=_CATALOG,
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
