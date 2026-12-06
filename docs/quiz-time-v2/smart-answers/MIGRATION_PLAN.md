# Migration Plan — Smart Answers 1.0

## 1. Compatibility guarantees (hard requirements)

- Session `b1e73e0c` scoring behavior preserved: AutoMod-block-event
  scoring, first-correct-wins, idempotent `message_id`, deadline
  enforcement — untouched.
- V1 sessions: zero impact. V1 `normalize_answer`/`build_answer_coverage`
  remain the V1 path; smart compile is V2-only.
- V2 revisions published before smart-answers: `acceptance` field
  absent → compile runs lazily at NEXT prepare or on-demand migration;
  admission treats missing spec as "compile required" and fails closed
  with `acceptance_missing` until compiled — same pattern as
  `COMPOSITION_POLICY_VERSION` staleness (`prepared/2`).
- Running sessions pin their revision → spec; deploy mid-session is
  safe (spec persisted in revision row, loaded at session start).

## 2. Phase plan (maps to ARCHITECTURE.md §5)

### P0 — Contract & L1/L2 (no behavior change yet)

- Land `smart/` package: normalize.py (norm/1), equivalents.py,
  spec.py, compiler.py skeleton.
- `AcceptedAnswerSet` compiled at prepare time and persisted, but
  AutoMod/engine still consume `AnswerSpec` — spec is SHADOW output
  only. Diff-report: for every existing fixture/revision, log where
  smart-accepted ⊋ current-accepted (would-be widening) and where
  coverage verdict degrades.
- Gate: shadow report reviewed; zero questions that would lose
  playability vs today.

### P1 — L3/L4 + cutover

- Organizer alias input path (import extension + Library write API).
- Bounded typo generator per class.
- CUTOVER: `build_answer_coverage` + V2 admin matcher read
  `AcceptedAnswerSet`. Feature flag `QUIZ_V2_SMART_ACCEPTANCE=1`
  (default off → on in staging).
- Gate: 200-case matrix green; TargetedE2E + MediaE2E packs recompile
  with verdicts reviewed; adversarial negatives all reject.

### P2 — AutoMod coverage audit

- Live probes P-A..P-O on staging; conformance fixtures committed.
- Budget planner: minimal-pattern-set search within 10×260;
  `budget_overflow` reporting wired to admission.
- Gate: probe report; no `alias_uncoverable` regressions on real
  pack corpus (MediaE2E 13q + TargetedE2E 6q + library packs).

### P3 — L5 offline AI suggestions

- Offline job (prepare worker or separate script): LLM proposes
  candidate aliases → `suggestions[]` pending review; NEVER auto-
  accepted; provenance `ai_suggest:<model>:<ver>`.
- Organizer review queue in Library.
- Gate: 100% of AI aliases organizer-approved or rejected; zero
  auto-accepts in audit table.

### P4 — Library editor

- Per LIBRARY_INTEGRATION.md; Agent 08 implements UI against the
  stable spec schema (schema frozen at P1 — UI can start in
  parallel once P1 lands).
- Gate: Agent 08 acceptance + interactive test endpoint parity.

### P5 — Staged rollout

- Staging guild packs → owner plays → metrics: score distribution,
  `automod_coverage_miss` rate, `confirm_blocked` rejections,
  `smart` provenance counts.
- Production: separate approval; flag-gated enable per guild.

## 3. Data migration

```sql
ALTER TABLE quiz_v2_revisions
  ADD COLUMN IF NOT EXISTS acceptance JSONB;   -- {qkey: AcceptedAnswerSet}
CREATE TABLE IF NOT EXISTS quiz_v2_acceptance_audit (...);  -- §5 contract
```

- Backfill: script `scripts/quiz_v2_smart_compile.py --all-revisions`
  compiles specs for existing revisions WITHOUT touching
  `asset_manifest`/questions — additive only.
- Revisions are immutable: backfill writes `acceptance` once;
  recompile creates fingerprint diff → audit row, not overwrite.

## 4. Rollback

- Flag `QUIZ_V2_SMART_ACCEPTANCE=0` → consumers fall back to
  `AnswerSpec` path (kept intact as `legacy_acceptance`).
- Specs remain persisted (audit value); no data loss on rollback.
- AutoMod pattern content may differ between paths — rollback
  changes which strings are hidden; acceptable because acceptance
  only ever WIDENS vs L0+aliases (verify in P0 shadow diff: smart
  set ⊇ legacy set for every shipped revision, else block cutover).

## 5. Risk register

| Risk | Mitigation |
|---|---|
| Budget overflow on alias-heavy questions | budget planner + organizer reduce-set flow; fail-closed exclusion |
| engine↔AutoMod divergence (Rust vs Python re) | conformance suite + live probes; conservative pattern subset only |
| Over-blocking: generated alias hides a WRONG answer | collision checks vs wrong_answers + other questions' canonicals (G16/G19 matrix) |
| Reveal leakage of generated variants | `display_aliases` whitelist; test G20 |
| AI-suggested bad aliases | offline-only + mandatory organizer approval + audit |
| Compile nondeterminism | fingerprint; sorted iteration; no wall-clock/RNG in compile |
| Latency in prepare worker | ≤50ms/q budget, hard cap; sequential worker unchanged |

## 6. Open questions for owner (blocking P1 cutover)

1. Which languages get L2 number-word tables first — RU+EN, or
   RU+KZ+EN all at once? (KZ table needs native review.)
2. Typo L4 default bounds per class — approve matrix as drafted?
3. `display_aliases`: show generated-and-approved synonyms in
   reveal ("также принимается: …")? Default NO per secrecy.
4. Feature-flag granularity: per-guild or global staging first?
5. AI provider for L5 — existing infra or new? (No runtime calls
   regardless; offline batch only.)
