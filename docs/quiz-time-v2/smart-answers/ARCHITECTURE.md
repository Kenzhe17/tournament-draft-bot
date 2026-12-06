# Smart Answers 1.0 — Architecture

Status: DESIGN CONTRACT — owner review required before implementation.
Baseline: `integration/quiz-time-v2` @ `fb30f3e5` (post `710c4047`
composition fail-closed). No runtime changes in this deliverable.

Product objective: players must not need to reproduce the exact SIQ
wording. Accept equivalent, unambiguous answers while preserving
competitive fairness, answer secrecy and deterministic scoring.

## 0. Existing implementation audit (ground truth)

| Layer | Current state | File |
|---|---|---|
| L0 source | `AnswerSpec{kind, aliases, composite, choices, numeric, case_sensitive}` frozen dataclass; `aliases` from SIQ `<answer>` elements; `fingerprint` = sha of normalized Q+A | `services/quiz_time/v2/contracts.py:380`, `services/quiz_time/siq.py:256` |
| L1 normalize | V1 `normalize_answer`: NFKC→lower→ё→е→strip non-alnum to spaces→RU/KZ→LAT translit→compact. Aggressive: removes ALL punctuation incl. `:` `.` inside tokens (kills `CS:GO`→`cs go` handled, but also merges version dots). | `services/quiz_time/engine.py:82` |
| L2 equivalents | Numeric: `numeric_rule_values` enumerates min..max/step; `_num_variants` adds digit/word forms; translit variants via `transliterate` flag. No number-words table for KZ, no version-class handling. | `v2/automod.py:230-330` |
| L3 semantic aliases | NONE — only pack-provided aliases. | — |
| L4 typo tolerance | NONE by design (`alias_uncoverable`, strict literals). Char-flex `\s\-` separators only. | `v2/automod.py:167-230` |
| L5 AI | NONE. | — |
| Coverage→scoring | `build_answer_coverage(spec)` → `AnswerCoverageV2{patterns, by_answer, rejected}`; `playable` = patterns ∧ ¬rejected; fail-closed admission at every session start (`preflight.classify_admission`). | `v2/automod.py:376`, `v2/preflight.py` |
| Scoring path | Regular players score ONLY via real AutoMod block events (`on_automod_action` → `confirm_blocked` → settle). `on_message` feeds admins only + `automod_coverage_miss` shadow log. Admin path uses engine matcher (`match_answer_spec`). | `session.py`, `v2/gate.py` |
| V1 twin | `services/quiz_time/automod.py` `build_answer_coverage` — same contract, V1 question model. | `services/quiz_time/automod.py:145` |

Verified live (session `b1e73e0c`, 2026-12-05): 6/6 AutoMod-scored,
0 coverage misses, 0 confirm_blocked rejections, rules deleted at
round close only. This behavior is the regression floor — Smart
Answers must not weaken it.

## 1. Layer model

```
L0  Immutable SIQ source answers (canonical + original aliases)
L1  Safe normalization          → NormalizedForm (versioned)
L2  Deterministic equivalents   → generated alias candidates
L3  Question semantic aliases   → organizer/AI-assisted, reviewed
L4  Bounded typo variants       → class-gated, generated+validated
L5  Offline AI enrichment       → suggestions only, never runtime
        │
        ▼  AcceptedAnswerSet v1 (immutable, fingerprinted)
    ┌───┴────────────────────────────┐
    ▼                                ▼
AutoMod compiler              Answer Engine matcher
(regex budget, fail-closed)   (same spec, never re-interpreted)
```

Invariant: **one compiled acceptance spec feeds both consumers**.
AutoMod hides what the engine would score; the engine scores only
what AutoMod provably hid (`by_answer` second gate already enforces
this for AutoMod-sourced submissions; the same spec object is used
for admin `on_message` scoring).

## 2. Compilation pipeline (prepare-time, durable)

```
SIQ import → QuestionIR (AnswerSpec L0)
   → smart compile (NEW, prepare worker, same job as compositions)
       L1 normalize each accepted string
       L2 expand deterministic equivalents per AnswerClass
       L3 merge organizer-approved aliases (revision-scoped)
       L4 generate bounded typo variants per class policy
       L5 (offline job) propose candidates → organizer review queue
   → AcceptedAnswerSet v1 persisted in quiz_v2_revisions.acceptance
   → AutoMod coverage compile consumes AcceptedAnswerSet (superset
     of today's AnswerSpec aliases; AnswerSpec stays the L0 record)
   → admission: coverage.playable per question (existing fail-closed)
```

- Compile runs in the existing durable prepare worker (sequential,
  lease-bounded) — no new runtime hot path, no Discord calls.
- `AcceptedAnswerSet` is immutable per revision; sessions pin
  revision → spec (same guarantee as composition_manifest).
- `COMPOSITION_POLICY_VERSION` analogue: `ACCEPTANCE_SPEC_VERSION=1`;
  stale specs rejected like stale composition policies.

## 3. Runtime behavior (unchanged contract)

- AutoMod rule per round consumes compiled patterns — budget
  unchanged (≤10 regex × ≤260 chars, see AUTOMOD_COVERAGE.md).
- `on_automod_action` → confirm → score. `answer_source` gains
  `smart_alias` ONLY as provenance tag on the matched accepted key;
  the *mechanism* stays AutoMod-block-event scoring. No new scoring
  path, no on_message scoring for regular players.
- Admin `on_message` path uses the same `AcceptedAnswerSet` via the
  engine matcher — identical acceptance, wider net only where
  AutoMod provably covers it.
- `automod_coverage_miss` shadow log remains the detector for
  uncovered variants → feeds L5 suggestion corpus.

## 4. File ownership (proposed)

| Path | Owner | Contents |
|---|---|---|
| `services/quiz_time/v2/smart/__init__.py` | Agent 00 | package marker |
| `services/quiz_time/v2/smart/normalize.py` | Agent 00 | NormalizationPolicy v1 (pure functions) |
| `services/quiz_time/v2/smart/equivalents.py` | Agent 00 | L2 deterministic generators (numbers, dates, versions, translit, abbreviations) |
| `services/quiz_time/v2/smart/typo.py` | Agent 00 | L4 bounded variant generator + validator |
| `services/quiz_time/v2/smart/spec.py` | Agent 00 | AcceptedAnswerSet/SmartAnswerSpec dataclasses + fingerprint |
| `services/quiz_time/v2/smart/compiler.py` | Agent 00 | L0→L5 compile orchestration, coverage verdict |
| `services/quiz_time/v2/smart/store.py` | Agent 00 | persistence in revisions + verdicts/audit tables |
| `services/quiz_time/v2/automod.py` | Agent 00 | consume AcceptedAnswerSet instead of raw aliases |
| `services/quiz_time/engine.py` | Agent 00 | matcher reads AcceptedAnswerSet (admin path) |
| `services/quiz_time/v2/preflight.py` | Agent 00 | admission uses spec coverage verdict |
| `docs/quiz-time-v2/smart-answers/*` | Agent 00 | this design set |
| Library editor UI | Agent 08 | per LIBRARY_INTEGRATION.md |
| Migration script | Agent 00 | `scripts/quiz_v2_smart_compile.py` |

## 5. Implementation phases & release gates

- **P0 — contract + L1/L2**: spec schema, normalization policy,
  numeric/date/version equivalents. Gate: 200-case matrix green,
  zero regression on b1e73e0c fixture set.
- **P1 — L3/L4**: organizer alias flow + bounded typo classes.
  Gate: adversarial negatives (GTA V≠IV, CS2≠CS:GO, 1945≠1944,
  iPhone 15≠16, 42≠420, negation) all rejected.
- **P2 — AutoMod coverage audit**: live probes for regex/unicode/
  limits; uncovered-variant reporting; capacity planning.
  Gate: probe report + fail-closed proof on crafted packs.
- **P3 — L5 offline AI**: suggestion pipeline → review queue.
  Gate: zero auto-accepted AI aliases; provenance complete.
- **P4 — Library integration**: editor displays spec + testing.
  Gate: Agent 08 acceptance.
- **P5 — rollout**: staging packs → owner sign-off → flag-gated
  enable. Production merge remains prohibited until separate approval.

## 6. Performance budget

- Compile is prepare-time only: ≤50ms/question target, hard cap
  500ms/question inside existing 900s prepare lease.
- Regex budget hard-capped by Discord (10×260); compiler must
  *report* overflow candidates, never truncate silently
  (AUTOMOD_COVERAGE.md §4).
- No per-message cost added to the hot path: matching stays
  regex-event driven; matcher change is alias-list widening only.

## 7. Explicit non-goals (this contract)

- No runtime LLM calls, ever (L5 is offline-only).
- No substring/fuzzy AutoMod matching — Rust regex subset only.
- No mutation of published revisions or historical sessions.
- No new Discord intents or privileged intents.
- No change to AutoMod rule lifecycle (create/delete per round,
  existing ownership audit stays authoritative).
