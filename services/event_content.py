"""Каталоги заданий событийных игр (Events Content Expansion).

Bundled-ресурсы ``content/events/{words,krokodil}_ru.json``
(ru) и ``content/events/history_kz.json`` (kk) внутри пакета —
доступны в Docker-образе независимо от рабочего каталога.
Загружаются через importlib.resources/filesystem fallback,
валидируются по схеме игры; при ошибке — безопасный fallback
на последнюю валидную bundled-версию (каталог не может «уронить»
бота: пустой/невалидный источник → игра недоступна для выбора).

Рабочая (редактируемая через Control Center) копия живёт в
PostgreSQL — ``storage/event_content_store``. Этот модуль —
только bundled-загрузка, диспетчер валидаторов и чистая
нормализация ответов ru-игр.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from functools import cache
from typing import Any

logger = logging.getLogger(__name__)

CONTENT_PKG = "content.events"
GAME_FILES = {
    "word": "words_ru.json",
    "krokodil": "krokodil_ru.json",
}
HISTORY_GAME = "history_kz"
# Legacy-каталожные типы (12 встроенных игр минус каталоги).
# Extension-каталоги регистрируются через services.event_types
# (spec.catalog) — см. is_catalog_game().
GAMES = ("word", "krokodil", HISTORY_GAME)
DIFFICULTIES = ("easy", "medium", "hard")
CATEGORIES_WORD = (
    "Быт и предметы", "Еда и напитки", "Животные",
    "Наука и культура", "Природа и география",
    "Профессии и общество", "Растения и сад",
    "Спорт и игры", "Технологии и интернет",
    "Транспорт и город",
)

_SCHEMA_KEYS = {"schema_version", "content_version", "locale",
                "game", "entries"}


def _import_file(filename: str):
    """importlib.resources — работает и из wheel, и из каталога."""
    from importlib import resources
    try:
        return resources.files(CONTENT_PKG).joinpath(filename).open(
            "r", encoding="utf-8")
    except (ModuleNotFoundError, FileNotFoundError, TypeError):
        # content/ — пакет верхнего уровня репозитория; fallback
        # на файловый путь рядом с корнем проекта.
        import pathlib
        p = pathlib.Path(__file__).resolve().parents[1] \
            / "content" / "events" / filename
        return p.open("r", encoding="utf-8")


def is_catalog_game(game: str) -> bool:
    """Тип имеет контентный каталог: legacy GAMES или
    зарегистрированный extension-спек с spec.catalog."""
    if game in GAMES:
        return True
    try:
        from services import event_types
        spec = event_types.get_spec(game)
        return spec is not None and spec.catalog is not None
    except Exception:
        return False


def catalog_games() -> tuple[str, ...]:
    """Все каталожные типы: legacy + extension (sorted)."""
    try:
        from services import event_types
        event_types.discover()
        return tuple(sorted(
            set(GAMES) | set(event_types.catalog_game_ids())))
    except Exception:
        return GAMES


def _extension_catalog(game: str):
    """CatalogSpec extension-игры или None."""
    try:
        from services import event_types
        spec = event_types.get_spec(game)
        return spec.catalog if spec is not None else None
    except Exception:
        return None


def catalog_locale(game: str) -> str:
    """Locale bundled/рабочего каталога игры (kk для истории)."""
    if game == HISTORY_GAME:
        return "kk"
    cat = _extension_catalog(game)
    if cat is not None:
        return str(getattr(cat, "locale", "ru") or "ru")
    return "ru"


def validate_catalog(data: Any, game: str) -> list[str]:
    """Структурная валидация каталога. Возвращает список ошибок
    (пустой = валиден)."""
    if game == HISTORY_GAME:
        from services import history_kz
        return history_kz.validate_catalog(data)
    cat = _extension_catalog(game)
    if cat is not None:
        try:
            errors = cat.validate(data)
            return list(errors) if errors else []
        except Exception:
            logger.exception("catalog validate failed game=%s",
                             game)
            return ["catalog validator crashed"]
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    if not _SCHEMA_KEYS <= set(data):
        errors.append("missing root keys")
    if data.get("game") != game:
        errors.append(f"game mismatch: {data.get('game')!r}")
    if data.get("locale") != "ru":
        errors.append("locale must be 'ru'")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["entries is not a list"]
    seen_ids: set[str] = set()
    seen_norm: set[str] = set()
    seen_clues: set[str] = set()
    seen_anagrams: dict[str, str] = {}
    for idx, e in enumerate(entries):
        if isinstance(e, dict) and e.get("id"):
            tag = f"entries[{idx}]({e['id']})"
        else:
            tag = f"entries[{idx}]"
        if not isinstance(e, dict):
            errors.append(f"{tag}: not an object")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not eid:
            errors.append(f"{tag}: missing id")
        elif eid in seen_ids:
            errors.append(f"{tag}: duplicate id {eid}")
        else:
            seen_ids.add(eid)
        if e.get("enabled") is not True and e.get("enabled") is not False:
            errors.append(f"{tag}: enabled must be bool")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(f"{tag}: bad difficulty {e.get('difficulty')!r}")
        cat = e.get("category")
        if not isinstance(cat, str) or not cat.strip():
            errors.append(f"{tag}: category must be non-empty str")
        if game == "word":
            w = e.get("word")
            if not isinstance(w, str) or not w:
                errors.append(f"{tag}: missing word")
            else:
                n = normalize_word_key(w)
                if n != normalize_word_key(w.strip()):
                    errors.append(f"{tag}: word not normalized {w!r}")
                if len(w) < 4 or len(w) > 15:
                    errors.append(f"{tag}: word length {len(w)}")
                if not all("а" <= ch.lower() <= "я" or ch == "ё"
                           for ch in w):
                    errors.append(f"{tag}: non-cyrillic word {w!r}")
                if " " in w or "-" in w:
                    errors.append(f"{tag}: word has space/hyphen {w!r}")
                # Строгий ответ: только исходное слово —
                # синонимы/сокращения не принимаются, поле
                # accepted в word-каталоге запрещено.
                acc = e.get("accepted")
                if acc is not None:
                    errors.append(
                        f"{tag}: 'accepted' is forbidden for "
                        "word entries")
                # Перемешивание обязано отличаться от оригинала —
                # слово с <2 различными буквами невозможно.
                if len(set(n)) < 2:
                    errors.append(
                        f"{tag}: word cannot be scrambled "
                        f"(distinct letters < 2): {w!r}")
                if n in seen_norm:
                    errors.append(f"{tag}: duplicate word {w!r}")
                seen_norm.add(n)
                sig = "".join(sorted(n))
                if sig in seen_anagrams:
                    errors.append(
                        f"{tag}: anagram of {seen_anagrams[sig]!r} "
                        f"({w!r})")
                seen_anagrams[sig] = w
        else:
            ans = e.get("answer")
            clue = e.get("clue")
            acc = e.get("accepted")
            if not isinstance(ans, str) or not ans.strip():
                errors.append(f"{tag}: missing answer")
            if not isinstance(clue, str) or len(clue.strip()) < 10:
                errors.append(f"{tag}: missing/short clue")
            if not isinstance(acc, list) or not acc or \
                    not all(isinstance(a, str) and a.strip()
                            for a in acc):
                errors.append(f"{tag}: accepted must be non-empty "
                              "string list")
            elif normalize_answer(ans) != normalize_answer(acc[0]):
                errors.append(f"{tag}: accepted[0] != answer")
            if isinstance(ans, str) and isinstance(clue, str):
                na = normalize_answer(ans)
                nc = normalize_answer(clue)
                if na and na in nc:
                    errors.append(f"{tag}: clue contains answer")
                if nc in seen_clues:
                    errors.append(f"{tag}: duplicate clue")
                seen_clues.add(nc)
            if isinstance(acc, list):
                for a in acc:
                    if not isinstance(a, str):
                        continue  # тип уже отмечен ошибкой выше
                    na = normalize_answer(a)
                    if na in seen_norm:
                        errors.append(
                            f"{tag}: duplicate accepted {a!r}")
                    seen_norm.add(na)
                    if isinstance(clue, str) and na and \
                            na in normalize_answer(clue):
                        errors.append(
                            f"{tag}: clue contains alias {a!r}")
    return errors


def _load_json_file(filename: str) -> dict[str, Any] | None:
    try:
        with _import_file(filename) as fh:
            return json.load(fh)
    except Exception:
        logger.exception("event content load failed: %s", filename)
        return None


@cache
def bundled_catalog(game: str) -> dict[str, Any] | None:
    """Bundled-каталог игры или None при ошибке/невалидности.
    Кэшируется — файл статичен внутри образа."""
    if game == HISTORY_GAME:
        from services import history_kz
        try:
            data = history_kz.load_catalog()
        except Exception:
            logger.exception("bundled catalog %s load failed",
                             HISTORY_GAME)
            return None
        errors = history_kz.validate_catalog(data)
        if errors:
            logger.error("bundled catalog %s invalid: %s",
                         HISTORY_GAME, errors[:10])
            return None
        return data
    cat = _extension_catalog(game)
    if cat is not None:
        try:
            data = cat.bundled()
        except Exception:
            logger.exception("bundled catalog %s load failed",
                             game)
            return None
        if not isinstance(data, dict):
            return None
        errors = validate_catalog(data, game)
        if errors:
            logger.error("bundled catalog %s invalid: %s",
                         game, errors[:10])
            return None
        return data
    if game not in GAME_FILES:
        return None
    data = _load_json_file(GAME_FILES[game])
    if data is None:
        return None
    errors = validate_catalog(data, game)
    if errors:
        logger.error("bundled catalog %s invalid: %s",
                     GAME_FILES[game], errors[:10])
        return None
    return data


def bundled_entries(game: str) -> list[dict[str, Any]]:
    data = bundled_catalog(game)
    if not data:
        return []
    return [dict(e) for e in data.get("entries") or []
            if isinstance(e, dict)]


def bundled_version(game: str) -> str:
    cat = _extension_catalog(game)
    if cat is not None:
        try:
            v = cat.bundled_version()
            if v:
                return str(v)
        except Exception:
            pass
    data = bundled_catalog(game)
    return str((data or {}).get("content_version") or "")


# ---------------------------------------------------------- нормализация

def normalize_answer(text: str) -> str:
    """Ответ игрока: NFC, lowercase, ё→е, внешние пробелы,
    только буквы/цифры/пробелы. Внутренние символы НЕ
    удаляютсяпроизвольно — дефисы/пробелы составных ответов
    нормализуются к пробелу."""
    t = unicodedata.normalize("NFC", text or "")
    t = t.strip().lower().replace("ё", "е")
    out = []
    for ch in t:
        if ch.isalnum():
            out.append(ch)
        elif ch in "-–—_" or ch.isspace():
            out.append(" ")
    return " ".join("".join(out).split())


def normalize_word_key(word: str) -> str:
    """Ключ слова для дедупликации/сравнения."""
    return normalize_answer(word).replace(" ", "")


def answer_matches(text: str, accepted: list[str] | tuple[str, ...]
                   ) -> bool:
    """Точное совпадение после нормализации — без fuzzy."""
    norm = normalize_answer(text)
    if not norm:
        return False
    return any(norm == normalize_answer(a) for a in accepted)


def scramble_word(word: str, rng) -> str:
    """Перемешать буквы слова: тот же мультимножество букв
    (включая повторяющиеся и ё), результат != оригиналу.

    Fallback — циклические сдвиги (гарантированно отличаются
    для любого слова с ≥2 различными буквами; word[::-1]
    мог вернуть palindrome-оригинал)."""
    letters = list(word)
    for _ in range(30):
        rng.shuffle(letters)
        s = "".join(letters)
        if s != word:
            return s
    for i in range(1, len(word)):
        s = word[i:] + word[:i]
        if s != word:
            return s
    return word[::-1]
