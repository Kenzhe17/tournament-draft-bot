"""memory_quiz — «Память» (Логика, 30 с, чат).

Extension-модуль EVENT EXTENSION CONTRACT v1. Автономен:
без Discord/PG/сети на верхнем уровне; вся логика — чистые
функции.

Механика:
- 30 с всего: SHOW_SECONDS=5 с публичный показ
  процедурно сгенерированной последовательности, затем
  ANSWER-окно ~25 с;
- последовательность — 4–8 однозначных символов: смешанные
  буквы/цифры из алфавита без пар сходства (нет O/0, I/l/1,
  B/8, G/6, S/5, Z/2, L/7, U/V) ИЛИ single-codepoint emoji
  (без VS16/ZWJ/тонов кожи);
- show-фаза: последовательность публична (puzzle), ответы НЕ
  принимаются — validate_action молча отклоняет всё до
  started_ts + SHOW_SECONDS;
- conceal: правка карточки engine в точках phase_boundaries
  (show_until + один retry через 3 с); с этого момента
  public_payload отдаёт скрытую карточку и больше НИКОГДА не
  показывает последовательность (фаза — чистая функция
  started_ts, рестарт безопасен: восстановленная сессия сразу
  перерисовывает карточку скрытым payload). Эффективный статус
  conceal — conceal_status_effective(): 'pending' → 'done' при
  наступлении answer-фазы, 'failed' по явным флагам;
  compute_outcome не платит, пока conceal не 'done'.
- answer-фаза: неограниченные попытки до дедлайна, первый
  верный ответ побеждает; разделители (пробелы/пунктуация)
  допустимы, порядок строгий; победитель — штатный
  winner/must_absent/finish-контур engine.

Известный зазор контракта v1 (задокументирован в
docs/MEMORY_QUIZ_INTEGRATION.md): движок не сообщает spec'у
факт неудачи фазовой правки карточки (conceal edit). Игра
почётно обрабатывает флаги ``conceal_status='failed'`` в config
и ``actions['conceal_failed']`` (forward-compatible): при их
наличии ответы не принимаются, а compute_outcome возвращает
no_winner/'conceal_failed'. Просьба о минимальном расширении —
в отчёте сессии.
"""

from __future__ import annotations

import hashlib
import random
import unicodedata
from typing import Any, Mapping

from services.event_types import register
from services.event_types.spec import (
    ActionContext,
    ActionVerdict,
    GameSpec,
    InputMode,
    UiSpec,
)

GAME_ID = "memory_quiz"
TITLE = "Память"
CATEGORY = "Логика"
DURATION = 30.0
SHOW_SECONDS = 5.0
ANSWER_SECONDS = DURATION - SHOW_SECONDS  # 25.0
MIN_LENGTH = 4
MAX_LENGTH = 8
MAX_ANSWER_CHARS = 200

STYLES = ("alnum", "emoji")
# Утверждённые coordinator'ом веса по умолчанию: 80% alnum /
# 20% emoji (KNOWN_DEFECTS memory_quiz).
STYLE_WEIGHTS = {"alnum": 0.8, "emoji": 0.2}

# Буквы/цифры без пар сходства в стандартном шрифте Discord.
# Каноническая форма — UPPERCASE; ответы casefold'ятся.
ALNUM_ALPHABET = "ACDEFHJKMNPQRTWXY" + "23456789"
FORBIDDEN_ALNUM = frozenset("O0I1LlBGSVZUV")

# 48 single-codepoint emoji: визуально различимы, без U+FE0F,
# U+200D и модификаторов тона кожи (проверяется тестами).
EMOJI_POOL = (
    "😀", "😎", "🤩", "😴", "🤔", "😡", "🥳", "😱",
    "🤯", "🙄", "😇", "🤠", "🥺", "😈", "👻", "🤖",
    "👽", "🐱", "🐶", "🐸", "🦊", "🐻", "🐼", "🦁",
    "🐯", "🦅", "🦋", "🐢", "🐙", "🦖", "🌵", "🍄",
    "🌈", "⭐", "🔥", "💧", "🍎", "🍕", "🎂", "⚽",
    "🏀", "🎯", "🎲", "🎸", "🎨", "🚀",
)

# Разделители в ответе: пробелы + Unicode-категории P (пунктуация),
# Z (разделители), C (форматные). Буквы/цифры/символы/знаки НЕ
# удаляются — лишний реальный символ ломает совпадение.
_SEPARATOR_CATEGORIES = ("P", "Z", "C")


# ------------------------------------------------------------ нормализация

def _is_separator(ch: str) -> bool:
    if ch.isspace():
        return True
    return unicodedata.category(ch)[0] in _SEPARATOR_CATEGORIES


def normalize_answer(text: Any, style: str = "alnum") -> str:
    """Канонический ключ сравнения ответа игрока.

    NFKC + casefold; U+FE0F (variation selector) и U+200D (ZWJ)
    отбрасываются; разделители удаляются. Порядок и точный набор
    символов важны — fuzzy/substring matching отсутствует,
    кириллица и латиница не смешиваются.
    """
    if not isinstance(text, str):
        return ""
    s = unicodedata.normalize("NFKC", text).casefold()
    out = []
    for ch in s:
        if ch in ("️", "‍"):
            continue
        if _is_separator(ch):
            continue
        out.append(ch)
    norm = "".join(out)
    return norm.upper() if style == "alnum" else norm


def display_sequence(config: Mapping[str, Any]) -> str:
    """Публичное отображение последовательности (show-карта и
    post-game reveal). alnum — символы через пробел, emoji —
    через пробел."""
    seq = (config or {}).get("sequence") or []
    return " ".join(str(t) for t in seq)


def _canonical_answer(style: str, tokens: list[str]) -> str:
    if style == "alnum":
        return "".join(tokens).upper()
    return "".join(tokens)


# ------------------------------------------------------------- генератор

def _length_bounds(settings: Mapping[str, Any]) -> tuple[int, int]:
    st = settings or {}
    try:
        lo = int(st.get("memory_length_min", MIN_LENGTH))
        hi = int(st.get("memory_length_max", MAX_LENGTH))
    except (TypeError, ValueError):
        lo, hi = MIN_LENGTH, MAX_LENGTH
    lo = max(MIN_LENGTH, min(MAX_LENGTH, lo))
    hi = max(MIN_LENGTH, min(MAX_LENGTH, hi))
    if lo > hi:
        lo, hi = hi, lo
    return lo, hi


def _style_weights(settings: Mapping[str, Any]) -> dict[str, float]:
    st = settings or {}
    raw = st.get("memory_style_weights")
    if not isinstance(raw, dict) or not raw:
        return dict(STYLE_WEIGHTS)
    out = {}
    for s in STYLES:
        try:
            out[s] = max(0.0, float(raw.get(s, STYLE_WEIGHTS[s])
                                   or 0.0))
        except (TypeError, ValueError):
            out[s] = 0.0
    if sum(out.values()) <= 0:
        return dict(STYLE_WEIGHTS)
    return out


def pick_style(rng: random.Random,
               settings: Mapping[str, Any]) -> str:
    w = _style_weights(settings)
    return rng.choices(list(w), weights=list(w.values()), k=1)[0]


def generate_sequence(rng: random.Random, *,
                      settings: Mapping[str, Any]
                      ) -> tuple[str, list[str]]:
    """Seeded-генератор: (style, tokens). Детерминирован для
    заданного состояния rng (engine передаёт свой RNG)."""
    style = pick_style(rng, settings)
    lo, hi = _length_bounds(settings)
    length = rng.randint(lo, hi)
    pool = ALNUM_ALPHABET if style == "alnum" else EMOJI_POOL
    tokens = [pool[rng.randrange(len(pool))] for _ in range(length)]
    return style, tokens


# ------------------------------------------------------------- фазы

def _anchor_ts(config: Mapping[str, Any],
               start_ts: float | None) -> float | None:
    """Якорь фаз: engine передаёт start_ts в public_payload;
    в config он же лежит как started_ts (ставится engine до
    публикации карточки)."""
    if start_ts is not None:
        try:
            return float(start_ts)
        except (TypeError, ValueError):
            pass
    try:
        v = float((config or {}).get("started_ts") or 0.0)
    except (TypeError, ValueError):
        return None
    return v or None


def _elapsed(config: Mapping[str, Any], now: float | None,
             start_ts: float | None) -> float | None:
    if now is None:
        return None
    anchor = _anchor_ts(config, start_ts)
    if anchor is None:
        return None
    try:
        return float(now) - anchor
    except (TypeError, ValueError):
        return None


def _conceal_failed(config: Mapping[str, Any],
                    actions: Mapping[str, Any] | None = None) -> bool:
    """Abort-флаг: либо spec пометил config (forward-compat),
    либо engine записал actions['conceal_failed']."""
    if str((config or {}).get("conceal_status") or "") == "failed":
        return True
    return bool((actions or {}).get("conceal_failed"))


def conceal_status_effective(config: Mapping[str, Any], now: float,
                             actions: Mapping[str, Any] | None = None,
                             start_ts: float | None = None) -> str:
    """Эффективный статус conceal: 'failed' | 'done' | 'pending'.

    'done' — фазовая граница пройдена: engine выполнил (или
    выполняет) единственную правку карточки в точке
    phase_boundaries; с этого момента public_payload уже
    отдаёт скрытую версию при любом следующем рендере.
    'failed' — явный abort-флаг (config/actions). 'pending' —
    show-фаза, conceal ещё не наступал."""
    if _conceal_failed(config, actions):
        return "failed"
    elapsed = _elapsed(config, now, start_ts)
    if elapsed is None:
        return "pending"
    show = float((config or {}).get("show_seconds", SHOW_SECONDS))
    if elapsed < show:
        return "pending"
    # 'done' требует durable-подтверждения engine: успешная
    # фазовая правка карточки записывает actions
    # ['phase_edit_ok:<offset>'] (cogs/coin_drop._phase_refresher).
    # Одного истечения show_seconds недостаточно — при сбое
    # Discord edit карточка может всё ещё показывать
    # последовательность, а ответы/выплата уже открыты.
    acts = actions or {}
    if any(str(k).startswith("phase_edit_ok:") for k in acts):
        return "done"
    return "pending"


def answers_open(config: Mapping[str, Any], now: float,
                 actions: Mapping[str, Any] | None = None,
                 start_ts: float | None = None) -> bool:
    """Ответы принимаются ТОЛЬКО в answer-фазе: после
    started_ts+SHOW_SECONDS (conceal = фазовая правка карточки
    engine, статус 'done') и до дедлайна (верхняя граница —
    на стороне engine, иммутабельный deadline_at в PG).
    Conceal-failed → закрыто навсегда."""
    return conceal_status_effective(
        config, now, actions, start_ts) == "done"


# ------------------------------------------------------------- хуки spec

def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any]:
    """Скрытая конфигурация ДО публикации. ``content`` не
    используется — игра процедурная (catalog=None)."""
    style, tokens = generate_sequence(rng, settings=settings or {})
    cfg: dict[str, Any] = {
        "answer_mode": "chat",
        "kind": GAME_ID,
        "style": style,
        "length": len(tokens),
        "sequence": list(tokens),
        "answer": _canonical_answer(style, tokens),
        "show_seconds": SHOW_SECONDS,
        "answer_seconds": ANSWER_SECONDS,
        "conceal_status": "pending",
        "content_difficulty": "",
    }
    return cfg


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная карточка. Show-фаза показывает последовательность
    (это и есть задание); после started_ts+SHOW_SECONDS —
    НЕИЗМЕННО скрытая карточка: последовательность и canonical
    answer сюда не попадают никогда."""
    cfg = config or {}
    length = int(cfg.get("length") or len(cfg.get("sequence") or []))
    elapsed = _elapsed(cfg, now, start_ts)
    show_secs = float(cfg.get("show_seconds", SHOW_SECONDS))
    # Show только внутри show-окна; без якоря времени — conceal
    # (fail-closed: последовательность не показываем наугад).
    show = (elapsed is not None and elapsed < show_secs
            and conceal_status_effective(cfg, now, start_ts=start_ts)
            == "pending")
    if show:
        return {
            "puzzle": f"## {display_sequence(cfg)}",
            "hint": "Запомни последовательность!",
            "status": f"Показ {int(SHOW_SECONDS)} сек. — "
                      "ответы пока не принимаются",
            "counter": f"{length} символов",
            "hide_rule": False,
        }
    return {
        "puzzle": "## " + " ".join("❓" for _ in
                                   range(max(length, 1))),
        "hint": "Повтори последовательность в чат — "
                "разделители можно, порядок важен.",
        "status": "Приём ответов",
        "counter": f"{length} символов",
        "hide_rule": True,
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct с фазовым гейтом.

    None — молча проигнорировать (show-фаза, conceal-failed,
    чужой kind, уже есть победитель, не-попытка, неверный ответ).
    Верный ответ в answer-фазе → winner-patch + finish — тот же
    атомарный контур, что у остальных chat-игр."""
    if ctx.kind != "chat":
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None
    cfg = ctx.config or {}
    if _conceal_failed(cfg, actions):
        return None
    # Фазовый гейт: до started_ts+SHOW_SECONDS (и при неизвестном
    # якоре) ответы не принимаются — show-фаза и окно conceal.
    # Верхняя граница не проверяется здесь: иммутабельный
    # deadline_at в PG — единственный авторитетный дедлайн.
    if not answers_open(cfg, float(ctx.now), actions):
        return None
    text = ctx.text or ""
    if not text.strip() or len(text) > MAX_ANSWER_CHARS:
        return None
    style = str(cfg.get("style") or "alnum")
    norm = normalize_answer(text, style)
    if not norm:
        return None
    tokens = cfg.get("sequence") or []
    canonical = _canonical_answer(style, list(tokens))
    if not canonical or norm != canonical:
        return None
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id), "winner_ts": float(ctx.now)},
        must_absent=("winner",),
        finish="correct_answer",
        refresh=False,
        ack=None,
    )


def compute_outcome(config: Mapping[str, Any],
                    actions: Mapping[str, Any],
                    prize: Mapping[str, Any],
                    now: float) -> dict[str, Any]:
    """Итог: первый верный (winner в actions). Conceal НЕ 'done'
    → штатный no_winner без выплаты (payout blocked unless
    conceal confirmed); conceal 'failed' — отдельный reason."""
    none = {"winners": [], "reason": "no_winner", "payout": None,
            "detail": ""}
    if _conceal_failed(config, actions):
        return {**none, "reason": "conceal_failed",
                "detail": "последовательность не скрыта — "
                          "приз не присуждается"}
    # Payout blocked unless conceal confirmed 'done': фаза
    # answer наступила (started_ts в config всегда ставится
    # engine до публикации; без якоря — 'pending' → нет выплаты).
    st = conceal_status_effective(config, float(now), actions)
    if st != "done":
        return {**none, "reason": "conceal_pending",
                "detail": "conceal не подтверждён"}
    w = (actions or {}).get("winner")
    if w is None:
        return none
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return none
    payout = None
    if str((prize or {}).get("type") or "") != "item":
        try:
            payout = int((prize or {}).get("amount") or 0)
        except (TypeError, ValueError):
            payout = 0
    return {"winners": [uid], "reason": "correct_answer",
            "payout": payout, "detail": ""}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки — только после завершения."""
    seq = display_sequence(config or {})
    return seq or None


def attempt_shaped(text: str) -> bool:
    """Попытко-образность для activity-gate — намеренно УЗКАЯ:
    ответ — 4–8 символов, поэтому обычная реплика не должна
    «съедать» activity gate. alnum: нормализованная длина
    1..12 (ответ + пара опечаток/лишних символов); emoji:
    1..12 emoji-символов в тексте."""
    t = (text or "").strip()
    if not t or len(t) > 120:
        return False
    emoji_count = sum(
        1 for c in t
        if 0x1F000 <= ord(c) <= 0x1FAFF or
        0x2600 <= ord(c) <= 0x27BF)
    if emoji_count:
        return emoji_count <= 12
    norm = normalize_answer(t, "alnum")
    return 0 < len(norm) <= 12


def phase_boundaries(config: Mapping[str, Any]) -> list[float]:
    """Фазовые точки conceal: основная правка ровно на
    show_until + ОДИН retry через 3 с (страховка от сбоя
    Discord edit — не per-second edits, всего 2 правки).
    Повторный render отдаёт тот же скрытый payload."""
    show = float((config or {}).get("show_seconds", SHOW_SECONDS))
    if not (0 < show < float(DURATION)):
        return []
    return [show, show + 3.0]


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Строки финала: формат и длина последовательности."""
    cfg = config or {}
    out: list[str] = []
    style = str(cfg.get("style") or "")
    if style == "emoji":
        out.append("Формат: эмодзи")
    elif style == "alnum":
        out.append("Формат: буквы и цифры")
    length = cfg.get("length")
    if length:
        out.append(f"Длина: {length}")
    return out[:8]


def seed_fingerprint(config: Mapping[str, Any]) -> str:
    """Canonical fingerprint procedural-задания (для логов/тестов
    воспроизводимости): style+length+sequence."""
    cfg = config or {}
    raw = "|".join([str(cfg.get("style") or ""),
                    str(cfg.get("length") or ""),
                    "".join(str(t) for t in
                            (cfg.get("sequence") or []))])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


SPEC = GameSpec(
    game_id=GAME_ID,
    title=TITLE,
    category=CATEGORY,
    duration=DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    actions=(),
    ui=UiSpec(
        icon="🧠",
        title=TITLE,
        accent=0x8E44AD,
        rule="Запомни последовательность за 5 секунд и повтори "
             "её в чат. До скрытия ответы не принимаются.",
        chat_hint="Ответ — сообщением в чат. Slowmode 5 сек. "
                  "Первый правильный побеждает.",
    ),
    catalog=None,
    media=None,
    make_config=make_config,
    public_payload=public_payload,
    validate_action=validate_action,
    compute_outcome=compute_outcome,
    reveal=reveal,
    attempt_shaped=attempt_shaped,
    phase_boundaries=phase_boundaries,
    result_extra=result_extra,
    seed_fingerprint=seed_fingerprint,
)

register(SPEC)
