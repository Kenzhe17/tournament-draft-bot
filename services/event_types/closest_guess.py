"""closest_guess — «Ближе всех» (Факты/Оценка, 35 с, private_guess).

Extension-модуль EVENT EXTENSION CONTRACT v1 (Session 23).
Автономен: без Discord/PG/сети на верхнем уровне; все проверки —
чистые функции, состояние только в плоских actions-ключах PG.

Механика: ОДНА приватная числовая попытка на игрока через модалку
«Ваш ответ» (input_mode=private_guess). Точное попадание НЕ
завершает игру — исход после дедлайна: побеждает минимальная
абсолютная ошибка |ответ − верное|; при равенстве — самый ранний
принятый ответ по атомарному порядку (``t`` в actions, затем uid);
без ответов — штатный no-winner.

Числовой ввод (ясные правила, без смешанных единиц):
- разделитель десятичной части — ',' ИЛИ '.', но не оба сразу;
- разделитель тысяч — пробел/NBSP/тонкий пробел строго группами
  по 3 цифры в целой части (``1 234,5`` валидно, ``12 34`` нет);
- знак только ведущий ``+``/``-``; экспонента запрещена;
- не более 6 знаков после разделителя; буквы/единицы/NaN/Infinity
  отклоняются как невалидный формат и НЕ расходуют попытку;
- число обязано попадать в диапазон [min,max] задания — выход за
  диапазон тоже не расходует попытку;
- один валидный ввод атомарно расходует попытку: ключ
  ``guess:<uid>``, must_absent-гард в PG.

Каталог ``content/events/closest_guess.json``: 348 проверенных
числовых вопросов с источником, датой и условиями измерения.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from decimal import Decimal, InvalidOperation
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

GAME_ID = "closest_guess"
TITLE = "Ближе всех"
CATEGORY = "Факты"
DURATION = 35.0
LOCALE = "ru"
CATALOG_FILENAME = "closest_guess.json"

DIFFICULTIES = ("easy", "medium", "hard")
CATEGORY_LABELS = {
    "geo_height": "География: высоты",
    "geo_distance": "География: расстояния",
    "geo_area": "География: площади",
    "geo_population": "География: население",
    "physics_chem": "Физика и химия",
    "biology": "Биология",
    "astronomy": "Астрономия",
    "sports": "Спорт и рекорды",
    "history_duration": "История: длительности",
    "misc": "Разное",
}

_ID_RE = re.compile(r"^cg_[a-z]+_[a-z0-9]{3,64}$")
_NUM_RE = re.compile(
    r"^[+-]?\d{1,3}(?: \d{3})+(?:[.,]\d+)?$"   # пробелы тысяч
    r"|^[+-]?\d+(?:[.,]\d+)?$"                 # обычная запись
)
_FORBIDDEN_CHARS_RE = re.compile(r"[^\d\s.,+\-]")
_GUESS_PREFIX = "guess:"
MAX_FRACTION_DIGITS = 6
MAX_INPUT_LEN = 40


# ------------------------------------------------------------- числовой ввод

def _normalize_text(text: Any) -> str:
    """NFKC + схлопывание пробелов; узкие пробелы → обычный."""
    if not isinstance(text, str):
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = s.replace(" ", " ").replace(" ", " ").replace(" ", " ")
    return re.sub(r"[ \t]+", " ", s).strip()


def parse_number(text: Any) -> Decimal | None:
    """Строгий разбор одного числа → Decimal или None.

    None покрывает все невалидные форматы: буквы/единицы, смешанные
    разделители, неверные группы тысяч, длинная дробная часть,
    NaN/Infinity, пустой/не-строковый ввод.
    """
    s = _normalize_text(text)
    if not s or len(s) > MAX_INPUT_LEN:
        return None
    if _FORBIDDEN_CHARS_RE.search(s):
        return None
    if "," in s and "." in s:
        return None
    if not _NUM_RE.match(s):
        return None
    int_part = s.lstrip("+-").split(",")[0].split(".")[0]
    if " " in int_part:
        groups = int_part.split(" ")
        if not groups[0].isdigit() or not (1 <= len(groups[0]) <= 3):
            return None
        if any(not (len(g) == 3 and g.isdigit()) for g in groups[1:]):
            return None
        s = s.replace(" ", "")
    try:
        # Decimal понимает только '.'; ',' — единый разделитель,
        # смешанные формы уже отсечены регэкспом выше.
        value = Decimal(s.replace(",", "."))
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    if -value.as_tuple().exponent > MAX_FRACTION_DIGITS:
        return None
    return value


def check_input(config: Mapping[str, Any], text: Any) -> dict:
    """``{"status": "ok"|"format"|"range", "value": Decimal|None}``.

    "format" и "range" НЕ расходуют попытку игрока.
    """
    value = parse_number(text)
    if value is None:
        return {"status": "format", "value": None}
    lo = Decimal(str(config["min"]))
    hi = Decimal(str(config["max"]))
    if value < lo or value > hi:
        return {"status": "range", "value": value}
    return {"status": "ok", "value": value}


# ------------------------------------------------------------- действия

def _guess_key(user_id: int) -> str:
    return f"{_GUESS_PREFIX}{int(user_id)}"


def _decode_guess(raw: Any) -> tuple[Decimal, float] | None:
    """Разбор значения actions["guess:<uid>"] = "<num>|<ts>".

    Плоское скалярное значение (контракт: без вложенных
    структур в patch-значениях). Битые записи → None."""
    if not isinstance(raw, str):
        return None
    num, sep, ts = raw.rpartition("|")
    if not sep:
        return None
    value = parse_number(num)
    if value is None:
        return None
    try:
        t = float(ts)
    except (TypeError, ValueError):
        return None
    return value, t


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """private_guess: одна валидная попытка на игрока.

    - kind != "guess" → None (молча);
    - попытка уже есть → ok=False + deny;
    - невалидный формат / выход за диапазон → ok=False + deny,
      patch пуст — попытка НЕ расходуется;
    - валидный ввод → patch ``{"guess:<uid>": "<num>|<ts>"}`` с
      must_absent-гардом (атомарно одна попытка в PG);
      игра НЕ завершается — даже точное попадание ждёт
      дедлайна (finish=None).
    """
    if ctx.kind != "guess":
        return None
    cfg = ctx.config or {}
    uid = int(ctx.user_id)
    key = _guess_key(uid)
    if key in (ctx.actions or {}):
        return ActionVerdict(
            ok=False,
            deny="Вы уже сделали свою попытку в этом событии.",
            refresh=False,
        )
    check = check_input(cfg, ctx.text)
    if check["status"] == "format":
        return ActionVerdict(
            ok=False,
            deny="Не понял число. Введите одно число, например "
                 "1234 или 1234,56 — без единиц измерения.",
            refresh=False,
        )
    if check["status"] == "range":
        unit = str(cfg.get("unit") or "")
        unit_part = f" {unit}" if unit else ""
        return ActionVerdict(
            ok=False,
            deny=f"Ответ вне допустимого диапазона "
                 f"{cfg.get('min')}–{cfg.get('max')}{unit_part}.",
            refresh=False,
        )
    value = check["value"]
    assert value is not None
    stored = f"{value.normalize()}|{float(ctx.now):.6f}"
    return ActionVerdict(
        ok=True,
        ack="Ответ принят — ждите итог события.",
        patch={key: stored},
        must_absent=(key,),
        finish=None,
        refresh=False,
    )


def compute_outcome(config: Mapping[str, Any],
                    actions: Mapping[str, Any],
                    prize: Mapping[str, Any],
                    now: float) -> dict[str, Any]:
    """Итог: победитель — минимальная |ответ − верное|.

    При равной ошибке — самый ранний принятый ответ по ``t``
    (затем по uid — детерминированный tie-break). Без валидных
    ответов — ``winners=[]``, reason="no_answers".
    """
    answer = Decimal(str((config or {}).get("answer")))
    scored: list[tuple[Decimal, float, int, str]] = []
    for key, raw in (actions or {}).items():
        if not isinstance(key, str) \
                or not key.startswith(_GUESS_PREFIX):
            continue
        try:
            uid = int(key[len(_GUESS_PREFIX):])
        except ValueError:
            continue
        dec = _decode_guess(raw)
        if dec is None:
            continue
        value, ts = dec
        scored.append((abs(value - answer), ts, uid, str(raw)))
    if not scored:
        return {"winners": [], "reason": "no_answers",
                "payout": None,
                "detail": "Никто не дал числовой ответ — "
                          "победителя нет."}
    scored.sort(key=lambda x: (x[0], x[1], x[2]))
    best_err, _ts, winner_uid, best_raw = scored[0]
    unit = str((config or {}).get("unit") or "")
    unit_part = f" {unit}" if unit else ""
    num_part = best_raw.rsplit("|", 1)[0]
    detail = (
        f"Верное значение {config.get('answer')}{unit_part}; "
        f"ответ победителя {num_part}{unit_part}; "
        f"отклонение {best_err.normalize()}{unit_part}.")
    return {
        "winners": [winner_uid],
        "reason": "closest_answer",
        "payout": _payout(prize),
        "detail": detail,
        "closest_error": str(best_err.normalize()),
        "winner_answer": num_part,
        "correct_value": str((config or {}).get("answer")),
    }


def _payout(prize: Mapping[str, Any] | None) -> int | None:
    prize = prize or {}
    if prize.get("type") == "item":
        return None
    try:
        return int(prize.get("amount") or 0)
    except (TypeError, ValueError):
        return 0


def reveal(config: Mapping[str, Any]) -> str | None:
    """Верное значение для финальной карточки — только после
    завершения события."""
    ans = str((config or {}).get("answer") or "").strip()
    if not ans:
        return None
    unit = str((config or {}).get("unit") or "")
    return f"{ans} {unit}".strip()


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финальной карточки: источник/условия/
    пояснение записи каталога."""
    cfg = config or {}
    out: list[str] = []
    src = str(cfg.get("source") or "").strip()
    as_of = str(cfg.get("as_of") or "").strip()
    cond = str(cfg.get("conditions") or "").strip()
    if src:
        out.append(f"Источник: {src}" + (f" (на {as_of})" if as_of else ""))
    if cond:
        out.append(f"Условия: {cond}")
    expl = str(cfg.get("explanation") or "").strip()
    if expl:
        out.append(expl[:300])
    return out[:8]


# ------------------------------------------------------------- config/UI

def _precision_hint(precision: int) -> str:
    if precision <= 0:
        return "округляя до целого"
    return ("с точностью до "
            + f"{Decimal(1).scaleb(-precision):f}").replace(".", ",")


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any]:
    """Скрытая конфигурация из записи каталога (выбранной
    store.pick). ``answer`` остаётся приватным — в
    public_payload не попадает."""
    entry = dict(content or {})
    for f in ("question", "answer", "min", "max",
              "precision", "explanation", "source", "as_of",
              "conditions"):
        if entry.get(f) in (None, ""):
            raise ValueError(f"closest_guess: missing {f}")
    answer = parse_number(entry["answer"])
    lo = parse_number(entry["min"])
    hi = parse_number(entry["max"])
    if answer is None or lo is None or hi is None \
            or not (lo <= answer <= hi):
        raise ValueError("closest_guess: bad numeric fields")
    cfg: dict[str, Any] = {
        "kind": "closest_guess",
        "content_id": str(entry.get("id") or ""),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "prompt": str(entry["question"]),
        "unit": str(entry["unit"]),
        "min": str(entry["min"]),
        "max": str(entry["max"]),
        "precision": int(entry.get("precision") or 0),
        "answer": str(entry["answer"]),
        "explanation": str(entry.get("explanation") or ""),
        "source": str(entry.get("source") or ""),
        "as_of": str(entry.get("as_of") or ""),
        "conditions": str(entry.get("conditions") or ""),
    }
    return cfg


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная часть карточки: вопрос, единица, диапазон,
    точность и кнопка модалки. Ответ/источник/пояснение НЕ
    раскрываются до завершения."""
    cfg = config or {}
    unit = str(cfg.get("unit") or "")
    unit_part = f" {unit}" if unit else ""
    hint = (
        f"Диапазон: {cfg.get('min')}–{cfg.get('max')}{unit_part} · "
        f"{_precision_hint(int(cfg.get('precision') or 0))} · "
        "одна попытка на игрока")
    return {
        "puzzle": str(cfg.get("prompt") or ""),
        "hint": hint,
        "status": "Игра идёт — у вас одна попытка",
        "counter": "",
        "rows": [[{"label": "Ваш ответ", "action": "answer",
                   "style": "primary"}]],
        "hide_rule": False,
    }


# ------------------------------------------------------------- каталог

def validate_catalog(data: Any) -> list[str]:
    """Структурная валидация каталога closest_guess.
    ``[]`` = валиден. Вызывается и для bundled, и для
    pseudo-каталога из PG (записи с enabled/difficulty/
    category колонками)."""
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
    seen_q: set[str] = set()
    parsed: list[dict] = []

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
        if "enabled" in e and type(e.get("enabled")) is not bool:
            errors.append(f"{tag}: enabled must be bool")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(f"{tag}: bad difficulty {e.get('difficulty')!r}")
        cat = e.get("category")
        # category в записи — короткий ключ таксона (geo_height и т.п.)
        # для difficulty/category weighting; CATEGORY_LABELS —
        # только отображение.
        if not isinstance(cat, str) or not cat.strip():
            errors.append(f"{tag}: category must be non-empty str")
        q = e.get("question")
        if not isinstance(q, str) or not (10 <= len(q.strip()) <= 400):
            errors.append(f"{tag}: invalid question")
        elif any(tok in q for tok in ("<@", "@everyone", "@here",
                                      "```")):
            errors.append(f"{tag}: unsafe question")
        if isinstance(q, str):
            qkey = re.sub(r"\s+", " ", q.strip().lower())
            if qkey in seen_q:
                errors.append(f"{tag}: duplicate question")
            seen_q.add(qkey)
        unit = e.get("unit")
        if not isinstance(unit, str) or len(unit) > 24:
            errors.append(f"{tag}: invalid unit")
        ans = parse_number(e.get("answer"))
        if ans is None:
            errors.append(f"{tag}: invalid answer {e.get('answer')!r}")
        lo = parse_number(e.get("min"))
        hi = parse_number(e.get("max"))
        if lo is None or hi is None or lo >= hi:
            errors.append(f"{tag}: invalid min/max")
        elif ans is not None and not (lo <= ans <= hi):
            errors.append(f"{tag}: answer outside [min,max]")
        prec = e.get("precision")
        if not isinstance(prec, int) or isinstance(prec, bool) \
                or not (0 <= prec <= MAX_FRACTION_DIGITS):
            errors.append(f"{tag}: invalid precision")
        for f in ("explanation", "source", "as_of", "conditions"):
            v = e.get(f)
            if not isinstance(v, str) or not v.strip():
                errors.append(f"{tag}: missing {f}")
        if ans is not None:
            parsed.append(e)
    if not parsed:
        errors.append("no valid entries")
    return errors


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
        logger.exception("closest_guess catalog load failed")
        return None
    errors = validate_catalog(data)
    if errors:
        logger.error("closest_guess catalog invalid: %s", errors[:10])
        return None
    return data


def bundled_catalog() -> dict[str, Any] | None:
    return _load_bundled()


def bundled_version() -> str:
    data = bundled_catalog()
    return str((data or {}).get("content_version") or "")


def seed_fingerprint(entry: Mapping[str, Any]) -> str:
    """Стабильный fingerprint записи (id+answer+unit)."""
    raw = "|".join(str(entry.get(k) or "") for k in
                   ("id", "answer", "unit"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ------------------------------------------------------------- GameSpec

SPEC = GameSpec(
    game_id=GAME_ID,
    title=TITLE,
    category=CATEGORY,
    duration=DURATION,
    input_mode=InputMode.PRIVATE_GUESS,
    difficulty="medium",
    ui=UiSpec(
        icon="🎯",
        title=TITLE,
        accent=0xE67E22,
        rule="Одна попытка на игрока: введите число, максимально "
             "близкое к верному. Точное попадание не завершает "
             "игру — побеждает минимальная ошибка.",
        modal_title="Ваш ответ",
    ),
    catalog=CatalogSpec(
        validate=validate_catalog,
        bundled=bundled_catalog,
        bundled_version=bundled_version,
        entry_fields=("question", "unit", "min", "max", "precision",
                      "answer", "explanation", "source", "as_of",
                      "conditions", "category"),
        required_fields=("question", "unit", "min", "max",
                         "precision", "answer", "explanation",
                         "source", "as_of", "conditions",
                         "category"),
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
