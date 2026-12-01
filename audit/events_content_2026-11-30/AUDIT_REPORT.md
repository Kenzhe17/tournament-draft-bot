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
- **Update (later same day)**: agent 00 has since drafted
  `docs/EVENT_EXTENSION_CONTRACT.md` (v1, ~290 lines) plus
  `services/event_types/{__init__,spec,registry}.py` and
  `services/event_media.py` — still **uncommitted** in `tdb-foundation`
  (HEAD remains `abe1509c`, dirty=13). Contract reviewed: module shape
  `services/event_types/<game_id>.py` + `SPEC=GameSpec` + `register()`,
  5 input modes, CatalogSpec/MediaSpec formats, rollout gating
  (`extension_enabled_types`, disabled-by-default), media manifest
  `{assets:{id:{file,mime,bytes,sha256,rights}}}` with opaque
  `<sha256[:16]>.<ext>` names — audit tooling updated to accept the
  dict-form manifest.
- Consequence: there is still **no committed/frozen Foundation SHA**.
  Audited modules fall in two camps: (a) contract-style
  `services/event_types/<gid>.py` — only `missing_letters` so far, and
  it hard-imports the uncommitted package (P0, must rebase);
  (b) standalone `services/<game>.py` pre-contract modules — all other
  deliveries; they will need adaptation into the contract shape at
  integration (expected, not a defect per se, but each adaptation must
  be re-audited at its new SHA).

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

## 3d. Deep reviews — Sessions 17/18/19 (commits `abbf4413`, `6ab451db`, `b0b06be8`)

### association_quiz @ `abbf4413` — 300 entries

- `pytest tests/test_association_quiz.py`: **13/13 passed** (catalog shape,
  distribution, matching, normalization, payload privacy, negatives).
- Independent validator: 0 P0/P1; own `validate_catalog` clean.
- Deep audit (`tools/audit/deep_content_audit.py`): 0 hint→answer leaks,
  0 duplicate hint-sets, accepted[0]==answer everywhere; ~7 near-dup
  answers (word families, P2).
- Quality (Gate 2.0): hint-triples are genuinely associative and mostly
  unambiguous («ливень/небо/складной»→зонт; «провода/кусачки/электрик»→
  пассатижи). Spot-check of medium/hard found plausible answers; genre
  is inherently subjective — rare borderline items (e.g. «цветок/
  насекомые/опыление»→пыльца could also be «нектар») noted P2.
- Findings: **P2** difficulty flat 33/33/33 vs gate 50/35/15; **P1**
  120/300 answers duplicate missing_letters words and 134 overlap legacy
  words_ru / 136 krokodil_ru — ~45% vocabulary already in rotation
  (see systemic finding A-09).
- Verdict: catalog **PASS-with-notes as staging**; game **BLOCKED** —
  foundation + integration + owner approval. Recommend difficulty rebalance.

### missing_letters @ `6ab451db` — 920 entries

- **P0 process defect**: commit contains ONLY
  `services/event_types/missing_letters.py` — the module imports
  `services.event_types.{register,spec}` (contract v1 API) but
  `services/event_types/{__init__,spec,registry}.py` are **absent from
  the branch** (they exist only as uncommitted files in the agent-00
  worktree). The PR is not self-contained: module unimportable, its own
  tests cannot run on this branch. It was developed against the
  *uncommitted* foundation draft — must be rebased onto the committed
  foundation SHA once agent 00 lands, and re-verified against the frozen
  contract (contract may still change).
- With agent-00's working-tree contract files, `pytest
  tests/test_event_missing_letters.py`: **passed** (part of 75/75 green
  run together with the other two modules).
- Independent validator: 0 P0/P1 structural; **P1** no provenance block
  anywhere in catalog.
- Deep audit: mask consistency checked for all 920 — **3 defective
  entries** where a visible mask char contradicts the word's ё/е:
  `ml_81bd6be15d79cc4e` (расчёска: mask shows 'е' at pos 4),
  `ml_dfd56b6a5555e34b` (свёкла pos 2), `ml_172b795898b54a33` (берёза
  pos 3). Mask must show the true letter or entries fixed → **P1**.
- Hidden-letter histogram: 2 hidden ×376, 3 ×204, 4 ×254, 5–8 ×86 —
  mostly light masking; acceptable for easy-heavy pool.
- **P1 systemic**: all 920 words are a **100% subset of legacy
  `words_ru.json`** (and 898 also in `krokodil_ru.json`) — zero new
  vocabulary. Same words already power the `word` scramble game.
- Verdict: **BLOCKED** — non-self-contained PR (P0), mask defects (P1),
  no provenance (P1), derivative catalog (P1, integrator decision).

### speed_typing @ `b0b06be8` — 336 entries

- `pytest tests/test_speed_typing.py`: passed (part of 75/75 run).
- Independent validator: only P2s (easy share 39% vs 50% target);
  `locale:'mixed'` is legitimate — per-entry `lang` field present
  (validator whitelist updated).
- Deep audit: 0 duplicate phrases, accepted[0]==phrase everywhere,
  lang/script consistency verified (ru→cyrillic, en→latin).
- Content: ru 152 / en 154 enabled; **kk 30 entries all `enabled=false`
  pending native editorial review** — honest gating, validator-enforced.
  Phrases are natural, varied (1–17 words), difficulty tracks length —
  good typing-game material. Easy items are short greetings/phrases —
  appropriate, not filler.
- Findings: **P2** easy 39%/medium 36%/hard 25%(incl. disabled kk) vs
  gate; recount after kk activation.
- Verdict: catalog **PASS-with-notes as staging**; game **BLOCKED** —
  foundation + integration + KK review + owner approval.

## 3e. Systemic content finding (Gate 2.0)

**A-09 (P1)**: vocabulary recycling across games. missing_letters is a
100% subset of words_ru; association_quiz ~40–45% overlaps existing
catalogs; speed_typing phrases are distinct (0 overlap). If all word
games activate, players will repeatedly see the same ~900–1000 words.
Recommendation to integrator/developers: either (a) formally accept a
shared word pool as intended design and document it, or (b) assign
disjoint slices per game at integration. Not a per-game blocker by
itself, but must be decided before rollout — flagged for owner.

## 3f. Deep reviews — Sessions 05/14/15 (`e918fd8f`, `48711a49`, `af60742c`)

All three: standalone `services/<game>.py` modules + `content/events/*.json`
catalogs + unit tests, explicitly pre-foundation/unregistered. Verified:
`pytest` on committed files — **104/104 passed** (character_guess,
odd_one_out, true_false incl. catalog integrity, leak checks, choice
normalization, deterministic winner, outcome shapes). Independent
validator: **0 P0/P1** on all three catalogs.

### character_guess @ `e918fd8f` — 250 clues / 125 characters

- Structure: 2 clues per character across easy/medium/hard; franchises
  Властелин колец, Игра престолов, Гарри Поттер, Нарто, Атака титанов,
  Один кусок, Marvel-adjacent games (Mario, FF7, Witcher, Metroid),
  Disney, Simpsons, Looney Tunes, Scooby-Doo — good CIS/youth+FF-audience
  coverage. `accepted` includes RU+EN+transliteration variants
  (Luke Skywalker, Лукас Скайуокер) — alias handling correct.
- Deep checks: 0 answer leaks in questions; per-character clue pairs
  give the same `answer` twice (repeated-answer exposure across rounds —
  same pattern as cartoon_frame, P2).
- Findings: **P2** difficulty 19/60/21 vs gate 50/35/15 (easy-starved,
  medium-heavy); mature franchises (Игра престолов, Клан Сопрано,
  Американский психопат) present in hard pool — acceptable for the
  audience but noted.
- Verdict: catalog **PASS-with-notes as staging**; game **BLOCKED**.

### odd_one_out @ `48711a49` — 238 sets

- Structure: own-authored sets across science/language/logic/geography/
  games/everyday + 25 emoji sets; `items`+`answer_index`+`answer`+
  `criterion`+explanation; source=own-authored, license=proprietary.
- Deep checks: 0 structural errors — `items[answer_index]==answer` for
  all 238, no duplicate item-sets, no intra-set duplicates.
- Catalog `answer_index` is 88% position 3 — **not a defect**: module
  shuffles items into config at round creation (`rng.shuffle`), so
  positional bias never reaches players. Verified in source.
- Quality spot-check: mostly clean odd-one-outs; a few sloppy items —
  e.g. hard «спорт» set where «художественная гимнастика» is itself an
  Olympic sport (ambiguous), and a «глубина/высота» set whose odd item
  is a factually false claim («Сахара — самая маленькая пустыня») —
  works as a trick but is sloppy. **P2** content-polish list for author.
- Verdict: catalog **PASS-with-notes**; game **BLOCKED**.

### true_false @ `af60742c` — 250 statements

- Structure: 125 true / 125 false exactly; 50 per category
  (science/geography/history/culture/math); per-entry explanation +
  `source_refs` resolved against a real `sources` manifest
  (britannica, nasa, noaa, who, olympic, mathworld, cia, guinness,
  unesco, iupac).
- Fact spot-check (15 random + targeted): all sampled statements
  verified correct (√169≠11, Fuji∉China, origami≠Rome, pentagon=540°,
  light speed, Jupiter period, etc.). No stale/false "true" items found
  in sample; full 250-statement fact-check remains a manual residual.
- Findings: **P2** difficulty 47/44/9 vs gate 50/35/15 (hard starved);
  `answer` is boolean so "repeated answer" warnings are inherent —
  not a defect.
- Verdict: catalog **PASS-with-notes as staging**; game **BLOCKED**.

## 3h. Deep reviews — Sessions 23/06/20 (`e7d97cc3`, `2986cb4a`, `83edbc33`)

`pytest` on committed files: **112/112 passed** (closest_guess 85,
emoji_quiz, word_chain). Independent validator: 0 P0 on all three.

### closest_guess @ `e7d97cc3` — 348 numeric questions

- Structure is the strongest seen: per-entry `question`, `unit`,
  `min`/`max` bounds, `precision`, `answer`, `explanation`, `source`,
  `as_of` (date!), `conditions` — directly addresses the "changing
  facts need versions/dates" rule. 10 categories (geo height/area/
  population/distance, physics_chem, sports, astronomy, biology, history,
  misc).
- Deep checks: 0 errors — every `answer ∈ [min,max]`, Decimal parsing,
  no missing source/as_of, no duplicate questions. Fact spot-checks all
  correct: Everest 8848.86 m (2020 joint measurement — current),
  K2 8611, Kangchenjunga 8586, London–NY 5570 km, Logan 5959 m,
  Kenya 580367 km², pole vault 6.14 m, Sun 333 000 M⊕, hammer 86.74 m.
- «Население Омана → 5 млн» is approximate (~4.6M actual) — within
  tolerance design but noted P2 for precision review.
- Findings: **P2** difficulty 22/38/40 vs gate 50/35/15 — hard-heavy;
  `Decimal` strictness (no thousands-sep mixing) verified in tests.
- Contract note: imports `services.event_types.spec` lazily with
  dict-fallback — self-contained AND contract-ready (better pattern
  than missing_letters' hard dependency).
- Verdict: catalog **PASS-with-notes as staging**; game **BLOCKED**.

### emoji_quiz @ `2986cb4a` — 250 rebus puzzles

- Emoji→title rebuses across movie 72 / anime 60 / game 60 / cartoon 58;
  RU+EN `accepted` (527 aliases total); per-entry explanation +
  editorial review status.
- Deep checks: 250 unique answers, 250 unique puzzles, all enabled,
  0 structural findings. Sampled puzzles are recognizable and fair
  (🚢🧊💔→Титаник, 🐟🌊🚲→Лука, ❄️👸⛄→Холодное сердце,
  ⛓️🏢🚪→Побег из Шоушенка); obscure picks sit correctly at hard.
- Findings: **P2** difficulty 34/44/22 vs gate; a few puzzles admit
  alternate readings (inherent to rebus genre) — acceptable.
- Verdict: catalog **PASS-with-notes as staging**; game **BLOCKED**.

### word_chain @ `83edbc33` (commits `aa05ec49`+`83edbc33`) — 5000-word dict

- Real licensed source: OpenRussian `nouns.csv` pinned commit
  `50e210c`, CC BY-SA 4.0, attribution + selection criteria +
  `BLOCKED_WORDS` list documented in `word_chain_ru.SOURCES.md` —
  exemplary provenance (validator's earlier "no provenance" was a false
  positive; 'provenance' root key now recognized).
- Chain-ability verified: 29 distinct initial letters, only 'ь' is a
  dead-end final — excellent connectivity for the serial mechanic.
- Findings:
  - **P1** Sensitive/proper-noun residue for a family party game:
    «чечня», «дрянь», «террор», «сосок» (plus «мать» borderline,
    «героиня» false-positive of substring scan). Recommend removing
    before enabling — small manual list.
  - **P2** Category heuristic is visibly wrong in places
    («фантазия»→Животные, «сосок»→Еда и напитки, «выделение»→Транспорт
    и город); 3193/5000 fall back to «Нейтральные существительные» —
    cosmetic unless category filters are user-facing.
  - **P2** ё→е normalization means «ёлка» plays as «елка» — confirm
    evaluator accepts both spellings (module tests suggest normalized
    matching; verify at integration).
  - **P2** difficulty 30/40/30 vs gate 50/35/15.
- Verdict: dictionary **PASS-with-notes as staging** pending the P1
  word-list cleanup; game **BLOCKED** (also needs foundation + PG
  serial-state integration).

## 3i. Running tally

| Game | Commit | Module tests | Catalog validator | Deep audit | Verdict |
|------|--------|--------------|-------------------|------------|---------|
| memory_quiz (16) | c7d7a077 | 27/27 | n/a procedural | spec-conformant | module PASS, game BLOCKED |
| pattern_quiz (13) | 4e622232 | 47/47 | n/a procedural | 1×P2 family-dup | module PASS, game BLOCKED |
| cartoon_frame (03) | 56cb664e | 18/18 | 0 P0/P1, 120 disabled | assets=0 | staging PASS, game BLOCKED |
| association_quiz (17) | abbf4413 | 13/13 | 0 P0/P1 | hints clean; ~45% vocab overlap | staging PASS, game BLOCKED |
| missing_letters (18) | 6ab451db | pass* | 0 P0/P1 + provenance P1 | 3 mask defects; 100% vocab subset | **BLOCKED (P0 non-self-contained)** |
| speed_typing (19) | b0b06be8 | pass | 0 P0/P1 | kk gated correctly | staging PASS, game BLOCKED |
| character_guess (05) | e918fd8f | pass | 0 P0/P1 | 2 clues/char | staging PASS, game BLOCKED |
| odd_one_out (14) | 48711a49 | pass | 0 P0/P1 | 0 structural errs; few sloppy items | staging PASS, game BLOCKED |
| true_false (15) | af60742c | pass | 0 P0/P1 | facts spot-verified | staging PASS, game BLOCKED |
| closest_guess (23) | e7d97cc3 | 85/85 | 0 P0 | bounds+sources+as_of verified | staging PASS, game BLOCKED |
| emoji_quiz (06) | 2986cb4a | pass | 0 P0 | 250 unique puzzles verified | staging PASS, game BLOCKED |
| word_chain (20) | 83edbc33 | pass | 0 P0 (prov. false-pos fixed) | chain-ability verified; P1 word residue | staging PASS w/ P1 fix, game BLOCKED |

*mixed run: 75/75, 104/104 and 112/112 green on committed files.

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
| A-09 | cross-catalog | P1 | vocabulary recycling: missing_letters ⊂ words_ru 100%, association_quiz ~40–45% overlaps legacy catalogs — decide shared-pool vs disjoint slices before rollout |
| A-10 | missing_letters @6ab451db | P0 | PR not self-contained: imports `services.event_types.{register,spec}` but package files absent from branch (uncommitted foundation draft) — unimportable, tests can't run standalone; rebase onto committed foundation SHA |
| A-11 | missing_letters.json @6ab451db | P1 | 3 mask/word ё-е inconsistencies (ml_81bd6be15d79cc4e, ml_dfd56b6a5555e34b, ml_172b795898b54a33); no provenance block in catalog |
| A-12 | association_quiz.json @abbf4413 | P2 | flat 33/33/33 difficulty vs gate 50/35/15; rare borderline associations |
| A-13 | speed_typing.json @b0b06be8 | P2 | easy share below gate target; 30 kk entries disabled pending native review (correct gating) |
| A-14 | character_guess.json @e918fd8f | P2 | difficulty 19/60/21 vs gate; 2 clues/character share answer; mature titles in hard pool (noted) |
| A-15 | odd_one_out.json @48711a49 | P2 | a few ambiguous/sloppy hard items (rhythmic-gymnastics «sport» set; false-claim Sahara item); answer_index 88%@pos3 neutralized by runtime shuffle (verified) |
| A-16 | true_false.json @af60742c | P2 | hard share 9% vs gate 15%; 250-statement full fact-check remains manual residual (15-sample spot check clean) |
| A-17 | closest_guess.json @e7d97cc3 | P2 | difficulty 22/38/40 hard-heavy vs gate; Oman population approximate |
| A-18 | emoji_quiz.json @2986cb4a | P2 | difficulty 34/44/22 vs gate; rare alternate rebus readings |
| A-19 | word_chain_ru.json @83edbc33 | P1 | sensitive/proper-noun residue («чечня», «дрянь», «террор», «сосок») — remove before enable; category heuristic mislabeled; ё→е spelling policy to confirm |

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

---

## 6. Phase 2 — full 23-event content audit (2026-12-01, Quality Gate 2.0)

Scope: every event branch re-audited at its **current tip** (origin preferred, local
fallback). Catalogs extracted read-only; no developer branch was modified.
Automated pass: `tools/audit/audit_event_catalog.py` per catalog + manifest
hash verification (sha256+bytes) for all committed media. Visual acceptance is
delegated to the owner via the generated galleries — automated tests alone do
not yield PASS.

**Deliverables**: `galleries/index.html` + per-game `index.html` (24
stratified-by-difficulty items each, question → click-to-reveal answer +
accepted variants + explanation + source/license) and `contact_sheet.jpg`
for every media game (anime_frame, cartoon_frame, flag_quiz, logo_quiz,
movie_frame, outline_quiz). Generator: `tools/audit/build_galleries.py`.
Galleries total ~41 MB (movie frames dominate).

### 6.1 Per-game verdicts

| # | Game | SHA audited | Catalog | Verdict | Key evidence |
|---|------|-------------|---------|---------|--------------|
| 1 | memory_quiz | c7d7a077 | none (code-driven) | **BLOCKED** | module PASS (phase 1); no `content/events` catalog exists — nothing to gate |
| 2 | pattern_quiz | 4e622232 / v2 f2f5ffb2 | none | **BLOCKED** | module PASS (phase 1); no catalog on either branch |
| 3 | cartoon_frame | 7995fee2 (v1+v2 identical content) | 120 | **NEEDS_FIX** | all 120 `media_status=fixture_ready`, `asset.kind=fixture_png` — synthetic placeholders, **zero real cartoon frames**; v1 had correctly disabled all (0 rights), v2 re-enabled fixtures. Rights unresolved |
| 4 | association_quiz | abbf4413 / v2 ef0d040a | 300 | **NEEDS_FIX** | difficulty 100/100/100 vs target 50/35/15; ~45 % word overlap with other word games (A-09 integrator decision) |
| 5 | missing_letters | 6ab451db | 920 | **BLOCKED** | P0: not self-contained (imports uncommitted foundation); P1: no provenance; mask defects ё/е; 100 % words ⊂ words_ru |
| 6 | speed_typing | b0b06be8 (origin; local f7326e5a unpushed drift) | 336 | **NEEDS_FIX→PASS pending rebase** | staging catalog clean; kk entries correctly disabled; needs rebase onto committed foundation like all games |
| 7 | character_guess | b9660ce5 | 250 | **NEEDS_FIX** | good clues; medium share 60 % vs 35 % target (P2 rebalance) |
| 8 | odd_one_out | 48711a49 | 238 | **PASS (content)** | 0 structural errors, shuffle verified, difficulty near target |
| 9 | true_false | af60742c | 250 | **PASS (content)** | facts spot-verified phase 1; real sources manifest |
| 10 | closest_guess | 82612d19 | 348 | **NEEDS_FIX** | best provenance (source+as_of+bounds); hard share 40 % vs 15 % |
| 11 | emoji_quiz | 385a1367 | 250 | **PASS (content)** | 250 unique rebuses, clean metadata |
| 12 | word_chain | 6e8306db | 5000 | **NEEDS_FIX** | P1: «чечня/дрянь/террор/сосок» in CC BY-SA dictionary — must be filtered; difficulty 30/40/30 |
| 13 | anime_frame | 8087c07d | 150 | **NEEDS_FIX** | catalog strong (150 works, RU/EN/JA accepted, wiki sources); **only 32 playable, all synthetic fixtures** — 118 `pending_license`; enabled correctly limited to fixture_ready. Real frames required |
| 14 | flag_quiz | 75bc7ff6 | 195 | **NEEDS_FIX** | media verified: 195/195 sha256+bytes OK (flagcdn, PD claim — spot-check advised); P1: locale `multi` not in enum, no catalog-level provenance |
| 15 | freefire_quiz | 7bc3c657 | 416 | **PASS (content)** | official-API provenance per entry, versioned (`official-api-2026-11-30`); perfect CIS/Free Fire fit; difficulty 47/40/13 ≈ target |
| 16 | game_guess | cda95e37 | none | **BLOCKED** | branch has zero own commits — content not submitted |
| 17 | geo_guess | abd8b5bc | 150 | **BLOCKED** | 0 playable, `pending_no_verified_assets`, 0 media files — fail-closed correct; needs real geo imagery with rights |
| 18 | logo_quiz | de096e94 (contract branch) | 175 | **PASS (content)** | 175 logos committed, manifest 175/175 hash-verified; sources simpleicons/Wikimedia incl. NAVI/FlyQuest/AESF — strong esports/CIS fit |
| 19 | movie_frame | 400aeea4 | 160 | **NEEDS_FIX** | 160 real Wikimedia frames, 160/160 hash-verified, per-entry license labels; validator "P0 duplicate prompts" = **false positive** (generic per-film prompt, 2 frames/film by design — downgraded to P2 note); difficulty easy 15 %/hard 39 % skew; ~10 dark frames flagged for visual check in contact sheet |
| 20 | odd_one_out_v2 | cda95e37 | — | n/a | integration copy, no own content |
| 21 | outline_quiz | uncommitted (worktree only) | 187 | **BLOCKED** | catalog + 188 Natural Earth silhouette PNGs + manifest exist only uncommitted in `tdb-outline-quil`; P1 no provenance, near-dup answers (e.g. region variants), difficulty 31/46/23 |
| 22 | pattern_quiz_v2 | f2f5ffb2 | none | **BLOCKED** | no catalog (same as #2) |
| 23 | plot_guess | cda95e37 / -v2 | none | **BLOCKED** | content not submitted on any branch |
| 24 | riddle_quiz | 9b3c9c7c | 250 | **NEEDS_FIX** | easy share 69 % vs 50 %; several artificial items («Какое число больше: -10 или -2?» is arithmetic, not a riddle; awkward explanations) |
| 25 | translation_quiz | cda95e37 | none | **BLOCKED** | only untracked `services/translation_quiz.py` — no catalog |

(23 events + 2 v2/contract duplicates counted separately where they carry own content.)

### 6.2 Systemic findings (new this phase)

- **A-11 Fixture-media pattern**: anime_frame and cartoon_frame ship synthetic
  placeholder images (`fixture_png`/`project-original`) as playable content.
  anime_frame gates correctly (enabled=fixture_ready only, 32); cartoon_frame-v2
  enables all 120 fixtures. Neither satisfies "real recognizable frames" —
  both NEEDS_FIX until licensed real frames exist. Recommend contract clarify
  that `fixture_*` assets are dev-only and must never be `enabled` in a
  release catalog.
- **A-12 Validator false positive**: media-guess games use a generic prompt
  per item ("Угадайте город по фотографии", "Кадр из фильма …") — exact/near
  duplicate *prompt* is expected; dedupe must key on (prompt+answer+media),
  not prompt alone. movie_frame's 77 "P0" and geo_guess's 148 "P0" are this
  artifact, not real defects. Validator needs a `--media-game` mode.
- **A-13 Uncommitted-content risk**: outline_quiz (full catalog+media) and
  logo_quiz media sit uncommitted or on a differently-named contract branch —
  audit by branch tip alone would miss them. Integration agent must reconcile
  branch naming (`feat/event-logo-quiz` vs `-contract`).
- **A-14 Not-submitted games**: game_guess, plot_guess, translation_quiz,
  pattern/memory catalogs — 5 of 23 events have no submittable content yet.

### 6.3 Gate 2.0 status

No event receives unconditional PASS: every PASS above is **content-level**
(interestingness, facts, aliases, sources, media integrity) and still requires
owner visual review of the galleries/contact sheets, foundation-SHA
integration, and explicit owner activation approval. Production untouched.
