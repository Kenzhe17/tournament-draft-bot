"""speed_typing — «Скоростная печать» (Слова, 25 с, чат).

Extension-модуль EVENT EXTENSION CONTRACT v1. Автономен:
без Discord/PG/сети на верхнем уровне; все хуки — чистые
функции. Механика: карточка показывает короткую нейтральную
фразу обычным текстом; участник повторяет её ЦЕЛИКОМ обычным
сообщением в чат; побеждает первый точный ответ
(slowmode 5 c — контракт chat_first_correct).

Сравнение ответов — строгое, без substring/fuzzy:
NFKC → удалить Cf (zero-width и пр. format-символы) →
casefold → тире унифицируются к '-' → все пробельные
последовательности в один пробел → strip. Значимые знаки
пунктуации, буквы, цифры и порядок слов сохраняются.
Ё/Е НЕ сливаются — разные буквы; вариант с ё→е допускается
только как явный алиас записи каталога. Латиница и кириллица
никогда не считаются равными. Копирование фразы разрешено —
игра честно измеряет скорость отправки, anti-cheat отсутствует
by design; ввод длиннее MAX_INPUT_LEN считается malformed.

Каталог ``content/events/speed_typing.json``: 306 enabled фраз
(ru/en, отредактированы) + 30 kk pending_review (disabled до
носительского ревью). Проверка ОБЪЁМА каталога — только при
bundled-загрузке: spec.catalog.validate обязан пропускать
pseudo-каталоги Control Center из одной записи.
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

GAME_ID = "speed_typing"
TITLE = "Скоростная печать"
CATEGORY = "Слова"
DURATION = 25.0
LOCALE = "mixed"
CATALOG_FILENAME = "speed_typing.json"

DIFFICULTIES = ("easy", "medium", "hard")
LANGS = ("ru", "en", "kk")
CATEGORIES = (
    "Быт и предметы", "Еда и напитки", "Природа и погода",
    "Город и транспорт", "Время и числа", "Животные",
    "Цвета и формы", "Общие фразы", "Праздники",
    "Наука и техника",
)
REVIEW_STATUSES = ("editorial_reviewed", "pending_review")
ORIGINS = ("original", "adapted", "public_domain")

# id записи: bundled — стабильный st_<sha256[:16]>, но панель
# может создавать записи с uuid-id (store генерирует hex[:16]) —
# оба формата допустимы, требуется только безопасный алфавит.
_ID_SAFE_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
# Длина нормализованной фразы по сложности.
LEN_LIMITS = {"easy": (3, 45), "medium": (10, 100),
              "hard": (35, 180)}
# easy — только буквы и пробелы.
_EASY_RE = re.compile(r"^[^\W\d_]+(?: [^\W\d_]+)*$")
MAX_INPUT_LEN = 600
# Минимальный объём bundled-каталога (проверяется ТОЛЬКО при
# bundled-загрузке, не в spec.catalog.validate — панель
# валидирует pseudo-каталоги из одной записи).
MIN_ENABLED_TOTAL = 300
MIN_ENABLED_PER_LANG = {"ru": 140, "en": 140}
MIN_ENABLED_PER_DIFFICULTY = {"easy": 75, "medium": 75,
                              "hard": 75}
# Казахские специфические буквы — маркер kk-контента.
KZ_EXTRA = frozenset("әғқңөұүһіӘҒҚҢӨҰҮҺІ")
DASHES = str.maketrans({"–": "-", "—": "-", "‑": "-", "−": "-",
                        "‐": "-", "―": "-"})
_UNSAFE = ("<@", "@everyone", "@here", "```", "http://",
           "https://", "www.", "discord.")


# ---------------------------------------------------------- нормализация

def normalize(value: Any) -> str:
    """Явное правило сравнения speed_typing.

    NFKC → удалить Cf → casefold → тире к '-' → пробелы к
    одному → strip. Пунктуация, буквы, цифры, порядок слов —
    значимы. Ё/Е не сливаются. Не-str → ''."""
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFKC", value)
    s = "".join(ch for ch in s
                if unicodedata.category(ch) != "Cf")
    s = s.casefold().translate(DASHES)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def answer_matches(text: str, accepted: list[str] | tuple[str, ...]
                   ) -> bool:
    """Точное совпадение после normalize — без substring/fuzzy."""
    n = normalize(text)
    if not n:
        return False
    return any(n == normalize(a) for a in accepted)


def stable_id(phrase: str) -> str:
    return "st_" + hashlib.sha256(
        normalize(phrase).encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------- attempt heuristic

def attempt_shaped(text: str) -> bool:
    """«Попытко-образность» для activity-gate чат-режима.

    Консервативно: сообщение считается попыткой, если это
    короткий (<=260) текст из букв/цифр/пробелов/пунктуации
    без @, <, >, `, ссылок и emoji/управляющих символов —
    покрывает все фразы каталога (easy..hard), но не обычный
    болтливый чат с эмодзи и упоминаниями."""
    t = (text or "").strip()
    if not t or len(t) > 260:
        return False
    if any(ch in t for ch in "@<>`") or "://" in t \
            or "www." in t.lower():
        return False
    has_letter = False
    for ch in t:
        cat = unicodedata.category(ch)
        if cat.startswith(("L", "N", "P")) or cat == "Zs" \
                or ch.isspace():
            if cat.startswith("L"):
                has_letter = True
            continue
        return False
    return has_letter


# ------------------------------------------------------------- каталог

def _script_errors(tag: str, phrase_n: str, lang: str,
                   errors: list[str]) -> None:
    has_cyr = any("Ѐ" <= ch <= "ӿ" for ch in phrase_n)
    has_lat = any("a" <= ch <= "z" for ch in phrase_n)
    if lang == "en" and has_cyr:
        errors.append(f"{tag}: en phrase contains cyrillic")
    if lang in ("ru", "kk") and has_lat:
        errors.append(f"{tag}: {lang} phrase contains latin")
    if lang == "kk" and not any(ch in KZ_EXTRA for ch in phrase_n):
        errors.append(f"{tag}: kk phrase lacks kazakh letters")


def _unsafe(tag: str, field: str, value: str,
            errors: list[str]) -> None:
    if any(tok in value for tok in _UNSAFE):
        errors.append(f"{tag}: unsafe {field}")


def validate_catalog(data: Any) -> list[str]:
    """Структурная валидация каталога/записи. [] = валиден.

    Проверки — только пер-записные и дедупликация внутри
    переданного списка: Control Center вызывает валидатор на
    pseudo-каталогах из одной записи, поэтому глобальные
    проверки объёма здесь ЗАПРЕЩЕНЫ (они живут в
    bundled_catalog)."""
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    errors: list[str] = []
    if data.get("game") != GAME_ID or data.get("locale") != LOCALE \
            or data.get("schema_version") != 1:
        errors.append("catalog: invalid game/locale/schema_version")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"]:
        errors.append("catalog: invalid content_version")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["catalog: entries must be list"]
    seen_ids: set[str] = set()
    seen_phrases: set[str] = set()
    seen_answers: set[str] = set()
    for i, e in enumerate(entries):
        tag = f"entries[{i}]"
        if not isinstance(e, dict):
            errors.append(tag + ": object required")
            continue
        eid = e.get("id")
        if eid is None or eid == "":
            # id может отсутствовать у новой записи панели —
            # store сгенерирует; дубликаты проверяем только
            # для присутствующих id.
            pass
        elif isinstance(eid, str) and _ID_SAFE_RE.fullmatch(eid):
            if eid in seen_ids:
                errors.append(f"{tag}: duplicate id {eid}")
            seen_ids.add(eid)
            tag = eid
        else:
            errors.append(f"{tag}: invalid id {eid!r}")
        phrase = e.get("phrase")
        pn = ""
        if not isinstance(phrase, str) or not phrase.strip():
            errors.append(f"{tag}: missing phrase")
        else:
            _unsafe(tag, "phrase", phrase, errors)
            # Только буквы/цифры/пунктуация/пробелы — без
            # emoji, control и format-символов (invisible
            # Unicode-ловушки в контенте запрещены).
            bad = [ch for ch in phrase
                   if not (unicodedata.category(ch).startswith(
                           ("L", "N", "P"))
                           or unicodedata.category(ch) == "Zs"
                           or ch.isspace())]
            if bad:
                errors.append(
                    f"{tag}: phrase has disallowed chars "
                    f"{[hex(ord(c)) for c in bad[:5]]}")
            pn = normalize(phrase)
            if not pn:
                errors.append(f"{tag}: phrase normalizes to empty")
            elif pn != phrase.strip():
                errors.append(f"{tag}: phrase not in canonical "
                              "normalized form")
        diff = e.get("difficulty")
        lang = e.get("lang")
        if diff not in DIFFICULTIES:
            errors.append(f"{tag}: invalid difficulty")
        if lang not in LANGS:
            errors.append(f"{tag}: invalid lang")
        if pn:
            if pn in seen_phrases:
                errors.append(f"{tag}: duplicate phrase")
            seen_phrases.add(pn)
            if diff in LEN_LIMITS:
                lo, hi = LEN_LIMITS[diff]
                if not lo <= len(pn) <= hi:
                    errors.append(
                        f"{tag}: phrase length {len(pn)} out of "
                        f"{diff} range {lo}..{hi}")
            if diff == "easy" and not _EASY_RE.match(pn):
                errors.append(f"{tag}: easy phrase has "
                              "punctuation/digits")
            if lang in LANGS:
                _script_errors(tag, pn, lang, errors)
        cat = e.get("category")
        if not isinstance(cat, str) or not cat.strip():
            errors.append(f"{tag}: category must be non-empty str")
        # accepted: строго [phrase] + необязательный вариант
        # ё→е (значимые буквы не сливаются в normalize).
        accepted = e.get("accepted")
        if not isinstance(accepted, list) or not accepted \
                or len(accepted) > 3:
            errors.append(f"{tag}: accepted must be list 1..3")
        elif pn:
            pn_e = pn.replace("ё", "е")
            allowed = {pn, pn_e} if pn_e != pn else {pn}
            norms = []
            for a in accepted:
                if not isinstance(a, str) or not a.strip():
                    errors.append(f"{tag}: bad accepted item")
                    continue
                _unsafe(tag, "accepted", a, errors)
                norms.append(normalize(a))
            if norms:
                if norms[0] != pn:
                    errors.append(
                        f"{tag}: accepted[0] must equal phrase")
                if len(set(norms)) != len(norms):
                    errors.append(f"{tag}: duplicate accepted")
                for n in norms:
                    if n not in allowed:
                        errors.append(
                            f"{tag}: alias {n!r} is not the "
                            "phrase or its ё→е variant")
                    if n in seen_answers:
                        errors.append(
                            f"{tag}: accepted collides with "
                            "another entry")
                    seen_answers.add(n)
        if type(e.get("enabled")) is not bool:
            errors.append(f"{tag}: invalid enabled")
        if e.get("review_status") not in REVIEW_STATUSES:
            errors.append(f"{tag}: invalid review_status")
        # pending_review записи не участвуют в выборе до ревизии.
        if e.get("review_status") == "pending_review" \
                and e.get("enabled") is True:
            errors.append(
                f"{tag}: pending_review entry must be disabled")
        if e.get("origin") not in ORIGINS:
            errors.append(f"{tag}: invalid origin")
        refs = e.get("source_refs")
        if not isinstance(refs, list) or not refs \
                or any(not isinstance(r, str) or not r for r in refs):
            errors.append(f"{tag}: missing source references")
        expl = e.get("explanation")
        if expl is not None and (not isinstance(expl, str)
                                 or not 1 <= len(expl.strip()) <= 300
                                 or any(x in expl for x in _UNSAFE)):
            errors.append(f"{tag}: invalid explanation")
    return errors


def _volume_errors(data: dict[str, Any]) -> list[str]:
    """Глобальные критерии объёма — ТОЛЬКО для bundled-файла."""
    errors: list[str] = []
    entries = data.get("entries") or []
    enabled = [e for e in entries
               if isinstance(e, dict) and e.get("enabled") is True]
    if len(enabled) < MIN_ENABLED_TOTAL:
        errors.append(f"catalog: only {len(enabled)} enabled "
                      f"entries (< {MIN_ENABLED_TOTAL})")
    by_lang = {l: 0 for l in LANGS}
    by_diff = {d: 0 for d in DIFFICULTIES}
    for e in enabled:
        if e.get("lang") in by_lang:
            by_lang[e["lang"]] += 1
        if e.get("difficulty") in by_diff:
            by_diff[e["difficulty"]] += 1
    for lang, minimum in MIN_ENABLED_PER_LANG.items():
        if by_lang.get(lang, 0) < minimum:
            errors.append(f"catalog: enabled {lang} "
                          f"{by_lang.get(lang, 0)} < {minimum}")
    for diff, minimum in MIN_ENABLED_PER_DIFFICULTY.items():
        if by_diff.get(diff, 0) < minimum:
            errors.append(f"catalog: enabled {diff} "
                          f"{by_diff.get(diff, 0)} < {minimum}")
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
        logger.exception("speed_typing catalog load failed")
        return None
    errors = validate_catalog(data) + _volume_errors(data)
    if errors:
        logger.error("speed_typing catalog invalid: %s",
                     errors[:10])
        return None
    return data


def bundled_catalog() -> dict[str, Any] | None:
    return _load_bundled()


def bundled_version() -> str:
    data = bundled_catalog()
    return str((data or {}).get("content_version") or "")


def catalog_stats(data: dict[str, Any] | None = None
                  ) -> dict[str, Any]:
    """Счётчики для отчётов/тестов (не hook контракта)."""
    data = data if data is not None else bundled_catalog() or {}
    stats = {"total": 0, "enabled": 0,
             "by_lang": {l: 0 for l in LANGS},
             "enabled_by_lang": {l: 0 for l in LANGS},
             "by_difficulty": {d: 0 for d in DIFFICULTIES},
             "enabled_by_difficulty": {d: 0 for d in DIFFICULTIES},
             "pending_review": 0}
    for e in data.get("entries") or []:
        if not isinstance(e, dict):
            continue
        stats["total"] += 1
        lang, diff = e.get("lang"), e.get("difficulty")
        if lang in stats["by_lang"]:
            stats["by_lang"][lang] += 1
        if diff in stats["by_difficulty"]:
            stats["by_difficulty"][diff] += 1
        if e.get("enabled") is True:
            stats["enabled"] += 1
            if lang in stats["enabled_by_lang"]:
                stats["enabled_by_lang"][lang] += 1
            if diff in stats["enabled_by_difficulty"]:
                stats["enabled_by_difficulty"][diff] += 1
        if e.get("review_status") == "pending_review":
            stats["pending_review"] += 1
    return stats


# ------------------------------------------------------------- хуки spec

def _payout(prize: Mapping[str, Any] | None) -> int | None:
    prize = prize or {}
    if prize.get("type") == "item":
        return None
    try:
        return int(prize.get("amount") or 0)
    except (TypeError, ValueError):
        return 0


def _accepted_for(phrase_n: str) -> list[str]:
    """Канонический accepted: фраза + явный вариант ё→е."""
    acc = [phrase_n]
    e_var = phrase_n.replace("ё", "е")
    if e_var != phrase_n:
        acc.append(e_var)
    return acc


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any]:
    """Зафиксировать выбранную запись каталога ДО публикации.

    ``content`` — запись каталога (payload + id); без неё —
    ValueError (fail-closed: тип без каталога недоступен).
    Снимок config не пересчитывается после рестарта."""
    entry = dict(content or {})
    phrase = str(entry.get("phrase") or "").strip()
    if not phrase:
        raise ValueError("speed_typing requires catalog entry")
    pn = normalize(phrase)
    if not pn:
        raise ValueError("speed_typing empty phrase")
    accepted = entry.get("accepted")
    if not (isinstance(accepted, list) and accepted
            and all(isinstance(a, str) and a.strip()
                    for a in accepted)):
        accepted = _accepted_for(pn)
    cfg: dict[str, Any] = {
        "answer_mode": "chat",
        "kind": GAME_ID,
        "content_id": str(entry.get("id") or ""),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_lang": str(entry.get("lang") or ""),
        "content_category": str(entry.get("category") or ""),
        "phrase": pn,
        "accepted": [str(a) for a in accepted],
    }
    return cfg


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная часть карточки: только фраза и категория.
    accepted/source_refs/content_id сюда НЕ попадают."""
    cfg = config or {}
    phrase = str(cfg.get("phrase") or "")
    category = str(cfg.get("content_category") or "").strip()
    hint = f"Категория: {category}" if category else \
        "Повтори фразу целиком"
    return {
        "puzzle": phrase,
        "hint": hint,
        "status": "Приём ответов",
        "counter": "",
        "rows": [],
        "hide_rule": False,
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый точный ответ побеждает.

    Неверные/непохожие сообщения молча игнорируются
    (ok=False, deny=None, patch пуст — в PG ничего не пишется).
    """
    if ctx.kind != "chat":
        return ActionVerdict(ok=False)
    if "winner" in (ctx.actions or {}):
        return ActionVerdict(ok=False)
    text = ctx.text or ""
    if not isinstance(text, str) or len(text) > MAX_INPUT_LEN:
        return ActionVerdict(ok=False)
    cfg = ctx.config or {}
    accepted = cfg.get("accepted") or []
    if not accepted or not answer_matches(text, accepted):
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
    """Итог: единственный победитель по actions['winner'].
    Чистая функция снимка — детерминирована по (config, actions)."""
    none = {"winners": [], "reason": "no_winner",
            "payout": None, "detail": ""}
    w = (actions or {}).get("winner")
    if w is None:
        return none
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return none
    phrase = str((config or {}).get("phrase") or "")
    return {"winners": [uid], "reason": "correct_answer",
            "payout": _payout(prize), "detail": phrase[:80]}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Фраза для финальной карточки — она публична по
    определению (показывалась в активной карточке)."""
    phrase = str((config or {}).get("phrase") or "").strip()
    return phrase or None


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финальной карточки (категория/язык/сложность)."""
    cfg = config or {}
    out: list[str] = []
    cat = str(cfg.get("content_category") or "").strip()
    lang = str(cfg.get("content_lang") or "").strip()
    diff = str(cfg.get("content_difficulty") or "").strip()
    lang_label = {"ru": "RU", "en": "EN", "kk": "KK"}.get(lang, lang)
    if cat:
        out.append(f"Категория: {cat}")
    if lang_label:
        out.append(f"Язык: {lang_label}")
    if diff:
        labels = {"easy": "лёгкий", "medium": "средний",
                  "hard": "сложный"}
        out.append(f"Сложность: {labels.get(diff, diff)}")
    return out[:8]


def seed_fingerprint(entry: Mapping[str, Any]) -> str:
    """Стабильный fingerprint записи (id+phrase+lang+difficulty)."""
    raw = "|".join(str(entry.get(k) or "") for k in
                   ("id", "phrase", "lang", "difficulty"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


SPEC = GameSpec(
    game_id=GAME_ID,
    title=TITLE,
    category=CATEGORY,
    duration=DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    ui=UiSpec(
        icon="⌨️",
        title=TITLE,
        accent=0x3498DB,
        rule="Повторите фразу в чате целиком — побеждает "
             "первый точный ответ.",
        chat_hint="Напишите фразу обычным сообщением. "
                  "Slowmode 5 сек.",
    ),
    catalog=CatalogSpec(
        validate=validate_catalog,
        bundled=bundled_catalog,
        bundled_version=bundled_version,
        entry_fields=("phrase", "accepted", "lang"),
        required_fields=("phrase", "accepted"),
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
