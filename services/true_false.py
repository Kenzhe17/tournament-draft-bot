"""Игра «Правда или ложь» (true_false) — автономный модуль.

Подготовлено Session 15 до утверждения Foundation SHA. НЕ изменяет
общий engine (event_games/event_content/coin_drop): модуль
самодостаточен и покрыт собственными тестами. Интеграция в
GAME_DEFS / диспетчер кнопок / каталог — после контракта foundation.

Механика (по ТЗ):
    * 30 секунд, два persistent-контрола «Правда» / «Ложь»;
    * ровно один выбор на пользователя — повторные клики и
      повторные нажатия той же кнопки игнорируются;
    * голоса и правильный ответ НЕ раскрываются до дедлайна;
    * итог: случайный победитель среди ответивших верно
      (детерминированно по seed события); никто не угадал —
      штатный no-winner результат;
    * никаких наград за участие — только один приз победителю
      через существующий reward pipeline (интеграция позже).

Формат ``actions`` (совместим с префиксной схемой event engine):
    ``choice:<uid>`` — "true" | "false" (один выбор на юзера)
    ``ts:<uid>``     — unix-время принятого выбора (int)

Чистые функции без I/O: evaluate/apply_action/pick_winner/
compute_outcome можно переиспользовать и в будущем Event Rush
(evaluator возвращает корректность без побочных эффектов).
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

GAME = "true_false"
TITLE = "Правда или ложь"
DURATION = 30
SLOWMODE = 5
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
TRUE_VALUES = ("true",)
FALSE_VALUES = ("false",)
CHOICE_ALIASES = {
    # кнопки шлют канонические 'true'/'false'; алиасы — для
    # chat/manual-вызовов и тестов, только проверенные варианты
    "true": "true", "истина": "true", "правда": "true",
    "верно": "true", "yes": "true",
    "false": "false", "ложь": "false", "неверно": "false",
    "no": "false",
}
CATALOG_PATH = (Path(__file__).resolve().parents[1]
                / "content" / "events" / "true_false.json")
MIN_BALANCE_SHARE = 0.40  # доля каждого ответа; цель 50/50


# ------------------------------------------------------------------
# Нормализация и разбор выбора
# ------------------------------------------------------------------

def normalize(text: str) -> str:
    """NFKC + casefold + схлопывание пробелов. Кириллица/латиница
    не смешиваются: 'правда' и 'true' — разные ключи, поэтому
    разбор выбора идёт через CHOICE_ALIASES, а не normalize."""
    if not isinstance(text, str):
        return ""
    s = unicodedata.normalize("NFKC", text).casefold().strip()
    return re.sub(r"\s+", " ", s)


def normalize_choice(value: Any) -> str | None:
    """'true'/'false' или None. Принимает только явные варианты —
    никакого fuzzy/substring matching."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if not isinstance(value, str):
        return None
    return CHOICE_ALIASES.get(normalize(value))


# ------------------------------------------------------------------
# Валидация каталога
# ------------------------------------------------------------------

def _check_text(tag: str, field: str, value: Any, errors: list[str],
                lo: int, hi: int) -> str:
    if not isinstance(value, str) or not lo <= len(value.strip()) <= hi:
        errors.append(f"{tag}: invalid {field}")
        return ""
    if any(x in value for x in ("<@", "@everyone", "@here", "```")):
        errors.append(f"{tag}: unsafe {field}")
        return ""
    return value


def validate_catalog(data: Any) -> list[str]:
    """Структурная валидация каталога. Пустой список = валиден."""
    if not isinstance(data, dict):
        return ["catalog: object required"]
    errors: list[str] = []
    if data.get("game") != GAME or data.get("locale") != "ru" \
            or data.get("schema_version") != 1:
        errors.append("catalog: invalid game/locale/schema_version")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"]:
        errors.append("catalog: invalid content_version")
    sources = data.get("sources")
    if not isinstance(sources, dict) or not sources:
        errors.append("catalog: sources manifest required")
        sources = {}
    else:
        for k, v in sources.items():
            if not isinstance(k, str) or not k \
                    or not isinstance(v, str) or not v.strip():
                errors.append("catalog: invalid source entry")
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        return errors + ["catalog: entries must be a non-empty list"]
    seen_ids: set[str] = set()
    seen_stmt: set[str] = set()
    counts = {"true": 0, "false": 0}
    for i, e in enumerate(entries):
        tag = f"entries[{i}]"
        if not isinstance(e, dict):
            errors.append(tag + ": object required")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) \
                or not re.fullmatch(r"tf_[a-f0-9]{16}", eid):
            errors.append(tag + ": invalid id")
        elif eid in seen_ids:
            errors.append(tag + ": duplicate id")
        else:
            seen_ids.add(eid)
            tag = eid
        stmt = _check_text(tag, "statement", e.get("statement"),
                           errors, 8, 600)
        if stmt:
            nstmt = normalize(stmt)
            if nstmt in seen_stmt:
                errors.append(tag + ": duplicate statement")
            seen_stmt.add(nstmt)
        ans = e.get("answer")
        if ans not in ("true", "false"):
            errors.append(tag + ": answer must be 'true' or 'false'")
        else:
            counts[ans] += 1
        if e.get("category") not in CATEGORIES:
            errors.append(tag + ": invalid category")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(tag + ": invalid difficulty")
        if type(e.get("enabled")) is not bool:
            errors.append(tag + ": enabled must be bool")
        refs = e.get("source_refs")
        if not isinstance(refs, list) or not refs \
                or any(not isinstance(r, str) or r not in sources
                       for r in refs):
            errors.append(tag + ": missing/unknown source_refs")
        expl = e.get("explanation")
        _check_text(tag, "explanation", expl, errors, 10, 800)
        if e.get("origin") not in ("original", "original_adapted",
                                   "editorial"):
            errors.append(tag + ": invalid origin")
        if e.get("review_status") not in ("editorial_reviewed",
                                          "pending", "draft"):
            errors.append(tag + ": invalid review_status")
    total = counts["true"] + counts["false"]
    if total:
        share = min(counts["true"], counts["false"]) / total
        if share < MIN_BALANCE_SHARE:
            errors.append(
                f"catalog: true/false imbalance "
                f"({counts['true']}/{counts['false']}, "
                f"share {share:.2f} < {MIN_BALANCE_SHARE})")
    return errors


@lru_cache(maxsize=1)
def load_catalog() -> dict:
    """Загрузить и провалидировать bundled-каталог."""
    try:
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — fail-closed наверх
        raise ValueError(f"true_false catalog unreadable: {exc}") from exc
    errors = validate_catalog(data)
    if errors:
        raise ValueError("; ".join(errors[:10]))
    return data


def enabled_entries(category: str | None = None,
                    difficulty: str | None = None
                    ) -> list[dict[str, Any]]:
    """Валидные записи для выбора; фильтры по настройкам."""
    out = []
    for e in load_catalog().get("entries") or []:
        if not isinstance(e, dict) or e.get("enabled") is not True:
            continue
        if category and e.get("category") != category:
            continue
        if difficulty and e.get("difficulty") != difficulty:
            continue
        out.append(e)
    return out


def catalog_counts() -> dict[str, int]:
    """Фактические счётчики для отчётов/Control Center."""
    data = load_catalog()
    per_cat: dict[str, int] = {c: 0 for c in CATEGORIES}
    per_diff = {d: 0 for d in DIFFICULTIES}
    for e in data.get("entries") or []:
        if isinstance(e, dict):
            per_cat[e.get("category")] = \
                per_cat.get(e.get("category"), 0) + 1
            per_diff[e.get("difficulty")] = \
                per_diff.get(e.get("difficulty"), 0) + 1
    return {"total": len(data.get("entries") or []),
            "by_category": per_cat, "by_difficulty": per_diff}


def entry_public(entry: dict[str, Any]) -> dict[str, Any]:
    """Публичная проекция записи каталога: БЕЗ ответа,
    объяснения и источников — для превью/Control Center."""
    return {
        "id": entry.get("id"),
        "statement": entry.get("statement"),
        "category": entry.get("category"),
        "difficulty": entry.get("difficulty"),
    }


# ------------------------------------------------------------------
# Конфигурация раунда и payload
# ------------------------------------------------------------------

def make_config(entry: dict[str, Any]) -> dict[str, Any]:
    """Заморозить выбранную запись. Вызывать только ПОСЛЕ
    durable-резервации записи в хранилище."""
    return {
        "answer_mode": "buttons_single_choice",
        "content_id": str(entry["id"]),
        "statement": str(entry["statement"]),
        "answer": str(entry["answer"]),          # 'true' | 'false'
        "explanation": str(entry.get("explanation") or ""),
        "category": str(entry.get("category") or ""),
        "difficulty": str(entry.get("difficulty") or ""),
    }


def public_payload(config: dict[str, Any]) -> dict[str, Any]:
    """Публичные данные карточки: задание + подсказки.
    Никогда не содержит answer/explanation/источники."""
    cat = CATEGORY_LABELS.get(str(config.get("category") or ""), "")
    diff = DIFFICULTY_LABELS.get(str(config.get("difficulty") or ""), "")
    hint = " · ".join(x for x in (cat, diff) if x)
    return {
        "statement": str(config.get("statement") or ""),
        "category_label": cat,
        "difficulty_label": diff,
        "hint": hint,
    }


def correct(config: dict[str, Any], choice: Any) -> bool:
    """Чистая проверка выбора против config['answer']."""
    c = normalize_choice(choice)
    return c is not None and c == str(config.get("answer"))


def evaluation_result(config: dict[str, Any],
                      choice: Any) -> dict[str, Any]:
    """Чистый evaluator для будущего Rush: корректность и
    нормализованный ключ без таймеров, сети и начислений."""
    c = normalize_choice(choice)
    if c is None:
        return {"valid": False, "correct": False, "normalized": None}
    return {"valid": True,
            "correct": c == str(config.get("answer")),
            "normalized": c}


# ------------------------------------------------------------------
# Actions: один выбор на пользователя (чистый reducer)
# ------------------------------------------------------------------

def apply_choice(actions: dict[str, Any], uid: int,
                 choice: Any, now: float,
                 deadline: float) -> tuple[dict[str, Any] | None, str]:
    """Атомарно (на уровне переданного dict) применить выбор.

    Возвращает (новый_actions, status) или (None, status).
    status: 'accepted' | 'duplicate' | 'invalid_choice' | 'late'.
    Никогда не перезаписывает существующий выбор юзера.
    """
    try:
        uid_i = int(uid)
    except (TypeError, ValueError):
        return None, "invalid_choice"
    if uid_i <= 0:
        return None, "invalid_choice"
    key = f"choice:{uid_i}"
    if key in actions:
        return None, "duplicate"
    c = normalize_choice(choice)
    if c is None:
        return None, "invalid_choice"
    if float(now) > float(deadline):
        return None, "late"
    new = dict(actions)
    new[key] = c
    new[f"ts:{uid_i}"] = int(float(now))
    return new, "accepted"


def votes(actions: dict[str, Any]) -> dict[int, str]:
    """Снимок голосов {uid: 'true'|'false'} из actions."""
    out: dict[int, str] = {}
    for k, v in (actions or {}).items():
        if isinstance(k, str) and k.startswith("choice:"):
            try:
                uid = int(k[len("choice:"):])
            except ValueError:
                continue
            c = normalize_choice(v)
            if c is not None:
                out[uid] = c
    return out


def pick_winner(correct_uids: list[int] | tuple[int, ...],
                seed: Any) -> int | None:
    """Детерминированный случайный выбор одного победителя.

    Один и тот же seed + один и тот же набор → один и тот же
    победитель при любом пересчёте (idempotent settlement).
    Пустой набор → None (нет победителя).
    """
    uids = sorted({int(u) for u in correct_uids})
    if not uids:
        return None
    rng = random.Random(f"true_false:{seed}")
    return rng.choice(uids)


def compute_outcome(config: dict[str, Any],
                    actions: dict[str, Any],
                    prize: dict[str, Any],
                    seed: Any,
                    now: float | None = None) -> dict[str, Any]:
    """Итог события. Возвращает winners/reason/payout/detail +
    счётчики для финальной карточки. Ничего не начисляет.

    prize: {"type": "coins"|"xp"|"rep"|"item", "amount": int} —
    payout повторяет контракт event_games.compute_outcome.
    """
    all_votes = votes(actions)
    answer = str(config.get("answer"))
    correct_uids = [u for u, c in all_votes.items() if c == answer]
    none_result = {"winners": [], "reason": "no_winner",
                   "payout": None, "detail": "",
                   "votes": len(all_votes),
                   "correct": len(correct_uids)}
    if not all_votes:
        return {**none_result, "reason": "no_votes",
                "detail": "голосов не было"}
    if not correct_uids:
        return {**none_result, "reason": "no_correct",
                "detail": "никто не ответил верно"}
    winner = pick_winner(correct_uids, seed)
    if winner is None:
        return {**none_result, "reason": "no_winner",
                "detail": "нет победителя"}
    if prize.get("type") == "item":
        payout = None
    else:
        try:
            payout = int(prize.get("amount") or 0)
        except (TypeError, ValueError):
            payout = 0
    return {"winners": [winner],
            "reason": "correct_choice",
            "payout": payout,
            "detail": (f"верных: {len(correct_uids)} "
                       f"из {len(all_votes)}"),
            "votes": len(all_votes),
            "correct": len(correct_uids)}


# ------------------------------------------------------------------
# Карточки (presentation only)
# ------------------------------------------------------------------

def active_text(config: dict[str, Any], reward_label: str,
                deadline: int, *,
                slowmode_applied: bool = False) -> dict[str, Any]:
    """Активная карточка. Не раскрывает ответ и голоса."""
    pub = public_payload(config)
    return {
        "title": f"🎯 {TITLE}",
        "accent": 0x9B59B6,
        "task": pub["statement"],
        "instruction": ("Выбери «Правда» или «Ложь» — один выбор "
                        "на игрока, ответ откроется после времени!"),
        "reward": reward_label,
        "deadline": f"<t:{int(deadline)}:R>",
        "meta": ("Правда / Ложь · Баяу: 5 сек."
                 if slowmode_applied else "Правда / Ложь"),
        "hint": pub["hint"],
    }


def final_text(config: dict[str, Any], winner_id: int | None,
               actual_reward: str = "",
               correct_count: int | None = None,
               vote_count: int | None = None,
               elapsed: float | None = None) -> dict[str, Any]:
    """Финальная карточка: правильный ответ + объяснение раскрываются
    только здесь. actual_reward — из фактического grant settlement."""
    answer = str(config.get("answer") or "")
    answer_label = "Правда" if answer == "true" else "Ложь"
    expl = str(config.get("explanation") or "")
    stats = ""
    if vote_count is not None and correct_count is not None:
        stats = f"Верных: {correct_count} из {vote_count}"
    if winner_id is None:
        return {"title": TITLE, "status": "Время вышло",
                "answer": answer_label, "statement":
                str(config.get("statement") or ""),
                "explanation": expl, "winner": None,
                "reward": "", "stats": stats, "accent": 0x747F8D}
    return {"title": "🏆 Победитель найден", "game": TITLE,
            "winner": f"<@{int(winner_id)}>",
            "answer": answer_label,
            "statement": str(config.get("statement") or ""),
            "explanation": expl, "reward": actual_reward,
            "stats": stats,
            "elapsed": (f"{max(0, elapsed):.1f}".replace(".", ",")
                        + " сек." if elapsed is not None else ""),
            "accent": 0xF1C40F}


# ------------------------------------------------------------------
# Спецификация для будущего Event Rush (не реализуется сейчас)
# ------------------------------------------------------------------

GAME_SPEC: dict[str, Any] = {
    "game_id": GAME,
    "title": TITLE,
    "category": "logic_facts",
    "duration_seconds": DURATION,
    "input_mode": "persistent_buttons_single_choice",
    "phases": ["collect_votes", "settle"],
    "determinism": "winner = random.Random(seed).choice(sorted(correct))",
    "repeat_rule": "one_choice_per_user",
    "scoring_compatible": True,
    "rush_notes": ("Каждый правильный выбор может давать очко; "
                   "нужны per-user scoring в actions и "
                   "идемпотентный учёт, так как сейчас побеждает "
                   "один случайный из верных."),
    "content_contract": {
        "file": "content/events/true_false.json",
        "min_entries": 250,
        "balance": "true/false ~50/50",
        "categories": list(CATEGORIES),
    },
}
