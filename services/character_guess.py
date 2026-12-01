"""Offline «Угадай персонажа» (character_guess) event module.

Self-contained Session 05 implementation prepared ahead of the approved
foundation contract. It intentionally has no Discord/PostgreSQL imports:
the shared engine must adapt ``game_spec``/``prepare``/``public_payload``/
``evaluate``/``reveal`` through the agreed extension contract.

Catalog: ``content/events/character_guess.json``. The bundled catalog is
text-only. Image/silhouette modes are represented in the schema for the
future contract, but no media entries are shipped until licensed assets
and the shared media pipeline are approved.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

GAME = "character_guess"
TITLE = "Угадай персонажа"
DURATION = 30
SLOWMODE = 5
INPUT_MODE = "chat_message"
SCHEMA_VERSION = 1
CONTENT_VERSION = "2026-12-01.1"
LOCALE = "ru"

MEDIA_TYPES = ("film", "series", "anime", "cartoon", "game")
HINT_TYPES = ("text", "image", "silhouette")
DIFFICULTIES = ("easy", "medium", "hard")
CATEGORIES = MEDIA_TYPES
ORIGINS = ("original_adapted", "editorial")

MEDIA_TYPE_LABELS = {
    "film": "фильм",
    "series": "сериал",
    "anime": "аниме",
    "cartoon": "мультфильм",
    "game": "игра",
}
MEDIA_TYPE_LABELS_RU = {
    "film": "кино",
    "series": "сериал",
    "anime": "аниме",
    "cartoon": "мультфильм",
    "game": "видеоигра",
}
DIFFICULTY_LABELS = {
    "easy": "лёгкий",
    "medium": "средний",
    "hard": "сложный",
}
HINT_TYPE_LABELS = {
    "text": "текстовое описание",
    "image": "изображение персонажа",
    "silhouette": "силуэт/фрагмент",
}

CATALOG_PATH = (
    Path(__file__).resolve().parents[1]
    / "content" / "events" / "character_guess.json"
)
_ID_RE = re.compile(r"^cg_[a-f0-9]{16}$")
_WORK_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,60}$")
_UNSAFE_RE = re.compile(r"<@|@everyone|@here|```")
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")


def normalize(value: str) -> str:
    """NFKC/casefold normalization for answers and aliases.

    Punctuation becomes whitespace, digits/letters are preserved, and
    Cyrillic Ё is folded to Е. Latin and Cyrillic are never transliterated
    into each other; cross-script answers must be explicit aliases.
    """
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFKC", value).casefold().strip()
    s = s.replace("ё", "е")
    chars = []
    for ch in s:
        if ch.isalnum():
            chars.append(ch)
        else:
            chars.append(" ")
    return " ".join("".join(chars).split())


def _norm_set(values: Any) -> set[str]:
    return {normalize(v) for v in values or [] if normalize(v)}


def answer_matches(text: str, accepted: list[str] | tuple[str, ...]
                   ) -> bool:
    """Exact normalized match only — no fuzzy/substring matching."""
    n = normalize(text)
    return bool(n) and n in _norm_set(accepted)


def _contains_phrase(haystack: str, needle: str) -> bool:
    """Whole-phrase containment in normalized text.

    Very short aliases (<3 chars) are ignored for leak checks because a
    one-letter answer such as «Л» cannot be checked meaningfully without
    false positives.
    """
    if len(needle) < 3:
        return False
    pattern = rf"(?<!\w){re.escape(needle)}(?!\w)"
    return re.search(pattern, haystack, flags=re.UNICODE) is not None


def _check_text(tag: str, field: str, value: Any, errors: list[str],
                lo: int, hi: int, *, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not lo <= len(value.strip()) <= hi:
        errors.append(f"{tag}: invalid {field}")
        return ""
    if _UNSAFE_RE.search(value):
        errors.append(f"{tag}: unsafe {field}")
        return ""
    return value.strip()


def _validate_media(tag: str, media: Any, errors: list[str]) -> None:
    if media is None:
        return
    if not isinstance(media, dict):
        errors.append(f"{tag}: media must be object")
        return
    for field in ("asset_id", "mime", "sha256", "license",
                  "attribution", "source"):
        v = media.get(field)
        if not isinstance(v, str) or not v.strip():
            errors.append(f"{tag}: media.{field} required")
    sha = media.get("sha256")
    if isinstance(sha, str) and not _SHA256_RE.fullmatch(sha.strip()):
        errors.append(f"{tag}: media.sha256 must be sha256 hex")
    for field in ("width", "height", "size_bytes"):
        v = media.get(field)
        if v is not None and (not isinstance(v, int) or v <= 0):
            errors.append(f"{tag}: media.{field} must be positive int")


def validate_catalog(data: Any) -> list[str]:
    """Validate a character_guess catalog payload.

    Returns a list of human-readable errors; an empty list means valid.
    The validator is intentionally strict about answer leakage: the
    public question must not contain the canonical answer or any alias
    as a whole phrase.
    """
    if not isinstance(data, dict):
        return ["catalog: object required"]
    errors: list[str] = []
    if data.get("game") != GAME or data.get("locale") != LOCALE \
            or data.get("schema_version") != SCHEMA_VERSION:
        errors.append("catalog: invalid game/locale/schema_version")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"].strip():
        errors.append("catalog: invalid content_version")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["catalog: entries must be list"]

    seen_ids: set[str] = set()
    seen_questions: set[str] = set()
    seen_keys: set[tuple[str, str]] = set()
    counts = {d: 0 for d in DIFFICULTIES}
    counts_media = {m: 0 for m in MEDIA_TYPES}
    counts_hint = {h: 0 for h in HINT_TYPES}
    character_keys: set[str] = set()

    for i, e in enumerate(entries):
        tag = f"entries[{i}]"
        if not isinstance(e, dict):
            errors.append(tag + ": object required")
            continue

        eid = e.get("id")
        if not isinstance(eid, str) or not _ID_RE.fullmatch(eid):
            errors.append(tag + ": invalid id")
        elif eid in seen_ids:
            errors.append(tag + ": duplicate id")
        else:
            seen_ids.add(eid)
            tag = eid

        answer = _check_text(tag, "answer", e.get("answer"), errors,
                             1, 120)
        franchise = _check_text(tag, "franchise", e.get("franchise"),
                                errors, 1, 120)
        question = _check_text(tag, "question", e.get("question"),
                               errors, 20, 600)
        if question:
            nq = normalize(question)
            if nq in seen_questions:
                errors.append(tag + ": duplicate question")
            seen_questions.add(nq)

        accepted = e.get("accepted")
        if not isinstance(accepted, list) or not 1 <= len(accepted) <= 12 \
                or any(not isinstance(a, str) or not 1 <= len(a.strip()) <= 120
                       for a in accepted):
            errors.append(tag + ": invalid accepted")
            accepted_norms: list[str] = []
        else:
            accepted_norms = [normalize(a) for a in accepted]
            if len(set(accepted_norms)) != len(accepted_norms):
                errors.append(tag + ": duplicate accepted")
            if accepted_norms and accepted_norms[0] != normalize(answer):
                errors.append(tag + ": accepted[0] must equal answer")
            for a in accepted:
                if _UNSAFE_RE.search(a):
                    errors.append(tag + ": unsafe accepted")
                    break

        # Public prompt must not leak the answer or aliases.
        if question and answer:
            nq = normalize(question)
            leak = normalize(answer)
            if _contains_phrase(nq, leak):
                errors.append(tag + ": question contains answer")
            for a in accepted_norms or []:
                if _contains_phrase(nq, a):
                    errors.append(tag + ": question contains alias")
                    break

        if e.get("media_type") not in MEDIA_TYPES:
            errors.append(tag + ": invalid media_type")
        else:
            counts_media[e["media_type"]] += 1
        if e.get("category") not in CATEGORIES:
            errors.append(tag + ": invalid category")
        elif e.get("category") != e.get("media_type"):
            errors.append(tag + ": category must equal media_type")

        work_id = e.get("work_id")
        if not isinstance(work_id, str) \
                or not _WORK_ID_RE.fullmatch(work_id):
            errors.append(tag + ": invalid work_id")

        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(tag + ": invalid difficulty")
        else:
            counts[e["difficulty"]] += 1

        hint = e.get("hint_type", "text")
        if hint not in HINT_TYPES:
            errors.append(tag + ": invalid hint_type")
        else:
            counts_hint[hint] += 1
            if hint != "text":
                media = e.get("media")
                if media is None:
                    errors.append(f"{tag}: media required for {hint} hint")
                else:
                    _validate_media(tag, media, errors)

        if type(e.get("enabled")) is not bool:
            errors.append(tag + ": invalid enabled")

        key = e.get("character_key")
        expected_key = f"{normalize(answer)}|{normalize(franchise)}" \
            if answer and franchise else ""
        if key is not None:
            if not isinstance(key, str) or not key.strip() \
                    or len(key) > 240:
                errors.append(tag + ": invalid character_key")
            elif expected_key and key != expected_key:
                errors.append(tag + ": character_key mismatch")
            else:
                character_keys.add(key)
                pair = (key, normalize(question))
                if pair in seen_keys:
                    errors.append(tag + ": duplicate character/question")
                seen_keys.add(pair)

        # Provenance is optional for Control Center imports; bundled
        # entries keep source_refs/origin/review_status for audit.
        refs = e.get("source_refs")
        if refs is not None and (not isinstance(refs, list) or not refs
                                 or any(not isinstance(r, str)
                                        or not r.strip() or len(r) > 120
                                        for r in refs)):
            errors.append(tag + ": invalid source references")

        expl = e.get("explanation")
        if expl is not None and (not isinstance(expl, str)
                                 or not 1 <= len(expl.strip()) <= 600
                                 or _UNSAFE_RE.search(expl)):
            errors.append(tag + ": invalid explanation")

        if e.get("origin") is not None and e.get("origin") not in ORIGINS:
            errors.append(tag + ": invalid origin")
        if e.get("review_status") is not None \
                and e.get("review_status") != "editorial_reviewed":
            errors.append(tag + ": invalid review_status")

    # Readiness checks are intentionally not enforced here: Control Center
    # imports may be partial. The bundled catalog is checked by tests.
    return errors


@lru_cache(maxsize=1)
def load_catalog() -> dict[str, Any]:
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    errors = validate_catalog(data)
    if errors:
        raise ValueError("; ".join(errors[:20]))
    return data


def catalog_entries() -> list[dict[str, Any]]:
    return [dict(e) for e in load_catalog().get("entries") or []
            if isinstance(e, dict)]


def catalog_stats() -> dict[str, Any]:
    entries = [e for e in catalog_entries() if e.get("enabled")]
    by_diff = {d: 0 for d in DIFFICULTIES}
    by_media = {m: 0 for m in MEDIA_TYPES}
    chars = set()
    for e in entries:
        if e.get("difficulty") in by_diff:
            by_diff[e["difficulty"]] += 1
        if e.get("media_type") in by_media:
            by_media[e["media_type"]] += 1
        if e.get("character_key"):
            chars.add(e["character_key"])
    return {"entries": len(entries), "characters": len(chars),
            "by_difficulty": by_diff, "by_media_type": by_media}


def character_key(answer: str, franchise: str) -> str:
    return f"{normalize(answer)}|{normalize(franchise)}"


def stable_id(question: str, answer: str, franchise: str = "") -> str:
    seed = "|".join([normalize(question), normalize(answer),
                     normalize(franchise)])
    return "cg_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def make_config(entry: dict[str, Any]) -> dict[str, Any]:
    """Freeze a selected catalog entry into secret event config.

    Call only after the shared engine has durably reserved the entry.
    """
    accepted = [str(a) for a in entry.get("accepted") or []]
    if str(entry.get("answer")) not in accepted:
        accepted.insert(0, str(entry.get("answer")))
    return {
        "answer_mode": "chat",
        "content_id": str(entry.get("id") or ""),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "content_character_key": str(entry.get("character_key") or ""),
        "work_id": str(entry.get("work_id") or ""),
        "media_type": str(entry.get("media_type") or ""),
        "franchise": str(entry.get("franchise") or ""),
        "hint_type": str(entry.get("hint_type") or "text"),
        "question": str(entry.get("question") or ""),
        "answer": str(entry.get("answer") or ""),
        "accepted": accepted,
        "explanation": str(entry.get("explanation") or ""),
    }


def prepare(entry: dict[str, Any]) -> dict[str, Any]:
    """Future-contract alias for catalog-entry preparation."""
    return make_config(entry)


def _public_text_leaks(config: dict[str, Any], text: str) -> bool:
    """True when public meta text contains answer/alias as whole phrase."""
    nt = normalize(text)
    secrets = [config.get("answer"), *(config.get("accepted") or [])]
    return any(_contains_phrase(nt, normalize(s)) for s in secrets)


def public_question(config: dict[str, Any]) -> str:
    """Public task text. Never exposes answer, aliases or sources."""
    parts = [str(config.get("question") or "").strip()]
    meta: list[str] = []
    media = str(config.get("media_type") or "")
    if media in MEDIA_TYPE_LABELS:
        meta.append(MEDIA_TYPE_LABELS[media])
    franchise = str(config.get("franchise") or "").strip()
    if franchise and not _public_text_leaks(config, franchise):
        meta.append(f"вселенная «{franchise}»")
    hint = str(config.get("hint_type") or "text")
    if hint in HINT_TYPE_LABELS:
        meta.append(f"подсказка: {HINT_TYPE_LABELS[hint]}")
    if meta:
        parts.append(" · ".join(meta))
    return "\n".join(p for p in parts if p)


def public_payload(config: dict[str, Any]) -> dict[str, Any]:
    """Safe public payload for the future GameSpec adapter."""
    return {
        "title": TITLE,
        "task": public_question(config),
        "instruction": "Напиши имя персонажа в чат — первый правильный "
                       "ответ побеждает!",
        "input_mode": INPUT_MODE,
        "duration_seconds": DURATION,
        "slowmode_seconds": SLOWMODE,
    }


def evaluate(config: dict[str, Any], action: dict[str, Any]
             ) -> dict[str, Any]:
    """Pure evaluator for a chat-message action.

    Returns validity/correctness/normalized key without timers, I/O,
    rewards or network calls. The shared engine remains responsible for
    deadline checks, atomic winner claims and settlement.
    """
    kind = str((action or {}).get("type") or
               (action or {}).get("kind") or "")
    if kind not in ("chat_message", "message", "text"):
        return {"valid": False, "correct": False,
                "normalized": "", "reason": "unsupported_action"}
    text = (action or {}).get("text")
    if not isinstance(text, str):
        return {"valid": False, "correct": False,
                "normalized": "", "reason": "missing_text"}
    norm = normalize(text)
    accepted = _norm_set(config.get("accepted") or [])
    correct = bool(norm) and norm in accepted
    return {"valid": True, "correct": correct, "normalized": norm,
            "reason": "correct" if correct else "incorrect"}


def correct(config: dict[str, Any], text: str) -> bool:
    return answer_matches(text, config.get("accepted") or [])


def reveal(config: dict[str, Any]) -> dict[str, Any]:
    """Post-game reveal payload; call only after settlement."""
    return {
        "answer": str(config.get("answer") or ""),
        "explanation": str(config.get("explanation") or ""),
        "franchise": str(config.get("franchise") or ""),
        "media_type": str(config.get("media_type") or ""),
    }


def game_spec() -> dict[str, Any]:
    """Versioned capability descriptor for the future foundation."""
    return {
        "contract_version": 1,
        "game_id": GAME,
        "title": TITLE,
        "category": "Кино / аниме / мультфильмы / игры",
        "duration_seconds": DURATION,
        "input_mode": INPUT_MODE,
        "phases": ("prepare", "public_payload", "chat_answers",
                   "first_correct", "reveal"),
        "difficulty_levels": DIFFICULTIES,
        "media_types": MEDIA_TYPES,
        "hint_types": HINT_TYPES,
        "deterministic": True,
        "scoring": {
            "mode": "first_correct_chat",
            "unlimited_attempts_until_deadline": True,
            "one_winner": True,
            "rewards_once": True,
        },
        "capabilities": {
            "chat_answers": True,
            "private_guess": False,
            "buttons": False,
            "memory_phases": False,
            "serial_moves": False,
            "media_assets": False,
            "event_rush_ready": True,
        },
        "content": {
            "catalog_path": "content/events/character_guess.json",
            "schema_version": SCHEMA_VERSION,
            "locale": LOCALE,
            "bundled_entries": len(catalog_entries()),
        },
    }


def active_text(config: dict[str, Any], reward_label: str,
                deadline: int, *, slowmode_applied: bool = False
                ) -> dict[str, Any]:
    "Presentation-only active card fields for standalone adapters."
    meta = "Ответов сколько угодно"
    if slowmode_applied:
        meta += " · Баяу режим: 5 сек."
    return {
        "title": f"🕵️ {TITLE}",
        "accent": 0x8E44AD,
        "task": public_question(config),
        "instruction": "Напиши имя персонажа в чат!",
        "reward": reward_label,
        "deadline": f"<t:{int(deadline)}:R>",
        "meta": meta,
    }


def final_text(config: dict[str, Any], winner_id: int | None,
               actual_reward: str = "",
               elapsed: float | None = None) -> dict[str, Any]:
    "Presentation-only final card fields for standalone adapters."
    rev = reveal(config)
    if winner_id is None:
        return {
            "title": TITLE,
            "status": "Время вышло — никто не угадал",
            "answer": rev["answer"],
            "explanation": rev["explanation"],
            "winner": None,
            "reward": "",
            "accent": 0x747F8D,
        }
    return {
        "title": "🏆 Победитель найден",
        "game": TITLE,
        "winner": f"<@{int(winner_id)}>",
        "answer": rev["answer"],
        "explanation": rev["explanation"],
        "reward": actual_reward,
        "elapsed": (f"{max(0, elapsed):.1f}".replace(".", ",") + " сек."
                    if elapsed is not None else ""),
        "accent": 0xF1C40F,
    }
