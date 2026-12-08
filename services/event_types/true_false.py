"""true_false — «Правда или ложь» (EVENTS EXPANSION, contract v1).

Механика (ТЗ Session 15):
- ``input_mode`` = ``button_choice``: два persistent-контрола
  «Правда»/«Ложь» в публичной карточке;
- ``duration`` = 30 c; ровно ОДИН выбор на пользователя —
  повторные клики (в т.ч. другой кнопкой) отклоняются;
- голоса и правильный ответ НЕ раскрываются до дедлайна;
- итог: один случайный победитель среди ответивших верно
  (детерминирован по (config, actions) — повторный settle не
  перевыбирает); никто не угадал — штатный no-winner.

Все хуки — чистые функции без I/O. Секрет (ответ) живёт только
в ``config`` и раскрывается через ``reveal``/``result_extra``
после завершения. Каталог — 250 проверенных утверждений
(science/geography/history/culture/math, баланс 125/125).
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import unicodedata
from functools import cache
from pathlib import Path
from typing import Any, Mapping

from services.event_types import (
    ActionContext,
    ActionVerdict,
    CatalogSpec,
    GameSpec,
    InputMode,
    UiSpec,
    register,
)

GAME_ID = "true_false"
_DURATION = 30.0
_CATALOG_FILE = "true_false.json"

CATEGORIES = ("science", "geography", "history", "culture", "math")
CATEGORY_LABELS = {
    "science": "Наука",
    "geography": "География",
    "history": "История",
    "culture": "Культура",
    "math": "Математика",
}
DIFFICULTIES = ("easy", "medium", "hard")
DIFFICULTY_LABELS = {"easy": "Лёгкий", "medium": "Средний",
                     "hard": "Сложный"}

# Верб кнопок: action в payload.rows → se2:{eid}:tf:true|tf:false.
_ACTION_TRUE = "tf:true"
_ACTION_FALSE = "tf:false"
_ACTIONS = (_ACTION_TRUE, _ACTION_FALSE)

MIN_BALANCE_SHARE = 0.40  # доля каждого ответа; цель 50/50


def _normalize(text: Any) -> str:
    """NFKC + casefold + схлопывание пробелов (как в
    event_content.normalize_answer, но без потери внутренней
    пунктуации — для дедупликации формулировок)."""
    t = unicodedata.normalize("NFKC", str(text or ""))
    t = t.strip().casefold()
    return re.sub(r"\s+", " ", t)


def _choice_label(choice: str) -> str:
    return "Правда" if choice == "true" else "Ложь"


def _votes(actions: Mapping[str, Any]) -> dict[int, str]:
    """{uid: 'true'|'false'} из плоских ключей ``choice:<uid>``."""
    out: dict[int, str] = {}
    for k, v in (actions or {}).items():
        if isinstance(k, str) and k.startswith("choice:"):
            try:
                uid = int(k[len("choice:"):])
            except ValueError:
                continue
            if v in ("true", "false"):
                out[uid] = str(v)
    return out


def _choice_key(uid: int) -> str:
    return f"choice:{int(uid)}"


def _seed_for(config: Mapping[str, Any],
              actions: Mapping[str, Any]) -> str:
    """Детерминированный seed победителя: функция только от
    (config, actions) — повторный settle даёт того же winner."""
    votes = sorted(_votes(actions).items())
    blob = json.dumps({"c": str(config.get("content_id") or ""),
                       "v": votes}, ensure_ascii=False,
                      sort_keys=True)
    return "tf:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ------------------------------------------------------------- catalog

@cache
def _load_bundled() -> dict[str, Any] | None:
    """Bundled-каталог (читается при вызове, не при импорте)."""
    try:
        from importlib import resources
        with resources.files("content.events") \
                .joinpath(_CATALOG_FILE).open(
                    "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        pass
    try:
        p = Path(__file__).resolve().parents[2] / "content" / \
            "events" / _CATALOG_FILE
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _bundled() -> dict[str, Any] | None:
    return _load_bundled()


def _bundled_version() -> str:
    data = _load_bundled() or {}
    return str(data.get("content_version") or "")


def _check_text(tag: str, field: str, value: Any,
                errors: list[str], lo: int, hi: int) -> str:
    if not isinstance(value, str) \
            or not lo <= len(value.strip()) <= hi:
        errors.append(f"{tag}: invalid {field}")
        return ""
    if any(x in value for x in ("<@", "@everyone", "@here", "```")):
        errors.append(f"{tag}: unsafe {field}")
        return ""
    return value


def _validate_catalog(data: Any) -> list[str]:
    """Чистая валидация pseudo-каталога (CatalogSpec.validate).

    Pseudo-каталог из event_content_store НЕ содержит корневой
    манифест ``sources`` — он проверяется только когда реально
    присутствует (bundled-файл)."""
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    errors: list[str] = []
    if data.get("game") != GAME_ID:
        errors.append(f"game mismatch: {data.get('game')!r}")
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    sources = data.get("sources")
    if sources is not None and not isinstance(sources, dict):
        errors.append("sources must be an object")
        sources = None
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        return errors + ["entries must be a non-empty list"]

    seen_ids: set[str] = set()
    seen_stmt: set[str] = set()
    counts = {"true": 0, "false": 0}
    for i, e in enumerate(entries):
        tag = f"entries[{i}]"
        if not isinstance(e, dict):
            errors.append(f"{tag}: not an object")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not eid.strip():
            errors.append(f"{tag}: missing id")
        elif eid in seen_ids:
            errors.append(f"{tag}: duplicate id {eid!r}")
        else:
            seen_ids.add(eid)
            tag = f"entries[{i}]({eid})"

        stmt = _check_text(tag, "statement", e.get("statement"),
                           errors, 8, 600)
        if stmt:
            nstmt = _normalize(stmt)
            if nstmt in seen_stmt:
                errors.append(f"{tag}: duplicate statement")
            seen_stmt.add(nstmt)

        ans = e.get("answer")
        if ans not in ("true", "false"):
            errors.append(f"{tag}: answer must be 'true'/'false'")
        else:
            counts[ans] += 1
        if e.get("category") not in CATEGORIES:
            errors.append(f"{tag}: bad category {e.get('category')!r}")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(
                f"{tag}: bad difficulty {e.get('difficulty')!r}")
        if e.get("enabled") is not True and e.get("enabled") is not False:
            errors.append(f"{tag}: enabled must be bool")
        _check_text(tag, "explanation", e.get("explanation"),
                    errors, 10, 800)
        refs = e.get("source_refs")
        if not isinstance(refs, list) or not refs \
                or any(not isinstance(r, str) or not r for r in refs):
            errors.append(f"{tag}: missing source_refs")
        elif isinstance(sources, dict):
            for r in refs:
                if r not in sources:
                    errors.append(f"{tag}: unknown source_ref {r!r}")
    total = counts["true"] + counts["false"]
    if total:
        share = min(counts["true"], counts["false"]) / total
        if share < MIN_BALANCE_SHARE:
            errors.append(
                f"true/false imbalance {counts['true']}/"
                f"{counts['false']} (share {share:.2f})")
    return errors


_CATALOG = CatalogSpec(
    validate=_validate_catalog,
    bundled=_bundled,
    bundled_version=_bundled_version,
    entry_fields=("statement", "answer", "explanation"),
    required_fields=("statement", "answer"),
    locale="ru",
)


# ------------------------------------------------------------- hooks

def _make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                 rng, *, content: Mapping[str, Any] | None = None
                 ) -> dict[str, Any] | None:
    """Скрытая конфигурация: утверждение + правильный ответ.

    None (не-dict) при битой записи — тип пропускается
    fail-closed до публикации карточки."""
    if not isinstance(content, dict):
        return None
    statement = content.get("statement")
    answer = content.get("answer")
    if not isinstance(statement, str) or not statement.strip() \
            or len(statement.strip()) > 600 \
            or answer not in ("true", "false"):
        return None
    explanation = content.get("explanation")
    return {
        "answer_mode": "buttons_single_choice",
        "content_id": str(content.get("id") or ""),
        "statement": statement.strip(),
        "answer": answer,
        "explanation": str(explanation or ""),
        "category": str(content.get("category") or ""),
        "difficulty": str(content.get("difficulty") or ""),
    }


def _public_payload(config: Mapping[str, Any], *,
                    now: float | None = None,
                    start_ts: float | None = None) -> dict[str, Any]:
    """Публичная карточка: утверждение + кнопки + счётчик голосов.
    Ответ, объяснение и голоса по игрокам НЕ раскрываются."""
    cat = CATEGORY_LABELS.get(str(config.get("category") or ""), "")
    diff = DIFFICULTY_LABELS.get(
        str(config.get("difficulty") or ""), "")
    hint = " · ".join(x for x in (cat, diff) if x)
    # counter недоступен: public_payload видит только config,
    # actions в него не входят — счётчик голосов не показываем.
    return {
        "puzzle": str(config.get("statement") or ""),
        "hint": hint or None,
        "rows": [[
            {"label": "✅ Правда", "action": _ACTION_TRUE,
             "style": "success"},
            {"label": "❌ Ложь", "action": _ACTION_FALSE,
             "style": "danger"},
        ]],
    }


def _validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """button_choice: один выбор 'true'/'false' на пользователя.

    Дубликат (тот же uid уже голосовал — в т.ч. другой кнопкой)
    отклоняется deny; must_absent-guard разруливает гонку на
    уровне PG. Голоса до дедлайна не раскрываются, finish не
    ставится — исход считает compute_outcome на settle."""
    if ctx.kind != "button":
        return None
    if ctx.action == _ACTION_TRUE:
        choice = "true"
    elif ctx.action == _ACTION_FALSE:
        choice = "false"
    else:
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None  # событие уже завершено
    key = _choice_key(ctx.user_id)
    if key in actions:
        return ActionVerdict(
            ok=False,
            deny="Вы уже сделали свой выбор — ждём итог!")
    return ActionVerdict(
        ok=True,
        patch={key: choice},
        must_absent=(key,),
        ack="Выбор принят — ответ откроется после времени!",
        refresh=True)


def _compute_outcome(config: Mapping[str, Any],
                     actions: Mapping[str, Any],
                     prize: Mapping[str, Any],
                     now: float) -> dict[str, Any]:
    """Итог: один случайный победитель среди верных.

    Детерминирован по (config, actions): seed — sha256 от
    content_id + отсортированных голосов; повторный settle
    возвращает того же победителя."""
    votes = _votes(actions)
    answer = str(config.get("answer") or "")
    correct = [u for u, c in votes.items() if c == answer]
    base = {"votes": len(votes), "correct": len(correct)}
    if not votes:
        return {"winners": [], "reason": "no_votes",
                "payout": None, "detail": "голосов не было",
                **base}
    if not correct:
        return {"winners": [], "reason": "no_correct",
                "payout": None,
                "detail": "никто не ответил верно", **base}
    rng = random.Random(_seed_for(config, actions))
    winner = rng.choice(sorted(correct))
    if str((prize or {}).get("type") or "") == "item":
        payout = None
    else:
        try:
            payout = int((prize or {}).get("amount") or 0)
        except (TypeError, ValueError):
            payout = None
    payouts = {winner: payout} if payout is not None else {}
    return {
        "winners": [winner],
        "reason": "correct_choice",
        "payout": payout,
        "payouts": payouts,
        "detail": (f"Верных: {len(correct)} из {len(votes)} · "
                   f"ответ: {_choice_label(answer)}"),
        **base}


def _reveal(config: Mapping[str, Any]) -> str | None:
    """Правильный ответ — только после завершения."""
    ans = str((config or {}).get("answer") or "")
    if ans not in ("true", "false"):
        return None
    return _choice_label(ans)


def _result_extra(config: Mapping[str, Any],
                  outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финальной карточки: само утверждение,
    пояснение и статистика голосов (≤8 строк, клиппятся)."""
    lines: list[str] = []
    stmt = str((config or {}).get("statement") or "").strip()
    if stmt:
        lines.append(f"Утверждение: {stmt}")
    expl = str((config or {}).get("explanation") or "").strip()
    if expl:
        lines.append(f"Пояснение: {expl}")
    votes = (outcome or {}).get("votes")
    correct = (outcome or {}).get("correct")
    if votes is not None and correct is not None:
        lines.append(f"Голосов: {votes} · верных: {correct}")
    return lines


SPEC = GameSpec(
    game_id=GAME_ID,
    title="Правда или ложь",
    category="Логика и факты",
    duration=_DURATION,
    input_mode=InputMode.BUTTON_CHOICE,
    difficulty="medium",
    version=1,
    actions=_ACTIONS,
    ui=UiSpec(
        icon="🎯",
        title="Правда или ложь",
        accent=0x9B59B6,
        rule=("Один выбор на игрока: «Правда» или «Ложь». "
              "Ответ и голоса откроются после дедлайна; "
              "победителя выберут случайно среди верных.")),
    catalog=_CATALOG,
    media=None,
    item_prize=True,
    slowmode=False,  # slowmode относится к chat-режиму
    make_config=_make_config,
    public_payload=_public_payload,
    validate_action=_validate_action,
    compute_outcome=_compute_outcome,
    reveal=_reveal,
    result_extra=_result_extra,
)

register(SPEC)
