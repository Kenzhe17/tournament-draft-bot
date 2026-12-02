"""Discord AutoMod policy for Quiz Time.

Quiz Time creates its own keyword/regex AutoMod rule per round. The rule
must be isolated to the game channel by exempting every other messaging
surface (text/voice/forum channels; threads are covered via their parent
or explicit IDs). Discord AutoMod has no "include channel" — only exempt
lists, max 50 channels. If isolation cannot be proven, startup is refused.
"""

from __future__ import annotations

import re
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


def _answer_variants(answer: str) -> list[str]:
    """Return surface variants for one approved answer.

    Normalization handles case/ё/е/punctuation for scoring, but AutoMod
    sees raw text before scoring — so regexes must cover common
    orthographic variants: ё/е, hyphen/space, case-insensitive flag.
    """
    base = (answer or "").strip()
    if not base:
        return []
    variants = {base}
    if "ё" in base.lower():
        variants.add(base.lower().replace("ё", "е"))
        variants.add(base.lower().replace("е", "ё"))
    # space/hyphen flexibility is handled in regex builder, not here.
    return [v for v in variants if v]


def _pattern_for_answer(answer: str) -> str | None:
    """Build one safe regex for an answer phrase.

    - case-insensitive inline flag (?i)
    - word boundaries for single-token answers
    - flexible whitespace/hyphen between words
    - ё/е equivalence via char classes where cheap
    """
    variants = _answer_variants(answer)
    if not variants:
        return None
    # Choose shortest normalized surface to keep regex small.
    variants.sort(key=len)
    surface = variants[0]
    # Tokenize on whitespace/hyphens; join with [\s\-]+ to allow
    # "Санкт-Петербург" == "Санкт Петербург" == "санкт-петербург".
    parts = [p for p in re.split(r"[\s\-]+", surface) if p]
    if not parts:
        return None
    escaped_parts: list[str] = []
    for part in parts:
        # ё/е char-class expansion only for Russian answers; keep bounded.
        if "е" in part.lower() or "ё" in part.lower():
            buf = ""
            for ch in part:
                low = ch.lower()
                if low == "е" or low == "ё":
                    buf += "[еёЕЁ]"
                else:
                    buf += re.escape(ch)
            escaped_parts.append(buf)
        else:
            escaped_parts.append(re.escape(part))
    body = r"[\s\-]+".join(escaped_parts)
    # Rust regex (Discord AutoMod) has no look-around — use \b only.
    # Multi-word answers still get phrase boundaries via \b because the
    # pattern starts/ends on word characters after escaping.
    pattern = rf"(?i)\b{body}\b"
    if len(pattern) > MAX_REGEX_LENGTH:
        return None
    return pattern


def build_answer_patterns(answers: Iterable[str]) -> tuple[list[str], list[str], list[str]]:
    """Build AutoMod regex patterns + keyword fallback + rejections.

    Returns (regex_patterns, keyword_filter, rejected_answers).
    If regex cannot cover an answer safely, it is rejected — caller must
    not publish the question unless owner explicitly accepts reduced
    coverage.
    """
    regex: list[str] = []
    keywords: list[str] = []
    rejected: list[str] = []
    for ans in answers:
        pattern = _pattern_for_answer(ans)
        if pattern and len(regex) < MAX_REGEX_PATTERNS:
            regex.append(pattern)
            continue
        # Fallback: exact keyword (Discord matches substring; still safer
        # than nothing for short answers, but we keep it only when the
        # normalized answer is a single word and reasonably long).
        norm = normalize_answer(ans)
        if norm and " " not in norm and len(norm) >= 4 and len(keywords) < MAX_REGEX_PATTERNS:
            keywords.append(ans.strip())
        else:
            rejected.append(ans)
    return regex, keywords, rejected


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
