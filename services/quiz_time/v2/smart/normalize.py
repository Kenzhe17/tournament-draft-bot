"""Smart Answers — normalization policy ``norm/1``.

Implements docs/quiz-time-v2/smart-answers/NORMALIZATION_POLICY.md.
Pure deterministic functions; NO transliteration (that is an L2
generated alias with provenance), NO typo tolerance (L4, P2), NO
punctuation destruction beyond the class-aware rules below.

Consumers: smart/spec.py (alias keys), smart/equivalents.py,
shadow-diff reporting. Live scoring does NOT use this module in P0.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum

NORM_VERSION = "norm/1"

# Script detection sets.
_CYRILLIC = re.compile(r"[а-яёқғұүңіәА-ЯЁҚҒҰҮҢІӘ]")
_LATIN = re.compile(r"[a-zA-Z]")
_KZ_EXTRA = re.compile(r"[қғұүңіәҚҒҰҮҢІӘ]")
_DIGIT = re.compile(r"[0-9]")

# All dash codepoints players actually type -> ASCII '-'.
_DASHES = "‐‑‒–—―−﹣－"
_DASH_RE = re.compile("[" + re.escape(_DASHES) + "]")
_WS_RE = re.compile(r"\s+")
_EDGE_PUNCT_RE = re.compile(r"^[\s\"'«»“”‘’.,;:!?()\[\]{}<>*#_~`|/\\-]+|[\s\"'«»“”‘’.,;:!?()\[\]{}<>*#_~`|/\\-]+$")


class Script(str, Enum):
    CYRILLIC = "cyrillic"
    LATIN = "latin"
    KAZAKH_EXTENDED = "kazakh_extended"
    DIGITS = "digits"
    MIXED = "mixed"
    EMPTY = "empty"


@dataclass(frozen=True)
class NormalizedForm:
    """norm/1 output. ``key`` is the equality/dedup key; ``surface``
    preserves readable text; ``compact`` is the alnum projection used
    ONLY for equality checks, never for AutoMod matching."""

    norm_version: str
    surface: str
    key: str
    compact: str
    tokens: tuple[str, ...]
    script: Script
    punct_class: str  # version|date|name_multi|numeric|free_text


def _detect_script(text: str) -> Script:
    has_kz = bool(_KZ_EXTRA.search(text))
    has_cyr = bool(_CYRILLIC.search(text))
    has_lat = bool(_LATIN.search(text))
    has_dig = bool(_DIGIT.search(text))
    letters = sum(bool(x) for x in (has_kz or has_cyr, has_lat))
    if has_kz and not has_lat:
        return Script.KAZAKH_EXTENDED if not has_dig or letters == 1 \
            else Script.MIXED
    if has_cyr and not has_lat:
        return Script.CYRILLIC
    if has_lat and not (has_cyr or has_kz):
        return Script.LATIN if not has_dig or letters == 1 else Script.MIXED
    if not (has_cyr or has_lat or has_kz) and has_dig:
        return Script.DIGITS
    if not (has_cyr or has_lat or has_kz or has_dig):
        return Script.EMPTY
    return Script.MIXED


def _punct_class(surface: str) -> str:
    """Class-aware punctuation bucket (NORMALIZATION_POLICY §3)."""
    s = surface.strip()
    if not s:
        return "free_text"
    # date FIRST: requires TWO separators («09.05.1945») or a
    # 4-digit year group — «4.2» is numeric, not a date.
    if re.search(r"\d{1,2}[./\-]\d{1,2}[./\-]\d{2,4}", s) or \
            re.search(r"\d{4}[./\-]\d{1,2}[./\-]\d{1,2}", s):
        return "date"
    # version: v-prefix, dotted digits, edition letters
    if re.fullmatch(r"(?i)(v|ver|version)?\s*\d+(\.\d+)*\s*[a-z]?", s):
        return "version"
    if re.search(r"\d", s) and re.search(r"[а-яёa-z]", s, re.IGNORECASE):
        # numeric+word mixes («5 мая», «iPhone 15») — keep separators
        return "date" if re.search(r"(январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр|january|february|march|april|may|june|july|august|september|october|november|december|q[1-4])", s, re.IGNORECASE) else "version"
    if re.fullmatch(r"[\d\s.,+\-]+", s):
        return "numeric"
    if "-" in s and len(s.split()) <= 4:
        return "name_multi"
    return "free_text"


def normalize(text: str) -> NormalizedForm:
    """norm/1. Deterministic, total. Empty/None -> EMPTY form."""
    raw = text or ""
    # N1 NFKC, N2 casefold, N3 ё->е (Cyrillic only), N7 dashes.
    s = unicodedata.normalize("NFKC", raw).casefold()
    s = s.replace("ё", "е")
    s = _DASH_RE.sub("-", s)
    # N4 whitespace collapse.
    s = _WS_RE.sub(" ", s).strip()
    # N5 edge punctuation only — inner punctuation preserved for
    # version/date/name_multi classes; free_text inner repeats of
    # the SAME punct char collapse (!!! -> !).
    cls = _punct_class(s)
    if cls == "numeric":
        # Sign and decimal separators are SEMANTIC (amendment G:
        # -42 != 42, 4.2 != 42) — strip only quotes/brackets/space.
        s = s.strip(" \t\"'«»“”‘’()[]{}<>")
    else:
        # ALL non-numeric classes strip full edge punctuation —
        # trailing «!», «?», quotes are never semantic for version,
        # date or name_multi either («Dota 2!» == «Dota 2»).
        # Interior punctuation («Санкт-Петербург», «CS:GO», «1.2»)
        # is preserved by the class rules.
        s = _EDGE_PUNCT_RE.sub("", s)
        if cls == "free_text":
            s = re.sub(r"([!?,;])\1+", r"\1", s)
        s = _WS_RE.sub(" ", s).strip()
    # N8 keys.
    tokens = tuple(t for t in s.split(" ") if t)
    compact = "".join(
        ch for ch in s if ch.isalnum())
    key = s  # surface IS the key after norm/1 (already folded)
    return NormalizedForm(
        norm_version=NORM_VERSION, surface=s, key=key,
        compact=compact, tokens=tokens,
        script=_detect_script(s), punct_class=cls)


def same_answer(a: NormalizedForm | str, b: NormalizedForm | str) -> bool:
    """Equality on norm keys; compact fallback for separator-only
    differences («санкт-петербург» vs «санкт петербург»)."""
    na = a if isinstance(a, NormalizedForm) else normalize(a)
    nb = b if isinstance(b, NormalizedForm) else normalize(b)
    if na.key == nb.key:
        return True
    return bool(na.compact) and na.compact == nb.compact
