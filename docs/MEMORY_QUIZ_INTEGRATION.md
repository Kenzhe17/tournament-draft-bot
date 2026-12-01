# memory_quiz — Session 16 integration notes (contract v1)

Status: **contract-ready module**, registered via
`services/event_types/memory_quiz.py` (`SPEC = GameSpec(...)`,
`register(SPEC)`). Foundation SHA used:
`1573723027cbb69def2479a82aff30b00a133adb`; integration base:
`cda95e37ae66e5f4c0c928c032adbdad4931ad39`
(`origin/integration/events-expansion`).

## Game spec implemented

- 30 s total: `SHOW_SECONDS=5` public show + ~25 s answer window.
- Procedural seeded sequence of 4–8 unambiguous symbols:
  - `alnum`: uppercase letters/digits minus confusion pairs
    (no O/0, I/l/1, B/8, G/6, S/5, Z/2, L/7, U/V);
  - `emoji`: 48 single-codepoint emoji (no VS16/ZWJ/skin tones).
- Default style weights **80% alnum / 20% emoji**
  (`STYLE_WEIGHTS`; override via settings
  `memory_style_weights`, `memory_length_min/max`).
- input_mode `chat_first_correct` + `phase_boundaries` —
  see "Registry note" below.
- Show phase: `public_payload` returns the sequence (that IS the
  task); `validate_action` silently rejects everything until
  `started_ts + show_seconds`.
- Conceal: engine phase-refresh at `show_until` (+ one retry at
  +3 s — total 2 edits, not per-second). From then on
  `public_payload` returns the concealed card and NEVER re-shows
  the sequence (phase is a pure function of `started_ts`,
  restart-safe: restored sessions re-render concealed payload).
- Conceal status: `conceal_status_effective()` →
  `pending → done` at answer phase, `failed` on explicit flags
  (`config.conceal_status='failed'` or
  `actions['conceal_failed']`). `compute_outcome` returns
  `conceal_pending`/`conceal_failed` no_winner — payout blocked
  unless conceal is 'done'.
- First correct chat answer wins (`winner` + `must_absent` +
  `finish='correct_answer'` — standard engine path). Unlimited
  attempts until the immutable PG deadline; separators allowed,
  order strict; NFKC+casefold normalization; Cyrillic homoglyphs
  rejected.
- Screenshots/client cache cannot be prevented — documented
  limitation; secrecy of pixels is not a gameplay requirement.

## Contract hooks implemented

`make_config`, `public_payload`, `validate_action`,
`compute_outcome`, `reveal` — all pure, no I/O. Optional:
`attempt_shaped` (narrow: normalized len ≤ 12 / ≤ 12 emoji),
`phase_boundaries` (`[5.0, 8.0]`), `result_extra`,
`seed_fingerprint`. No catalog (`catalog=None`, procedural),
no media (`media=None`).

## Registry note (coordinator action needed)

`docs/events_integration/registry.json` declares
`memory_quiz.input_mode = "timed_phases"`. Contract v1 routes
chat answers + slowmode ONLY for `chat_first_correct`
(`_is_chat_session`); `timed_phases` is button-driven and would
make the game unplayable (no chat path, no slowmode). The spec
therefore uses `CHAT_FIRST_CORRECT` + `phase_boundaries` — the
engine already supports phase refreshes for any spec. Please
correct the registry entry to `chat_first_correct` (or confirm a
contract v1.1 routing for chat+phases).

## Known contract gap → minimal extension request

The engine does not surface phase-refresh (conceal edit)
failure to the spec: `_refresh_card_locked` only logs
`discord.HTTPException`. The game handles explicit failure flags
(`conceal_status='failed'`, `actions['conceal_failed']`) but
nothing currently sets them.

Minimal extension (coordinator-owned, ~5 lines): in the
phase-refresher path, when a boundary card edit fails
persistently, write `actions[f"conceal_failed"] = offset` via
`patch_actions` (or invoke an optional
`spec.on_phase_edit_failed(config)` hook). Until then the game
is fail-safe in the common case (phase payload is concealed on
EVERY subsequent render, incl. restart) with a residual risk
only on permanent Discord edit failure.

## Sources & rights manifest

- Content: 100% original procedural generation — no catalog
  file, no third-party text/images/audio. License:
  project-internal.
- Emoji glyphs: Unicode emoji via Discord native font — no
  image assets distributed.
- No external calls at runtime; no secrets.

## Test evidence

- `pytest tests/test_event_memory_quiz.py` → **37 passed**
  (10k-generation fuzz, alphabets, phase/public_payload
  boundaries incl. never-reshow, validate_action branches,
  conceal transitions, outcome/payout gating, attempt_shaped,
  fingerprint).
- `pytest tests/test_event_memory_quiz_pg.py` → **3 passed** on
  real PostgreSQL (pgserver+asyncpg): JSONB round-trip,
  restart recovery → concealed payload + working
  validate_action, first-correct `must_absent` race (exactly one
  winner), settle exactly-once via `spec.compute_outcome`,
  conceal_failed → no_winner/no payout.
- `pytest tests/test_event_types_foundation.py
  tests/test_event_types_pg.py tests/test_events_integration.py
  tests/test_event_flag_quiz.py tests/test_event_missing_letters.py`
  → green (foundation regression).
- `registry.discover()` picks up `memory_quiz`
  (test_registered_and_discoverable).

## Known limitations

- Engine integration (automatic pick, /forcedrop, CC weights,
  disabled_types, extension_enabled_types rollout) is engine-side
  and already generic — no shared-file changes made or needed.
- `timed_phases` registry entry mismatch — see above.
- Conceal-edit failure surfacing — contract extension requested.
- Emoji answers require typing the same Unicode emoji;
  `:shortcode:` text not accepted (can be added via alias table
  later if desired).
- Type stays disabled by default: requires
  `events.extension_enabled_types` to include `memory_quiz`
  per guild (contract §7 rollout) — no production enable.
