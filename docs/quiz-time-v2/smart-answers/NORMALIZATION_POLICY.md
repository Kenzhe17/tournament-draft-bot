# Normalization Policy — `norm/1`

Versioned, deterministic, total function:
`normalize(text, policy_version) -> NormalizedForm`.

A `NormalizedForm` is `{surface_key, compact_key, tokens[], script,
class_hints}` — the *key* used for dedup/equivalence, NOT the display
string. Original text is always preserved (L0 immutability).

## 1. Pipeline order (norm/1)

| Step | Operation | Rationale |
|---|---|---|
| N1 | `unicodedata.normalize("NFKC", text)` | Compatibility chars (ﬁ→fi, full-width→ASCII). NFC for storage already done at SIQ parse (`siq.py:133`). |
| N2 | `casefold()` (not lower) | Correct Unicode caseless matching (ß→ss etc.). Existing code uses `.lower()` — policy upgrade, flag-gated. |
| N3 | `ё`→`е`, `Ё`→`Е` | Russian ё/е equivalence — REQUIRED (live T5 proved need). Kazakh `і` stays distinct (it's a different letter, not a variant). |
| N4 | Whitespace: all `\s+`→single space, strip | Safe. |
| N5 | Punctuation policy — CLASS-DEPENDENT (see §3). Default for unclassified text: keep `:` `.` `-` `/` `+` as token-internal, collapse repeated, strip leading/trailing. | V1 `normalize_answer` strips ALL punctuation → destroys `CS:GO` (→`cs go`, recoverable) but also `1945.` and `v1.2` boundaries. |
| N6 | Script detection: `cyrillic | latin | kazakh_extended | digits | mixed`. Kazakh-specific letters (қғұүңіә) force `kazakh_extended`. | Drives transliteration tables and class guards. |
| N7 | Controlled hyphen: `‐‑‒–—―-` → `-`; `ё` handled N3. | Covers all dash codepoints players actually type. |
| N8 | Compact key: alnum-only projection of surface (per script set) — used ONLY for equality/dedup, never for matching into AutoMod. | |

## 2. What norm/1 explicitly does NOT do

- Does NOT remove spaces inside multi-word answers (V1 `_compact`
  exists for equality check only — keep that separation).
- Does NOT strip `:` `.` unconditionally (version/date/IP answers).
- Does NOT transliterate by default — transliteration is an L2
  *generated alias* with provenance, not a normalization.
- Does NOT fold Kazakh `і`↔`и` or `ү`↔`у` — distinct letters; only
  explicit L3 aliases may bridge them.
- Does NOT apply typo tolerance — that's L4, class-gated.
- Does NOT touch negation words (`не`, `no`, ``…) — they are
  semantic content, part of the answer class guard.

## 3. Punctuation classes

| Class | Examples | Policy |
|---|---|---|
| `version` | `v1.2`, `CS2`, `GTA V` | keep `.`, digits+letters adjacency; `v` prefix optional alias |
| `date` | `1945`, `09.05.1945`, `5 мая 1945` | keep `.`/`/` separators internally; numeric equivalence at L2 |
| `name_multi` | `Санкт-Петербург`, `Jean-Luc` | hyphen→space AND hyphen→compact both generated at L2; norm keeps `-` |
| `numeric` | `42`, `3,14`, `1 000` | `,`→`.` decimal, thin/nbsp space groups → L2 numeric canonical |
| `free_text` | everything else | strip edge punctuation, collapse inner repeats |

## 4. NormalizedForm contract

```python
@dataclass(frozen=True)
class NormalizedForm:
    norm_version: str          # "norm/1"
    surface: str               # display-preserving normalized text
    key: str                   # equality/dedup key
    compact: str               # alnum-only projection
    tokens: tuple[str, ...]
    script: Script
    answer_class_hint: str     # feeds ANSWER_CLASSES.md
```

Every alias in `AcceptedAnswerSet` stores `NormalizedForm` +
`provenance` (see ACCEPTANCE_CONTRACT.md). Two aliases with equal
`key` are the same accepted string — dedup at compile, count once
against the AutoMod budget.

## 5. Migration note

V1 `normalize_answer` stays for V1 sessions untouched. V2 smart
compile uses norm/1; the engine matcher for V2 admin path switches
to norm/1 keys behind `ACCEPTANCE_SPEC_VERSION`. V2's current
`answer_matches`/`match_answer_spec` semantics (whole-message or
short-context phrase) are preserved — normalization only widens
*which strings count as the same alias*, never *where* a match is
allowed.
