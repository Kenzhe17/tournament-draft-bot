# Session 25 — Independent Content & Media Audit

Date: 2026-11-30 · Auditor branch: `audit/events-content` · Base audited: `abe1509c`
(`feat/classic-riz3-cv2` HEAD at audit time; approved Foundation SHA: **not yet fixed** — see §1)

## 0. Content Quality Gate 2.0 (owner requirement, added 2026-11-30)

In addition to technical validity, each catalog is judged on real
interestingness for the CIS/KZ youth + Free Fire audience:

- Media: recognizable popular anime/film/cartoon/game frames; characteristic
  scenes/characters/objects/locations; no random landscapes, empty rooms,
  blurry/dark frames, frames where the answer is not unambiguous, no title
  text or obvious hints in image, no AI-generated stand-ins for real frames,
  verified provenance and republication rights.
- Questions: no generic/boring/artificially hard items; unambiguous verifiable
  answers; accepted common RU/EN/KK names, translations, transliterations;
  factual accuracy, no stale facts or unnatural phrasing; no filler added just
  to hit a numeric minimum.
- Difficulty weights: Easy 50% / Medium 35% / Hard 15% recommended; difficulty
  must reflect real recognizability, not be random. (Validator now emits P2
  when a catalog deviates >±10pp from target.)
- Visual acceptance: per event an interactive preview/HTML gallery with ≥20
  representative items across difficulties (question hidden → reveal answer +
  source); media events additionally need contact sheets of all images.
- Per-catalog quality report required; unsatisfactory content is returned to
  the developer. **PASS is never granted on automated tests alone**, and no
  new event may be activated in production before owner approval.

Gate 2.0 status at audit time: **not evaluable** — no catalogs/media exist
yet. These checks become mandatory per-PR gates below.

## 1. Foundation status — BLOCKING

- `feat/events-expansion-foundation` HEAD = `abe1509c` (identical to production base).
  Agent 00's framework exists only as **uncommitted** changes in worktree
  `tdb-foundation`: modified `cogs/coin_drop.py`, `services/event_config.py`,
  `services/event_content.py`, `services/settings_registry.py`,
  `storage/event_content_store.py`; new `services/event_media.py`,
  `services/event_types/{__init__,registry,spec}.py`.
- **No `EVENT_EXTENSION_CONTRACT.md` exists** in the worktree or repo (searched
  `docs/`, repo root, all branches). No handoff document with an approved
  immutable Foundation SHA was found in the workspace.
- Consequence: there is no frozen contract to audit catalogs against, and no
  committed foundation SHA. Per session-25 rules, game content cannot receive
  PASS until (a) foundation SHA is fixed and published, and (b) each game PR is
  committed/pushed with an exact SHA.

## 2. What was audited and how

Method (fully reproducible):

1. `git fetch --all`, `git ls-remote origin`, full local branch/worktree survey
   (`git worktree list`, `git rev-list --count`, `git status --porcelain`) across
   all `feat/event-*` branches and their worktrees under `~/Downloads/tdb-*`.
2. Content discovery: searched every worktree for new files under
   `content/events/*.json`, `assets/`, `media/`, catalog builders, and service
   modules. Only the three pre-existing bundled catalogs exist
   (`words_ru.json`, `krokodil_ru.json`, `history_kz.json` — unchanged from base).
3. Independent validator built for this audit:
   `tools/audit/audit_event_catalog.py` (stdlib-only). Checks: schema root keys,
   stable slug-safe unique IDs, enabled/difficulty/category typing, difficulty
   distribution, prompt↔answer leak (incl. aliases, word-boundary aware for
   short answers), exact + near-duplicate prompts (normalized token-sort key +
   bounded Levenshtein), repeated/near-duplicate answers, per-entry vs root
   provenance (`source_refs`/`origin`/`sources`), media reference sanity
   (no runtime URLs, opaque filenames), and a `--manifest` mode verifying
   sha256/MIME/size/rights fields and on-disk file presence+hash.
4. Validator sanity run against the three existing production catalogs:
   **0 P0 findings** (P1/P2 notes are known legacy gaps: word/krokodil catalogs
   have no provenance block; history_kz is kk-locale with 82% medium skew —
   pre-existing, out of scope for new-game audit).

Not verified (explicitly): factual correctness of any new-game questions,
RU/EN/KK alias accuracy, image rights — **no new-game catalog or media manifest
exists yet to check**. Docker/Railway asset budget: no new assets found, so no
delta to measure; will re-check per PR.

## 3. Per-session results (Sessions 01–23)

All branches are at `abe1509c` = production base, **0 commits ahead**, and none
are pushed to `origin` (`git ls-remote` shows no `feat/event-*` refs). Work
observed is uncommitted in worktrees — it cannot be pinned to an auditable SHA
and is listed as "in-progress, not a PR".

| # | Session | Branch | HEAD | Worktree state observed | Catalogs/Media found | Verdict |
|---|---------|--------|------|------------------------|----------------------|---------|
| 01 | anime_frame | feat/event-anime-frame | abe1509c | `services/anime_frame.py` (untracked) | none | BLOCKED — no PR/SHA |
| 02 | movie_frame | feat/event-movie-frame | abe1509c | clean | none | BLOCKED — no content |
| 03 | cartoon_frame | feat/event-cartoon-frame | **56cb664e** (1 commit) | committed module + catalog (120 tasks/60 works) + builder + tests + docs | catalog only; **0 media assets** — all `asset.status=pending`, all entries `enabled=false` | **BLOCKED** — module/catalog PASS as staging artifact; activation impossible without cleared-rights assets + foundation |
| 04 | plot_guess | feat/event-plot-guess | abe1509c | no dedicated worktree; `services/plot_guess.py` sits **untracked in the freefire worktree** (leftover from branch switch — ownership ambiguous, P2 hygiene note for integrator) | none | BLOCKED — no PR/SHA |
| 05 | character_guess | feat/event-character-guess | abe1509c | `services/character_guess.py` (untracked) | none | BLOCKED — no PR/SHA |
| 06 | emoji_quiz | feat/event-emoji-quiz | abe1509c | `services/emoji_quiz.py` (untracked) | none | BLOCKED — no PR/SHA |
| 07 | flag_quiz | feat/event-flag-quiz | abe1509c | clean | none | BLOCKED — no content |
| 08 | geo_guess | feat/event-geo-guess | abe1509c | `services/geo_guess.py` (untracked) | none | BLOCKED — no PR/SHA |
| 09 | outline_quiz | feat/event-outline-quiz | abe1509c | clean | none | BLOCKED — no content |
| 10 | freefire_quiz | feat/event-freefire-quiz | abe1509c | main worktree; only stray `services/plot_guess.py` | none | BLOCKED — no PR/SHA |
| 11 | game_guess | feat/event-game-guess | abe1509c | `tournament-draft-bot-game-guess` clean | none | BLOCKED — no content |
| 12 | logo_quiz | feat/event-logo-quiz | abe1509c | clean | none | BLOCKED — no content |
| 13 | pattern_quiz | feat/event-pattern-quiz | **4e622232** (1 commit) | committed module + tests; procedural, no catalog by design | none (procedural) | **BLOCKED for activation** — module reviewed below |
| 14 | odd_one_out | feat/event-odd-one-out | abe1509c | `tools/build_odd_one_out_catalog.py` (untracked) | none | BLOCKED — no PR/SHA |
| 15 | true_false | feat/event-true-false | abe1509c | `_tfgen/` scratch dir (untracked) | none | BLOCKED — no PR/SHA |
| 16 | memory_quiz | feat/event-memory-quiz | **c7d7a077** (1 commit) | committed module + tests + integration doc; procedural game, no catalog by design | none (procedural) | **BLOCKED for activation** — module reviewed below; game unregistered per spec until foundation |
| 17 | association_quiz | feat/event-association-quiz | abe1509c | `services/association_quiz.py`, `scripts/build_association_quiz.py` (untracked) | none | BLOCKED — no PR/SHA |
| 18 | missing_letters | feat/event-missing-letters | abe1509c | clean (only stray `nul` file) | none | BLOCKED — no content |
| 19 | speed_typing | feat/event-speed-typing | abe1509c | `services/speed_typing.py` (untracked) | none | BLOCKED — no PR/SHA |
| 20 | word_chain | feat/event-word-chain | abe1509c | clean | none | BLOCKED — no content |
| 21 | translation_quiz | feat/event-translation-quiz | abe1509c | `services/translation_quiz.py` (untracked) | none | BLOCKED — no PR/SHA |
| 22 | riddle_quiz | feat/event-riddle-quiz | abe1509c | clean | none | BLOCKED — no content |
| 23 | closest_guess | feat/event-closest-guess | abe1509c | clean | none | BLOCKED — no content |

Minimum per game (ТЗ): ready catalog(s) with stable unique IDs, minimum unique
entries per prompt spec, difficulty distribution, RU/EN/KK alias accuracy,
provenance/rights manifest for media, reproducible generator where procedural,
negative-answer coverage, exact PR SHA. **None met — 0/23 PASS, 23 BLOCKED.**

## 3a. Deep review — Session 16 `memory_quiz` @ `c7d7a077`

First committed artifact. Scope is explicitly pre-foundation: pure module +
unit tests + integration notes; NOT registered in GAME_DEFS/engine (correct —
no foundation SHA exists). Reviewed `services/memory_quiz.py` (512 lines),
`tests/test_memory_quiz.py`, `docs/MEMORY_QUIZ_INTEGRATION.md`.

Verified by audit (not just author's claims):
- `python -m pytest tests/test_memory_quiz.py` on the committed files:
  **27/27 passed** (incl. `test_10000_generations`, phase boundaries,
  conceal-transition guards, restart purity, answer-card leak check).
- Spec conformance (16_memory_quiz.txt): 30 s = 5 s show + 25 s answer;
  seeded 4–8 symbol sequences; ambiguity-free alphabets (alnum excludes
  O/0,I/l,1,B/8,G/6,S/5,Z/2,L/7,U/V pairs; emoji pool single-codepoint, no
  VS16/ZWJ); absolute `show_until`/`deadline`; single concealed edit;
  `conceal_status pending→done|failed` with answers gated on `done`;
  failed conceal ⇒ no prize; evaluator is pure (no I/O/timers/rewards);
  public payloads verified not to leak sequence/answer.
- Code review notes (non-blocking):
  - P2: `answer_text` shows fixed 8 `❓` glyphs regardless of sequence
    length — leaks only max-length bound (4–8), cosmetic.
  - P2: `evaluate()` without `now` skips phase gating — documented as
    engine responsibility; integrator must always pass `now`.
  - P2: integration doc requests contract extensions (two-phase hook,
    chat-answer gating) — correctly escalated to architect instead of
    diverging.
- Gate 2.0: procedural game — no static catalog/media; difficulty is the
  spec-mandated length band (easy 4–5 / medium 5–6 / hard 7–8), acceptable.
  Gallery/preview requirement N/A until UI exists.

Verdict: module **PASS as pre-foundation artifact**; game **BLOCKED** —
requires foundation contract, engine wiring, PG/recovery tests, CI, and
owner approval before any activation. No catalog ⇒ content-quality gate
items deferred to integration review.

## 3b. Deep review — Session 13 `pattern_quiz` @ `4e622232`

Committed autonomous module (`services/pattern_quiz.py`, 1018 lines,
`tests/test_pattern_quiz.py`), explicitly pre-foundation/unregistered.

Verified by audit:
- `pytest tests/test_pattern_quiz.py` on committed files: **47/47 passed**
  (incl. `test_ten_thousand_seeded_rounds`, tamper detection via
  `verify_round`, fingerprint no-repeat, public-payload secrecy,
  letter-alphabet disclosure).
- Spec conformance (13_pattern_quiz.txt): 14 generation families ≥ required
  12 (arith, geom, squares, cubes, triangular, pronic, fib,
  second_diff, alt_arith, alt_ops, diff_grow, recurrence, letters_step,
  letters_alt); deterministic by seed; independent evaluator
  (`_rebuild_terms`/`expected_answer`) recomputes answers from params
  only; canonical sha256 fingerprint; integer/letter answers only,
  Unicode-minus/NFKC normalization, strict reject of extra text;
  rule-class hint shown publicly while answer/rule/params stay private —
  satisfies "no uniqueness claim without disclosed rule class".
- Findings:
  - **P2** `second_diff` and `diff_grow` families generate the *identical*
    term formula `t0 + d0·i + c·i(i−1)/2` with overlapping parameter
    ranges — the same numeric sequence can appear under two families
    (different `family` in fingerprint ⇒ no-repeat won't dedupe them).
    Answer stays correct (same formula ⇒ same next term) and both hints
    are true, but it is a cross-family near-duplicate content risk —
    recommend disjoint parameter ranges or family merge before rollout.
  - P2: `verify_round`/`expected_answer` trust `params['shown']`; a
    tampered `shown` could desync — mitigated because integrator stores
    terms+params together; noted for contract review.
- Gate 2.0: procedural; difficulty = family/difficulty-gated term bounds —
  reasonable mapping to real difficulty. Gallery N/A until UI.

Verdict: module **PASS as pre-foundation artifact**; game **BLOCKED** —
needs foundation contract, engine wiring, PG tests, CI, owner approval.

## 3c. Deep review — Session 03 `cartoon_frame` @ `56cb664e`

First catalog-bearing commit. Files: `services/cartoon_frame.py` (481),
`content/events/cartoon_frame.json` (120 entries/60 works),
`tools/build_cartoon_frame_catalog.py`, `tests/test_cartoon_frame.py`,
`docs/EVENT_CARTOON_FRAME.md`.

Verified by audit:
- `pytest tests/test_cartoon_frame.py`: **18/18 passed**.
- Author's `validate_catalog()` on the shipped JSON: **0 errors**.
- Independent validator (`tools/audit/audit_event_catalog.py`): **0 P0/P1**;
  P2s below. Provenance is per-entry (`source_refs` Wikipedia,
  `origin=metadata_only`, `review_status=metadata_reviewed`).
- Rights handling is exemplary fail-closed: `enabled=true` is rejected by
  the validator unless `asset.status='cleared'` + license/source_url/
  attribution/checksum_sha256 — all 120 entries correctly `enabled=false`
  with `asset.status='pending'`. No fake licenses/links created. ✔
- Mechanics per spec: 30 s chat-answer, first correct wins, kind
  (film/series) shown, answer = work not character; public task does not
  leak answer; `evaluate_answer`/`outcome_for_winner` pure.
- Catalog stats: 86 films / 34 series; techniques 2d/3d/stop_motion;
  years 1937–2020; RU+EN `accepted` aliases (98×2, 22×3 incl. year
  disambiguators like "Cinderella (1950)"); **no KK aliases**.
- Content quality (Gate 2.0, list-level): recognizable mix — Disney
  classics, Russian cartoons (Ну погоди!, Крокодил Гена, Простоквашино,
  Смешарики, Маша и Медведь, Фиксики, Лунтик), youth titles (Гриффины,
  Футурама, Южный парк, Рик и Морти, Adventure Time, Гамбл, Барбоскины).
  Gaps vs. popularity: no post-2020 hits, thin modern Pixar (no
  Incrediblese 2/Coco/Onward-era), no Peppa/Сами коты… — enrichment
  recommended but not blocking while disabled.

Findings:
- **P1** Media: zero assets — visual acceptance (frame quality, no title
  text/watermarks, unambiguous answer, contact sheets, ≥20-item gallery)
  cannot be evaluated. Game correctly stays disabled; PASS impossible
  until cleared-rights assets exist.
- **P2** Metadata: year spot-check found likely inaccuracies not visible
  to players (e.g. «Финес и Ферб» listed 2008 — premiered 2007;
  «Гамбл» listed 2010 — premiered 2011). Full metadata pass required
  before enabling; year/studio are not in the public payload.
- **P2** Difficulty distribution easy 43% / medium 47% / hard 10% vs gate
  50/35/15 — medium over target.
- **P2** Two frames per work share the same `answer` — the same film can
  be dealt twice (different frames); consider anti-repeat by work, not
  only by entry id.
- **P2** No KK transliteration aliases — recommended for KZ audience.
- Verified non-issue: «Белка и Стрелка» year=2010 is correct (2010 3D
  feature «Звёздные собаки»); answer string also matches the 1984/1993
  versions — same answer, acceptable ambiguity.

Verdict: module+staging catalog **PASS as pre-foundation artifact**;
game **BLOCKED** — needs foundation, cleared-rights assets, metadata
cleanup, then full Gate-2.0 visual/content review.

## 4. Defects register

| ID | File/Location | Severity | Description |
|----|---------------|----------|-------------|
| A-01 | repo-wide | P0 (process) | No committed Foundation SHA / no EVENT_EXTENSION_CONTRACT.md — audit criteria not frozen; all game audits blocked |
| A-02 | `tournament-draft-bot-main` worktree | P2 | `services/plot_guess.py` untracked on `feat/event-freefire-quiz` — likely session-04 leftover; risks wrong-branch commit by integrator |
| A-03 | all other `feat/event-*` branches | P0 (process) | 0 commits ahead of base, nothing pushed — no auditable PR SHAs exist yet |
| A-04 | memory_quiz module | P2 | `answer_text` fixed 8-glyph mask leaks max length bound; `evaluate(now=None)` ungated by design — integrator must pass `now` |
| A-05 | pattern_quiz @4e622232 | P2 | `second_diff`/`diff_grow` families share identical term formula + overlapping params → cross-family duplicate sequences escape fingerprint no-repeat; merge or disjoint ranges before rollout |
| A-06 | cartoon_frame.json @56cb664e | P1 | 0/120 assets have confirmed rights (`status=pending`) — visual/content quality unverifiable; all entries correctly disabled |
| A-07 | cartoon_frame.json @56cb664e | P2 | year metadata spot-errors (Финес и Ферб 2008→2007, Гамбл 2010→2011); full metadata pass needed pre-enable |
| A-08 | cartoon_frame.json @56cb664e | P2 | difficulty 43/47/10 vs gate 50/35/15; 2 frames/work share answer (same film can repeat); no KK aliases |

No content defects can be assigned yet: there is no submitted catalog to check.

## 5. Re-audit triggers & procedure for next run

For each game PR, on its exact head SHA:

```
python tools/audit/audit_event_catalog.py <new catalog.json> [...]
python tools/audit/audit_event_catalog.py --manifest <media_manifest.json> --root <assets_dir>
python tools/audit/audit_event_catalog.py --scan <dir-with-new-catalogs>
```

Then manual pass: fact/alias spot-checks (flag Free Fire items by version/date),
rights verification for every media asset (source ≠ permission), ambiguous-item
review, Gate 2.0 interestingness review (no boring/filler items, recognizable
popular titles for the CIS/KZ + Free Fire audience), and cross-game duplicate
check on the integration HEAD. Required per-PR deliverables before PASS:
catalog(s) meeting the session minimum, media manifest with provenance/rights,
interactive preview/HTML gallery ≥20 representative items (question→reveal
answer+source), contact sheets for media events, per-catalog quality report.
Automated tests alone never yield PASS. Any game that cannot reach its ТЗ
minimum, confirm rights, or pass the quality gate → BLOCKED and returned to
the developer.

Integration HEAD re-check (after agent 24 merges): re-run `--scan` over the
merged `content/events/` plus a cross-catalog duplicate pass (the validator's
per-file checks do not dedupe *across* files — a follow-up `--scan-all` mode or
manual diff of normalized answers/prompts across games is required; noted as a
tooling gap, P2).
