"""translation_quiz — «Переводчик» (Языки, 30 с, чат).

Extension-модуль EVENT EXTENSION CONTRACT v1. Автономен:
без Discord/PG/сети на верхнем уровне; все хуки — чистые
функции. Механика: показывается слово/короткое выражение и
направление перевода, побеждает первый правильный ответ
обычным сообщением в чат (slowmode 5 c — контракт
chat_first_correct).

Направления (``direction`` записи каталога):
    en_ru  English → Русский
    ru_en  Русский → English
    kk_ru  Қазақша → Русский
    ru_kk  Русский → Қазақша

Каталог ``content/events/translation_quiz.json`` — 300
редакторски вычитанных карточек (минимум 50 на направление).
Каждая запись: стабильный id, prompt, канонический answer,
проверенные алиасы (только в языке ответа), часть речи pos,
необязательный context для омонимов, difficulty, category,
source_refs, необязательный explanation. Машинный перевод
не является источником истины — все пары вычитаны редактором.

Проверка ответа — точное совпадение после нормализации
(NFKC, casefold, ё→е, разделители → пробел, только
буквы/цифры/пробелы). Латиница и кириллица не смешиваются:
ответ не на том языке просто не совпадёт с accepted.
Fuzzy/substring matching отсутствует намеренно; диакритика
сохраняется (café ≠ cafe, если нет явного алиаса).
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

GAME_ID = "translation_quiz"
TITLE = "Переводчик"
CATEGORY = "Языки"
DURATION = 30.0
LOCALE = "multi"
CATALOG_FILENAME = "translation_quiz.json"

DIFFICULTIES = ("easy", "medium", "hard")
DIRECTIONS = ("en_ru", "ru_en", "kk_ru", "ru_kk")
DIRECTION_LABELS = {
    "en_ru": "English → Русский",
    "ru_en": "Русский → English",
    "kk_ru": "Қазақша → Русский",
    "ru_kk": "Русский → Қазақша",
}
# Сторона алфавита prompt/answer по направлению — для
# отлова «ответ не на том языке» на уровне данных.
LANG_SIDE = {
    "en": re.compile(r"^[A-Za-zÀ-ɏ0-9'’\- ]+$"),
    "ru": re.compile(r"^[А-Яа-яЁё0-9'’\- ]+$"),
    "kk": re.compile(
        r"^[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі0-9'’\- ]+$"),
}
DIRECTION_LANGS = {
    "en_ru": ("en", "ru"),
    "ru_en": ("ru", "en"),
    "kk_ru": ("kk", "ru"),
    "ru_kk": ("ru", "kk"),
}

CATEGORIES = {
    "everyday", "food", "nature", "animals", "people",
    "science", "travel", "abstract", "grammar",
}
CATEGORY_LABELS = {
    "everyday": "Быт и предметы",
    "food": "Еда и напитки",
    "nature": "Природа и погода",
    "animals": "Животные",
    "people": "Люди и общество",
    "science": "Наука и техника",
    "travel": "Город и путешествия",
    "abstract": "Абстрактное",
    "grammar": "Грамматика",
}
POS = {"noun", "verb", "adj", "adv", "pron", "num", "prep",
       "conj", "interj", "phrase"}
POS_LABELS = {
    "noun": "сущ.", "verb": "глагол", "adj": "прил.",
    "adv": "нареч.", "pron": "мест.", "num": "числ.",
    "prep": "предл.", "conj": "союз", "interj": "межд.",
    "phrase": "фраза",
}

_ID_RE = re.compile(r"^tq_(en_ru|ru_en|kk_ru|ru_kk)_[a-z0-9_]{1,48}$")
_UNSAFE_RE = re.compile(r"<@|@everyone|@here|```")
# Тире/кавычки/апострофы → единый разделитель.
_SEP_RE = re.compile(r"[\s\-‐‑‒–—―'’‘`´]+")
# «Попытко-образный» ответ: слова буквами (RU/EN/KK) через
# пробелы/дефисы/апострофы, ≤80 символов — как у flag_quiz.
_ATTEMPT_RE = re.compile(
    r"^[^\W\d_]+(?:[ .'’\-]+[^\W\d_]+)*\.?$", re.UNICODE)


# ------------------------------------------------------------ normalize

def _norm(text: Any) -> str:
    """Каноническая форма: NFKC → casefold → ё→е →
    разделители в пробел → только буквы/цифры/пробелы,
    пробелы схлопнуты. Диакритика (é, ұ, ң…) — значимые
    буквы и сохраняется."""
    if not isinstance(text, str):
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = s.casefold().replace("ё", "е")
    s = _SEP_RE.sub(" ", s)
    out = []
    for ch in s:
        if ch.isalnum():
            out.append(ch)
        else:
            # Любой иной символ — разделитель, не «склейка»:
            # «hello,world» → «hello world», не «helloworld».
            out.append(" ")
    return " ".join("".join(out).split())


def _script_ok(text: str, lang: str) -> bool:
    """Грубая проверка алфавита стороны (латиница/кириллица)."""
    if not text or not text.strip():
        return False
    return bool(LANG_SIDE[lang].match(text.strip()))


def _lang_of(direction: str, side: str) -> str:
    return DIRECTION_LANGS[direction][0 if side == "prompt" else 1]


# ------------------------------------------------------------- catalog

@cache
def _load_bundled() -> dict[str, Any] | None:
    """Bundled-каталог (читается при вызове, не при импорте)."""
    try:
        from importlib import resources
        with resources.files("content.events") \
                .joinpath(CATALOG_FILENAME).open(
                    "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        pass
    try:
        p = Path(__file__).resolve().parents[2] / "content" \
            / "events" / CATALOG_FILENAME
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def bundled_catalog() -> dict[str, Any] | None:
    data = _load_bundled()
    if data is not None:
        errors = validate_catalog(data)
        if errors:
            logger.error("translation_quiz catalog invalid: %s",
                         errors[:10])
            return None
    return data


def bundled_version() -> str:
    data = _load_bundled() or {}
    return str(data.get("content_version") or "")


def validate_catalog(data: Any) -> list[str]:
    """Структурная + контентная валидация pseudo-каталога.
    Пустой список = валиден."""
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    errors: list[str] = []
    if data.get("game") != GAME_ID:
        errors.append(f"game mismatch: {data.get('game')!r}")
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if data.get("locale") != LOCALE:
        errors.append("locale must be 'multi'")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"].strip():
        errors.append("content_version must be non-empty str")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["entries is not a list"]

    seen_ids: set[str] = set()
    seen_prompts: set[tuple[str, str]] = set()
    per_dir: dict[str, int] = {d: 0 for d in DIRECTIONS}

    for i, e in enumerate(entries):
        tag = f"entries[{i}]"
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
            tag = f"entries[{i}]({eid})"

        if type(e.get("enabled")) is not bool:
            errors.append(f"{tag}: enabled must be bool")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(
                f"{tag}: bad difficulty {e.get('difficulty')!r}")
        cat = e.get("category")
        if cat not in CATEGORIES:
            errors.append(f"{tag}: bad category {cat!r}")

        direction = e.get("direction")
        if direction not in DIRECTIONS:
            errors.append(f"{tag}: bad direction {direction!r}")
            direction = None
        else:
            per_dir[direction] += 1

        prompt = e.get("prompt")
        answer = e.get("answer")
        accepted = e.get("accepted")
        if not isinstance(prompt, str) \
                or not 1 <= len(prompt.strip()) <= 60:
            errors.append(f"{tag}: invalid prompt")
        if not isinstance(answer, str) \
                or not 1 <= len(answer.strip()) <= 80:
            errors.append(f"{tag}: invalid answer")

        # accepted: непустой список строк, accepted[0] == answer
        # после нормализации, без дублей; каждый алиас — на
        # языке ОТВЕТА (нельзя ответить исходным словом).
        acc_norms: list[str] = []
        if not isinstance(accepted, list) or not accepted \
                or len(accepted) > 10 or any(
                    not isinstance(a, str) or not a.strip()
                    or len(a.strip()) > 80 for a in accepted):
            errors.append(f"{tag}: accepted must be non-empty "
                          "string list (<=10)")
        else:
            for a in accepted:
                n = _norm(a)
                if not n:
                    errors.append(f"{tag}: empty accepted {a!r}")
                    continue
                if n in acc_norms:
                    errors.append(f"{tag}: duplicate accepted {a!r}")
                acc_norms.append(n)
                if _UNSAFE_RE.search(a):
                    errors.append(f"{tag}: unsafe accepted {a!r}")
            if acc_norms and isinstance(answer, str) \
                    and answer.strip() \
                    and _norm(answer) != acc_norms[0]:
                errors.append(f"{tag}: accepted[0] != answer")
            if direction:
                ans_lang = _lang_of(direction, "answer")
                for a in accepted:
                    if isinstance(a, str) and a.strip() \
                            and not _script_ok(a, ans_lang):
                        errors.append(
                            f"{tag}: alias {a!r} wrong script "
                            f"for {direction}")
                        break

        if direction and isinstance(prompt, str) \
                and isinstance(answer, str):
            np_, na_ = _norm(prompt), _norm(answer)
            if np_ and (direction, np_) in seen_prompts:
                errors.append(f"{tag}: duplicate prompt {prompt!r}")
            seen_prompts.add((direction, np_))
            # Однонаправленная пара: prompt и answer не должны
            # совпадать (перевод «слово в себя»).
            if np_ and np_ == na_:
                errors.append(f"{tag}: prompt == answer")
            # Проверка алфавита prompt/answer по направлению.
            p_lang = _lang_of(direction, "prompt")
            a_lang = _lang_of(direction, "answer")
            if prompt.strip() and not _script_ok(prompt, p_lang):
                errors.append(
                    f"{tag}: prompt {prompt!r} wrong script "
                    f"for {direction}")
            if answer.strip() and not _script_ok(answer, a_lang):
                errors.append(
                    f"{tag}: answer {answer!r} wrong script "
                    f"for {direction}")

        pos = e.get("pos")
        if pos not in POS:
            errors.append(f"{tag}: bad pos {pos!r}")
        ctx = e.get("context")
        if ctx is not None and (not isinstance(ctx, str)
                                or len(ctx) > 120
                                or _UNSAFE_RE.search(ctx)):
            errors.append(f"{tag}: invalid context")
        if isinstance(prompt, str) and _UNSAFE_RE.search(prompt):
            errors.append(f"{tag}: unsafe prompt")
        if not isinstance(e.get("source_refs"), list) \
                or not e["source_refs"] \
                or any(not isinstance(r, str) or not r.strip()
                       for r in e["source_refs"]):
            errors.append(f"{tag}: missing source references")
        expl = e.get("explanation")
        if expl is not None and (not isinstance(expl, str)
                                 or len(expl.strip()) > 400
                                 or _UNSAFE_RE.search(expl)):
            errors.append(f"{tag}: invalid explanation")

    # Минимальный объём: >=50 записей на направление —
    # критерий приёмки ТЗ (300 целевых).
    for d in DIRECTIONS:
        if per_dir[d] < 50:
            errors.append(
                f"catalog: direction {d} has {per_dir[d]} "
                "entries (<50)")
    return errors


# ------------------------------------------------------------- hooks

def _payout(prize: Mapping[str, Any] | None) -> int | None:
    prize = prize or {}
    if prize.get("type") == "item":
        return None
    try:
        return int(prize.get("amount") or 0)
    except (TypeError, ValueError):
        return 0


def _hint_parts(config: Mapping[str, Any]) -> list[str]:
    parts: list[str] = []
    pos = str(config.get("pos") or "")
    if pos in POS_LABELS:
        parts.append(POS_LABELS[pos])
    ctx = str(config.get("context") or "").strip()
    if ctx:
        parts.append(ctx)
    # Категория в hint НЕ выводится: её русская метка может
    # дословно совпадать с ответом (қала → «город» при
    # категории «Город и путешествия») — это утечка ответа.
    return parts


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any]:
    """Зафиксировать выбранную запись каталога ДО публикации.

    Возвращает dict с секретом (answer/accepted/answer_keys)
    или бросает ValueError при битой записи — fail-closed,
    тип пропускается до публикации карточки."""
    entry = dict(content or {})
    prompt = str(entry.get("prompt") or "").strip()
    answer = str(entry.get("answer") or "").strip()
    accepted = entry.get("accepted")
    direction = str(entry.get("direction") or "")
    if not prompt or not answer or direction not in DIRECTIONS \
            or not isinstance(accepted, list) or not accepted:
        raise ValueError("translation_quiz requires catalog entry")
    keys = sorted({_norm(a) for a in accepted if _norm(a)})
    nk = _norm(answer)
    if nk and nk not in keys:
        keys.append(nk)
    if not keys:
        raise ValueError("translation_quiz empty answer keys")
    return {
        "answer_mode": "chat",
        "kind": GAME_ID,
        "content_id": str(entry.get("id") or ""),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "direction": direction,
        "prompt": prompt,
        "answer": answer,
        "accepted": [str(a) for a in accepted],
        "answer_keys": keys,
        "pos": str(entry.get("pos") or ""),
        "context": str(entry.get("context") or ""),
        "explanation": str(entry.get("explanation") or ""),
    }


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная часть карточки: prompt + направление +
    подсказка (часть речи/контекст/категория). Ответ,
    accepted, answer_keys и content_id сюда НЕ попадают."""
    cfg = config or {}
    prompt = str(cfg.get("prompt") or "").strip()
    direction = str(cfg.get("direction") or "")
    label = DIRECTION_LABELS.get(direction, direction)
    puzzle = f"{prompt} — {label}" if prompt else ""
    hint = " · ".join(_hint_parts(cfg)) or "Напишите перевод в чат"
    return {
        "puzzle": puzzle,
        "hint": hint,
        "status": "Приём переводов",
        "counter": "",
        "rows": [],
        "hide_rule": False,
    }


def attempt_shaped(text: str) -> bool:
    """Сообщение похоже на попытку-перевод: слова буквами
    (RU/EN/KK) через пробелы/дефисы/апострофы, ≤80 символов."""
    t = (text or "").strip()
    return 0 < len(t) <= 80 and bool(_ATTEMPT_RE.match(t))


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый верный перевод побеждает.

    Неверные/непохожие сообщения молча игнорируются (None);
    patch с ``winner`` получает must_absent-guard в
    ActionVerdict.__post_init__ — гонка разруливается PG."""
    if ctx.kind != "chat":
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None
    text = ctx.text or ""
    if not attempt_shaped(text):
        return None
    cfg = ctx.config or {}
    keys = cfg.get("answer_keys")
    if not isinstance(keys, (list, tuple, set)):
        return None
    if _norm(text) not in set(keys):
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
    """Итог: единственный победитель по actions['winner'].
    Чистая функция снимка — вызывается внутри PG settle."""
    none = {"winners": [], "reason": "no_winner",
            "payout": None, "detail": ""}
    w = (actions or {}).get("winner")
    if w is None:
        return none
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return none
    cfg = config or {}
    detail = (f"{cfg.get('prompt')} → {cfg.get('answer')} "
              f"({DIRECTION_LABELS.get(str(cfg.get('direction')), '')})")
    return {"winners": [uid], "reason": "correct_answer",
            "payout": _payout(prize), "detail": detail.strip()}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки — только после финиша."""
    cfg = config or {}
    prompt = str(cfg.get("prompt") or "").strip()
    answer = str(cfg.get("answer") or "").strip()
    if not answer:
        return None
    direction = str(cfg.get("direction") or "")
    label = DIRECTION_LABELS.get(direction, direction)
    return f"{prompt} → {answer} ({label})"


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финальной карточки: объяснение/варианты."""
    cfg = config or {}
    out: list[str] = []
    expl = str(cfg.get("explanation") or "").strip()
    if expl:
        out.append(expl)
    accepted = cfg.get("accepted") or []
    variants = [str(a) for a in accepted[1:]
                if str(a).strip()][:4]
    if variants:
        out.append("Также: " + ", ".join(variants))
    return out[:8]


def seed_fingerprint(entry: Mapping[str, Any]) -> str:
    """Стабильный fingerprint записи каталога."""
    raw = "|".join(str(entry.get(k) or "") for k in
                   ("id", "direction", "prompt", "answer",
                    "difficulty"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


_CATALOG = CatalogSpec(
    validate=validate_catalog,
    bundled=bundled_catalog,
    bundled_version=bundled_version,
    entry_fields=("direction", "prompt", "answer", "accepted",
                  "pos", "context", "explanation"),
    required_fields=("direction", "prompt", "answer", "accepted"),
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
        icon="🌐",
        title=TITLE,
        accent=0x00AFCA,
        rule="Первый правильный перевод в чате забирает приз.",
        chat_hint="Напишите перевод в чат — без лимита попыток. "
                  "Slowmode 5 сек."),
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
