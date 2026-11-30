"""Игра «Лишний элемент» (odd_one_out) — спонтанные события r!z3.

Механика: 25 секунд, чат-ответы, первый правильный побеждает.
Игрок видит публичный критерий сравнения и 4–5 перемешанных
объектов (иногда emoji); ответ — название объекта или его номер,
если номера отображаются (``numbered``).

Модуль автономен: без Discord/PG-зависимостей, по образцу
``services/history_kz.py``. Интеграция в общий движок — через
согласованный Foundation contract (GameSpec/adapter); до его
появления модуль не подключён к GAME_DEFS и выключен по умолчанию.

Каталог: ``content/events/odd_one_out.json`` — 200+ проверенных
заданий own-authored (license: proprietary), категории
science/language/logic/geography/games/everyday.
"""
from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

GAME = "odd_one_out"
TITLE = "Лишний элемент"
DURATION = 25
SLOWMODE = 5
DIFFICULTIES = ("easy", "medium", "hard")
CATEGORIES = ("science", "language", "logic", "geography",
              "games", "everyday")
CATALOG_PATH = (Path(__file__).resolve().parents[1]
                / "content" / "events" / "odd_one_out.json")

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

_UNSAFE = ("<@", "@everyone", "@here", "```")
_ID_RE = re.compile(r"^ooo_\d{4,}$")


# ------------------------------------------------------------------
# Нормализация
# ------------------------------------------------------------------

def normalize(text: str) -> str:
    """NFKC-ish: NFC, casefold, ё→е, пробелы, только буквы/цифры."""
    if not isinstance(text, str):
        return ""
    t = unicodedata.normalize("NFC", text).strip().lower()
    t = t.replace("ё", "е")
    out = []
    for ch in t:
        if ch.isalnum() or ch.isspace():
            out.append(ch)
        elif ch in "-–—_":
            out.append(" ")
    return " ".join("".join(out).split())


def normalize_raw(text: str) -> str:
    """Сырая форма для emoji/символьных ответов: NFC, без пробелов,
    без variation selector U+FE0F."""
    if not isinstance(text, str):
        return ""
    t = unicodedata.normalize("NFC", text)
    return "".join(t.split()).replace("️", "")


def is_symbol_item(item: str) -> bool:
    """Emoji/символьный объект: нет ни одной буквы. Цифры без
    букв (включая keycap-эмодзи 1️⃣) считаются символами —
    текстовые числовые задания используют numbered=False."""
    return not any(ch.isalpha() for ch in unicodedata.normalize(
        "NFC", item or ""))


def item_key(item: str) -> str:
    """Ключ уникальности объекта: текст — normalize, символ — raw."""
    if is_symbol_item(item):
        return "S:" + normalize_raw(item)
    return "T:" + normalize(item)


# ------------------------------------------------------------------
# Каталог
# ------------------------------------------------------------------

def validate_catalog(data: Any) -> list[str]:
    """Структурная валидация каталога; [] = валиден."""
    if not isinstance(data, dict):
        return ["catalog: object required"]
    errors: list[str] = []
    if data.get("game") != GAME or data.get("locale") != "ru" \
            or data.get("schema_version") != 1:
        errors.append("catalog: invalid game/locale/schema_version")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"]:
        errors.append("catalog: invalid content_version")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["catalog: entries must be list"]

    seen_ids: set[str] = set()
    seen_sigs: set[str] = set()
    for idx, e in enumerate(entries):
        tag = f"entries[{idx}]"
        if not isinstance(e, dict):
            errors.append(tag + ": object required")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not _ID_RE.fullmatch(eid):
            errors.append(tag + ": invalid id")
        elif eid in seen_ids:
            errors.append(tag + ": duplicate id")
        else:
            seen_ids.add(eid)
            tag = eid

        if e.get("category") not in CATEGORIES:
            errors.append(tag + ": invalid category")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(tag + ": invalid difficulty")
        if type(e.get("enabled")) is not bool:
            errors.append(tag + ": invalid enabled")

        crit = e.get("criterion")
        if not isinstance(crit, str) or not 3 <= len(crit.strip()) <= 160:
            errors.append(tag + ": invalid criterion")
        elif any(x in crit for x in _UNSAFE):
            errors.append(tag + ": unsafe criterion")
        items = e.get("items")
        if not isinstance(items, list) or not 4 <= len(items) <= 5:
            errors.append(tag + ": items must be list of 4-5")
            items = []
        else:
            keys = []
            for it in items:
                if not isinstance(it, str) or not 1 <= len(it.strip()) <= 80:
                    errors.append(tag + ": invalid item")
                elif any(x in it for x in _UNSAFE):
                    errors.append(tag + ": unsafe item")
                keys.append(item_key(it) if isinstance(it, str) else "?")
            if len(set(keys)) != len(keys):
                errors.append(tag + ": duplicate/ambiguous items "
                              + repr(items))

        ai = e.get("answer_index")
        if not isinstance(ai, int) or isinstance(ai, bool) \
                or not 0 <= ai < len(items or []):
            errors.append(tag + ": invalid answer_index")
        answer = e.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            errors.append(tag + ": missing answer")
        elif items and 0 <= ai < len(items) and items[ai] != answer:
            errors.append(tag + ": answer != items[answer_index]")

        acc = e.get("accepted")
        if not isinstance(acc, list) or not 1 <= len(acc) <= 10 \
                or any(not isinstance(a, str) or not a.strip()
                       for a in acc):
            errors.append(tag + ": accepted must be non-empty str list")
        else:
            if isinstance(answer, str):
                a0 = acc[0]
                same = (normalize(a0) == normalize(answer)) or \
                    (normalize_raw(a0) == normalize_raw(answer))
                if not same:
                    errors.append(tag + ": accepted[0] != answer")
            seen_acc: set[str] = set()
            for a in acc:
                k = "S:" + normalize_raw(a) if is_symbol_item(a) \
                    else "T:" + normalize(a)
                if not k[2:]:
                    errors.append(tag + f": empty alias {a!r}")
                elif k in seen_acc:
                    errors.append(tag + f": duplicate alias {a!r}")
                seen_acc.add(k)
                # алиас не должен совпадать с другим объектом
                for it in items or []:
                    if it == answer:
                        continue
                    ik = item_key(it)
                    ak = "S:" + normalize_raw(a) if is_symbol_item(a) \
                        else "T:" + normalize(a)
                    if ik == ak:
                        errors.append(
                            tag + f": alias {a!r} collides with "
                            f"item {it!r}")

        numbered = e.get("numbered", True)
        if type(numbered) is not bool:
            errors.append(tag + ": numbered must be bool")
        if numbered and items:
            pos = {str(i + 1) for i in range(len(items))}

            def _plain_number(s: str) -> bool:
                n = normalize(s)
                return bool(n.isdigit()) and s.strip() == n

            for it in items:
                # конфликт только у «чистого» числа; emoji-варианты
                # (1️⃣) и текстовые слова не считаются
                if isinstance(it, str) and _plain_number(it) \
                        and normalize(it) in pos:
                    errors.append(
                        tag + f": item {it!r} collides with "
                        "position number")
            for a in acc or []:
                if isinstance(a, str) and _plain_number(a) \
                        and normalize(a) in pos:
                    errors.append(
                        tag + f": alias {a!r} collides with "
                        "position number")

        # дубликат вопроса = тот же критерий И тот же набор объектов
        sig = normalize(crit or "") + "|" + "|".join(
            sorted(item_key(i) for i in items
                   if isinstance(i, str)))
        if sig in seen_sigs:
            errors.append(tag + ": duplicate question")
        seen_sigs.add(sig)

        expl = e.get("explanation")
        if not isinstance(expl, str) or not 10 <= len(expl.strip()) <= 400:
            errors.append(tag + ": invalid explanation")
        elif any(x in expl for x in _UNSAFE):
            errors.append(tag + ": unsafe explanation")
        elif isinstance(answer, str) and not is_symbol_item(answer):
            na = normalize(answer)
            if na and len(na) >= 3 and na in normalize(crit or ""):
                errors.append(tag + ": criterion contains answer")

        for f in ("source", "license"):
            v = e.get(f)
            if not isinstance(v, str) or not v.strip():
                errors.append(tag + f": missing {f}")
        refs = e.get("source_refs")
        if not isinstance(refs, list) or not refs \
                or any(not isinstance(r, str) or not r.strip()
                       for r in refs):
            errors.append(tag + ": missing source_refs")
    return errors


@lru_cache(maxsize=1)
def load_catalog() -> dict:
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    errors = validate_catalog(data)
    if errors:
        raise ValueError("; ".join(errors[:10]))
    return data


def enabled_entries(data: dict | None = None) -> list[dict]:
    """Включённые записи каталога (enabled=true)."""
    data = data if data is not None else load_catalog()
    return [e for e in data.get("entries") or []
            if isinstance(e, dict) and e.get("enabled") is True]


def entries_for(data: dict, *, category: str | None = None,
                difficulty: str | None = None) -> list[dict]:
    out = []
    for e in enabled_entries(data):
        if category and e.get("category") != category:
            continue
        if difficulty and e.get("difficulty") != difficulty:
            continue
        out.append(e)
    return out


# ------------------------------------------------------------------
# Конфиг раунда (после PG-резерва записи)
# ------------------------------------------------------------------

def make_config(entry: dict, rng) -> dict:
    """Сгенерировать скрытую конфигурацию ДО публикации карточки.
    Перемешивает позиции и запоминает соответствие номер→объект."""
    items = [str(i) for i in entry["items"]]
    shown = list(items)
    rng.shuffle(shown)
    answer = str(entry["answer"])
    shown_answer_pos = shown.index(answer)
    accepted = [str(a) for a in entry.get("accepted") or [answer]]
    return {
        "answer_mode": "chat",
        "content_id": str(entry["id"]),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "criterion": str(entry["criterion"]),
        "items": shown,
        "answer_position": shown_answer_pos,  # 0-based в shown
        "answer": answer,
        "accepted": accepted,
        "explanation": str(entry.get("explanation") or ""),
        "numbered": bool(entry.get("numbered", True)),
    }


def public_items(config: dict) -> list[str]:
    """Публичный список объектов в порядке отображения."""
    return [str(i) for i in config.get("items") or []]


def public_question(config: dict) -> str:
    """Публичный критерий сравнения (без ответа)."""
    return str(config.get("criterion") or "")


def public_payload(config: dict) -> dict:
    """Полный публичный payload карточки — без секретов."""
    return {"criterion": public_question(config),
            "items": public_items(config),
            "numbered": bool(config.get("numbered", True))}


def items_text(config: dict) -> str:
    """Нумерованный список для отображения в карточке."""
    lines = []
    for i, it in enumerate(public_items(config), 1):
        lines.append(f"{i}. {it}")
    return "\n".join(lines)


def correct(config: dict, text: str) -> bool:
    """Серверная проверка ответа. Чистая функция, без I/O."""
    if not isinstance(text, str):
        return False
    t = text.strip()
    if not t:
        return False
    items = config.get("items") or []
    n = len(items)
    # номер допустим только при отображаемой нумерации
    if config.get("numbered", True) and re.fullmatch(r"\d{1,2}", t):
        pos = int(t)
        return 1 <= pos <= n and pos - 1 == int(
            config.get("answer_position", -1))
    norm = normalize(t)
    if norm:
        for a in config.get("accepted") or []:
            if norm == normalize(a):
                return True
    raw = normalize_raw(t)
    if raw:
        for a in config.get("accepted") or []:
            if raw == normalize_raw(a):
                return True
    return False


def reveal(config: dict) -> dict:
    """Данные для финальной карточки (только после settlement)."""
    return {"answer": str(config.get("answer") or ""),
            "explanation": str(config.get("explanation") or ""),
            "criterion": public_question(config),
            "items": public_items(config)}


# ------------------------------------------------------------------
# Представление (как у history_kz: только текст, без логики)
# ------------------------------------------------------------------

def active_text(config: dict, reward_label: str, deadline: int,
                *, slowmode_applied: bool = False) -> dict:
    """Presentation only; никогда не возвращает answer/accepted."""
    return {
        "title": "🎯 Лишний элемент",
        "accent": 0x9B59B6,
        "task": public_question(config),
        "items": items_text(config),
        "instruction": ("Напиши название или номер лишнего элемента!"
                        if config.get("numbered", True)
                        else "Напиши название лишнего элемента!"),
        "reward": reward_label,
        "deadline": f"<t:{int(deadline)}:R>",
        "meta": ("Ответы без ограничений"
                 + (" · Бронирование: 5 сек." if slowmode_applied else "")),
    }


def final_text(config: dict, winner_id: int | None,
               actual_reward: str = "",
               elapsed: float | None = None) -> dict:
    """Финальная карточка. actual_reward — только из grant
    settlement; до него награда не показывается как начисленная."""
    rev = reveal(config)
    base = {"title": TITLE, "answer": rev["answer"],
            "explanation": rev["explanation"],
            "accent": 0x747F8D}
    if winner_id is None:
        return {**base, "status": "Время вышло",
                "winner": None, "reward": ""}
    return {**base, "status": "🏆 Победитель найден",
            "winner": f"<@{int(winner_id)}>",
            "reward": actual_reward,
            "elapsed": (f"{max(0, elapsed):.1f}".replace(".", ",")
                        + " сек." if elapsed is not None else "")}
