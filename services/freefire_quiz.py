"""Offline Free Fire quiz event content and pure game logic.

Autonomous Session 10 module. It intentionally has no Discord/PG imports:
the shared spontaneous-event engine is expected to call the pure helpers
(load_catalog, pick_entry, make_config, public_payload, chat_verdict,
compute_outcome, reveal) after the foundation contract is approved.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

GAME = "freefire_quiz"
TITLE = "Free Fire Quiz"
DURATION = 35.0
SLOWMODE = 5.0
DIFFICULTIES = ("easy", "medium", "hard")
CATEGORIES = ("characters", "maps", "items", "mechanics")
CATEGORY_LABELS = {
    "characters": "Персонажи и способности",
    "maps": "Карты и локации",
    "items": "Предметы и оружие",
    "mechanics": "Механики и обновления",
}
MIN_PER_CATEGORY = 40
MIN_ENTRIES = 250
CATALOG_PATH = Path(__file__).resolve().parents[1] / "content" / "events" / "freefire_quiz.json"
ID_RE = re.compile(r"ffq_[a-f0-9]{16}")
DASHES = str.maketrans({"–": "-", "—": "-", "‑": "-", "−": "-", "‐": "-"})
UNSAFE = ("<@", "@everyone", "@here", "```")
ORIGINS = ("official_api", "official_article", "editorial")
REVIEW_STATUSES = ("official_source_reviewed", "editorial_reviewed")


def normalize(value: str) -> str:
    """Strict answer normalization: NFKC + casefold + whitespace/dash
    canonicalization. No fuzzy, substring, transliteration or digit
    stripping — ambiguous answers must be listed explicitly."""
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFKC", value).casefold().strip().translate(DASHES)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r" *- *", "-", s)
    return s


def answer_matches(text: str, accepted: Sequence[str]) -> bool:
    n = normalize(text)
    return bool(n and any(n == normalize(a) for a in accepted))


def _clean_text(value: Any, lo: int, hi: int) -> str:
    if not isinstance(value, str):
        return ""
    s = value.strip()
    if not lo <= len(s) <= hi or any(x in s for x in UNSAFE):
        return ""
    return s


def _source_manifest(data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    sources = data.get("sources")
    if not isinstance(sources, dict):
        return {}
    return {str(k): v for k, v in sources.items() if isinstance(v, dict)}


def validate_catalog(data: Any) -> list[str]:
    """Validate the bundled/imported catalog. Empty list means valid."""
    if not isinstance(data, dict):
        return ["catalog: object required"]
    errors: list[str] = []
    if data.get("game") != GAME or data.get("locale") != "ru" \
            or data.get("schema_version") != 1:
        errors.append("catalog: invalid game/locale/schema_version")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"]:
        errors.append("catalog: invalid content_version")
    sources = _source_manifest(data)
    if not sources:
        errors.append("catalog: sources manifest required")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["catalog: entries must be list"]
    if len(entries) < MIN_ENTRIES:
        errors.append(f"catalog: only {len(entries)} entries (< {MIN_ENTRIES})")

    seen_ids: set[str] = set()
    seen_questions: set[str] = set()
    per_category = {c: 0 for c in CATEGORIES}
    for i, entry in enumerate(entries):
        tag = f"entries[{i}]"
        if not isinstance(entry, dict):
            errors.append(tag + ": object required")
            continue
        eid = entry.get("id")
        if not isinstance(eid, str) or not ID_RE.fullmatch(eid):
            errors.append(tag + ": invalid id")
        elif eid in seen_ids:
            errors.append(tag + ": duplicate id")
        else:
            seen_ids.add(eid)
            tag = eid

        question = _clean_text(entry.get("question"), 10, 600)
        if not question:
            errors.append(tag + ": invalid question")
        else:
            nq = normalize(question)
            if nq in seen_questions:
                errors.append(tag + ": duplicate question")
            seen_questions.add(nq)
            answer = entry.get("answer")
            accepted = entry.get("accepted") if isinstance(entry.get("accepted"), list) else []
            # A public question must not leak the canonical answer or a
            # verified alias (same guard as krokodil/history catalogs).
            for candidate in [answer, *accepted]:
                nc = normalize(candidate) if isinstance(candidate, str) else ""
                if nc and nc in nq:
                    errors.append(tag + ": question contains answer")
                    break

        answer = _clean_text(entry.get("answer"), 1, 120)
        if not answer:
            errors.append(tag + ": invalid answer")
        accepted = entry.get("accepted")
        if not isinstance(accepted, list) or not 1 <= len(accepted) <= 20 \
                or any(not isinstance(a, str) or not 1 <= len(a.strip()) <= 120
                       or any(x in a for x in UNSAFE) for a in accepted):
            errors.append(tag + ": invalid accepted")
        else:
            norms = [normalize(a) for a in accepted]
            if len(set(norms)) != len(norms):
                errors.append(tag + ": duplicate accepted")
            if norms and norms[0] != normalize(answer):
                errors.append(tag + ": accepted[0] must equal answer")

        category = entry.get("category")
        if category not in CATEGORIES:
            errors.append(tag + ": invalid category")
        else:
            per_category[category] += 1
        if entry.get("difficulty") not in DIFFICULTIES:
            errors.append(tag + ": invalid difficulty")
        if type(entry.get("enabled")) is not bool:
            errors.append(tag + ": invalid enabled")

        refs = entry.get("source_refs")
        if not isinstance(refs, list) or not refs \
                or any(not isinstance(r, str) or not r for r in refs):
            errors.append(tag + ": missing source references")
        elif sources:
            missing = [r for r in refs if r not in sources]
            if missing:
                errors.append(tag + ": unknown source_refs " + ",".join(missing[:3]))
        version = entry.get("source_version")
        if not isinstance(version, str) or not 1 <= len(version.strip()) <= 120:
            errors.append(tag + ": invalid source_version")
        if entry.get("origin") not in ORIGINS:
            errors.append(tag + ": invalid origin")
        if entry.get("review_status") not in REVIEW_STATUSES:
            errors.append(tag + ": invalid review_status")
        explanation = entry.get("explanation")
        if explanation is not None and (
                not isinstance(explanation, str)
                or not 1 <= len(explanation.strip()) <= 600
                or any(x in explanation for x in UNSAFE)):
            errors.append(tag + ": invalid explanation")

    for category in CATEGORIES:
        if per_category[category] < MIN_PER_CATEGORY:
            errors.append(
                f"catalog: category {category} has {per_category[category]} "
                f"entries (< {MIN_PER_CATEGORY})")
    return errors


@lru_cache(maxsize=1)
def load_catalog() -> dict[str, Any]:
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    errors = validate_catalog(data)
    if errors:
        raise ValueError("; ".join(errors[:10]))
    return data


def catalog_entries(*, enabled_only: bool = True) -> list[dict[str, Any]]:
    entries = load_catalog().get("entries") or []
    if enabled_only:
        return [e for e in entries if e.get("enabled") is True]
    return list(entries)


def stable_id(question: str) -> str:
    return "ffq_" + hashlib.sha256(normalize(question).encode()).hexdigest()[:16]


def _entry_enabled(entry: Mapping[str, Any]) -> bool:
    return entry.get("enabled") is True


def pick_entry(
    *,
    rng: random.Random,
    entries: Sequence[Mapping[str, Any]] | None = None,
    difficulty_weights: Mapping[str, float] | None = None,
    disabled_categories: Iterable[str] | None = None,
    exclude_ids: Iterable[str] | None = None,
) -> dict[str, Any] | None:
    """Choose one catalog entry with guild difficulty/category filters.

    ``exclude_ids`` is the PG no-repeat reservation set. If filtering leaves
    nothing, returns None so the engine can exclude the type instead of
    looping forever; the caller may retry without exclusions for a new cycle.
    """
    pool = [e for e in (entries if entries is not None else catalog_entries())
            if _entry_enabled(e)]
    disabled = {str(c) for c in (disabled_categories or [])}
    if disabled:
        pool = [e for e in pool if str(e.get("category")) not in disabled]
    excluded = {str(x) for x in (exclude_ids or [])}
    if excluded:
        pool = [e for e in pool if str(e.get("id")) not in excluded]
    if not pool:
        return None

    weights = difficulty_weights or {}
    weighted: list[tuple[dict[str, Any], float]] = []
    for entry in pool:
        diff = str(entry.get("difficulty") or "medium")
        try:
            weight = float(weights.get(diff, weights.get("*", 1.0)))
        except (TypeError, ValueError):
            weight = 1.0
        if weight > 0:
            weighted.append((entry, weight))
    if not weighted:
        return None
    total = sum(w for _, w in weighted)
    pick = rng.random() * total
    acc = 0.0
    for entry, weight in weighted:
        acc += weight
        if pick <= acc:
            return dict(entry)
    return dict(weighted[-1][0])


def make_config(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Freeze a selected catalog entry into hidden event config."""
    return {
        "answer_mode": "chat",
        "game": GAME,
        "content_id": str(entry.get("id") or ""),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "question": str(entry.get("question") or ""),
        "answer": str(entry.get("answer") or ""),
        "accepted": list(entry.get("accepted") or []),
        "explanation": str(entry.get("explanation") or ""),
        "source_version": str(entry.get("source_version") or ""),
    }


def public_question(config: Mapping[str, Any]) -> str:
    category = CATEGORY_LABELS.get(str(config.get("content_category") or ""), "")
    question = str(config.get("question") or "")
    return f"{question}\nКатегория: {category}" if category else question


def correct(config: Mapping[str, Any], text: str) -> bool:
    return answer_matches(text, list(config.get("accepted") or []))


def evaluate(config: Mapping[str, Any], text: str) -> dict[str, Any]:
    """Pure answer evaluator for future Rush/engine adapters.

    Returns only correctness/normalized key — no timing, rewards, network
    or Discord state. The shared engine remains responsible for settlement.
    """
    ok = correct(config, text)
    return {
        "ok": ok,
        "valid": bool(str(text or "").strip()),
        "normalized": normalize(text) if ok else "",
        "reason": "correct" if ok else "incorrect",
    }


def public_payload(config: Mapping[str, Any], *, now: float | None = None,
                   start_ts: float | None = None) -> dict[str, Any]:
    """Public card payload. Never includes answer/accepted/sources."""
    category = str(config.get("content_category") or "")
    return {
        "puzzle": public_question(config),
        "hint": CATEGORY_LABELS.get(category, ""),
        "status": "Ответьте в чат — первый правильный побеждает!",
    }


def chat_verdict(config: Mapping[str, Any], actions: Mapping[str, Any],
                 user_id: int, text: str, *, now: float) -> dict[str, Any]:
    """Chat-first-correct verdict compatible with flat PG actions.

    Correct answers atomically claim ``winner``; incorrect answers are not
    persisted (unlimited attempts until deadline, per product rules).
    """
    if "winner" in actions:
        return {"ok": False, "deny": "Победитель уже найден — событие завершено."}
    if not correct(config, text):
        return {"ok": False, "deny": None, "refresh": False}
    return {
        "ok": True,
        "patch": {"winner": int(user_id)},
        "must_absent": ("winner",),
        "finish": "correct_answer",
        "ack": "Верно! Вы победили — смотрите карточку.",
    }


def compute_outcome(config: Mapping[str, Any], actions: Mapping[str, Any],
                    prize: Mapping[str, Any], now: float) -> dict[str, Any]:
    """Outcome reducer: winner is read only from persisted actions."""
    winner = actions.get("winner")
    if winner is None:
        return {"winners": [], "reason": "no_answer", "payout": None,
                "detail": "никто не ответил правильно"}
    try:
        uid = int(winner)
    except (TypeError, ValueError):
        return {"winners": [], "reason": "bad_winner", "payout": None,
                "detail": "некорректный победитель"}
    amount = prize.get("amount") if isinstance(prize, Mapping) else None
    payout = int(amount) if isinstance(amount, int) else None
    return {"winners": [uid], "reason": "correct_answer", "payout": payout,
            "detail": "первый правильный ответ"}


def reveal(config: Mapping[str, Any]) -> str | None:
    answer = str(config.get("answer") or "")
    return answer or None


def active_text(config: Mapping[str, Any], reward_label: str, deadline: int,
                *, slowmode_applied: bool = False) -> dict[str, Any]:
    """Presentation only. Never returns answers or source metadata."""
    return {
        "title": "🔥 Free Fire Quiz",
        "accent": 0xF97316,
        "task": public_question(config),
        "instruction": "Напиши ответ в чат — первый правильный побеждает!",
        "reward": reward_label,
        "deadline": f"<t:{int(deadline)}:R>",
        "meta": "Ответов сколько угодно · Баяу режим: 5 сек."
                if slowmode_applied else "Ответов сколько угодно",
    }


def final_text(config: Mapping[str, Any], winner_id: int | None,
               actual_reward: str = "", elapsed: float | None = None
               ) -> dict[str, Any]:
    """Presentation only. actual_reward must come from grant settlement."""
    answer = str(config.get("answer") or "")
    explanation = str(config.get("explanation") or "")
    if winner_id is None:
        return {"title": TITLE, "status": "Время вышло — никто не ответил",
                "answer": answer, "explanation": explanation,
                "winner": None, "reward": "", "accent": 0x747F8D}
    return {"title": "🏆 Победитель найден", "game": TITLE,
            "winner": f"<@{int(winner_id)}>", "answer": answer,
            "explanation": explanation, "reward": actual_reward,
            "elapsed": f"{max(0, elapsed):.1f}".replace(".", ",") + " сек."
            if elapsed is not None else "", "accent": 0xF1C40F}
