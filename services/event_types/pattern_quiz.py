"""pattern_quiz — «Закономерность» (EVENTS EXPANSION).

Extension-игра по контракту v1 (``docs/EVENT_EXTENSION_CONTRACT.md``):
- ``input_mode`` = ``chat_first_correct``: ответ обычным сообщением
  в чат, slowmode 5 c, первый верный ответ завершает событие;
- ``duration`` = 30 c;
- процедурный контент: 14 семейств последовательностей
  (services/pattern_quiz.py) — детерминированный генератор по seed,
  без статического каталога (``catalog=None``);
- ответ — целое число либо одна буква явно показанного алфавита
  (без Ё); evaluator чистый, без I/O.

Все хуки — чистые функции без I/O. Секрет (следующий член ряда,
правило и params) живёт только в ``config`` и раскрывается через
``reveal`` после завершения; ``public_payload`` показывает лишь
ряд, класс правила и алфавит для буквенных заданий.
"""

from __future__ import annotations

import random
import re
from typing import Any, Mapping

from services.event_types import _pattern_quiz_core as _core
from services.event_types import (
    ActionContext,
    ActionVerdict,
    GameSpec,
    InputMode,
    UiSpec,
    register,
)

GAME_ID = "pattern_quiz"
_DURATION = 30.0

# Попытко-образный ответ: целое число с опционным знаком и
# завершающей пунктуацией ИЛИ одна буква. Длинный текст не
# считается попыткой для activity-gate (но всё равно проверяется
# validate_action — gate влияет только на зачёт активности).
_ATTEMPT_RE = re.compile(
    r"^\s*(?:[+\-−–—]?\d{1,12}[?!.,;:]*|\S)\s*$", re.UNICODE)


def _attempt_shaped(text: str) -> bool:
    t = (text or "").strip()
    return 0 < len(t) <= 40 and bool(_ATTEMPT_RE.match(t))


def _difficulty(rng: random.Random,
                settings: Mapping[str, Any]) -> str:
    """Сложность раунда: per-game override из настроек, иначе
    взвешенный выбор easy/medium/hard."""
    forced = str(settings.get("pattern_quiz_difficulty") or "")
    if forced in _core.DIFFICULTIES:
        return forced
    try:
        return rng.choices(
            list(_core.DIFFICULTIES), weights=[3, 5, 2], k=1)[0]
    except Exception:
        return "medium"


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any] | None:
    """Скрытая конфигурация: детерминированный seed-раунд.

    ``content`` не используется — игра процедурная (catalog=None).
    Возвращает None при любой ошибке генерации — тип пропускается
    fail-closed до публикации карточки."""
    try:
        seed = int(rng.getrandbits(64))
        difficulty = _difficulty(rng, settings or {})
        cfg = _core.generate_round(seed, difficulty)
    except Exception:
        return None
    out: dict[str, Any] = {
        "game": GAME_ID,
        "family": cfg["family"],
        "difficulty": cfg["difficulty"],
        "answer_kind": cfg["answer_kind"],
        "terms": list(cfg["terms"]),
        "answer": cfg["answer"],
        "params": cfg["params"],
        "rule": cfg["rule"],
        "hint": cfg["hint"],
        "fingerprint": cfg["fingerprint"],
        "seed": seed,
    }
    if cfg.get("alphabet"):
        out["alphabet"] = cfg["alphabet"]
    return out


def public_payload(config: Mapping[str, Any], *, now: float | None = None,
                   start_ts: float | None = None) -> dict[str, Any]:
    """Публичная карточка: ряд + класс правила + алфавит (буквы).
    Ответ, params и точное правило сюда НЕ попадают."""
    terms = config.get("terms") or []
    seq = ", ".join(str(t) for t in terms) + ", ?"
    puzzle = seq
    if config.get("answer_kind") == "letter" \
            and config.get("alphabet"):
        alpha = " ".join(str(config["alphabet"]))
        puzzle = f"{seq}\nАлфавит: {alpha}"
    hint = str(config.get("hint") or "") or None
    return {"puzzle": puzzle, "hint": hint}


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый точный ответ завершает игру.

    ``None`` — не попытка или уже есть победитель (молча).
    """
    if ctx.kind != "chat":
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None
    if not _core.correct(dict(ctx.config or {}), ctx.text or ""):
        return None
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id), "winner_ts": ctx.now},
        finish="correct_answer",
        ack="Верно!")


def compute_outcome(config: Mapping[str, Any],
                    actions: Mapping[str, Any],
                    prize: Mapping[str, Any], now: float
                    ) -> dict[str, Any]:
    """Первый верный ответ — единственный победитель; иначе
    штатный no_winner."""
    w = (actions or {}).get("winner")
    if w is None:
        return {"winners": [], "reason": "timeout", "payout": None,
                "detail": "никто не нашёл следующий член"}
    uid = int(w)
    payout = None
    if str((prize or {}).get("type") or "") != "item":
        try:
            payout = int((prize or {}).get("amount") or 0)
        except (TypeError, ValueError):
            payout = None
    return {"winners": [uid], "reason": "correct_answer",
            "payout": payout,
            "detail": f"следующий член: {config.get('answer')}"}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Правило + ответ — только после завершения события."""
    try:
        return _core.reveal_text(dict(config or {}))
    except Exception:
        ans = (config or {}).get("answer")
        return f"Ответ: {ans}" if ans is not None else None


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строка финальной карточки: семейство и сложность."""
    fam = str((config or {}).get("family") or "")
    diff = str((config or {}).get("difficulty") or "")
    label = {"easy": "лёгкий", "medium": "средний",
             "hard": "сложный"}.get(diff, diff)
    return [f"Семейство: {fam} · сложность: {label}"] if fam else []


def _seed_fingerprint(entry: Mapping[str, Any]) -> str:
    """Canonical fingerprint раунда для seed-based no-repeat."""
    try:
        return _core.round_fingerprint(dict(entry))
    except Exception:
        return ""


SPEC = GameSpec(
    game_id=GAME_ID,
    title="Закономерность",
    category="Логика",
    duration=_DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    version=1,
    actions=(),
    ui=UiSpec(
        icon="🔢",
        title="Закономерность",
        accent=0x3498DB,
        rule="Первый верный ответ в чате забирает приз.",
        chat_hint="Напишите следующий член ряда числом или буквой."),
    catalog=None,
    media=None,
    item_prize=True,
    slowmode=True,
    make_config=make_config,
    public_payload=public_payload,
    validate_action=validate_action,
    compute_outcome=compute_outcome,
    reveal=reveal,
    attempt_shaped=_attempt_shaped,
    result_extra=result_extra,
    seed_fingerprint=_seed_fingerprint,
)

register(SPEC)
