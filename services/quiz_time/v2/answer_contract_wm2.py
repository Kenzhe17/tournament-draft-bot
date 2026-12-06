"""Quiz Time V2 — whole-message acceptance contract wm-2 (minimal).

PROPOSAL — NOT WIRED INTO RUNTIME. Supersedes the wm-1 evaluation:
drops universal inverse-transliteration char classes in favour of a
small set of *bounded, explicit transliteration variants*, and
compiles ONE versioned acceptance artifact — the exact regex
patterns plus the answer-key mapping — that serves BOTH the local
runtime matcher and Discord AutoMod. There is no independently
broader normalization matcher: acceptance IS the compiled pattern
set, so engine and AutoMod cannot drift.

Contract ``answer-contract/wm-2``:

- Whole-message matching only: ``\\A…\\z`` anchored patterns; no
  intervening words, surrounding sentences, negation, subsequence or
  multiple-answer guesses — impossible by construction.
- Every explicit source alias is preserved: the native-script variant
  is mandatory; transliteration/inverse variants are optional and may
  be omitted with diagnostics (never silently — see ``omitted``).
- Safe variants per alias (bounded):
    * native  — the alias verbatim (native script, case-folded);
    * translit— char-wise ``_TRANSIT`` mapping (preserves punctuation
      structure, unlike ``normalize_answer`` which would collapse
      meaningful punctuation);
    * inverse — ONLY for pure-Latin aliases whose every char has a
      single-char native preimage (``paris`` -> ``парис``); skipped
      with a diagnostic otherwise.
- Meaningful punctuation is literal: between two digits (``2.0``,
  ``1/2``, ``10:30``), leading/trailing numeric signs (``-42``,
  ``+42``), and ``+#&`` runs touching alphanumerics (``C++``, ``C#``,
  ``AT&T``). Everything else is a soft separator EXCEPT identifier
  chars (``_`` included): they can never be absorbed into gaps, so
  ``ATT`` != ``AT&T`` and ``new york`` != ``new_york`` in both
  directions. Distinguishes ``-42``/``42``, ``C++``/``C``,
  ``C#``/``C``, ``2.0``/``20``, ``1/2``/``12``.
- ``case_sensitive`` specs keep literal ``\\A\\s*lit\\s*\\z`` patterns —
  identical to the deployed path.
- Kazakh semantics preserved via the same ``_TRANSIT`` table.

Regex subset: ``(?i)``, ``\\A``, ``\\z``, negated classes
(``[^\\w+#&\\-+.,:/]`` etc.), ``(?:…)``, ``\\s`` — all valid Rust
regex (Discord AutoMod) and Python ``re``
(``\\z`` -> ``\\Z`` at the Python boundary only). Residual
Discord-specific uncertainty: ``(?i)`` Unicode casefold edge cases
(e.g. U+0130) and ``\\z`` vs ``\\Z`` trailing-newline nuance — both
disclosed, neither observed to matter on single-line chat messages.
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from dataclasses import dataclass, field

from services.quiz_time import engine as _eng
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.automod import (
    MAX_REGEX_LENGTH,
    MAX_REGEX_PATTERNS,
    accepted_answer_keys,
)

CONTRACT_VERSION = "answer-contract/wm-2"

# ------------------------------------------------------- punctuation

# Punctuation that can be *meaningful* (literal) vs soft separator.
_PROT_PUNCT = frozenset(".,:;/\\_+-&#")
_SIGN_PUNCT = frozenset("-+")
_IDENT_PUNCT = frozenset("+#&")
_DASH_FAMILY = "‐‑‒–—―−-－"
_PUNCT_CANON = {c: "-" for c in _DASH_FAMILY}
_PUNCT_CANON.update({"．": ".", "，": ",", "：": ":", "／": "/",
                     "＿": "_", "＋": "+", "＃": "#", "＆": "&"})


def _canon_punct(ch: str) -> str:
    return _PUNCT_CANON.get(ch, ch)


def _meaningful_mask(s: str) -> set[int]:
    """Indices of punctuation chars that are meaningful (literal).

    Rules (evaluated on the NFKC/lowercased string):
    - between two ASCII digits            -> meaningful (2.0, 1/2);
    - ``-``/``+`` with a digit on the outer side and a non-alnum (or
      string edge) on the inner side    -> numeric sign (-42, +42);
    - maximal runs of ``+#&`` touching an alphanumeric -> identifier
      punctuation (C++, C#, AT&T).
    Everything else is a soft separator.
    """
    n = len(s)
    marked: set[int] = set()
    for i, ch in enumerate(s):
        if ch not in _PROT_PUNCT:
            continue
        left = s[i - 1] if i else ""
        right = s[i + 1] if i + 1 < n else ""
        ldig = "0" <= left <= "9"
        rdig = "0" <= right <= "9"
        lnum = left.isalnum()
        rnum = right.isalnum()
        if ldig and rdig or ch in _SIGN_PUNCT and (
                (rdig and not lnum) or (ldig and not rnum)) or ch in _IDENT_PUNCT and (lnum or rnum):
            marked.add(i)
    # Merge adjacent marked +#& into runs touching alnum — the per-char
    # rule above already marks each char adjacent to alnum; extend to
    # whole runs («C++»: second '+' has punct left, edge right).
    for i, ch in enumerate(s):
        if ch in _IDENT_PUNCT and i not in marked:
            # inside a marked run?
            j = i
            while j < n and s[j] in _IDENT_PUNCT:
                j += 1
            k = i - 1
            while k >= 0 and s[k] in _IDENT_PUNCT:
                k -= 1
            touches = (k >= 0 and s[k].isalnum()) or \
                      (j < n and s[j].isalnum())
            if touches:
                for x in range(k + 1, j):
                    marked.add(x)
    return marked


# ------------------------------------------------------- normalization

def _norm_base(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").strip().lower()
    return s.replace("ё", "е")


def _translit_raw(text: str) -> str:
    """Char-wise _TRANSIT mapping — preserves punctuation, case is
    folded later by _norm_base inside the pattern builder."""
    return "".join(
        _eng._TRANSIT.get(ord(c), c) for c in text or "")


# Deterministic inverse transliteration: canonical latin char ->
# primary native source (lowest codepoint — picks «е» over «э»,
# «а» over «ә», «у» over «ұ/ү», «и» over «і», «й» over «ы», «г» over
# «ғ», «н» over «ң», «қ» for q). Only single-char _TRANSIT entries;
# multi-char outputs (zh, sch, …) and unmapped letters (c, j, w, x)
# have no inverse.
_INV_PRIMARY: dict[str, str] = {}
_inv_src: dict[str, set[str]] = {}
for _n, _v in _eng._TRANSIT.items():
    if len(_v) == 1:
        _inv_src.setdefault(_v, set()).add(chr(_n))
for _v, _chars in _inv_src.items():
    _INV_PRIMARY[_v] = min(_chars)


def _inverse_variant(text: str) -> str | None:
    """Native-script variant of a pure-Latin alias, or None.

    Only produced when EVERY alphanumeric char has a single-char
    native preimage — partial inverses would create hybrid strings
    the engine does not accept (the compiled pattern IS the matcher,
    so an over-broad variant could score wrong answers).
    """
    out: list[str] = []
    for ch in text:
        if ch.isalnum():
            if ch in _INV_PRIMARY:
                out.append(_INV_PRIMARY[ch])
            elif "0" <= ch <= "9":
                out.append(ch)
            else:
                return None
        else:
            out.append(ch)
    return "".join(out)


def wm2_variants(source: str) -> tuple[str, ...]:
    """Bounded explicit variants for one accepted source string.

    Order: native, translit, inverse (latin-only, fully-mappable).
    Deduplicated; at most 3 variants per source.
    """
    base = _norm_base(source)
    variants = [base]
    # _TRANSIT keys are lowercase ordinals — normalize BEFORE
    # transliterating or uppercase natives never map.
    tr = _norm_base(_translit_raw(base))
    if tr != base:
        variants.append(tr)
    # Inverse only makes sense for latin-script aliases: detect by
    # absence of native alnum in the base form.
    if not any("а" <= c <= "я" or c in "ёёқғұүңіә" for c in base):
        inv_src = _inverse_variant(_norm_base(source))
        if inv_src and inv_src not in variants:
            variants.append(inv_src)
    return tuple(dict.fromkeys(variants))


# ------------------------------------------------------------- artifact

@dataclass(frozen=True)
class Wm2Pattern:
    regex: str
    key: str          # accepted_answer_keys entry
    variant: str      # which variant produced it (diagnostics)
    source: str = ""  # explicit source alias/composite string


@dataclass(frozen=True)
class Wm2Artifact:
    """Compiled acceptance artifact — the single representation used
    by BOTH the local matcher and Discord AutoMod."""

    version: str
    patterns: list[str]               # Discord-ready regexes (\z)
    by_answer: dict[str, list[str]]   # key -> its patterns
    meta: list[Wm2Pattern] = field(default_factory=list)
    omitted: list[tuple[str, str]] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    covered: tuple[str, ...] = ()  # sources with >=1 emitted pattern

    @property
    def playable(self) -> bool:
        return bool(self.patterns) and not self.rejected


# Separator classes — class-appropriate so meaningful punctuation in
# MESSAGES cannot be absorbed where the source has none:
#
#   digit<->digit : whitespace only        («42» rejects «4.2», «4-2»,
#                                          «4,2», «4_2»; accepts «4 2»)
#   punct atom involved : whitespace only  («- 42» ok; punctuation
#                                          structure of meaningful
#                                          marks is preserved)
#   other alnum pairs : soft punct EXCEPT identifier chars — space/
#       dash/dot variants work («New York» = «new-york» =
#       «new.york») while identifier punctuation cannot be absorbed
#       internally either («ATT» != «AT&T», «AB» != «A#B»,
#       «new york» != «new_york» — ``_`` is itself an identifier
#       char, so it is excluded with ``+#&``; disclosed narrowing)
#
# Edges forbid sign/identifier punctuation so it cannot be absorbed:
#   - always: ``+#&``, ``-``/``+``, dash family, fullwidth ``＋－＃＆``
#   - digit-edged tokens additionally: ``.,:/`` (lead) / ``,:/``
#     (trail — trailing ``.`` stays allowed for sentence ends),
#     plus fullwidth ``．，：／``
_WS_SEP = r"\s*"
# alnum<->alnum gaps (letter-letter AND letter-digit): any soft
# punctuation EXCEPT the identifier set ``+#&_`` — symmetric internal
# identifier collisions are rejected both directions («ATT» !=
# «AT&T», «AB» != «A#B», «50Cent» != «50#Cent», «new york» !=
# «new_york») while space/dash/dot variants («new york» =
# «new-york» = «new.york») keep working. ``_`` is a \w member
# (snake_case identifier char) so ``[^\w+#&]`` already excludes it
# together with ``+#&`` — one rule, no special case.
_ALNUM_SEP = r"[^\w+#&]*"

_EDGE_FORBID_BASE = "+#&-+" + _DASH_FAMILY + "＋－＃＆"
_EDGE_FORBID_LEAD_DIGIT = _EDGE_FORBID_BASE + ".,:/．，：／"
_EDGE_FORBID_TRAIL_DIGIT = _EDGE_FORBID_BASE + ",:/，：／"


def _edge_class(forbid: str) -> str:
    # Negated class: ``\\w`` plus the forbidden chars. Only ``-``
    # needs placement care (kept last so it stays literal); every
    # other forbid char is literal inside a class for both Python
    # ``re`` and Rust ``regex``.
    fs = [c for c in dict.fromkeys(forbid) if c != "-"]
    if "-" in forbid:
        fs.append("-")
    return "[^\\w" + "".join(fs) + "]*"


_EDGE_LEAD_DIGIT = _edge_class(_EDGE_FORBID_LEAD_DIGIT)
_EDGE_LEAD_OTHER = _edge_class(_EDGE_FORBID_BASE)
_EDGE_TRAIL_DIGIT = _edge_class(_EDGE_FORBID_TRAIL_DIGIT)
_EDGE_TRAIL_OTHER = _edge_class(_EDGE_FORBID_BASE)


def _char_body(ch: str) -> str:
    if ch in "еёЕЁ":
        return "[её]"
    return re.escape(ch)


def _punct_body(ch: str) -> str:
    canon = _canon_punct(ch)
    variants = [canon]
    for v, c in _PUNCT_CANON.items():
        if c == canon:
            variants.append(v)
    if canon == "-":
        variants = list(dict.fromkeys(
            list(_DASH_FAMILY) + ["-"]))
    cls = "".join(re.escape(v) for v in dict.fromkeys(variants))
    return f"[{cls}]"


def _variant_pattern(variant: str) -> str | None:
    """Anchored whole-message regex for one normalized variant.

    Atoms = alphanumerics + meaningful-punct chars; every other source
    char becomes a class-appropriate separator (see above). ``(?i)``
    case-folds literals; ``[её]`` guard keeps the native е/ё
    distinction the engine applies.
    """
    s = _norm_base(variant)
    if not s:
        return None
    marked = _meaningful_mask(s)
    atoms: list[tuple[str, str]] = []  # (class, char): d/l/p
    for i, ch in enumerate(s):
        if ch.isalnum():
            atoms.append(("d" if "0" <= ch <= "9" else "l", ch))
        elif i in marked:
            atoms.append(("p", ch))
    if not atoms:
        return None

    def _body(kind: str, ch: str) -> str:
        return _punct_body(ch) if kind == "p" else _char_body(ch)

    def _sep(lk: str, rk: str) -> str:
        if lk == "d" and rk == "d":
            return _WS_SEP
        if lk == "p" or rk == "p":
            return _WS_SEP
        return _ALNUM_SEP

    parts = [_body(*atoms[0])]
    for (lk, _), (rk, ch) in itertools.pairwise(atoms):
        parts.append(_sep(lk, rk))
        parts.append(_body(rk, ch))
    lead = _EDGE_LEAD_DIGIT if atoms[0][0] == "d" \
        else _EDGE_LEAD_OTHER
    trail = _EDGE_TRAIL_DIGIT if atoms[-1][0] == "d" \
        else _EDGE_TRAIL_OTHER
    pat = rf"(?i)\A{lead}{''.join(parts)}{trail}\z"
    return pat if len(pat) <= MAX_REGEX_LENGTH else None


def _literal_pattern(lit: str) -> str | None:
    lit = lit.strip()
    if not lit or len(lit) + 12 > MAX_REGEX_LENGTH:
        return None
    return rf"\A\s*{re.escape(lit)}\s*\z"


def _accepted_sources(spec: C.AnswerSpec) -> list[tuple[str, str]]:
    """(source_string, answer_key) pairs — same keys as
    ``accepted_answer_keys``."""
    keys = accepted_answer_keys(spec)
    if spec.kind == C.AnswerKind.COMPOSITE:
        parts = [str(p).strip() for p in spec.composite
                 if str(p).strip()]
        if not parts:
            return []
        key = keys[0] if keys else " + ".join(parts)
        return [("".join(parts), key), (" ".join(parts), key)] \
            if len(parts) > 1 else [("".join(parts), key)]
    return [(str(a), str(a)) for a in spec.aliases if str(a).strip()]


def compile_wm2(spec: C.AnswerSpec) -> Wm2Artifact:
    """Compile the wm-2 acceptance artifact for ``spec``.

    Mandatory: one pattern per explicit source alias (native variant
    preferred — it is the authored surface). Optional translit/inverse
    variants are added while the 10-pattern budget lasts; overflow is
    recorded in ``omitted`` with the variant name — source aliases are
    never silently dropped. ``case_sensitive`` -> literal patterns.
    """
    patterns: list[str] = []
    by_answer: dict[str, list[str]] = {}
    meta: list[Wm2Pattern] = []
    omitted: list[tuple[str, str]] = []
    rejected: list[str] = []
    seen: set[str] = set()
    covered: set[str] = set()

    def _key_of(pat: str) -> str:
        return pat.casefold() if pat.startswith("(?i)") else pat

    def _emit(pat: str | None, key: str, variant: str,
              source: str) -> bool:
        if pat is None:
            omitted.append((source, f"{variant}:pattern_too_long"))
            return False
        k = _key_of(pat)
        if k in seen:
            covered.add(source)
            return True
        if len(patterns) >= MAX_REGEX_PATTERNS:
            omitted.append((source, f"{variant}:pattern_budget"))
            return False
        seen.add(k)
        patterns.append(pat)
        by_answer.setdefault(key, []).append(pat)
        meta.append(Wm2Pattern(regex=pat, key=key, variant=variant,
                               source=source))
        covered.add(source)
        return True

    sources = _accepted_sources(spec)
    if not sources:
        rejected.append("no_accepted_sources")
        return Wm2Artifact(version=CONTRACT_VERSION, patterns=[],
                           by_answer={}, meta=meta, omitted=omitted,
                           rejected=rejected, covered=())

    if spec.case_sensitive:
        for src, key in sources:
            ok = _emit(_literal_pattern(src), key, "literal", src)
            if not ok and "literal_uncoverable" not in rejected:
                rejected.append("literal_uncoverable")
    else:
        # Pass 1 — mandatory native variant for EVERY source.
        pending: list[tuple[str, str, list[str]]] = []
        for src, key in sources:
            variants = wm2_variants(src)
            native = variants[0]
            ok = _emit(_variant_pattern(native), key,
                       "native", src)
            if not ok and "native_uncoverable" not in rejected:
                rejected.append("native_uncoverable")
            pending.append((src, key, list(variants[1:])))
        # Pass 2 — optional variants while budget remains.
        for src, key, opt in pending:
            for v in opt:
                kind = ("translit" if v == _norm_base(
                    _translit_raw(_norm_base(src))) else "inverse")
                _emit(_variant_pattern(v), key, kind, src)

    # Fail-closed source coverage: EVERY explicit source must have
    # >=1 emitted pattern. ``covered`` tracks emit success (incl.
    # dedup); anything missing rejects the whole spec — a playable
    # artifact with a silently dropped alias would leave a correct
    # answer unscorable.
    missing = [src for src, _ in sources if src not in covered]
    if missing and "source_alias_uncovered" not in rejected:
        rejected.append("source_alias_uncovered")

    if not patterns:
        rejected.append("no_patterns")
    return Wm2Artifact(version=CONTRACT_VERSION, patterns=patterns,
                       by_answer=by_answer, meta=meta,
                       omitted=omitted, rejected=rejected,
                       covered=tuple(sorted(covered)))


def wm2_match(artifact: Wm2Artifact, text: str) -> str | None:
    """Local runtime matcher — runs THE SAME compiled patterns as
    AutoMod (``\\z`` -> ``\\Z`` at the Python boundary only)."""
    if not text or not artifact.by_answer:
        return None
    for key, pats in artifact.by_answer.items():
        py = [p.replace("\\z", "\\Z") for p in pats]
        if any(re.search(p, text) for p in py):
            return key
    return None
