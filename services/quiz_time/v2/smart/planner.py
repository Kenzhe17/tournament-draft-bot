"""Smart Answers — deterministic coverage budget planner (P1).

Alias count != regex count (amendment D): each accepted alias
compiles to a set of pattern BODIES (alternative surfaces — e.g.
original script OR transliteration — ALL of which must appear inside
its covering pattern's alternation). The planner packs aliases into
at most ``budget`` Discord regex patterns, each <= ``max_len``
chars, preserving matching semantics exactly: a grouped pattern
``(?:b1|b2|…)`` matches iff any body matches — identical to separate
patterns.

Deterministic: aliases processed in sorted-key order, first-fit
into the group yielding the shortest resulting pattern. Single
pass, no unbounded search. Never truncates: aliases that fit
nowhere are reported ``uncovered`` — caller fails closed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

MAX_REGEX_PATTERNS = 10
MAX_REGEX_LENGTH = 260

# Whole-message wrapper (P0.2): ``(?i)\A[^\w]*(?:BODY)[^\w]*\z``
# — edge punctuation/space tolerated; letters/digits/underscore can
# never leak in or out, so «не X», «X или Y», «142», «4.2» fail.
_WM_PREFIX = "(?i)\\A[^\\w]*(?:"
_WM_SUFFIX = ")[^\\w]*\\z"
_WM_PREFIX_CS = "\\A[^\\w]*(?:"


@dataclass(frozen=True)
class PlannedPattern:
    pattern: str
    alias_keys: tuple[str, ...]   # accepted texts this pattern hides
    length: int


@dataclass
class PlanResult:
    patterns: list[PlannedPattern] = field(default_factory=list)
    uncovered: list[str] = field(default_factory=list)
    groups_used: int = 0

    @property
    def ok(self) -> bool:
        return not self.uncovered


def _wrap(body: str, *, case_sensitive: bool) -> str:
    if case_sensitive:
        return f"{_WM_PREFIX_CS}{body})[^\\w]*\\z"
    return f"{_WM_PREFIX}{body}{_WM_SUFFIX}"


def _fits(bodies: list[str], *, case_sensitive: bool,
          max_len: int) -> str | None:
    pat = _wrap("|".join(bodies), case_sensitive=case_sensitive)
    return pat if len(pat) <= max_len else None


def plan_bodies(bodies_per_alias: dict[str, list[str]], *,
                case_sensitive: bool = False,
                budget: int = MAX_REGEX_PATTERNS,
                max_len: int = MAX_REGEX_LENGTH) -> PlanResult:
    """Greedy first-fit packing.

    ``bodies_per_alias``: accepted-alias text -> REQUIRED bodies.
    All bodies of one alias must land in the SAME group (they are
    alternative surfaces of the same answer; splitting would leave
    the alias partially covered -> treated as uncovered instead).
    """
    res = PlanResult()
    entries = sorted(bodies_per_alias.items(), key=lambda kv: kv[0])
    groups: list[list[str]] = []
    group_aliases: list[list[str]] = []

    for text, bodies in entries:
        if not bodies:
            res.uncovered.append(text)
            continue
        bodies = list(dict.fromkeys(bodies))  # stable dedupe
        placed = False
        # existing groups: first-fit, prefer shortest result
        best_gi, best_len = -1, max_len + 1
        for gi in range(len(groups)):
            trial = groups[gi] + bodies
            pat = _fits(trial, case_sensitive=case_sensitive,
                        max_len=max_len)
            if pat is not None and len(pat) < best_len:
                best_gi, best_len = gi, len(pat)
        if best_gi >= 0:
            groups[best_gi].extend(bodies)
            group_aliases[best_gi].append(text)
            placed = True
        elif len(groups) < budget:
            pat = _fits(bodies, case_sensitive=case_sensitive,
                        max_len=max_len)
            if pat is not None:
                groups.append(list(bodies))
                group_aliases.append([text])
                placed = True
        if not placed:
            res.uncovered.append(text)

    for gi, bodies in enumerate(groups):
        pat = _fits(bodies, case_sensitive=case_sensitive,
                    max_len=max_len)
        if pat is None:  # defensive: insertion checked already
            res.uncovered.extend(group_aliases[gi])
            continue
        res.patterns.append(PlannedPattern(
            pattern=pat, alias_keys=tuple(sorted(group_aliases[gi])),
            length=len(pat)))
    res.groups_used = len(res.patterns)
    return res
