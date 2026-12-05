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

# Punctuation candidates for protection — meaningful only when
# embedded in an alphanumeric run containing a digit.
_PROT_PUNCT = ".,:;/\\_+-&#"
_DASH_FAMILY = "‐‑‒–—―−-－"
_PUNCT_CANON = {c: "-" for c in _DASH_FAMILY}
_PUNCT_CANON.update({"．": ".", "，": ",", "：": ":", "／": "/",
                     "＿": "_", "＋": "+", "＃": "#"})

_ALNUM_LAT = "0-9a-z"
_ALNUM_NATIVE = "0-9a-zа-яёқғұүңіә"
# Protected span: alnum run joined by single punct chars. The match
# must contain a digit — letters-only hyphenation («санкт-петербург»)
# stays soft, only digit-bearing identifiers keep punctuation.
_PROT_RE_LAT = re.compile(r"[0-9a-z]+(?:[.,:/\\_+\-][0-9a-z]+)+")
_PROT_RE_NATIVE = re.compile(
    r"[0-9a-zа-яёқғұүңіә]+(?:[.,:/\\_+\-]"
    r"[0-9a-zа-яёқғұүңіә]+)+")

_WS_LAT = re.compile(r"[^0-9a-z\x00]+")
_WS_NATIVE = re.compile(r"[^0-9a-zа-яёқғұүңіә\x00]+")

# Natives whose transliteration is a multi-char sequence — the
# inverse-class body cannot produce them from one char, so tokens
# containing them also get a native-surface alternative.
# str.maketrans maps ordinals -> strings; normalise to chars.
_MULTI_NATIVES = frozenset(
    chr(n) for n, v in _eng._TRANSIT.items() if len(v) > 1)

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
    """Replace digit-bearing punctuated spans with ``\\x00<i>\\x00``
    index placeholders (digits+NUL survive the alnum strip); returns
    the rewritten string and the canonical span list."""
    rx = _PROT_RE_NATIVE if native else _PROT_RE_LAT
    spans: list[str] = []
    out: list[str] = []
    pos = 0
    for m in rx.finditer(s):
        span = m.group(0)
        if not any(c.isdigit() for c in span):
            continue
        canon = "".join(_canon_punct(c) if not c.isalnum() else c
                        for c in span)
        out.append(s[pos:m.start()])
        out.append(f"\x00{len(spans)}\x00")
        spans.append(canon)
        pos = m.end()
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


def _alnum_char_body_native(ch: str) -> str:
    """Regex body for a native-script alnum char (surface fallback)."""
    if ch in "еёЕЁ":
        return "[её]"
    return re.escape(ch)


def _token_body_walk(token: str, char_body) -> str:
    """Shared walker: alnum runs char-flexed with ``[\\W_]*``;
    protected punctuation is a hard literal class (no separator may
    appear inside it — the canonical key treats it as a boundary)."""
    parts: list[str] = []
    i, n = 0, len(token)
    while i < n:
        ch = token[i]
        if ch.isalnum():
            j = i
            while j < n and token[j].isalnum():
                j += 1
            run = token[i:j]
            parts.append(r"[\W_]*".join(char_body(c) for c in run))
            i = j
        else:
            variants = [ch]
            for v, canon in _PUNCT_CANON.items():
                if canon == ch:
                    variants.append(v)
            if ch == "-":
                variants = list(dict.fromkeys(
                    list(_DASH_FAMILY) + ["-"]))
            cls = "".join(re.escape(v) for v in variants)
            parts.append(f"[{cls}]")
            i += 1
    return "".join(parts)


def _inv_token_body(token: str) -> str:
    """Inverse-translit body: each canonical char -> class of raw
    chars the engine maps to it (covers native/Latin/Kazakh/mixed)."""
    return _token_body_walk(
        token, lambda c: _INV_BODY.get(c, re.escape(c)))


def _native_token_body(token: str) -> str:
    return _token_body_walk(token, _alnum_char_body_native)


def _form_pattern(form: AcceptedForm) -> str | None:
    """Anchored whole-message regex for one accepted form.

    Per canonical token: inverse-translit body, plus a native-surface
    alternative when the source's native key contains multi-char
    transliteration chars (``ж,ц,ч,ш,щ,ю,я``). Tokens joined by
    ``[\\W_]*`` — covers word and compact keys alike.
    """
    nwk, _ = contract_keys(form.source, transliterate=False)
    ntoks = nwk.split()
    ttoks = form.word_key.split()
    if not ttoks or len(ntoks) != len(ttoks):
        return None
    bodies: list[str] = []
    for tt, nt in zip(ttoks, ntoks):
        inv = _inv_token_body(tt)
        if any(c in _MULTI_NATIVES for c in nt):
            nat = _native_token_body(nt)
            bodies.append(inv if inv == nat else f"(?:{inv}|{nat})")
        else:
            bodies.append(inv)
    body = r"[\W_]*".join(bodies)
    pat = rf"(?i)\A[\W_]*{body}[\W_]*\z"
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
