# memory_quiz — Session 16 integration notes (pre-foundation)

Status: **autonomous module only**. `services/memory_quiz.py` +
`tests/test_memory_quiz.py` are complete and tested, but the game is
NOT registered in `GAME_DEFS`/`GAME_ORDER`, NOT wired into
`cogs/coin_drop.py`, Control Center or settings — that requires the
approved Foundation SHA / `EVENT_EXTENSION_CONTRACT.md`, which does
not exist yet (checked 2026-11-30: no foundation commits, no contract
file, no foundation PR).

Base: `abe1509c92fbcec0a3097a42637c22647266b616`
(= `origin/feat/classic-riz3-cv2` at fetch time; local
`feat/classic-riz3-cv2` is `ee5203cf`, one unpushed hotfix ahead —
integrator should rebase onto the approved foundation SHA).

## Game spec implemented

- 30 s total: 5 s public show + 25 s answer window.
- Procedural seeded sequence of 4–8 unambiguous symbols:
  - `alnum`: uppercase letters/digits minus confusion pairs
    (no O/0, I/l/1, B/8, G/6, S/5, Z/2, L/7, U/V);
  - `emoji`: 48 single-codepoint emoji (no VS16/ZWJ/skin tones).
- Show phase: sequence public via `show_text()`; answers rejected.
- Answer phase: ONE edit of the existing card conceals the sequence
  (`answer_text()` — verified leak-free) and opens chat answers.
  No per-second edits, no extra messages.
- First correct chat answer wins; unlimited attempts until
  `deadline`; separators allowed, order strict.
- `show_until`/`deadline` are absolute unix timestamps stored in
  config before publish → restart recovery is pure `phase_at()`.
- `conceal_status`: `pending → done | failed`. Answers accepted only
  when `conceal_status == 'done'` inside the answer window. Failed
  conceal → `compute_outcome()` returns `conceal_failed`, no prize;
  engine restores slowmode per existing rules.
- Screenshots/client cache cannot be prevented — accepted
  limitation; secrecy of pixels is not a gameplay requirement.

## Module API (all pure, no I/O)

| Function | Purpose |
|---|---|
| `make_config(rng, now=, difficulty=, settings=)` / `make_config_seeded(seed, ...)` | durable round config (JSONB-safe) |
| `generate_sequence`, `pick_style`, `canonical_answer` | seeded generator |
| `phase_at`, `conceal_due`, `can_conceal`, `answers_open`, `conceal_failed` | phase machine |
| `with_conceal_status(cfg, 'done'|'failed', now=)` | guarded conceal transition |
| `evaluate(cfg, action, now=)` | pure evaluator → `{valid, correct, normalized, reason}` |
| `correct(cfg, text)` | boolean wrapper |
| `compute_outcome(cfg, actions, prize)` | same shape as `event_games.compute_outcome` |
| `show_text` / `answer_text` / `final_text` / `public_snapshot` | CV2 card payloads |
| `attempt_shaped(text, style)` | activity-gate heuristic |
| `normalize_answer(text, style)` | NFKC+casefold, separators stripped |

## Requested contract extensions (for architect)

1. **Two-phase timed game**: a phase reducer / `conceal_due` hook so
   the engine performs exactly one card edit at `show_until`
   (reveal→answer transition) and routes chat answers only while
   `answers_open()`. Existing `chat_answer` kind assumes answers are
   open for the whole duration.
2. **Chat-answer gating hook**: `_chat_answer_correct` /
   `_handle_chat_answer` need a per-game `answers_open(config, now)`
   predicate instead of only `start_ts <= ts < end_ts`.
3. **Abort path**: `conceal_failed` → finish with `no_winner`
   reason `conceal_failed` and standard slowmode restore; confirm
   settlement treats unknown `reason` values safely.
4. **GameSpec registration**: `memory_quiz`, title «Память»,
   category «Логика», duration 30, input_mode `chat_first_correct`,
   disabled by default until rollout.
5. **Settings** (typed, JSONB runtime cache): optional
   `memory_length_min/max`, `memory_style_weights` — already read by
   the module defensively; needs registry entries if exposed in CC.
6. **Activity gate**: `_chat_attempt_shaped` needs a `memory_quiz`
   branch (module provides `attempt_shaped`).

## Sources & rights manifest

- Content: 100% original procedural generation — no third-party
  text, images, audio or video. No catalog file required
  (`content/events/` untouched). License: project-internal.
- Emoji glyphs: Unicode emoji presented via Discord's native font —
  no image assets distributed.
- No external calls at runtime; no secrets.

## Test evidence

- `python -m pytest tests/test_memory_quiz.py -x -q` → **27 passed**
  (incl. 10 000-generation fuzz, phase boundaries, conceal
  transitions, restart recovery, evaluator contract, card privacy).
- PG/integration/CI: NOT run — module is not wired into the engine;
  will run after foundation integration.

## Known limitations / blockers

- Foundation contract absent → no engine integration, no PR to an
  integration branch yet; game unreachable (by design, disabled).
- Emoji answers require typing the same Unicode emoji; `:shortcode:`
  text is not accepted (documented; can be added later via alias
  table if the contract wants it).
- `attempt_shaped` for alnum is intentionally broad (any
  separator-surviving text) — conservative for the activity gate.
