# AutoMod Coverage — Discord constraints audit & probe plan

Python regex tests are necessary but NOT sufficient: Discord runs
Rust-flavored regex (no look-around, no backreferences) with hard
budgets. This document is the authoritative constraint list + the
live-probe plan required before P2 release gate.

## 1. Official limits (docs.discord.com/developers/resources/auto-moderation)

| Constraint | Value | Source |
|---|---|---|
| Keyword-trigger rules per guild | **6** (trigger_type KEYWORD) | official docs |
| Member-profile / spam / preset / mention-spam rules | 1 each per guild | official docs |
| `regex_patterns` per rule | **10** | official docs |
| Length per regex pattern | **260 chars** | official docs |
| `keyword_filter` entries | 100 per rule, ≤60 chars each | official docs |
| `exempt_channels` per rule | **50** | official docs |
| `exempt_roles` per rule | 20 | official docs |
| `allow_list` | 100 entries ≤60 chars (keyword triggers) | official docs |
| Regex flavor | **Rust regex** — no look-around `(?=…)`/`(?<!…)`, no backrefs `\1`, no lazy quantifier subtleties beyond RE2 semantics | official docs |
| Case sensitivity | patterns are matched case-insensitively for our `(?i)` prefix usage — VERIFY live | probe P-A |

Current code already encodes: `MAX_REGEX_PATTERNS=10`,
`MAX_REGEX_LENGTH=260`, `MAX_EXEMPT_CHANNELS=50`
(`services/quiz_time/automod.py:19-21`, `v2/automod.py`).

## 2. Existing implementation audit

`v2/automod.py` pattern generation:

- `_char_flex_body`: optional `\s\-` between EVERY alnum char —
  covers `п а р и ж`, `п-а-р-и-ж`, `париж` in one pattern. Cost:
  ~3-4 chars per input char → long answers blow the 260 budget →
  `_coverage_for_answer` falls back through 8 combos to narrower
  token-flex, then gives up → `alias_uncoverable` → fail-closed.
- `_numeric_patterns`: boundary-guarded alternation of enumerated
  values + word forms.
- `_composite_patterns`: full-sequence requirement; partial credit
  impossible by construction.
- Dedupe: casefold-keyed (`_pat_key`) — fixed seq13 duplicate.
- `validate_patterns` rejects look-around/backrefs defensively.

Gaps vs Smart Answers:

1. No alternation-budget planner: with N accepted aliases the
   compiler packs patterns greedily; no proof that a *minimal*
   pattern set exists. L2/L4 expansion multiplies alias count →
   budget pressure is the #1 new risk.
2. `\b` word boundaries are ASCII-ish in Rust regex — Cyrillic `\b`
   behavior must be probed (does `\b` treat `д` as word char? Rust
   regex `\b` is Unicode-aware by default — VERIFY live).
3. `(?i)` Unicode case folding: `Ё`/`Е`, `İ` edge cases unverified.
4. Exempt-channel 50-cap already enforced (`compute_exempt_channels`
   raises `cannot_isolate_channel`) — unchanged.
5. Guild rule budget: 6 keyword rules/guild. V2 creates one rule per
   ROUND — a 13-question session uses 1 rule at a time (create→
   delete per round), so concurrency is fine; but TWO simultaneous
   V2 sessions in one guild would need 2 rules — still under 6.
   VERIFY: rule creation latency/propagation — answers sent in the
   first ~1s of a window may race rule activation (observed? add
   probe).
6. AutoMod rule name prefix `QuizTimeV2-` used by ownership audit —
   preserved.

## 3. Live probe plan (staging guild, no player impact)

Execute via bot on hopeful-purpose against a dedicated probe
channel; each probe = create rule → send message → observe
block/custom message → delete rule. Log `automod_probe` events.

| ID | Probe | Pass criterion |
|---|---|---|
| P-A | `(?i)` + Cyrillic case: pattern `привет`, send `ПРИВЕТ` | blocked |
| P-B | `\b` + Cyrillic: pattern `\bкот\b`, send `кот`, `коты`, `скот` | blocks `кот` only |
| P-C | `ё` class: `[её]нот`, send `енот`,`ёнот`,`ЕНОТ` | all blocked |
| P-D | Pattern exactly 260 chars | accepted by API |
| P-E | Pattern 261 chars | rejected 50035-class error |
| P-F | 10 patterns vs 11th | 11th rejected |
| P-G | Kazakh letters `қғұүңіә` in pattern + message | blocked |
| P-H | `İ`/`I` Turkish-i edge in `(?i)` | document behavior |
| P-I | Rule propagation: send answer 0.2s/1s/3s after rule create | document earliest safe window → may require gate settle delay |
| P-J | `allow_list` interplay: none used — confirm N/A |
| P-K | Concurrent rules: 2 rules same channel different patterns | both fire independently |
| P-L | `exempt_channels` >50 | API error shape (already code-guarded) |
| P-M | Message with only punctuation variant `кот!!!` vs `\bкот\b` | boundary behavior documented |
| P-N | Emoji/ZWJ in message around answer | answer still detected |
| P-O | `keyword_filter` NOT used by V2 — confirm rule type stays KEYWORD with regex_patterns only | — |

## 4. Uncovered-variant policy (fail-closed, contractual)

When compile cannot cover an accepted alias:

1. Record `RejectedVariant{candidate, reason="automod_uncoverable",
   provenance}` in the AcceptedAnswerSet — never silent.
2. `CoverageVerdict.status="uncoverable"`, `uncovered` lists the
   exact texts.
3. Admission: `unsupported_playback:acceptance_uncoverable:<qkey>`
   → question excluded BEFORE session start (existing mechanism,
   new reason code — Agent 00 owns code registry).
4. Organizer options (Library UI): approve reduced alias set → new
   revision; split into multiple questions; mark pack partial.
   NEVER: auto-truncate aliases, auto-drop "unimportant" variants,
   or fall back to on_message scoring.

## 5. Equivalence verification

For every compiled pattern set, a conformance test replays the
accepted corpus through BOTH:
- Python `re` approximation (`content_matches_any`), and
- recorded live-probe outcomes (P-A..P-O fixtures).

Any divergence → pattern generator fix or alias rejection. The
equivalence claim "AutoMod hides ⟺ engine would score" is only as
strong as this conformance suite — it is a release gate, not a
one-time check.

## 6. Shared acceptance contract (P0 corpus fix, HEAD pending)

Engine (`engine.normalize_answer`/`answer_matches`) and the AutoMod
regex compiler now share ONE documented equivalence contract:

- **Separator class**: flex bodies join answer units with `[\W_]`
  (any non-letter/digit) — exactly the character set
  `normalize_answer` strips. `"Скала"`, `?`, `!`, `/`, `()`, emoji and
  edge whitespace variants the engine accepts are therefore always
  covered. Previously only `[\s\-]` was allowed → internal punctuation
  produced coverage misses (corpus: 286 misses / 58 questions).
- **Phrase aliases**: multi-token answers additionally require a
  bounded-gap phrase pattern (`[\s\S]{0,100}?` between tokens) because
  the engine accepts answer words as an ordered subsequence inside a
  <=6-word message. If it does not fit the 260-char cap the alias is
  `uncoverable` — fail-closed exclusion, surfaced via
  `Candidate.unsupported_reason` (`automod_uncoverable:*`) in the
  selection preview / Quiz Library.
- **Tokens**: `_tokens` splits on non-alphanumeric runs, so punctuation
  inside a source alias becomes a boundary — explicit source aliases
  are preserved verbatim as accepted keys (dedup only exact
  case-folded duplicates).
- **Negation / over-coverage**: Rust regex has no look-around, so
  `не X` and >6-word messages containing the answer ARE hidden while
  the engine rejects them. This is the SAFE direction: the dual gate
  (`match_answer_spec` AND `match_hidden_answer`) means such messages
  are deleted but can never score. Reported as `over_coverage`, never
  a miss. It is a documented limitation, not Discord-conformance
  proof — live conformance remains a separate gate.
- **Case-sensitive** specs keep `\A…\z` literal-exact patterns;
  numeric rules keep boundary-guard patterns; Kazakh letters flow
  through the same `[\W_]` classes (unicode-aware in both Rust regex
  and Python `re`).

Corpus gate: `scripts/qt2_corpus_diff.py` replays the battery over
ALL revisions (supported + partial), reports legacy and Smart Answers
separately, counts misses among ADMITTED questions only, lists
excluded questions with reasons, admission rate and alias
preservation. Zero `misses_admitted` is the release criterion.

## 7. Canonical admission + narrowed grammar (review corrections)

- Coverage is enforced inside ``preflight.classify_admission`` —
  the SAME verdict consumed by legacy ``host.start``, flagged
  selection, ``load_candidates`` preview, Quiz Library compat and the
  runtime gate. Uncoverable specs -> ``UNSUPPORTED`` with
  ``primary_reason=automod_uncoverable:*``; they are absent from both
  ``playable_keys`` and ``supported_keys`` and cannot enter a
  ``SessionPlan`` (corpus proof: ``plan_violations=0``).
- V1 isolation: ``build_answer_coverage(require_phrase=...)`` — V1
  keeps legacy semantics (punct fix only); V2 passes
  ``require_phrase=True``.
- Phrase grammar narrowed: ``{0,6-n}`` bounded WORD-RUN gaps +
  ``\b`` per token (was ``[\s\S]{0,100}?``). Intervening words are
  counted, arbitrary spans are not. Residual over-coverage:
  per-section budgets over-approximate the engine's TOTAL <=6-word
  cap, and unanchored flex still matches the answer inside longer
  messages — safe direction (dual gate prevents scoring), disclosed
  in corpus ``overs_by_cat``.
