"""Offline «География: страна или город» (geo_guess) event module.

Autonomous Session 08 implementation. No Discord/PG dependencies and no
shared-engine changes: this module is ready to be adapted by the approved
foundation contract. The bundled catalog is deliberately rights-gated —
entries without verified, licensed, EXIF-stripped media stay disabled, so
the game cannot accidentally run text-only or with unverified images.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

GAME = "geo_guess"
TITLE = "География: страна или город"
DURATION = 40
SLOWMODE = 5
LOCALE = "ru"
SCHEMA_VERSION = 1

MODES = ("country", "city")
MODE_LABELS = {"country": "страну", "city": "город"}
ANSWER_LEVEL_LABELS = {"country": "страна", "city": "город"}

DIFFICULTIES = ("easy", "medium", "hard")
DIFFICULTY_LABELS = {"easy": "Лёгкий", "medium": "Средний",
                     "hard": "Сложный"}

REGIONS = ("cis", "europe", "asia", "africa", "north_america",
           "south_america", "oceania")
REGION_LABELS = {
    "cis": "СНГ", "europe": "Европа", "asia": "Азия",
    "africa": "Африка", "north_america": "Северная Америка",
    "south_america": "Южная Америка", "oceania": "Океания",
}

# Current CIS members plus Georgia/Ukraine as post-Soviet region for
# gameplay balance; this is a content region, not a political claim.
CIS_CODES = {
    "AM", "AZ", "BY", "GE", "KZ", "KG", "MD", "RU", "TJ", "TM",
    "UA", "UZ",
}

MEDIA_MIMES = {"image/jpeg": "jpg", "image/png": "png",
               "image/webp": "webp"}
MEDIA_LICENSES = ("cc0", "public_domain", "cc_by", "cc_by_sa",
                  "owner_permission")
MEDIA_SUBJECTS = ("street", "nature", "architecture", "landmark",
                  "cityscape", "other")
MEDIA_ROOT = "content/events/assets/geo_guess"

MIN_CATALOG_ENTRIES = 150
MIN_PLACE_KEYS = 50
TARGET_CIS_ENTRIES = 30

CATALOG_PATH = (Path(__file__).resolve().parents[1]
                / "content" / "events" / "geo_guess.json")
ID_RE = re.compile(r"^geo_[a-f0-9]{16}$")
ASSET_ID_RE = re.compile(r"^geo_asset_[a-z0-9_]{4,80}$")
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")
UNSAFE_RE = re.compile(r"(<@|@everyone|@here|```)")
URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)

DASHES = str.maketrans({
    "-": " ", "–": " ", "—": " ", "‑": " ", "−": " ", "‐": " ",
    "_": " ",
})


def normalize(value: str) -> str:
    """NFKC + casefold, dash/underscore -> space, keep letters/digits.

    Cyrillic and Latin stay distinct (no transliteration); diacritics are
    preserved, so cross-script/localized answers must be explicit aliases.
    """
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFKC", value).casefold().strip()
    s = s.translate(DASHES)
    out = []
    for ch in s:
        if ch.isalnum():
            out.append(ch)
        elif ch.isspace():
            out.append(" ")
    return " ".join("".join(out).split())


def answer_matches(text: str, accepted: list[str] | tuple[str, ...]
                   ) -> bool:
    """Exact normalized equality only — no fuzzy/substring matching."""
    n = normalize(text)
    if not n:
        return False
    return any(n == normalize(a) for a in accepted)


def _safe_text(value: Any, lo: int, hi: int) -> str:
    if not isinstance(value, str):
        return ""
    s = value.strip()
    if not lo <= len(s) <= hi:
        return ""
    if UNSAFE_RE.search(s):
        return ""
    return s


def _norm_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    out = []
    for v in values:
        n = normalize(v)
        if n and n not in out:
            out.append(n)
    return out


def _contains_answer(hint: str, answer_norm: str,
                     alias_norms: list[str]) -> bool:
    """Public hint must not leak the answer/aliases.

    Short answers use token equality to avoid substring false positives;
    multi-word answers use phrase containment.
    """
    h = normalize(hint)
    if not h:
        return False
    tokens = set(h.split())
    for key in [answer_norm, *alias_norms]:
        if not key:
            continue
        if " " in key:
            if key in h:
                return True
        elif len(key) >= 4:
            if key in tokens or key in h.split():
                return True
        elif key in tokens:
            return True
    return False


def _validate_media(media: Any, tag: str, errors: list[str], *,
                    require_ready: bool) -> None:
    if media is None:
        if require_ready:
            errors.append(f"{tag}: enabled entry requires media")
        return
    if not isinstance(media, dict):
        errors.append(f"{tag}: media must be object or null")
        return
    asset_id = media.get("asset_id")
    if not isinstance(asset_id, str) or not ASSET_ID_RE.match(asset_id):
        errors.append(f"{tag}: invalid media.asset_id")
        asset_id = ""
    mime = media.get("mime")
    ext = MEDIA_MIMES.get(mime)
    if ext is None:
        errors.append(f"{tag}: invalid media.mime")
    path = media.get("path")
    expected = (f"{MEDIA_ROOT}/{asset_id}.{ext}"
                if asset_id and ext else "")
    if expected and path != expected:
        errors.append(f"{tag}: media.path must be {expected!r}")
    elif not expected and not isinstance(path, str):
        errors.append(f"{tag}: media.path must be str")
    elif isinstance(path, str) and (".." in path or path.startswith("/")
                                    or "http" in path.lower()):
        errors.append(f"{tag}: unsafe media.path")
    size = media.get("bytes")
    if not isinstance(size, int) or isinstance(size, bool) \
            or not 1 <= size <= 8_000_000:
        errors.append(f"{tag}: invalid media.bytes")
    if not isinstance(media.get("sha256"), str) \
            or not SHA256_RE.match(media.get("sha256")):
        errors.append(f"{tag}: invalid media.sha256")
    for dim in ("width", "height"):
        v = media.get(dim)
        if not isinstance(v, int) or isinstance(v, bool) \
                or not 1 <= v <= 20000:
            errors.append(f"{tag}: invalid media.{dim}")
    if media.get("license") not in MEDIA_LICENSES:
        errors.append(f"{tag}: invalid media.license")
    src = media.get("source_url")
    if not isinstance(src, str) or not URL_RE.match(src):
        errors.append(f"{tag}: invalid media.source_url")
    for field in ("attribution", "geolocation_source"):
        if not _safe_text(media.get(field), 1, 300):
            errors.append(f"{tag}: missing media.{field}")
    if media.get("subject") not in MEDIA_SUBJECTS:
        errors.append(f"{tag}: invalid media.subject")
    for flag in ("geolocation_verified", "rights_confirmed",
                 "exif_stripped", "requires_hint", "ambiguous"):
        if type(media.get(flag)) is not bool:
            errors.append(f"{tag}: media.{flag} must be bool")
    if require_ready:
        for flag in ("geolocation_verified", "rights_confirmed",
                     "exif_stripped"):
            if media.get(flag) is not True:
                errors.append(f"{tag}: enabled media requires "
                              f"{flag}=true")


def validate_catalog(data: Any) -> list[str]:
    """Structural validation. Returns list of errors ([] = valid).

    Global volume targets (150 places / >=50 countries-cities / CIS
    balance) are checked by ``target_status``/tests, not here, so small
    Control Center imports remain valid.
    """
    if not isinstance(data, dict):
        return ["catalog: object required"]
    errors: list[str] = []
    if data.get("game") != GAME or data.get("locale") != LOCALE \
            or data.get("schema_version") != SCHEMA_VERSION:
        errors.append("catalog: invalid game/locale/schema_version")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"]:
        errors.append("catalog: invalid content_version")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["catalog: entries must be list"]

    seen_ids: set[str] = set()
    seen_keys: dict[str, set[str]] = {m: set() for m in MODES}
    for i, e in enumerate(entries):
        tag = f"entries[{i}]"
        if not isinstance(e, dict):
            errors.append(tag + ": object required")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not ID_RE.match(eid):
            errors.append(tag + ": invalid id")
        elif eid in seen_ids:
            errors.append(tag + f": duplicate id {eid}")
        else:
            seen_ids.add(eid)
            tag = eid

        mode = e.get("mode")
        if mode not in MODES:
            errors.append(tag + ": invalid mode")
            mode = ""
        answer = _safe_text(e.get("answer"), 1, 120)
        if not answer:
            errors.append(tag + ": invalid answer")
        accepted = e.get("accepted")
        if not isinstance(accepted, list) or not 1 <= len(accepted) <= 30 \
                or any(not isinstance(a, str)
                       or not 1 <= len(a.strip()) <= 120
                       for a in accepted):
            errors.append(tag + ": invalid accepted")
            accepted_norms: list[str] = []
        else:
            accepted_norms = _norm_list(accepted)
            if len(accepted_norms) != len(accepted):
                errors.append(tag + ": duplicate accepted")
            if answer and accepted_norms \
                    and accepted_norms[0] != normalize(answer):
                errors.append(tag + ": accepted[0] must equal answer")
            for a in accepted:
                if isinstance(a, str) and UNSAFE_RE.search(a):
                    errors.append(tag + ": unsafe accepted")
                    break
        if answer and mode:
            keys = list(dict.fromkeys(
                [normalize(answer), *accepted_norms]))
            bucket = seen_keys[mode]
            for key in keys:
                if not key:
                    continue
                if key in bucket:
                    errors.append(tag + ": duplicate answer/alias "
                                  f"for mode {mode}: {key!r}")
                bucket.add(key)

        cc = e.get("country_code")
        if not isinstance(cc, str) or not COUNTRY_CODE_RE.match(cc):
            errors.append(tag + ": invalid country_code")
        region = e.get("region")
        if region not in REGIONS:
            errors.append(tag + ": invalid region")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(tag + ": invalid difficulty")
        if type(e.get("enabled")) is not bool:
            errors.append(tag + ": invalid enabled")
        status = e.get("media_status")
        if status not in ("ready", "missing", "pending", "rejected"):
            errors.append(tag + ": invalid media_status")
        enabled = e.get("enabled") is True
        if enabled and status != "ready":
            errors.append(tag + ": enabled entry requires "
                          "media_status='ready'")

        question = _safe_text(e.get("question"), 10, 300)
        if not question:
            errors.append(tag + ": invalid question")
        hint = e.get("hint", "")
        if hint is None:
            hint = ""
        if not isinstance(hint, str) or len(hint) > 300 \
                or UNSAFE_RE.search(hint):
            errors.append(tag + ": invalid hint")
        elif answer and _contains_answer(
                hint, normalize(answer), accepted_norms):
            errors.append(tag + ": hint contains answer/alias")
        if question and answer and _contains_answer(
                question, normalize(answer), accepted_norms):
            errors.append(tag + ": question contains answer/alias")

        expl = e.get("explanation")
        if expl is not None and (not isinstance(expl, str)
                                 or not 1 <= len(expl.strip()) <= 600
                                 or UNSAFE_RE.search(expl)):
            errors.append(tag + ": invalid explanation")
        refs = e.get("source_refs")
        if not isinstance(refs, list) or not refs \
                or any(not isinstance(r, str) or not r for r in refs):
            errors.append(tag + ": missing source_refs")
        if e.get("origin") not in ("original_adapted", "editorial"):
            errors.append(tag + ": invalid origin")
        if e.get("review_status") not in ("editorial_reviewed",
                                          "needs_review"):
            errors.append(tag + ": invalid review_status")

        media = e.get("media")
        _validate_media(media, tag, errors, require_ready=enabled)
        if enabled and media is not None:
            blob = normalize(
                f"{media.get('asset_id') or ''} {media.get('path') or ''}")
            for key in [normalize(answer), *accepted_norms]:
                if key and len(key) >= 4 and key in blob:
                    errors.append(tag + ": media filename leaks answer")
                    break
    return errors


@lru_cache(maxsize=1)
def load_catalog() -> dict:
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    errors = validate_catalog(data)
    if errors:
        raise ValueError("; ".join(errors[:20]))
    return data


def catalog_entries() -> list[dict[str, Any]]:
    return [dict(e) for e in load_catalog().get("entries") or []
            if isinstance(e, dict)]


def playable_entries() -> list[dict[str, Any]]:
    """Entries safe to show: enabled + media_status ready."""
    return [e for e in catalog_entries()
            if e.get("enabled") is True
            and e.get("media_status") == "ready"
            and isinstance(e.get("media"), dict)]


def bundled_entries() -> list[dict[str, Any]]:
    """All catalog entries for idempotent import (enabled flag kept)."""
    return catalog_entries()


def bundled_version() -> str:
    return str(load_catalog().get("content_version") or "")


def make_config(entry: dict[str, Any]) -> dict[str, Any]:
    """Freeze a selected catalog entry. Call only after durable PG
    reservation in the future foundation flow."""
    media = entry.get("media") if isinstance(entry.get("media"), dict) \
        else {}
    return {
        "answer_mode": "chat",
        "content_id": str(entry["id"]),
        "mode": str(entry["mode"]),
        "answer_level": str(entry["mode"]),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("region") or ""),
        "country_code": str(entry.get("country_code") or ""),
        "question": str(entry.get("question") or ""),
        "hint": str(entry.get("hint") or ""),
        "answer": str(entry["answer"]),
        "accepted": [str(a) for a in entry.get("accepted") or []],
        "explanation": str(entry.get("explanation") or ""),
        "media_asset_id": str(media.get("asset_id") or ""),
        "media_mime": str(media.get("mime") or ""),
        "media_subject": str(media.get("subject") or ""),
    }


def public_payload(config: dict[str, Any]) -> dict[str, Any]:
    """Public-safe payload for future GameSpec/Discord UI.

    Never exposes answer, aliases, explanation, source/license metadata,
    checksum, coordinates, EXIF, or country_code.
    """
    mode = str(config.get("mode") or config.get("answer_level") or "")
    return {
        "input_mode": "chat",
        "duration": DURATION,
        "answer_level": mode,
        "mode_label": MODE_LABELS.get(mode, mode),
        "prompt": str(config.get("question") or ""),
        "hint": str(config.get("hint") or ""),
        "media_asset_id": str(config.get("media_asset_id") or ""),
        "media_mime": str(config.get("media_mime") or ""),
        "media_subject": str(config.get("media_subject") or ""),
    }


def evaluate(config: dict[str, Any], action: Any) -> dict[str, Any]:
    """Pure answer evaluator for future GameSpec/Rush adaptation.

    Accepts a chat text string or ``{"text": ...}``/``{"answer": ...}``.
    Returns correctness/validity/normalized key without I/O, timers or
    rewards.
    """
    if isinstance(action, dict):
        text = action.get("text", action.get("answer", ""))
    else:
        text = action
    text = text if isinstance(text, str) else ""
    stripped = text.strip()
    valid = bool(stripped) and len(stripped) <= 120 \
        and not UNSAFE_RE.search(stripped) and "\n" not in stripped
    norm = normalize(text)
    accepted = config.get("accepted") or []
    correct = valid and answer_matches(text, accepted)
    return {
        "correct": bool(correct),
        "valid": bool(valid),
        "normalized": norm,
        "answer_level": str(config.get("mode")
                            or config.get("answer_level") or ""),
        "input_mode": "chat",
    }


def correct(config: dict[str, Any], text: str) -> bool:
    return answer_matches(text, config.get("accepted") or [])


def stable_id(mode: str, answer: str) -> str:
    return "geo_" + hashlib.sha256(
        f"{mode}|{normalize(answer)}".encode("utf-8")
    ).hexdigest()[:16]


def prompt_for_mode(mode: str) -> str:
    label = MODE_LABELS.get(mode, "место")
    return f"Угадайте {label} по фотографии места."


def public_question(config: dict[str, Any]) -> str:
    parts = [str(config.get("question") or prompt_for_mode(
        str(config.get("mode") or "")))]
    hint = str(config.get("hint") or "").strip()
    if hint:
        parts.append(f"Подсказка: {hint}")
    return "\n".join(parts)


def coverage(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Volume/balance report for acceptance checks."""
    by_mode = {m: 0 for m in MODES}
    by_region = {r: 0 for r in REGIONS}
    by_diff = {d: 0 for d in DIFFICULTIES}
    place_keys = set()
    countries = set()
    cities = set()
    cis = 0
    kz = 0
    enabled = playable = 0
    for e in entries:
        mode = str(e.get("mode") or "")
        if mode in by_mode:
            by_mode[mode] += 1
        region = str(e.get("region") or "")
        if region in by_region:
            by_region[region] += 1
        diff = str(e.get("difficulty") or "")
        if diff in by_diff:
            by_diff[diff] += 1
        key = f"{mode}|{normalize(str(e.get('answer') or ''))}"
        if key != "|":
            place_keys.add(key)
        cc = str(e.get("country_code") or "")
        if mode == "country":
            countries.add(cc)
        elif mode == "city":
            cities.add(cc)
        if cc in CIS_CODES:
            cis += 1
        if cc == "KZ":
            kz += 1
        if e.get("enabled") is True:
            enabled += 1
            if e.get("media_status") == "ready" \
                    and isinstance(e.get("media"), dict):
                playable += 1
    return {
        "total": len(entries), "place_keys": len(place_keys),
        "by_mode": by_mode, "by_region": by_region,
        "by_difficulty": by_diff,
        "distinct_countries": len(countries | cities),
        "cis_entries": cis, "kazakhstan_entries": kz,
        "enabled": enabled, "playable": playable,
    }


def target_status(entries: list[dict[str, Any]]) -> dict[str, Any]:
    cov = coverage(entries)
    checks = {
        "entries>=150": cov["total"] >= MIN_CATALOG_ENTRIES,
        "unique_places>=150": cov["place_keys"] >= MIN_CATALOG_ENTRIES,
        "countries_or_cities>=50":
            cov["distinct_countries"] >= MIN_PLACE_KEYS,
        "cis_represented": cov["cis_entries"] >= TARGET_CIS_ENTRIES,
        "kazakhstan_represented": cov["kazakhstan_entries"] >= 2,
        "modes_present": all(cov["by_mode"][m] > 0 for m in MODES),
        "difficulties_present": all(
            cov["by_difficulty"][d] > 0 for d in DIFFICULTIES),
    }
    return {"ok": all(checks.values()), "checks": checks,
            "coverage": cov}


def active_text(config: dict[str, Any], reward_label: str,
                deadline: int, *, slowmode_applied: bool = False
                ) -> dict[str, Any]:
    """Presentation only; never returns answers or private metadata."""
    mode = str(config.get("mode") or "")
    label = MODE_LABELS.get(mode, "место")
    out = {
        "title": "🌍 География",
        "accent": 0x2ECC71,
        "task": public_question(config),
        "answer_level": ANSWER_LEVEL_LABELS.get(mode, ""),
        "instruction": "Напиши ответ в чат — первый правильный побеждает!",
        "reward": reward_label,
        "deadline": f"<t:{int(deadline)}:R>",
        "media_asset_id": str(config.get("media_asset_id") or ""),
        "media_mime": str(config.get("media_mime") or ""),
        "meta": "Ответов сколько угодно"
                + (" · Баяу режим: 5 сек." if slowmode_applied else ""),
    }
    # Convenience aliases for adapters that expect prompt/task fields.
    out["prompt"] = out["task"]
    out["mode_label"] = label
    return out


def final_text(config: dict[str, Any], winner_id: int | None,
               actual_reward: str = "",
               elapsed: float | None = None) -> dict[str, Any]:
    """Presentation only. actual_reward must come from grant settlement."""
    answer = str(config.get("answer") or "")
    expl = str(config.get("explanation") or "")
    if winner_id is None:
        return {
            "title": TITLE, "status": "Время вышло — никто не угадал",
            "answer": answer, "explanation": expl, "winner": None,
            "reward": "", "accent": 0x747F8D,
        }
    return {
        "title": "🏆 Победитель найден", "game": TITLE,
        "winner": f"<@{int(winner_id)}>", "answer": answer,
        "explanation": expl, "reward": actual_reward,
        "elapsed": f"{max(0, elapsed):.1f}".replace(".", ",") + " сек."
        if elapsed is not None else "",
        "accent": 0xF1C40F,
    }
