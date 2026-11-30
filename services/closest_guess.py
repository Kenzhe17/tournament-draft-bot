"""«Ближе всех» (closest_guess) — автономный модуль спонтанного события.

Механика (ТЗ агента 23): 35 секунд, ОДНА приватная числовая попытка на
игрока через модалку «Ваш ответ» (input_mode ``private_guess``), итог
после дедлайна. Точное попадание НЕ завершает игру — побеждает
минимальная абсолютная ошибка; при равенстве — самый ранний принятый
ответ по атомарному порядку; без ответов победителя нет.

Модуль чистый: без Discord/PG/сети, без I/O при импорте. Подготовлен
независимо до утверждения Foundation SHA; адаптер под GameSpec
(services/event_types/spec.py, contract v1) — в конце файла, его
подключение выполняет интегратор после мержа foundation.

Числовой ввод (ясные правила, без смешанных единиц):
- разделитель десятичной части — ',' ИЛИ '.', но не оба сразу;
- разделитель тысяч — одиночный пробел (или NBSP/тонкий пробел) строго
  группами по 3 цифры в целой части: ``1 234,5`` валидно, ``12 34`` нет;
- знак только ведущий ``+``/``-``; экспоненциальная запись запрещена;
- не более 6 знаков после разделителя; NaN/Infinity/буквы/единицы
  (км, м, °C, %) отклоняются как невалидный формат;
- число обязано попадать в диапазон [min, max] задания — выход за
  диапазон не расходует попытку (как и невалидный формат);
- один валидный ввод атомарно расходует единственную попытку игрока
  (actions-ключ ``guess:<uid>``, must_absent-гард в адаптере).
"""
from __future__ import annotations

import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Optional

GAME = "closest_guess"
TITLE = "Ближе всех"
DURATION = 35.0
INPUT_MODE = "private_guess"
DURATION_SEC = 35
ACTION_PREFIX = "guess:"
MAX_FRACTION_DIGITS = 6
MAX_INPUT_LEN = 40
MAX_ABS_ERROR_DIGITS = 40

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
DIFFICULTIES = ("easy", "medium", "hard")

CATALOG_PATH = (
    Path(__file__).resolve().parents[1]
    / "content" / "events" / "closest_guess.json"
)
CATALOG_SCHEMA_VERSION = 1

_ID_RE = re.compile(r"^cg_[a-z]+_[a-z0-9]{3,64}$")
# Строгий разбор: целая часть + опциональный разделитель + дробная.
_NUM_RE = re.compile(
    r"^[+-]?\d{1,3}(?: \d{3})+(?:[.,]\d+)?$"          # с пробелами тысяч
    r"|^[+-]?\d+(?:[.,]\d+)?$"                        # обычная запись
)
_FORBIDDEN_CHARS_RE = re.compile(r"[^\d\s.,+\-]")


# ------------------------------------------------------------------ числовой ввод

def _normalize_text(text: Any) -> str:
    """Unicode-нормализация ввода: NFKC, casefold не нужен для чисел,
    узкие пробелы → обычный пробел, схлопывание пробелов."""
    if not isinstance(text, str):
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = s.replace(" ", " ").replace(" ", " ").replace(" ", " ")
    s = re.sub(r"[ \t]+", " ", s).strip()
    return s


def parse_number(text: Any) -> Optional[Decimal]:
    """Строгий разбор одного числа. Возвращает Decimal или None.

    None покрывает все невалидные форматы: буквы/единицы, смешанные
    разделители, неверные группы тысяч, слишком длинная дробная часть,
    NaN/Infinity (буквы отсекаются регэкспом), пустой ввод.
    """
    s = _normalize_text(text)
    if not s or len(s) > MAX_INPUT_LEN:
        return None
    if _FORBIDDEN_CHARS_RE.search(s):
        return None
    if "," in s and "." in s:
        return None  # смешанные разделители запрещены
    if not _NUM_RE.match(s):
        return None
    # Проверка групп тысяч: пробелы допустимы только как ' \d{3}'.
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


def validate_input(config: Mapping[str, Any], text: Any) -> dict:
    """Проверка попытки. Возвращает
    ``{"status": "ok"|"format"|"range", "value": Decimal|None}``.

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


def absolute_error(config: Mapping[str, Any], value: Decimal) -> Decimal:
    return abs(value - Decimal(str(config["answer"])))


# ------------------------------------------------------------------ конфиг раунда

def make_config(entry: Mapping[str, Any], prize: Optional[Mapping] = None,
                *, question_id: Optional[str] = None) -> dict:
    """Скрытая конфигурация события из записи каталога.

    Публичная часть (prompt/unit/min/max/precision) строится из тех же
    полей, канонический ``answer`` остаётся приватным до финала.
    """
    answer = Decimal(str(entry["answer"]))
    lo = Decimal(str(entry["min"]))
    hi = Decimal(str(entry["max"]))
    if not (lo <= answer <= hi):
        raise ValueError(f"{entry.get('id')}: answer outside [min,max]")
    cfg = {
        "game": GAME,
        "question_id": question_id or entry.get("id", ""),
        "category": entry.get("category", ""),
        "difficulty": entry.get("difficulty", "medium"),
        "prompt": entry["question"],
        "unit": entry.get("unit", ""),
        "min": str(entry["min"]),
        "max": str(entry["max"]),
        "precision": int(entry.get("precision", 0)),
        "answer": str(entry["answer"]),
        "explanation": entry.get("explanation", ""),
        "source": entry.get("source", ""),
        "as_of": entry.get("as_of", ""),
        "conditions": entry.get("conditions", ""),
        "prize": dict(prize) if prize else None,
    }
    return cfg


def _precision_hint(precision: int) -> str:
    if precision <= 0:
        return "округляя до целого"
    return f"с точностью до {Decimal(1).scaleb(-precision):f}".replace(".", ",")


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None, answers_count: int = 0) -> dict:
    """Публичная часть карточки. Ответ и источники НЕ раскрываются."""
    unit = str(config.get("unit") or "")
    unit_part = f" {unit}" if unit else ""
    hint = (
        f"Диапазон: {config['min']}–{config['max']}{unit_part} · "
        f"{_precision_hint(int(config.get('precision', 0)))} · "
        "одна попытка на игрока"
    )
    return {
        "puzzle": str(config.get("prompt") or ""),
        "hint": hint,
        "status": "Игра идёт — у вас одна попытка",
        "counter": f"Принято ответов: {answers_count}",
        "rows": [],
        "hide_rule": True,
    }


def reveal(config: Mapping[str, Any]) -> str:
    """Строка правильного ответа для финальной карточки (только после
    завершения события)."""
    unit = str(config.get("unit") or "")
    unit_part = f" {unit}" if unit else ""
    return f"Верное значение: {config['answer']}{unit_part}"


# ------------------------------------------------------------------ действия / итог

def action_key(user_id: int | str) -> str:
    return f"{ACTION_PREFIX}{user_id}"


def validate_action(config: Mapping[str, Any], *, user_id: int,
                    text: Any, now: float,
                    actions: Optional[Mapping[str, Any]] = None) -> dict:
    """Проверка приватной попытки (kind=``guess``).

    Возвращает verdict, совместимый с ActionVerdict contract v1:
    ``{"ok", "deny", "ack", "patch", "must_absent", "finish"}``.

    - невалидный формат / выход за диапазон → ok=False, deny-текст,
      попытка НЕ расходуется (patch пуст);
    - валидный ввод → patch ``{"guess:<uid>": {...}}`` с
      must_absent-гардом (одна попытка атомарно); игра НЕ завершается
      (finish=None) — даже точное попадание ждёт дедлайна;
    - повторная попытка → ok=False, deny.
    """
    actions = actions or {}
    key = action_key(user_id)
    if key in actions:
        return {
            "ok": False,
            "deny": "Вы уже сделали свою попытку в этом событии.",
            "ack": None, "patch": {}, "must_absent": (), "finish": None,
            "refresh": False,
        }
    check = validate_input(config, text)
    if check["status"] == "format":
        return {
            "ok": False,
            "deny": "Не понял число. Введите одно число, например "
                    "1234 или 1234,56 — без единиц измерения.",
            "ack": None, "patch": {}, "must_absent": (), "finish": None,
            "refresh": False,
        }
    if check["status"] == "range":
        return {
            "ok": False,
            "deny": f"Ответ вне допустимого диапазона "
                    f"{config['min']}–{config['max']} {config.get('unit', '')}.".strip(),
            "ack": None, "patch": {}, "must_absent": (), "finish": None,
            "refresh": False,
        }
    value = check["value"]
    patch = {key: {"v": str(value.normalize()), "t": float(now)}}
    return {
        "ok": True,
        "deny": None,
        "ack": "Ответ принят — ждите итог события.",
        "patch": patch,
        # must_absent гарантирует: вторая попытка того же игрока
        # не сможет записаться даже при гонке (атомарно в PG).
        "must_absent": (key,),
        "finish": None,
        "refresh": False,
    }


def _guess_entries(actions: Mapping[str, Any]) -> list[tuple[int, float, str, Decimal]]:
    """Разобрать actions в список (user_id, ts, raw, error-free value).

    Порядок атомарного принятия: (t, user_id) — timestamp ставится
    engine при записи patch; user_id — детерминированный tie-break.
    Битые записи игнорируются (не участвуют в итоге).
    """
    out = []
    for key, rec in (actions or {}).items():
        if not isinstance(key, str) or not key.startswith(ACTION_PREFIX):
            continue
        try:
            uid = int(key[len(ACTION_PREFIX):])
        except ValueError:
            continue
        if not isinstance(rec, Mapping):
            continue
        raw = rec.get("v")
        value = parse_number(raw) if isinstance(raw, str) else None
        if value is None:
            continue
        ts = rec.get("t")
        try:
            ts_f = float(ts)
        except (TypeError, ValueError):
            ts_f = 0.0
        out.append((uid, ts_f, raw, value))
    return out


def compute_outcome(config: Mapping[str, Any],
                    actions: Mapping[str, Any],
                    prize: Optional[Mapping] = None,
                    now: Optional[float] = None) -> dict:
    """Итог события: победитель — минимальная |ответ − верное|.

    При равной ошибке побеждает самый ранний принятый ответ
    (по ``t`` записанному в actions, затем по user_id). Без ответов —
    ``winners=[]``, штатный no-winner результат.
    """
    answer = Decimal(str(config["answer"]))
    entries = _guess_entries(actions)
    if not entries:
        return {
            "winners": [],
            "reason": "no_answers",
            "payout": None,
            "detail": "Никто не дал числовой ответ — победителя нет.",
        }
    scored = [
        (abs(v - answer), ts, uid, raw, v)
        for uid, ts, raw, v in entries
    ]
    scored.sort(key=lambda x: (x[0], x[1], x[2]))
    best_err = scored[0][0]
    winners = [scored[0][2]]
    best_raw = scored[0][3]
    best_val = scored[0][4]
    unit = str(config.get("unit") or "")
    unit_part = f" {unit}" if unit else ""
    detail = (
        f"Верное значение {config['answer']}{unit_part}; "
        f"ответ победителя {best_raw}{unit_part}; "
        f"отклонение {best_err.normalize()}{unit_part}."
    )
    return {
        "winners": winners,
        "reason": "closest_answer",
        "payout": None,  # сумма приза определяется prize/engine
        "detail": detail,
        "closest_error": str(best_err.normalize()),
        "winner_answer": best_raw,
        "correct_value": str(config["answer"]),
    }


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Дополнительные строки финальной карточки."""
    lines = []
    src = str(config.get("source") or "").strip()
    as_of = str(config.get("as_of") or "").strip()
    cond = str(config.get("conditions") or "").strip()
    if src:
        tail = f" (на {as_of})" if as_of else ""
        lines.append(f"Источник: {src}{tail}")
    if cond:
        lines.append(f"Условия: {cond}")
    expl = str(config.get("explanation") or "").strip()
    if expl:
        lines.append(expl[:300])
    return lines[:4]


# ------------------------------------------------------------------ каталог

def _entry_errors(idx: int, e: Any) -> list[str]:
    tag = f"entries[{idx}]"
    if not isinstance(e, dict):
        return [f"{tag}: object required"]
    errs = []
    eid = e.get("id")
    if not isinstance(eid, str) or not _ID_RE.match(eid):
        errs.append(f"{tag}: invalid id {eid!r}")
    cat = e.get("category")
    if cat not in CATEGORY_LABELS:
        errs.append(f"{tag}: unknown category {cat!r}")
    dif = e.get("difficulty")
    if dif not in DIFFICULTIES:
        errs.append(f"{tag}: invalid difficulty {dif!r}")
    q = e.get("question")
    if not isinstance(q, str) or not (10 <= len(q.strip()) <= 400):
        errs.append(f"{tag}: invalid question")
    elif any(tok in q for tok in ("<@", "@everyone", "@here", "```")):
        errs.append(f"{tag}: unsafe question")
    unit = e.get("unit")
    if not isinstance(unit, str) or len(unit) > 24:
        errs.append(f"{tag}: invalid unit")
    ans = e.get("answer")
    if parse_number(ans) is None:
        errs.append(f"{tag}: invalid answer {ans!r}")
    lo = parse_number(e.get("min"))
    hi = parse_number(e.get("max"))
    if lo is None or hi is None or lo >= hi:
        errs.append(f"{tag}: invalid min/max")
    elif parse_number(ans) is not None and not (lo <= parse_number(ans) <= hi):
        errs.append(f"{tag}: answer outside [min,max]")
    prec = e.get("precision")
    if not isinstance(prec, int) or not (0 <= prec <= MAX_FRACTION_DIGITS):
        errs.append(f"{tag}: invalid precision")
    for f in ("explanation", "source", "as_of", "conditions"):
        v = e.get(f)
        if not isinstance(v, str) or not v.strip():
            errs.append(f"{tag}: missing {f}")
    return errs


def validate_catalog(data: Any) -> list[str]:
    """Полная валидация bundled-каталога. Пустой список = валиден."""
    if not isinstance(data, dict):
        return ["catalog: object required"]
    errors: list[str] = []
    if data.get("game") != GAME or data.get("locale") != "ru" \
            or data.get("schema_version") != CATALOG_SCHEMA_VERSION:
        errors.append("catalog: invalid game/locale/schema_version")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"]:
        errors.append("catalog: invalid content_version")
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        return errors + ["catalog: entries must be a non-empty list"]
    seen_ids: set[str] = set()
    seen_q: set[str] = set()
    per_cat: dict[str, int] = {}
    per_dif: dict[str, int] = {d: 0 for d in DIFFICULTIES}
    for i, e in enumerate(entries):
        errors.extend(_entry_errors(i, e))
        if isinstance(e, dict):
            eid = e.get("id")
            if isinstance(eid, str):
                if eid in seen_ids:
                    errors.append(f"entries[{i}]: duplicate id {eid}")
                seen_ids.add(eid)
            q = e.get("question")
            if isinstance(q, str):
                key = re.sub(r"\s+", " ", q.strip().lower())
                if key in seen_q:
                    errors.append(f"entries[{i}]: duplicate question")
                seen_q.add(key)
            cat = e.get("category")
            if cat in CATEGORY_LABELS:
                per_cat[cat] = per_cat.get(cat, 0) + 1
            dif = e.get("difficulty")
            if dif in DIFFICULTIES:
                per_dif[dif] += 1
    if len(entries) < 50:
        errors.append(f"catalog: too few entries ({len(entries)} < 50)")
    return errors


@lru_cache(maxsize=1)
def load_catalog(path: Optional[Path] = None) -> Optional[dict]:
    """Загрузка bundled-каталога. None при отсутствии/невалидности —
    тип исключается из выбора (fail-closed)."""
    p = Path(path) if path else CATALOG_PATH
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if validate_catalog(data):
        return None
    return data


def bundled_catalog() -> Optional[dict]:
    return load_catalog()


def catalog_entries(data: Optional[Mapping] = None) -> list[dict]:
    d = data if data is not None else load_catalog()
    if not d:
        return []
    return [e for e in d.get("entries", []) if isinstance(e, dict)]


# ------------------------------------------------------------------ адаптер GameSpec v1

def _verdict_to_action_verdict(v: Mapping[str, Any]):
    """Конвертация verdict-dict в services.event_types.spec.ActionVerdict.

    Импорт spec выполняется лениво: модуль обязан оставаться
    import-safe без foundation. Возвращает dict, если spec недоступен
    (engine-адаптер разберёт его сам), иначе ActionVerdict.
    """
    try:
        from services.event_types import spec as _spec
    except Exception:
        return dict(v)
    must_absent = tuple(v.get("must_absent") or ())
    return _spec.ActionVerdict(
        ok=bool(v.get("ok", True)),
        deny=v.get("deny"),
        ack=v.get("ack"),
        patch=dict(v.get("patch") or {}),
        must_absent=must_absent,
        finish=v.get("finish"),
        refresh=bool(v.get("refresh", True)),
    )


def spec_validate_action(ctx):
    """GameSpec-хук validate_action (contract v1).

    ``ctx`` — ActionContext-подобный объект (duck-typed). Действия
    принимаются только kind=``guess``.
    """
    kind = getattr(ctx, "kind", None) or (
        ctx.get("kind") if isinstance(ctx, Mapping) else None)
    if kind != "guess":
        return _verdict_to_action_verdict({
            "ok": False, "deny": "Этот тип события принимает только "
                                 "приватные числовые ответы.",
            "patch": {}, "must_absent": (), "finish": None,
            "refresh": False})
    get = (lambda k, d=None: ctx.get(k, d)) if isinstance(ctx, Mapping) \
        else (lambda k, d=None: getattr(ctx, k, d))
    verdict = validate_action(
        get("config") or {},
        user_id=int(get("user_id") or 0),
        text=get("text"),
        now=float(get("now") or 0.0),
        actions=get("actions") or {},
    )
    return _verdict_to_action_verdict(verdict)


def spec_compute_outcome(config, actions, prize, now):
    return compute_outcome(config, actions, prize, now)


def spec_public_payload(config, *, now=None, start_ts=None):
    return public_payload(config, now=now, start_ts=start_ts)


def spec_make_config(prize, settings, rng, *, content=None):
    """GameSpec-хук make_config: content — запись каталога, уже
    выбранная engine (резерв/no-repeat — ответственность стора)."""
    if not isinstance(content, Mapping) or "answer" not in content:
        raise ValueError("closest_guess: catalog entry required")
    return make_config(content, prize)


def spec_reveal(config):
    return reveal(config)


def catalog_validate_fn(catalog: Any) -> list[str]:
    return validate_catalog(catalog)


__all__ = [
    "GAME", "TITLE", "DURATION", "INPUT_MODE", "ACTION_PREFIX",
    "CATEGORY_LABELS", "DIFFICULTIES", "CATALOG_PATH",
    "parse_number", "validate_input", "absolute_error",
    "make_config", "public_payload", "reveal",
    "action_key", "validate_action", "compute_outcome", "result_extra",
    "validate_catalog", "load_catalog", "bundled_catalog",
    "catalog_entries", "catalog_validate_fn",
    "spec_validate_action", "spec_compute_outcome", "spec_public_payload",
    "spec_make_config", "spec_reveal",
]
