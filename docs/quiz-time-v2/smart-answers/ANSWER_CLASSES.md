# Answer Classes — per-class acceptance policy

Each `AcceptedAnswerSet` entry carries `answer_class`. Class is
assigned at compile time from the canonical answer + question type;
organizer can override in the Library editor (creates new revision).

Classes determine: which L2 equivalents are legal, which L4 typo
variants are legal, and which AutoMod pattern shape is used.

## 1. Class taxonomy

| Class | Detect signal | Examples |
|---|---|---|
| `number` | pure digits / numeric rule | `42`, `3,14`, `1945` |
| `number_word` | number word in RU/KZ/EN | `сорок два`, `қырық екі`, `forty two` |
| `date` | date-shaped or temporal answer | `09.05.1945`, `5 мая`, `D-Day` |
| `version` | `v`/`ver` prefix, dotted digits, game editions | `CS2`, `GTA V`, `iPhone 15`, `Windows 11` |
| `short_id` | ≤4 alnum chars, identifier-like | `F1`, `B2`, `7` |
| `proper_name` | capitalized multi/single token person/place/character | `Пушкин`, `Kazbek`, `Наруто` |
| `multi_element` | composite spec or ≥2 required tokens | `Санкт-Петербург`, `красный+синий` |
| `term` | domain term, franchise, acronym | `AutoMod`, `speedrun`, `KPI` |
| `free_text` | fallback — phrase answers | `Нота Ля`, `Высокий тон` |
| `negation_sensitive` | overlay: canonical or any alias contains negation | `не`, `no`, `without`, `без` |

`negation_sensitive` is an **overlay flag**, not exclusive — a
`multi_element` answer containing `не` gets both classes.

## 2. Per-class policy matrix

| Class | L2 equivalents allowed | L4 typo policy | AutoMod shape |
|---|---|---|---|
| `number` | digit↔word (RU/KZ/EN), leading zeros, `+` sign, thousands separators, ordinal forms (`5`→`пятый` only if unambiguous) | NONE — digits are exact; `1945`≠`1944`, `42`≠`420` | exact + boundary-guarded numeric alternation from NumericRule/`_num_variants` |
| `number_word` | same as `number` + word order for multiword numbers | NONE on digits; word variants only via explicit aliases | word-flex patterns (existing `_token_flex_body`) |
| `date` | format variants `09.05.1945`/`9.5.1945`/`1945-05-09`/`5 мая 1945` — all must be *enumerated*, never fuzzy | NONE | per-format literal patterns; budget-checked |
| `version` | edition suffix equivalence ONLY via explicit alias (`CS2`↔`Counter-Strike 2` pack-provided); `CS2`≠`CS:GO`, `iPhone 15`≠`iPhone 16`, `GTA V`≠`GTA IV` | NONE — version digits exact | literal; adjacent-digit guard `\b` already in `_wrap_pattern` |
| `short_id` | case variants only | NONE | literal, case-insensitive flag |
| `proper_name` | translit variants (RU↔LAT verified table), common short forms IF unambiguous | bounded: 1 edit for len≥7, 0 for len<7; vowel-harmony-safe | char-flex existing + translit alternation |
| `multi_element` | per-element equivalents; element order fixed (unless pack marks unordered) | per-element bounded; cross-element swaps NOT generated | composite pattern requires full sequence (existing `_composite_patterns`) |
| `term` | abbreviations/acronyms only if organizer-approved; community terms via L3 | bounded len≥8, 1 edit; never inside acronyms | literal + approved alternates |
| `free_text` | synonyms only via L3/L5-reviewed aliases | bounded: Damerau-Levenshtein distance ≤1 for len 7–12, ≤2 for len≥13 with vowel-preservation check; 0 for len<7 | per-alias char-flex |
| `negation_sensitive` | none extra | HARD OFF — any variant must preserve negation token exactly | negation token mandatory in pattern (see §3) |

## 3. Hard rejection rules (compile-time, fail-closed)

A generated variant is REJECTED (recorded with reason, never
silently dropped into patterns) when:

1. It collides with a different accepted answer of the SAME question
   (alias `X` variant equals canonical `Y` → ambiguous).
2. It collides with a *rejected/wrong* answer or another question's
   accepted answer in the same pack (cross-question leakage).
3. For `version`/`number`/`short_id`: variant changes any digit.
4. For `negation_sensitive`: variant drops/alters the negation token
   or adds one.
5. Variant length < 3 chars after normalization (AutoMod noise).
6. Variant would exceed per-question regex budget — compiler emits
   `coverage_budget_overflow` with the exact dropped candidates;
   question excluded unless organizer approves a reduced set.
7. Proper-name variant that is a known different entity (curated
   blocklist grows from TEST_MATRIX adversarial cases).

## 4. Worked examples

| Canonical | Class | Generated (L2) | Rejected (why) |
|---|---|---|---|
| `42` | number | `сорок два`, `сорокдва`, `forty two`, `cuarenta y dos`? — NO: EN+RU only by default | `420`, `42,0`? (`42.0` allowed numeric-equal, `420` rejected digit-change) |
| `CS2` | version | `counter strike 2`, `counter-strike 2` (L3-approved only) | `cs go`, `cs:go`, `csgo` — different product |
| `iPhone 15` | version | `iphone15`, `айфон 15` (L3) | `iphone 16`, `iphone 5` |
| `Наруто` | proper_name | `naruto`, `нарутто` (translit) | `sasuke`, `sakura` — different character |
| `не Кукрыниксы` | negation_sensitive | none auto | `кукрыниксы`, `не кукрниксы` (misspelled negation still contains `не`→ actually allowed if negation preserved? NO — typo inside non-negation part bounded, negation token exact) |
| `Санкт-Петербург` | multi_element | `санкт петербург`, `spb`? (L3 only — ambiguous: also Sankt-Peterburgburg) | `петербург` alone — missing required element |

## 5. Answer secrecy invariant

Generated aliases widen the *hidden* set, never the *visible* set:
- Aliases never appear in RenderPlan/question text (AnswerSpec
  already never enters RenderPlan — invariant preserved).
- Reveal phase shows canonical + original aliases only (L0/L3
  approved display set), NOT generated typo variants — showing
  `cso go` as "also accepted" would leak matcher internals and look
  broken. Display set = `display_aliases` field, subset of accepted.
