"""association_quiz — «Ассоциации» (Слова, 30 с, чат).

Extension-модуль EVENT EXTENSION CONTRACT v1. Автономен:
без Discord/PG/сети на верхнем уровне; вся проверка — чистые
функции. Игроку показываются ТРИ короткие подсказки, все они
указывают на один общий ответ; побеждает первый правильный
ответ в чате (slowmode 5 c — контракт chat_first_correct).

Отличие от «Крокодила»: задание — не описание/определение, а
три ассоциации, сводящиеся к одному слову. Подсказки и ответ
фиксируются в ``config`` при подготовке и НЕ пересчитываются
после рестарта — reveal/итог читают config.

Каталог ``content/events/association_quiz.json``: 300
редакторских записей (5 категорий × 3 сложности). Для каждой
записи ``validate_catalog`` гарантирует: ровно 3 подсказки,
отсутствие корня ответа в подсказках, уникальность
канонического ответа, curated ``accepted``-алиасы.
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

GAME_ID = "association_quiz"
TITLE = "Ассоциации"
CATEGORY = "Слова"
DURATION = 30.0
LOCALE = "ru"
CATALOG_FILENAME = "association_quiz.json"
HINT_COUNT = 3

DIFFICULTIES = ("easy", "medium", "hard")
_ID_RE = re.compile(r"^aq_[a-f0-9]{16}$")
# Допустимые категории каталога (русские подписи — как в других
# каталогах; значения стабильны для events.catalog_disabled_
# categories["association_quiz"]).
CATALOG_CATEGORIES = ("Вещи и быт", "Природа", "Технологии",
                      "Спорт", "Культура")
DIFFICULTY_LABELS = {"easy": "Лёгкий", "medium": "Средний",
                     "hard": "Сложный"}
DASHES = str.maketrans({"–": "-", "—": "-", "‑": "-",
                        "−": "-", "‐": "-"})
MAX_HINTS = 80
MAX_ANSWER = 60
MAX_ACCEPTED = 12
MAX_EXPL = 400


# ------------------------------------------------------------ нормализация

def normalize(text: Any) -> str:
    """NFKC + casefold, унификация тире, схлопывание пробелов.
    Кириллица/латиница НЕ смешиваются и не транслитерируются —
    кросс-скриптовые ответы только через curated aliases."""
    if not isinstance(text, str):
        return ""
    s = unicodedata.normalize("NFKC", text).casefold() \
        .strip().translate(DASHES)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r" *- *", "-", s)
    return s


def answer_matches(text: str, accepted: list[str] | tuple[str, ...]
                   ) -> bool:
    """Строгое совпадение целого ответа после нормализации.
    Никакого fuzzy/substring — неверный ответ не засчитывается."""
    n = normalize(text)
    if not n:
        return False
    return any(n == normalize(a) for a in accepted)


def _contains_answer_root(hint: str, answer: str) -> bool:
    """Подсказка не должна содержать ответ (или наоборот) и не
    должна дословно повторять слово-основу длиной >= 4."""
    nh, na = normalize(hint), normalize(answer)
    if not nh or not na:
        return False
    if na in nh or nh in na:
        return True
    for w in na.split():
        if len(w) >= 4 and w in nh.split():
            return True
    return False


# ------------------------------------------------------------- каталог

def _check_text(tag: str, field: str, value: Any, errors: list[str],
                lo: int, hi: int) -> str:
    if not isinstance(value, str) or not lo <= len(value.strip()) <= hi:
        errors.append(f"{tag}: invalid {field}")
        return ""
    if any(x in value for x in ("<@", "@everyone", "@here", "```")):
        errors.append(f"{tag}: unsafe {field}")
    return value


def validate_catalog(data: Any) -> list[str]:
    """Структурная валидация каталога association_quiz.
    Пустой список = валиден. Проверяет форму записей, уникальность
    id/ответов, ровно 3 подсказки и отсутствие утечки корня
    ответа в подсказках."""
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
    seen_answers: dict[str, str] = {}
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
            errors.append(f"{tag}: missing/invalid id {eid!r}")
        elif eid in seen_ids:
            errors.append(f"{tag}: duplicate id {eid}")
        else:
            seen_ids.add(eid)

        if type(e.get("enabled")) is not bool:
            errors.append(f"{tag}: enabled must be bool")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(f"{tag}: bad difficulty {e.get('difficulty')!r}")
        cat = e.get("category")
        if cat not in CATALOG_CATEGORIES:
            errors.append(f"{tag}: bad category {cat!r}")

        ans = _check_text(tag, "answer", e.get("answer"), errors,
                          1, MAX_ANSWER)
        hints = e.get("hints")
        hints_ok = isinstance(hints, list) and len(hints) == HINT_COUNT
        if not hints_ok:
            errors.append(f"{tag}: hints must be list of "
                          f"{HINT_COUNT}")
            hints = []
        else:
            good = True
            for j, h in enumerate(hints):
                _check_text(tag, f"hints[{j}]", h, errors, 1, MAX_HINTS)
                if not isinstance(h, str) or not h.strip():
                    good = False
            if good and len({normalize(h) for h in hints}) \
                    != HINT_COUNT:
                errors.append(f"{tag}: duplicate hints")
        if ans and hints:
            if any(_contains_answer_root(h, ans) for h in hints):
                errors.append(f"{tag}: hint leaks answer root")

        accepted = e.get("accepted")
        if not isinstance(accepted, list) or not 1 <= len(accepted) \
                <= MAX_ACCEPTED \
                or any(not isinstance(x, str)
                       or not 1 <= len(x.strip()) <= MAX_ANSWER
                       for x in accepted):
            errors.append(f"{tag}: invalid accepted")
        else:
            norms = [normalize(x) for x in accepted]
            if len(set(norms)) != len(norms):
                errors.append(f"{tag}: duplicate accepted")
            if norms and norms[0] != normalize(ans):
                errors.append(f"{tag}: accepted[0] must equal answer")
            for x in accepted:
                if any(t in x for t in ("<@", "@everyone", "@here",
                                        "```")):
                    errors.append(f"{tag}: unsafe accepted")
                    break
        if ans:
            key = normalize(ans)
            if key in seen_answers:
                errors.append(f"{tag}: duplicate answer "
                              f"(same as {seen_answers[key]})")
            else:
                seen_answers[key] = tag

        expl = e.get("explanation")
        if expl is not None:
            _check_text(tag, "explanation", expl, errors, 1, MAX_EXPL)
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
        logger.exception("association_quiz catalog load failed")
        return None
    errors = validate_catalog(data)
    if errors:
        logger.error("association_quiz catalog invalid: %s",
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

    Подсказки/ответ/алиасы берутся из записи как есть — после
    restart ничего не пересчитывается (config — единственный
    источник). Пустая/битая запись → исключение → тип пропускается
    (fail-closed, резерв освобождается engine'ом)."""
    entry = dict(content or {})
    answer = str(entry.get("answer") or "").strip()
    hints = entry.get("hints")
    accepted = entry.get("accepted")
    if not answer or not isinstance(hints, list) \
            or len(hints) != HINT_COUNT \
            or not isinstance(accepted, list) or not accepted:
        raise ValueError("association_quiz requires catalog entry")
    if not all(isinstance(h, str) and h.strip() for h in hints):
        raise ValueError("association_quiz bad hints")
    cfg: dict[str, Any] = {
        "answer_mode": "chat",
        "kind": "association_quiz",
        "content_id": str(entry.get("id") or ""),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "hints": [str(h).strip() for h in hints],
        "answer": answer,
        "accepted": [str(x) for x in accepted],
        "explanation": str(entry.get("explanation") or ""),
    }
    return cfg


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная часть карточки: три подсказки + категория.
    Ответ, accepted, explanation, content_id сюда НЕ попадают."""
    cfg = config or {}
    hints = [str(h).strip() for h in (cfg.get("hints") or [])
             if str(h).strip()]
    puzzle = " · ".join(hints[:HINT_COUNT])
    cat = str(cfg.get("content_category") or "").strip()
    diff = DIFFICULTY_LABELS.get(str(cfg.get("content_difficulty")),
                               "")
    hint = " · ".join(x for x in (cat, diff) if x) or \
        "Одно слово объединяет все подсказки"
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

    Неверные/непохожие сообщения молча игнорируются
    (ok=False, deny=None); patch пуст — в PG ничего не пишется.
    """
    if ctx.kind != "chat":
        return ActionVerdict(ok=False)
    if "winner" in (ctx.actions or {}):
        return ActionVerdict(ok=False)
    text = ctx.text or ""
    if not text.strip():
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
    Чистая функция снимка — вызывается внутри PG settle."""
    none = {"winners": [], "reason": "no_winner",
            "payout": None, "detail": ""}
    if isinstance(actions, str):
        try:
            actions = json.loads(actions)
        except Exception:
            actions = {}
    w = (actions or {}).get("winner")
    if w is None:
        return none
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return none
    cfg = config or {}
    return {"winners": [uid], "reason": "correct_answer",
            "payout": _payout(prize),
            "detail": str(cfg.get("answer") or "")}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Канонический ответ для финальной карточки — только
    после завершения события."""
    answer = str((config or {}).get("answer") or "").strip()
    return answer or None


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финальной карточки: категория, сложность,
    пояснение связи (editorial, безопасно — только после финиша)."""
    cfg = config or {}
    out: list[str] = []
    cat = str(cfg.get("content_category") or "").strip()
    diff = DIFFICULTY_LABELS.get(
        str(cfg.get("content_difficulty") or ""), "")
    if cat or diff:
        out.append(" · ".join(x for x in (cat, diff) if x))
    expl = str(cfg.get("explanation") or "").strip()
    if expl:
        out.append(f"Связь: {expl}")
    return out[:8]


def seed_fingerprint(entry: Mapping[str, Any]) -> str:
    """Стабильный fingerprint записи каталога."""
    raw = "|".join(str(entry.get(k) or "") for k in
                   ("id", "answer", "difficulty"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


SPEC = GameSpec(
    game_id=GAME_ID,
    title=TITLE,
    category=CATEGORY,
    duration=DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    ui=UiSpec(
        icon="🔗",
        title=TITLE,
        accent=0x9B59B6,
        rule="Три подсказки — одно слово. Напишите ответ в чат.",
        chat_hint="Напишите слово-ответ в чат. Slowmode 5 сек.",
    ),
    catalog=CatalogSpec(
        validate=validate_catalog,
        bundled=bundled_catalog,
        bundled_version=bundled_version,
        entry_fields=("hints", "answer", "accepted", "explanation",
                      "category"),
        required_fields=("hints", "answer", "accepted", "category"),
        locale=LOCALE,
    ),
    make_config=make_config,
    public_payload=public_payload,
    validate_action=validate_action,
    compute_outcome=compute_outcome,
    reveal=reveal,
    result_extra=result_extra,
    seed_fingerprint=seed_fingerprint,
)

register(SPEC)
