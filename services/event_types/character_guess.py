"""character_guess — «Угадай персонажа» (Кино/аниме/мультфильмы/игры, 30 с, чат).

Extension-модуль EVENT EXTENSION CONTRACT v1. Текстовый режим: по
описанию/признакам в чате пишут имя вымышленного персонажа; побеждает
первый корректный ответ (slowmode 5 c — контракт chat_first_correct).

Каталог ``content/events/character_guess.json`` хранит два текстовых
варианта на персонажа. Ответ/алиасы/источники остаются в скрытом
``config``; ``public_payload`` показывает только вопрос, тип медиа,
вселенную (если она не совпадает с ответом) и тип подсказки.
"""

from __future__ import annotations

import hashlib
import json
import logging
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any, Mapping

from services import character_guess as cg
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

GAME_ID = cg.GAME
TITLE = cg.TITLE
CATEGORY = "Кино / аниме / мультфильмы / игры"
DURATION = cg.DURATION
LOCALE = cg.LOCALE
CATALOG_FILENAME = "character_guess.json"

MEDIA_TYPE_LABELS = cg.MEDIA_TYPE_LABELS
DIFFICULTY_LABELS = cg.DIFFICULTY_LABELS


def _payout(prize: Mapping[str, Any] | None) -> int | None:
    prize = prize or {}
    if prize.get("type") == "item":
        return None
    try:
        return int(prize.get("amount") or 0)
    except (TypeError, ValueError):
        return 0


# ------------------------------------------------------------- bundled

def _import_catalog_file():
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
        logger.exception("character_guess catalog load failed")
        return None
    errors = cg.validate_catalog(data)
    if errors:
        logger.error("character_guess catalog invalid: %s", errors[:10])
        return None
    return data


def bundled_catalog() -> dict[str, Any] | None:
    return _load_bundled()


def bundled_version() -> str:
    data = bundled_catalog()
    return str((data or {}).get("content_version") or "")


def validate_catalog(data: Any) -> list[str]:
    return cg.validate_catalog(data)


# ------------------------------------------------------------- config/UI

def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any]:
    """Зафиксировать запись каталога ДО публикации карточки.

    В config остаются секреты (answer/accepted/question/источники) —
    public_payload их не показывает. Запись без обязательных полей
    отвергается (fail-closed)."""
    entry = dict(content or {})
    required = ("question", "answer", "accepted", "franchise",
                "media_type", "hint_type", "work_id")
    missing = [k for k in required if entry.get(k) in (None, "", [])]
    if missing:
        raise ValueError(
            f"character_guess missing fields: {', '.join(missing)}")
    cfg = cg.make_config(entry)
    cfg.update({
        "kind": GAME_ID,
        "game_id": GAME_ID,
    })
    return cfg


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная часть: вопрос + безопасные метаданные. Секреты не
    включаем; вселенная опускается, если совпадает с ответом/алиасом."""
    cfg = dict(config or {})
    puzzle = cg.public_question(cfg)
    return {
        "puzzle": puzzle,
        "hint": "Напиши имя персонажа в чат — первый правильный "
                "ответ побеждает!",
        "status": "Приём ответов",
        "counter": "",
        "rows": [],
        "hide_rule": False,
    }


def validate_action(ctx: ActionContext) -> ActionVerdict:
    """chat_first_correct: первый верный ответ побеждает.

    Неверные/длинные/неподходящие сообщения молча игнорируются
    (ok=False); patch пуст — в PG ничего не пишется."""
    if ctx.kind != "chat":
        return ActionVerdict(ok=False)
    if "winner" in (ctx.actions or {}):
        return ActionVerdict(ok=False)
    text = ctx.text or ""
    if not (0 < len(text.strip()) <= 200):
        return ActionVerdict(ok=False)
    cfg = ctx.config or {}
    accepted = cfg.get("accepted") or []
    if not accepted or not cg.answer_matches(text, accepted):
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
    """Итог: единственный победитель по actions['winner']."""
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
    return {"winners": [uid], "reason": "correct_answer",
            "payout": _payout(prize),
            "detail": str(cfg.get("content_character_key")
                          or cfg.get("franchise") or "")}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки — только после финиша."""
    ans = str((config or {}).get("answer") or "").strip()
    return ans or None


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финальной карточки (вселенная/тип/сложность)."""
    cfg = config or {}
    out: list[str] = []
    franchise = str(cfg.get("franchise") or "").strip()
    media = str(cfg.get("media_type") or "")
    diff = str(cfg.get("content_difficulty") or "")
    if franchise:
        out.append(f"Вселенная: {franchise}")
    if media in MEDIA_TYPE_LABELS:
        out.append(f"Тип: {MEDIA_TYPE_LABELS[media]}")
    if diff in DIFFICULTY_LABELS:
        out.append(f"Сложность: {DIFFICULTY_LABELS[diff]}")
    return out[:8]


def seed_fingerprint(entry: Mapping[str, Any]) -> str:
    """Стабильный fingerprint записи каталога."""
    raw = "|".join(str(entry.get(k) or "") for k in
                   ("id", "answer", "franchise", "question",
                    "difficulty"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


SPEC = GameSpec(
    game_id=GAME_ID,
    title=TITLE,
    category=CATEGORY,
    duration=DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    ui=UiSpec(
        icon="🕵️",
        title=TITLE,
        accent=0x8E44AD,
        rule="Угадайте персонажа по описанию и напишите имя в чат.",
        chat_hint="Напишите имя персонажа в чат. Slowmode 5 сек.",
    ),
    catalog=CatalogSpec(
        validate=validate_catalog,
        bundled=bundled_catalog,
        bundled_version=bundled_version,
        entry_fields=("answer", "accepted", "franchise", "media_type",
                      "work_id", "question", "hint_type", "explanation"),
        required_fields=("answer", "accepted", "franchise",
                         "media_type", "work_id", "question", "hint_type"),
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
