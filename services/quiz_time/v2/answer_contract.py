"""Quiz Time V2 — whole-message answer acceptance contract (wm-1).

PROPOSAL — NOT WIRED INTO RUNTIME. Both the engine matcher and the
AutoMod coverage compiler derive behaviour from the same versioned
acceptance representation defined here, so the two gates cannot
drift apart.

Contract ``answer-contract/wm-1``:

- Whole-message acceptance: the normalized message must EQUAL one of
  the answer's canonical forms — word form (tokens joined by single
  spaces) or compact form (all soft separators removed). No
  intervening words, no surrounding sentences, no subsequence.
- Every explicit source alias is preserved as an accepted form.
- Case-insensitive matching unless ``spec.case_sensitive`` (that path
  is already literal whole-message and is delegated unchanged).
- Safe punctuation/whitespace normalization: NFKC, casefold, ё→е,
  RU/KZ→LAT transliteration — identical to ``engine.normalize_answer``.
- Meaningful numeric/identifier punctuation is preserved: punctuation
  *between* alphanumerics where at least one neighbour is a digit
  (``2.0``, ``10:30``, ``covid-19``, ``1/2``) stays literal inside the
  canonical token, so ``2.0`` ≠ ``20`` ≠ ``2 0``.
- Kazakh semantics preserved: same ``_TRANSIT`` table; native-script,
  transliterated and mixed-script messages are all covered.
- Negation / enumeration / multiple-choice guesses are impossible by
  construction: any extra word changes the canonical key.
- Composite answers: only the FULL composite (all parts, original
  order, nothing else) is accepted.

AutoMod side: one anchored whole-message regex per accepted form
(``\\A…\\z``). Each canonical char becomes an *inverse-transliteration
class* — the set of raw characters that ``normalize_answer`` maps to
it (``p`` -> ``[pп]``, ``e`` -> ``[eеэё]``, ``i`` -> ``[iиі]`` …) —
so Cyrillic, Latin, Kazakh and per-token mixed scripts are covered by
a single body. Multi-char transliterations (``ж->zh``, ``щ->sch``)
add a native-surface alternative per affected token. Protected
punctuation is a hard literal class; soft separators are ``[\\W_]*``.
Residual misses (``ь``/``ъ`` deletions, multi-char translit mixes,
Unicode letters the engine strips) are measured by the corpus A/B —
never hidden.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from services.quiz_time import engine as _eng
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.automod import (
    MAX_REGEX_LENGTH,
    MAX_REGEX_PATTERNS,
    AnswerCoverageV2,
    RejectedAnswer,
    accepted_answer_keys,
)

CONTRACT_VERSION = "answer-contract/wm-1"

# Punctuation is *meaningful* only between two digits — decimals,
# versions, times, dates, ranges (``2.0``, ``10:30``, ``1/2``).
# Letter<->digit hyphens stay soft separators: «50-Cent» ==
# «50 cent» == «50cent», «Dota-2» == «Dota 2» — matching how users
# actually write identifiers and how the legacy engine behaved.
_PROT_PUNCT = frozenset(".,:;/\\_+-&#")
_DASH_FAMILY = "‐‑‒–—―−-－"
_PUNCT_CANON = {c: "-" for c in _DASH_FAMILY}
_PUNCT_CANON.update({"．": ".", "，": ",", "：": ":", "／": "/",
                     "＿": "_", "＋": "+", "＃": "#"})

_ALNUM_LAT = "0-9a-z"
_ALNUM_NATIVE = "0-9a-zа-яёқғұүңіә"

_WS_LAT = re.compile(r"[^0-9a-z\x00]+")
_WS_NATIVE = re.compile(r"[^0-9a-zа-яёқғұүңіә\x00]+")
_WS_LAT_CH = re.compile(r"[^0-9a-z\x00]")
_WS_NATIVE_CH = re.compile(r"[^0-9a-zа-яёқғұүңіә\x00]")

# Inverse transliteration: canonical (post-translit) char -> set of
# raw chars the engine maps to it. Latin/digit chars map to
# themselves; single-char _TRANSIT entries add their native source.
_INV_SRC: dict[str, set[str]] = {
    c: {c} for c in "0123456789abcdefghijklmnopqrstuvwxyz"}
for _n, _v in _eng._TRANSIT.items():
    if len(_v) == 1:
        _INV_SRC.setdefault(_v, set()).add(chr(_n))

_INV_BODY: dict[str, str] = {}
for _c, _chars in _INV_SRC.items():
    if len(_chars) == 1:
        _INV_BODY[_c] = re.escape(next(iter(_chars)))
    else:
        _INV_BODY[_c] = "[" + "".join(
            re.escape(x) for x in sorted(_chars)) + "]"


def _protect_spans(s: str, *, native: bool
                   ) -> tuple[str, list[str]]:
    """Mark punct chars with a digit on BOTH sides, then replace each
    maximal run of ``alnum | marked-punct`` containing >=1 marked
    punct with a ``\\x00<i>\\x00`` index placeholder (digits+NUL
    survive the alnum strip). Returns ``(rewritten, canonical_spans)``.
    """
    ws_ch = _WS_NATIVE_CH if native else _WS_LAT_CH

    def _allowed(ch: str) -> bool:
        return ch != "\x00" and ws_ch.match(ch) is None

    n = len(s)
    marked = [False] * n
    for i, ch in enumerate(s):
        if (ch in _PROT_PUNCT and 0 < i < n - 1
                and "0" <= s[i - 1] <= "9"
                and "0" <= s[i + 1] <= "9"):
            marked[i] = True
    spans: list[str] = []
    out: list[str] = []
    pos = 0
    i = 0
    while i < n:
        if not (_allowed(s[i]) or marked[i]):
            i += 1
            continue
        j = i
        has_mark = False
        while j < n and (_allowed(s[j]) or marked[j]):
            has_mark = has_mark or marked[j]
            j += 1
        if has_mark:
            run = s[i:j]
            canon = "".join(
                _canon_punct(c) if c in _PROT_PUNCT else c
                for c in run)
            out.append(s[pos:i])
            out.append(f"\x00{len(spans)}\x00")
            spans.append(canon)
            pos = j
        i = j
    out.append(s[pos:])
    return "".join(out), spans


def _canon_punct(ch: str) -> str:
    return _PUNCT_CANON.get(ch, ch)


def contract_key(text: str, *, transliterate: bool = True) -> str:
    """Canonical whole-message word key under ``answer-contract/wm-1``."""
    wk, _ck = contract_keys(text, transliterate=transliterate)
    return wk


def contract_keys(text: str, *, transliterate: bool = True
                  ) -> tuple[str, str]:
    """``(word_key, compact_key)`` for ``text``.

    ``word_key``    — tokens joined by single spaces (soft punctuation
                      collapsed, protected spans kept intact).
    ``compact_key`` — all soft separators removed; protected punctuation
                      is retained, so ``2.0`` stays ``2.0`` while
                      ``new york`` collapses to ``newyork``.
    """
    if not text:
        return "", ""
    s = unicodedata.normalize("NFKC", text).strip().lower()
    s = s.replace("ё", "е").replace("\x00", "")
    if transliterate:
        s = s.translate(_eng._TRANSIT)
    native = not transliterate
    s, spans = _protect_spans(s, native=native)
    ws = _WS_NATIVE if native else _WS_LAT
    s = ws.sub(" ", s)
    tokens: list[str] = []
    for t in s.split():
        if t.startswith("\x00") and t.endswith("\x00"):
            try:
                tokens.append(spans[int(t[1:-1])])
                continue
            except (ValueError, IndexError):
                pass
        tokens.append(t)
    word = " ".join(tokens)
    compact = "".join(tokens)
    return word, compact


@dataclass(frozen=True)
class AcceptedForm:
    """One accepted answer string and its canonical keys."""

    source: str          # alias / composite display string
    word_key: str        # transliterated word key (canonical)
    compact_key: str


def accepted_forms(spec: C.AnswerSpec) -> tuple[AcceptedForm, ...]:
    """Versioned acceptance representation for ``spec``.

    ALIASES   — every non-empty alias, preserved verbatim.
    COMPOSITE — the full composite only: ``"".join(parts)`` and
                ``" ".join(parts)`` canonicalisations (both whole-
                message forms; partial composites are NOT accepted).
    Other kinds are not playable and yield no forms.
    """
    if spec is None or spec.kind not in C.PLAYABLE_ANSWER_KINDS:
        return ()
    out: list[AcceptedForm] = []
    seen: set[tuple[str, str]] = set()

    def _add(source: str) -> None:
        wk, ck = contract_keys(source)
        if not wk or (wk, ck) in seen:
            return
        seen.add((wk, ck))
        out.append(AcceptedForm(source=source, word_key=wk,
                                compact_key=ck))

    if spec.kind == C.AnswerKind.COMPOSITE:
        parts = [str(p).strip() for p in spec.composite
                 if str(p).strip()]
        if parts:
            _add("".join(parts))
            if len(parts) > 1:
                _add(" ".join(parts))
        return tuple(out)
    for alias in spec.aliases:
        a = str(alias).strip()
        if a:
            _add(a)
    return tuple(out)


def contract_match(spec: C.AnswerSpec, text: str) -> str | None:
    """Engine-side matcher under wm-1: whole-message equality only.

    Returns the matched ``source`` string (same convention as
    ``engine.answer_matches``) or None. ``case_sensitive`` specs keep
    the existing literal ``strip() == alias`` semantics.
    """
    if not text or spec is None:
        return None
    if spec.case_sensitive:
        t = text.strip()
        for a in spec.aliases:
            if t == a:
                return a
        if spec.kind == C.AnswerKind.COMPOSITE:
            joined = "".join(spec.composite).strip()
            if t == joined:
                return joined
        return None
    wk, ck = contract_keys(text)
    if not wk:
        return None
    for form in accepted_forms(spec):
        if wk == form.word_key or ck == form.compact_key:
            return form.source
    return None


# ------------------------------------------------------------- AutoMod


def _punct_class_body(ch: str) -> str:
    """Literal class for protected punctuation — covers NFKC/compat
    variants (dash family, fullwidth forms). Hard boundary: no
    separator may appear inside it (the canonical key agrees)."""
    variants = [ch]
    for v, canon in _PUNCT_CANON.items():
        if canon == ch:
            variants.append(v)
    if ch == "-":
        variants = list(dict.fromkeys(list(_DASH_FAMILY) + ["-"]))
    cls = "".join(re.escape(v) for v in variants)
    return f"[{cls}]"


def _translit_of(ch: str) -> str | None:
    """Canonical output of one native char: _TRANSIT value, identity
    for latin/digit, '' for deletable ь/ъ, None for non-alnum."""
    v = _eng._TRANSIT.get(ord(ch))
    if v is not None:
        return v
    return ch if ch.isalnum() else None


def _segment_bodies(native_tok: str) -> list[tuple[bool, str]]:
    """Per-char segment bodies for one native token, aligned to the
    canonical (transliterated) form.

    Returns ``[(is_punct, body), ...]``.

    - latin/digit char        -> inverse-translit class (identity +
      every native that maps to it);
    - multi-char translit     -> ``(?:inv_seq|native_char)`` so BOTH
      «джа» (single ж) and «dzha»/«d z h a» match;
    - deletable ь/ъ           -> no segment (covered by the
      ``[\\W_ьъ]`` separator class);
    - protected punct         -> hard literal class.
    """
    segs: list[tuple[bool, str]] = []
    for ch in native_tok:
        if not ch.isalnum():
            segs.append((True, _punct_class_body(ch)))
            continue
        canon = _translit_of(ch)
        if canon is None or canon == "":
            continue  # deletable — separator class covers it
        if len(canon) == 1:
            segs.append((False, _INV_BODY.get(canon,
                                              re.escape(canon))))
        else:
            inv_seq = r"[\W_ьъ]*".join(
                _INV_BODY.get(c, re.escape(c)) for c in canon)
            segs.append((False, f"(?:{inv_seq}|{re.escape(ch)})"))
    return segs


def _join_segments(segs: list[tuple[bool, str]]) -> str:
    """Join segment bodies: ``[\\W_ьъ]*`` between consecutive alnum
    segments, nothing around protected punctuation (hard boundary —
    the canonical key treats it the same way)."""
    out = ""
    prev_alnum = False
    for is_punct, body in segs:
        if is_punct:
            out += body
            prev_alnum = False
        else:
            if prev_alnum:
                out += r"[\W_ьъ]*"
            out += body
            prev_alnum = True
    return out


def _form_pattern(form: AcceptedForm) -> str | None:
    """Anchored whole-message regex for one accepted form.

    Built from the source's NATIVE tokenisation (segment-aligned to
    canonical), so native/Latin/Kazakh/mixed scripts share one body.
    Tokens joined by ``[\\W_ьъ]*`` — covers word and compact keys.
    """
    nwk, _ = contract_keys(form.source, transliterate=False)
    ntoks = nwk.split()
    if not ntoks:
        return None
    bodies: list[str] = []
    for nt in ntoks:
        segs = _segment_bodies(nt)
        if not segs:
            return None
        bodies.append(_join_segments(segs))
    body = r"[\W_ьъ]*".join(bodies)
    pat = rf"(?i)\A[\W_ьъ]*{body}[\W_ьъ]*\z"
    return pat if len(pat) <= MAX_REGEX_LENGTH else None


def contract_coverage(spec: C.AnswerSpec) -> AnswerCoverageV2:
    """AutoMod coverage under wm-1 — same shape as ``build_answer_coverage``.

    One anchored pattern per accepted form; any form that cannot be
    expressed within Discord limits rejects the whole spec
    (fail-closed), exactly like the deployed builder.
    """
    patterns: list[str] = []
    by_answer: dict[str, list[str]] = {}
    rejected: list[RejectedAnswer] = []
    forms = accepted_forms(spec)
    if not forms:
        rejected.append(RejectedAnswer("<spec>", "no_accepted_forms"))
        return AnswerCoverageV2(patterns=[], by_answer={},
                                rejected=rejected)
    keys = accepted_answer_keys(spec)
    seen_pats: set[str] = set()

    def _emit(pat: str | None, source: str, key: str,
              rejected: list[RejectedAnswer]) -> None:
        if pat is None:
            rejected.append(RejectedAnswer(source,
                                           "wm_pattern_too_long"))
            return
        k = pat.casefold() if pat.startswith("(?i)") else pat
        if k not in seen_pats:
            seen_pats.add(k)
            patterns.append(pat)
        by_answer.setdefault(key, []).append(pat)

    if spec.case_sensitive:
        # Literal whole-message — identical to the deployed
        # case-sensitive path. Engine accepts aliases VERBATIM (raw,
        # unstripped, case-distinct) and "".join(composite) raw.
        if spec.kind == C.AnswerKind.COMPOSITE:
            items = [("".join(str(p) for p in spec.composite),
                      keys[0] if keys else "")]
        else:
            items = [(str(a), str(a)) for a in spec.aliases
                     if str(a)]
        for lit, key in items:
            pat = (rf"\A\s*{re.escape(lit)}\s*\z"
                   if lit and len(lit) + 12 <= MAX_REGEX_LENGTH
                   else None)
            _emit(pat, lit, key, rejected)
    else:
        if spec.kind == C.AnswerKind.COMPOSITE:
            key_of = {f.source: (keys[0] if keys else f.source)
                      for f in forms}
        else:
            key_of = {f.source: f.source for f in forms}
        for form in forms:
            _emit(_form_pattern(form), form.source,
                  key_of.get(form.source, form.source), rejected)
    if len(patterns) > MAX_REGEX_PATTERNS:
        return AnswerCoverageV2(
            patterns=[], by_answer={},
            rejected=rejected + [RejectedAnswer(
                "<budget>", f"too_many_patterns:{len(patterns)}")])
    if rejected or not patterns:
        return AnswerCoverageV2(patterns=patterns, by_answer=by_answer,
                                rejected=rejected)
    return AnswerCoverageV2(patterns=patterns, by_answer=by_answer,
                            rejected=rejected)
