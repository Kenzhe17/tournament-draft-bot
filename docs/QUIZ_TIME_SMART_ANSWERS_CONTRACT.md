# Quiz Time V2 — Smart Answers Architecture Contract (DRAFT)

Status: design contract, not implemented. Depends on: targeted E2E PASS,
Quiz Library acceptance, composition policy v2 stable.

## 1. Problem

AutoMod coverage is regex-exact. Semantic variants («цветок, который
вяжут в венок» → «Ромашка»), translations the pack didn't alias, and
near-miss typos either miss scoring silently (now logged as
`automod_coverage_miss`) or require pack authors to enumerate every
alias. Smart Answers adds a bounded, auditable semantic layer —
without weakening the deterministic path.

## 2. Non-goals

- No LLM in the scoring hot path for V1 sessions.
- No real-time free-form chat judging during an open window beyond
  the existing settle deadline.
- No silent score grants: every smart-judged acceptance must be
  attributable (model, prompt version, confidence, evidence).
- No production rollout before staging acceptance.

## 3. Architecture

```
player message
   │
   ├─ AutoMod block event ──► deterministic score (unchanged, source=automod)
   │
   └─ on_message (non-admin, open window)
        ├─ alias/regex shadow match ──► log automod_coverage_miss only
        └─ NEW: SmartJudge.enqueue(session_id, round_id, question_id,
                                  generation, message_id, content)
              │  bounded queue, per-session semaphore, hard timeout
              ▼
        SmartJudge (async worker, outside gate lock)
              │  prompt = question + accepted aliases + explanation
              │  output = {verdict: accept|reject|uncertain,
              │            matched_alias, confidence, rationale_hash}
              ▼
        verdict=accept & confidence≥τ & deadline not passed
              └─► gate.submit_smart_answer(...)  → score, source=smart
        else ──► log only (source=smart_reject), never blocks AutoMod path
```

### 3.1 Components

- `services/quiz_time/v2/smart/judge.py` — provider-agnostic judge
  interface (`Judge` protocol), prompt builder, response schema
  validation, confidence calibration.
- `services/quiz_time/v2/smart/queue.py` — bounded asyncio queue
  (default cap 32/session, 256 global), per-guild fairness, drop-oldest
  with `smart_queue_drop` metric.
- `storage/` — `quiz_v2_smart_verdicts` table: session_id, round_id,
  question_id, message_id, model, prompt_version, verdict,
  confidence, matched_alias, latency_ms, created_at. Append-only
  audit; feeds post-session review and calibration.
- `gate.py` — new `submit_smart_answer` entry: same idempotency
  (`message_id` unique per round), same deadline check, same scoring
  function; sets `answer_source='smart'` and stores verdict FK.

### 3.2 Determinism & safety

- AutoMod remains the only path that can score *during* the window
  without extra latency; SmartJudge results arriving before deadline
  score via the same settle path used for late admin submissions.
- Hard deadline: verdicts computed after `deadline_wall` are recorded
  but never scored (fail-closed).
- Circuit breaker: provider error rate >20% in 5min → judge disabled
  for the session, `smart_disabled` logged; AutoMod unaffected.
- Kill switch: `QUIZ_V2_SMART_ENABLED=false` (default OFF until
  staging acceptance).

### 3.3 Scoring policy

- Smart accept grants the same points as AutoMod accept for that
  round; first-correct-wins ordering preserved by existing
  `first_correct` logic.
- `uncertain` verdicts never score; they emit a `smart_uncertain`
  log + optional host notification in a future phase (needs owner
  approval — avoids answer leakage).
- Confidence threshold τ per-question-type, stored in pack metadata
  (default 0.85); below τ → reject.

### 3.4 Cost & latency budget

- Max 1 judge call per player message per open window (dedupe by
  message_id); cache verdicts per (question_id, normalized content).
- Timeout 4s; worker concurrency ≤2 per guild; global ≤8.
- Expected volume: ≤ players × questions per session (~hundreds).

## 4. Data model additions

```sql
quiz_v2_smart_verdicts (
  id BIGSERIAL PK,
  session_id UUID, round_id UUID, question_id INT,
  generation INT, message_id BIGINT,
  user_id BIGINT,
  verdict TEXT CHECK (verdict IN ('accept','reject','uncertain','error')),
  confidence REAL, matched_alias TEXT,
  model TEXT, prompt_version TEXT,
  latency_ms INT, scored BOOLEAN DEFAULT FALSE,
  created_at TIMESTAMPTZ DEFAULT now()
);
```

## 5. Rollout plan

1. Shadow mode (staging): judge runs, verdicts logged, never scored.
   Compare against AutoMod outcomes + owner adjudication for 2 packs.
2. Advisory mode: `uncertain` verdicts surface to admins via existing
   notice channel (no score change).
3. Scoring mode: accept-path enabled behind flag; requires owner sign-off
   + calibration report (precision ≥ target on shadow corpus).
4. Random Selection ships independently — see section 6.

## 6. Random Selection (companion feature)

- Pack-level `selection` metadata already exists in revision plan
  (`order`/`random`); add `quiz_v2_session_picks` audit table
  (session_id, question_id, picked_at, seed) for reproducibility.
- Fisher–Yates over admitted questions at `load_revision_plan` time;
  seed = session_id-derived, persisted for dispute review.
- No interaction with Smart Answers; can ship first.

## 7. Open questions for owner

- Provider choice (existing bot LLM integration? new key? local model?).
- Language scope: RU only, or EN aliases too (TargetedE2E has both).
- Should `uncertain` notify admins live, or post-session report only?
- Scoring mode default τ and whether per-pack override allowed.
