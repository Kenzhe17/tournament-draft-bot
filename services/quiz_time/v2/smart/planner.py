"""Smart Answers — deterministic coverage budget planner (P1).

Alias count != regex count (amendment D): each accepted alias
compiles to required SURFACES — alternative spellings/scripts that
must EACH be hidden (e.g. «Москва» needs both the Cyrillic flex
body and the «moskva» transliteration body). Surfaces of one alias
may be covered by DIFFERENT patterns jointly (owner P1 rule) — an
alias is covered iff every one of its surfaces lands in some
pattern.

Edge policies (P0 — punctuation safety): the old universal
``[^\\w]*`` wrapper let «C++» match «C», «42%» match «42», «+42»
match «42». Every pattern now uses a class-specific edge set:

- ``sentence`` (free text / names / phrases): edges tolerate
  whitespace and sentence punctuation ``!?,.;:'"()[]{}«»…`` but
  NEVER operator/identifier characters ``+ - # % @ & = ~ ^ | \\ /
  * < > $ `` `` ``. «Minecraft!»/«Minecraft?» pass; «C++», «C#»,
  «42%» can never leak through the edge.
- ``strict`` (number / version / date / short id / negation): the
  prefix additionally excludes ``.``, ``,``, ``+``, ``-`` so
  «.42»/«+42»/«-42»/«,42» cannot alias «42»; the suffix still
  tolerates trailing ``.``,`,`` — digits after them still fail
  because ``\\w`` blocks.
- ``exact`` (case_sensitive AnswerSpec): whitespace edges only —
  mirrors the engine's ``content.strip() == alias`` contract.

Deterministic: items sorted by descending surface size (text
tiebreak), first-fit into the shortest resulting same-policy group;
new groups allowed while total patterns (groups + ready) fit the
budget. Nothing is truncated: unplaceable surfaces/aliases are
reported ``uncovered`` — the caller fails closed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

MAX_REGEX_PATTERNS = 10
MAX_REGEX_LENGTH = 260

# Characters that may NEVER appear at a whole-message edge: they
# extend identifiers (C++, C#), numbers (42%, +42, -42) or carry
# operator meaning. ``_`` and alphanumerics are already excluded
# via ``\\w``.
_EDGE_BAD = "+-#%@&=~^|\\/*<>$`"
# sentence edges: everything except \\w and _EDGE_BAD — allows
# whitespace, . , ! ? ; : quotes brackets «» …
_SENT_EDGE = "[^\\w" + _EDGE_BAD.replace("-", "\\-") + "]"
# strict prefix: additionally excludes . , so ".42"/",42" can't
# reach the body; strict suffix keeps . , ("42." is still 42).
_STRICT_PRE_BAD = ".," + _EDGE_BAD
_STRICT_PRE = "[^\\w" + _STRICT_PRE_BAD.replace("-", "\\-") + "]"
_STRICT_SUF = _SENT_EDGE


def _edge_pair(edge: str) -> tuple[str, str]:
    if edge == "strict":
        return _STRICT_PRE + "*", _STRICT_SUF + "*"
    if edge == "exact":
        return r"\s*", r"\s*"
    return _SENT_EDGE + "*", _SENT_EDGE + "*"


@dataclass(frozen=True)
class CoverageItem:
    """One accepted alias's coverage requirements.

    ``bodies`` — regex bodies, each a REQUIRED surface (may split
    across patterns). ``ready`` — complete whole-message patterns
    that each consume one budget slot. ``edge`` — edge policy for
    generated bodies.
    """
    text: str
    bodies: list[str] = field(default_factory=list)
    ready: list[str] = field(default_factory=list)
    edge: str = "sentence"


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
    # alias text -> tuple of pattern indices covering ALL its
    # surfaces (only fully covered aliases appear).
    by_alias: dict[str, tuple[int, ...]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.uncovered


def _wrap(body: str, *, edge: str, case_sensitive: bool) -> str:
    pre, suf = _edge_pair(edge)
    if case_sensitive:
        return f"\\A{pre}(?:{body}){suf}\\z"
    return f"(?i)\\A{pre}(?:{body}){suf}\\z"


def _fits(bodies: list[str], *, edge: str,
          case_sensitive: bool, max_len: int) -> str | None:
    pat = _wrap("|".join(bodies), edge=edge,
                case_sensitive=case_sensitive)
    return pat if len(pat) <= max_len else None


def plan_coverage(items: list[CoverageItem], *,
                  case_sensitive: bool = False,
                  budget: int = MAX_REGEX_PATTERNS,
                  max_len: int = MAX_REGEX_LENGTH) -> PlanResult:
    """Deterministic bounded packing (see module docstring)."""
    res = PlanResult()
    if not items:
        return res

    ordered = sorted(
        items,
        key=lambda it: (-sum(len(b) for b in it.bodies)
                        - 3 * len(it.ready), it.text))

    # group: {"edge": str, "bodies": list[str], "aliases": set[str]}
    groups: list[dict] = []
    placed: set[tuple[str, str]] = set()      # (edge, body)
    placed_in: dict[tuple[str, str], int] = {}  # (edge, body) -> gi
    alias_group_idx: dict[str, set[int]] = {}
    ready_seq: list[tuple[str, str]] = []     # (alias, pattern)
    uncovered: set[str] = set()
    slots = 0                                 # groups + ready used

    for it in ordered:
        bodies = list(dict.fromkeys(it.bodies))
        need = [b for b in bodies if (it.edge, b) not in placed]
        alias_ok = True
        for b in need:
            # first-fit: existing same-edge group giving shortest
            # resulting pattern.
            best_gi, best_len = -1, max_len + 1
            for gi, g in enumerate(groups):
                if g["edge"] != it.edge:
                    continue
                pat = _fits(g["bodies"] + [b], edge=it.edge,
                            case_sensitive=case_sensitive,
                            max_len=max_len)
                if pat is not None and len(pat) < best_len:
                    best_gi, best_len = gi, len(pat)
            if best_gi < 0:
                pat = _fits([b], edge=it.edge,
                            case_sensitive=case_sensitive,
                            max_len=max_len)
                if pat is not None and slots < budget:
                    groups.append({"edge": it.edge, "bodies": [],
                                   "aliases": set()})
                    best_gi = len(groups) - 1
                    slots += 1
                else:
                    alias_ok = False
                    break
            g = groups[best_gi]
            g["bodies"].append(b)
            g["aliases"].add(it.text)
            placed.add((it.edge, b))
            placed_in[(it.edge, b)] = best_gi
            alias_group_idx.setdefault(it.text, set()).add(best_gi)
        if alias_ok:
            for rp in it.ready:
                if slots < budget and len(rp) <= max_len:
                    ready_seq.append((it.text, rp))
                    slots += 1
                else:
                    alias_ok = False
        if not alias_ok:
            uncovered.add(it.text)

    # Emit: groups in creation order, then ready in placement order.
    # Track emitted index per group for by_alias.
    emitted: list[PlannedPattern] = []
    group_emit_idx: dict[int, int] = {}
    group_failed: set[int] = set()
    for gi, g in enumerate(groups):
        pat = _fits(g["bodies"], edge=g["edge"],
                    case_sensitive=case_sensitive, max_len=max_len)
        if pat is None:      # defensive: insertion checked fits
            group_failed.add(gi)
            for a in g["aliases"]:
                uncovered.add(a)
            continue
        group_emit_idx[gi] = len(emitted)
        emitted.append(PlannedPattern(
            pattern=pat, alias_keys=tuple(sorted(g["aliases"])),
            length=len(pat)))
    ready_emit_idx: dict[int, int] = {}
    for i, (a, rp) in enumerate(ready_seq):
        ready_emit_idx[i] = len(emitted)
        emitted.append(PlannedPattern(pattern=rp, alias_keys=(a,),
                                      length=len(rp)))

    # by_alias: alias -> sorted emitted indices covering ALL pieces.
    # Only aliases absent from `uncovered`.
    by_alias: dict[str, tuple[int, ...]] = {}
    ready_idx_of_alias: dict[str, list[int]] = {}
    for i, (a, _rp) in enumerate(ready_seq):
        ready_idx_of_alias.setdefault(a, []).append(ready_emit_idx[i])
    for it in ordered:
        if it.text in uncovered:
            continue
        idxs = set()
        for b in dict.fromkeys(it.bodies):
            gi = placed_in.get((it.edge, b))
            if gi is not None and gi in group_emit_idx:
                idxs.add(group_emit_idx[gi])
        idxs.update(ready_idx_of_alias.get(it.text, ()))
        # alias is covered iff EVERY body resolved to an emitted
        # group and every ready piece was placed.
        bodies_ok = all(
            (it.edge, b) in placed and
            placed_in.get((it.edge, b)) in group_emit_idx
            for b in dict.fromkeys(it.bodies))
        ready_ok = len(ready_idx_of_alias.get(it.text, ())) == \
            len(it.ready)
        if (it.bodies or it.ready) and bodies_ok and ready_ok:
            by_alias[it.text] = tuple(sorted(idxs))

    res.patterns = emitted
    res.uncovered = sorted(uncovered)
    res.groups_used = len(group_emit_idx)
    res.by_alias = by_alias
    return res


# Backwards-compatible thin wrapper for callers/tests that only have
# bodies (single edge policy).
def plan_bodies(bodies_per_alias: dict[str, list[str]], *,
                case_sensitive: bool = False,
                edge: str = "sentence",
                budget: int = MAX_REGEX_PATTERNS,
                max_len: int = MAX_REGEX_LENGTH) -> PlanResult:
    items = [CoverageItem(text=t, bodies=list(b), edge=edge)
             for t, b in sorted(bodies_per_alias.items())]
    return plan_coverage(items, case_sensitive=case_sensitive,
                         budget=budget, max_len=max_len)
