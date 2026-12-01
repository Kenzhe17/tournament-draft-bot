# RC Content Acceptance Audit — `062c9afd`

**RC**: `062c9afd23d35481904f687584811e107de0cfb7` — `integration/events-expansion`
("integrate sprint-2 contract games for release candidate"), audited read-only.
Extracted tree: `content/events/` (22 new catalogs + legacy) + `content/events/media/` +
`services/event_types/` (23 modules). No production touched; no developer branch modified.

**Method**: schema/stable-ID/duplicate/difficulty validator per catalog;
sha256+bytes verification of **every** committed media asset; per-image programmatic
quality stats (brightness/size/flatness); content diffs vs previously audited branch
tips; mechanics coverage check (catalog ↔ `event_types` module); owner visual
acceptance delegated to `galleries/` (per-game 24-item reveal galleries + contact
sheets for all 7 media games). PASS is never granted on schema validation alone.

## 1. Media integrity — all verified

| Game | Assets | sha256+size OK | License mix (manifest) |
|---|---|---|---|
| movie_frame | 160 | 160/160 | PD 156, CC BY-SA 4.0 3, CC0 1 |
| flag_quiz | 195 | 195/195 | "Public domain (Flagpedia/Wikimedia)" |
| logo_quiz | 175 | 175/175 | CC0 114, PD 54, CC BY-SA 4.0 6, CC BY 4.0 1 |
| outline_quiz | 187 | 187/187 | Public domain (Natural Earth) |
| geo_guess | 30 | 30/30 | CC BY 2.5, PD, CC0, CC BY-SA 3.0 de — per-asset source+credit+query |
| cartoon_frame | 120 | 120/120 | **"project-original placeholder — NOT the actual film frame" ×120** |
| anime_frame | 32 | 32/32 | **"project-original — NOT anime content" ×32** |

**Total: 899/899 assets hash-verified.** Mechanics: every catalog game has a
matching `services/event_types/<game>.py`; `memory_quiz`/`pattern_quiz` are
code-driven (no catalog — by design).

## 2. RC deltas vs previously audited tips

All carried-over catalogs are content-identical (only contract-field formatting
changed). Real deltas:

- **geo_guess**: 0 → **30 enabled, `media_status=licensed`** real Wikimedia photos
  (city+country modes, CIS-weighted: Russia/Kazakhstan easy→medium). 120 entries
  remain disabled pending assets — fail-closed correct.
- **NEW catalogs**: `game_guess` (298), `outline_quiz` (187), `translation_quiz` (453).
- **emoji_quiz** content_version 1.0.0 → 1.1.0 (metadata bump, same 250 entries).

## 3. Per-event verdicts (PASS / NEEDS_FIX / HOLD)

| Event | Verdict | Evidence |
|---|---|---|
| **movie_frame** | **NEEDS_FIX** | 160 real Commons frames, per-entry license labels, hashes OK. Defects: difficulty easy 15 %/hard 39 % (target 50/35/15); ~10 dark frames (<45 mean luminance) need visual check — see contact sheet; validator "P0 dup prompts" confirmed false positive (generic per-film prompt, 2 frames/film by design). Fix-task MT-01 below. |
| **cartoon_frame** | **HOLD** | All 120 enabled assets are self-declared placeholders, not cartoon frames; fixtures are 320×180. Cannot pass "real recognizable frames" gate. Fix-task CF-01. |
| **anime_frame** | **HOLD** | Same fixture problem; correctly only 32 enabled (`fixture_ready`), 118 `pending_license`. Catalog text itself strong (150 works, RU/EN/JA aliases, wiki sources). Fix-task AF-01. |
| **flag_quiz** | **NEEDS_FIX** | 195 flags hash-verified, flagcdn/Wikimedia PD claim plausible (spot-check advised); P1: `locale:"multi"` outside enum, no catalog-level provenance block (rights live only in manifest). Fix-task FQ-01. |
| **logo_quiz** | **PASS (content+media)** | 175 logos, all refs resolve, licenses CC0/PD/CC-BY-SA with attribution fields; esports orgs incl. NAVI/FlyQuest/AESF — strong CIS fit. Owner visual sign-off via gallery still required before activation. |
| **outline_quiz** | **NEEDS_FIX** | 187 Natural Earth PD silhouettes, hashes OK — but entries carry **only** id/answer/accepted/media: no question, hint, explanation, or provenance (P1); difficulty 31/46/23 skew. Fix-task OQ-01. |
| **association_quiz** | **NEEDS_FIX** | unchanged: 300 entries, difficulty exactly 100/100/100 vs 50/35/15; ~45 % vocabulary overlap with other word games (integrator decision A-09). |
| **character_guess** | **NEEDS_FIX** | unchanged: 250 clues good; medium share 60 % vs 35 % target. |
| **freefire_quiz** | **PASS (content)** | unchanged: 416 entries, per-entry official-API provenance + versioning; perfect Free Fire/CIS fit; difficulty 47/40/13 within tolerance. |
| **game_guess** | **NEEDS_FIX** | NEW, 298 games. Content sound (distinctive prompts, aliases incl. RU, no repeated answers; Zelda×15 etc. is franchise depth, prompts distinct). Defect: medium share 76 % vs 35 % — rebalance needed. Fix-task GG-01. |
| **riddle_quiz** | **NEEDS_FIX** | unchanged: easy 69 % vs 50 %; artificial items («−10 vs −2» arithmetic disguised as riddle; awkward machine-like explanations). |
| **translation_quiz** | **PASS (content)** | NEW, 453 entries, 4 directions (en_ru 74, ru_en 76, kk_ru 139, ru_kk 164) — strong KZ fit; 0 real duplicates per (direction,prompt); accepted non-empty; single-word scope acceptable for genre. P2 notes: provenance is only `editorial-curation`, difficulty medium 63 %. |
| geo_guess | **NEEDS_FIX** | 30/150 playable with verified licensed photos; coverage 20 % — expand licensed set (Wikimedia queries already scripted). P0 "dup prompts" = validator false positive (generic prompt, media-discriminated). |
| anime/cartoon/flag/logo/movie/outline | see above | — |
| odd_one_out | **PASS (content)** | unchanged, clean. |
| true_false | **PASS (content)** | unchanged, facts spot-verified. |
| emoji_quiz | **PASS (content)** | unchanged, 250 unique rebuses. |
| closest_guess | **NEEDS_FIX** | unchanged: excellent provenance; hard 40 % vs 15 %. |
| missing_letters | **NEEDS_FIX** | RC resolves the old P0 (module now in `event_types`); remaining: no provenance (P1), ё/е mask defects, 100 % words ⊂ words_ru. Fix-task ML-01. |
| speed_typing | **PASS (content)** | integrated at RC; kk entries correctly disabled. |
| word_chain | **NEEDS_FIX** | unchanged: profanity in dictionary («чечня/дрянь/террор/сосок») must be filtered; difficulty 30/40/30. Fix-task WC-01. |
| memory_quiz / pattern_quiz | **HOLD (n/a)** | code-driven games, no catalogs by design; modules present in `event_types`. Content gate not applicable. |

**Tally**: PASS 6 (logo, freefire, translation, odd_one_out, true_false, emoji, speed_typing = 7 content-level) ·
NEEDS_FIX 10 · HOLD 3 (cartoon_frame, anime_frame, memory/pattern n/a) · BLOCKED 0 —
no catalog is structurally unsubmittable at RC; all gaps are content/rights fixes.

## 4. Targeted fix-tasks for catalog owners

- **MT-01 movie_frame**: rebalance difficulty toward 50/35/15; replace or re-crop
  the ~10 dark frames (list available on request — luminance <45); keep 2-frames-
  per-film design but vary prompt text per frame to avoid reviewer confusion.
- **CF-01 cartoon_frame**: replace all 120 `fixture_png` placeholders with licensed
  real frames, or set `enabled=false` until then (anime_frame shows the correct
  gating pattern). Do **not** ship fixtures as content.
- **AF-01 anime_frame**: source licensed real frames for the 118 `pending_license`
  works (priority: titles recognizable to CIS youth — Spirited Away, Your Name,
  Demon Slayer, Jujutsu Kaisen, One Piece already in list); keep fixture gating.
- **FQ-01 flag_quiz**: add catalog-level `sources`/`provenance` block; change
  `locale` to an allowed enum value (`mixed` or `ru`); spot-verify 10 random flags
  visually against answers.
- **OQ-01 outline_quiz**: add `question`/`hint`/`explanation` + `source_refs`
  (Natural Earth public domain) per entry; rebalance difficulty; dedupe region
  variants (e.g. overseas territories vs metropole).
- **GG-01 game_guess**: shift ~60 entries medium→easy/hard to approach 50/35/15;
  audit prompts that give away the answer too directly (e.g. «Песочница из кубов»
  → Minecraft is fine as easy, verify labels).
- **ML-01 missing_letters**: add provenance; fix ё/е mask consistency; consider
  de-duplicating against `words_ru` (A-09).
- **WC-01 word_chain**: filter the 4 flagged profanity items + audit neighbors;
  rebalance difficulty.
- **GQ-01 geo_guess**: expand licensed photo set beyond 30 (script exists);
  keep CIS weighting.

## 5. Remaining gates before any activation

1. Owner visual review of `galleries/` (esp. contact sheets: movie dark frames,
   outline silhouette legibility, logo small/flat assets — 11 small, 16 flat,
   37 dark flagged programmatically).
2. Fixture-media policy decision (A-11): contract should forbid `enabled` on
   `fixture_*`/`project-original placeholder` assets in release catalogs.
3. Validator fix (A-12): media-game dedupe must key on (prompt+answer+media),
   not prompt alone — current P0s on movie_frame/geo_guess are false positives.
4. Explicit owner approval per event; production remains untouched.
