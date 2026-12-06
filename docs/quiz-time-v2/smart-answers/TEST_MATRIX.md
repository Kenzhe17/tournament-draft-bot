# Test Matrix — Smart Answers 1.0

Target: ≥200 cases across the taxonomy below. Structure: each case =
`{input, canonical, expected: accept|reject, matched_alias?, layer?,
notes}`. Positive cases must verify WHICH alias matched (provenance);
negative cases are adversarial, not just random strings.

Harness: `tests/quiz_time_v2_smart/` — pure unit tests for
normalize/equivalents/typo/spec; integration tests replaying through
`build_answer_coverage` + `content_matches_any` +
`match_answer_spec` for engine↔AutoMod equivalence; live probes
P-A..P-O from AUTOMOD_COVERAGE.md for Discord-side truth.

## 1. Matrix taxonomy (target counts)

| Group | Cases | Coverage |
|---|---|---|
| G1 Unicode/normalization | 20 | NFKC (ﬁ, ①, full-width), casefold (ß, İ), combining marks, zero-width chars, emoji adjacency |
| G2 Cyrillic ё/е | 15 | `ёлка/елка`, `все/всё`, uppercase `Ё`, mixed `ЕлКа` |
| G3 RU number words | 20 | units..millions, `двадцать один`/`двадцать один` spacing, `полтора`, ordinal traps (`пятый` vs `5`) |
| G4 KZ number words + letters | 15 | `қырық екі`, `жиырма бес`, `ү/у`,`і/и` NON-equivalence (must NOT merge), `ң` handling |
| G5 EN equivalents | 15 | `forty two`, `one hundred`, hyphenated `twenty-one`, `a hundred` ambiguity → reject or L3-only |
| G6 Transliteration | 15 | `париж/paris`, `москва/moskva`, verified-table only; reject `parizh` if table says `paris`? — table-driven, document each |
| G7 Gaming terms | 15 | `CS2`, `GTA V/IV`, `Dota 2`, `WoW`, `LoL`, abbreviations, `csgo` rejection |
| G8 Anime/movies | 15 | `Наруто/Naruto`, `Матрица/The Matrix`, season/part traps (`Матрица 2`≠`Матрица`) |
| G9 Person names | 15 | `Пушкин/Pushkin`, surname-only ambiguity (two people same surname → reject unless L3), initials |
| G10 Acronyms/short IDs | 15 | `KPI`, `F1`, `B2`, `7`, `А-100` — zero typo tolerance, case rules |
| G11 Numbers/dates/versions | 20 | `42/420`, `1945/1944`, `09.05.1945` formats, `v1.2/v12`, `iPhone 15/16`, leading zeros, `3,14/3.14`, `1 000/1000` |
| G12 Typos (L4) | 20 | within-class bounds: `наруто/нарото` accept(len≥7,1edit); `кот/кит` reject; doubled letters, missing char, transposition |
| G13 Synonyms/semantic | 10 | ONLY via L3-approved aliases — `автомобиль/car` works iff organizer approved; unapproved synonym must REJECT |
| G14 Negation | 10 | `не X` vs `X`; `no X`; `без Y`; negation token must be exact; `не` inside longer word must not trigger |
| G15 Multi-element | 15 | `Санкт-Петербург` variants; missing element reject; order swap reject (unless unordered flag); composite partial reject |
| G16 Ambiguous aliases | 10 | alias equal to another question's canonical; alias that's substring of wrong answer; `мир` (world/peace) context |
| G17 Regex/escaping | 10 | answers containing `.[]()*+?{}\|^$` — `C++`, `F#`, `Node.js`, `Mr. Freeman` — patterns must escape; Rust-regex validity |
| G18 AutoMod capacity | 10 | 10-pattern budget, 260-char cap, alias-count overflow → `budget_overflow` verdict with exact dropped list |
| G19 Adversarial negatives | 20 | see §2 |
| G20 Provenance/fingerprint | 10 | spec immutability, fingerprint drift detection, display_aliases secrecy (L2/L4 never in reveal set) |

## 2. Adversarial negative corpus (mandatory)

```
GTA V        vs  GTA IV, GTA 5, GTA San Andreas
CS2          vs  CS:GO, CSGO, CS 2, Counter-Strike: Global Offensive
1945         vs  1944, 1945s, 11945
42           vs  420, 42.0? (numeric-equal ACCEPT), 142, 24
iPhone 15    vs  iPhone 16, iPhone SE, iphone 15 pro? (class policy:
              edition suffix = separate element → L3 only)
Наруто       vs  Naruto Shippuden? (part of same franchise — policy:
              canonical decides; if canonical=«Наруто» then
              «Наруто Шиппуден» is a DIFFERENT work → reject unless
              L3-approved), Sasuke, Sakura
Мир          vs  world/peace senses — context-bound
Сбер         vs  Sberbank variants — bank≠brand shorthand unless L3
красный+синий vs синий+красный (order), красный alone, синий alone
не Кукрыниксы vs Кукрыниксы, не кукрниксы (typo in non-negation ok?
              negation token exact, rest bounded-L4 → ACCEPT if class
              allows; document decision)
Dota 2       vs  Dota, DotA 2 (spacing/case ok), Dota Underlords
KPI          vs  kpi lowercase? (case policy per class), KPI
007         vs  7, double-o-seven? (reject — digit change class)
```

## 3. Equivalence harness requirements

For every accepted corpus entry:

1. `engine.match_answer_spec(message)` verdict.
2. `content_matches_any(message, compiled_patterns)` verdict.
3. Live-probe recorded verdict (where probe fixture exists).

Assert: engine-accept ⟹ automod-hide (Python approximation);
recorded live divergences → generator fix, never matcher weakening.

## 4. Coverage-miss regression

Replay the b1e73e0c session corpus (all scored + all missed
answers from channel history) through the new spec: previously
scored answers must still score via same-or-wider acceptance;
previously missed in-window answers («Нота Ля», «сорокдва» etc.)
must remain accepted (they were — via AutoMod; the miss was rule
deletion, not coverage).

## 5."Release gate checklist

- [ ] ≥200 cases green
- [ ] All §2 adversarial negatives reject with correct reason codes
- [ ] engine↔AutoMod equivalence 100% on corpus
- [ ] Zero regressions: TargetedE2E.siq compiles, all 6 questions
      playable, display_aliases unchanged for reveal
- [ ] `automod_coverage_miss` rate on staging packs ≤ baseline
- [ ] Live probes P-A..P-O documented in AUTOMOD_COVERAGE.md §3
