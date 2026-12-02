"""Discord AutoMod policy for Quiz Time.

Quiz Time creates its own keyword/regex AutoMod rule per round. The rule
must be isolated to the game channel by exempting every other messaging
surface (text/voice/forum channels; threads are covered via their parent
or explicit IDs). Discord AutoMod has no "include channel" — only exempt
lists, max 50 channels. If isolation cannot be proven, startup is refused.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from services.quiz_time.engine import normalize_answer

MAX_REGEX_PATTERNS = 10
MAX_REGEX_LENGTH = 260
MAX_EXEMPT_CHANNELS = 50
CUSTOM_MESSAGE = "Ответ скрыт. Если он правильный, очки будут начислены автоматически."


class AutoModPolicyError(Exception):
    """AutoMod cannot safely isolate the game channel."""


@dataclass(frozen=True)
class AutoModPlan:
    regex_patterns: list[str]
    keyword_filter: list[str]
    exempt_channel_ids: list[int]
    warnings: list[str]


def _escape_literal(text: str) -> str:
    # Rust regex (Discord) supports \b and non-capturing groups, but not
    # look-around/backreferences. Keep patterns conservative.
    return re.escape(text)


@dataclass(frozen=True)
class AnswerCoverage:
    """AutoMod regexes grouped by approved answer for fail-closed scoring."""

    patterns: list[str]
    by_answer: list[tuple[str, list[str]]]
    rejected: list[str]


def _tokens(text: str) -> list[str]:
    return [p for p in re.split(r"[\s\-]+", (text or "").strip()) if p]


def _escape_token(token: str) -> str:
    buf = ""
    for ch in token:
        if ch.lower() in {"е", "ё"}:
            buf += "[еёЕЁ]"
        else:
            buf += re.escape(ch)
    return buf


def _token_flex_body(text: str) -> str | None:
    """Word-level pattern: flexible whitespace/hyphen between tokens."""
    parts = [_escape_token(p) for p in _tokens(text)]
    parts = [p for p in parts if p]
    if not parts:
        return None
    return r"[\s\-]+".join(parts)


def _compact_alnum(text: str, *, transliterate: bool) -> str:
    if transliterate:
        norm = normalize_answer(text)
        return "".join(ch for ch in norm if ch.isalnum())
    s = unicodedata.normalize("NFC", text or "")
    return "".join(ch for ch in s if ch.isalnum())


def _char_flex_body(text: str, *, transliterate: bool) -> str | None:
    """Char-level pattern: optional separators between every alnum char.

    Covers spaced letters, hyphenated and compact forms (e.g. "п а р и ж",
    "париж", "п-а-р-и-ж") for both the original script and Latin translit.
    """
    compact = _compact_alnum(text, transliterate=transliterate)
    if not compact:
        return None
    pieces: list[str] = []
    for ch in compact:
        if ch.lower() in {"е", "ё"}:
            pieces.append("[еёЕЁ]")
        else:
            pieces.append(re.escape(ch))
    return r"[\s\-]*".join(pieces)


def _wrap_pattern(body: str) -> str | None:
    if not body:
        return None
    # Rust regex (Discord AutoMod) has no look-around — use \b only.
    pattern = rf"(?i)\b(?:{body})\b"
    if len(pattern) > MAX_REGEX_LENGTH:
        return None
    return pattern


def _coverage_for_answer(answer: str) -> list[str] | None:
    """Return the single safest AutoMod regex covering an answer.

    Prefers char-flex (surface + translit) which subsumes token-flex; falls
    back to narrower token-flex combinations when the compact form would
    exceed the Discord length cap. Returns None when nothing fits.
    """
    surface_char = _char_flex_body(answer, transliterate=False)
    translit_char = _char_flex_body(answer, transliterate=True)
    surface_token = _token_flex_body(answer)
    translit_token = _token_flex_body(normalize_answer(answer))
    combos: list[list[str | None]] = [
        [surface_char, translit_char],
        [surface_char, translit_token],
        [surface_token, translit_char],
        [surface_token, translit_token],
        [surface_char],
        [translit_char],
        [surface_token],
        [translit_token],
    ]
    for combo in combos:
        bodies: list[str] = []
        for body in combo:
            if body and body not in bodies:
                bodies.append(body)
        if not bodies:
            continue
        pattern = _wrap_pattern("|".join(bodies))
        if pattern:
            return [pattern]
    return None


def build_answer_coverage(answers: Iterable[str]) -> AnswerCoverage:
    """Compile AutoMod coverage for every approved answer.

    Fail-closed: if any accepted answer cannot be covered by a safe regex
    within the Discord rule budget, the whole question must be excluded —
    otherwise Python could score variants AutoMod never hid.
    """
    patterns: list[str] = []
    by_answer: list[tuple[str, list[str]]] = []
    rejected: list[str] = []
    for ans in answers:
        pats = _coverage_for_answer(ans)
        if not pats:
            rejected.append(ans)
            continue
        for p in pats:
            if p not in patterns:
                patterns.append(p)
        by_answer.append((ans, list(pats)))
    if rejected or len(patterns) > MAX_REGEX_PATTERNS:
        all_answers = list(dict.fromkeys([*rejected, *(a for a, _ in by_answer)]))
        return AnswerCoverage(patterns=[], by_answer=[], rejected=all_answers)
    return AnswerCoverage(patterns=patterns, by_answer=by_answer, rejected=rejected)


def content_matches_any(content: str, patterns: Iterable[str]) -> bool:
    """Best-effort Python check that raw content hits an AutoMod regex.

    Used as a second gate for regular players: a score is only recorded when
    the message both matches the answer matcher AND matches the exact regex
    Discord used to hide it. Python ``re`` approximates Rust regex; patterns
    are generated to stay inside the shared subset (no look-around/backrefs).
    """
    if not content or not patterns:
        return False
    for pattern in patterns:
        try:
            if re.search(pattern, content):
                return True
        except re.error:
            continue
    return False


def validate_patterns(patterns: list[str]) -> list[str]:
    """Sanity-check patterns before sending to Discord (Rust regex subset)."""
    problems: list[str] = []
    if len(patterns) > MAX_REGEX_PATTERNS:
        problems.append(f"too_many_patterns:{len(patterns)}")
    for p in patterns:
        if len(p) > MAX_REGEX_LENGTH:
            problems.append(f"pattern_too_long:{len(p)}")
        # Rust regex has no look-around/backrefs; we already avoid them,
        # but reject obvious unsafe constructs defensively.
        if any(tok in p for tok in ("(?<=", "(?<!", "(?=", "(?!", "\\1", "\\g<")):
            # Our builder emits (?<!\w)/(?!\w) — those ARE look-around and
            # Rust regex does NOT support them. Strip check: builder must
            # not produce them; treat as fatal.
            problems.append(f"unsupported_regex_construct:{p[:40]}")
    return problems


def compute_exempt_channels(guild_channel_ids: Iterable[int],
                            game_channel_id: int) -> list[int]:
    """Return channel IDs to exempt so the rule applies ONLY to game channel.

    Discord AutoMod exempt_channels = channels where rule does NOT run.
    ``guild_channel_ids`` must be the messaging surfaces that can trigger
    the rule (text/voice/forum + uncovered threads), not every guild
    channel. If exemptions exceed Discord's 50-channel cap, isolation is
    impossible.
    """
    others = [int(c) for c in guild_channel_ids if int(c) != int(game_channel_id)]
    if len(others) > MAX_EXEMPT_CHANNELS:
        raise AutoModPolicyError(
            f"cannot_isolate_channel:need_{len(others)}_exemptions_max_{MAX_EXEMPT_CHANNELS}"
        )
    return others


def ensure_isolation_possible(guild_channel_count: int,
                              game_channel_id: int | None = None) -> None:
    """Fast pre-check before creating a rule."""
    # guild_channel_count includes the game channel itself.
    others = max(0, int(guild_channel_count) - 1)
    if others > MAX_EXEMPT_CHANNELS:
        raise AutoModPolicyError(
            f"cannot_isolate_channel:need_{others}_exemptions_max_{MAX_EXEMPT_CHANNELS}"
        )


def is_admin_or_guild_manager(member: object) -> bool:
    """Discord AutoMod does not filter Administrator/Manage Guild — those
    answers must be handled via on_message admin path instead."""
    perms = getattr(member, "guild_permissions", None)
    if perms is None:
        return False
    return bool(getattr(perms, "administrator", False)
                or getattr(perms, "manage_guild", False))
