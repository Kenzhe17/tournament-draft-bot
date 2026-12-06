# Unified Quiz Time Release — Staging Integration Report

SHA: `5840ce26` (+`59c7bf09` ignore-hygiene) · branch
`feat/quiz-library-review-center` · PR #108 → `feat/classic-riz3-cv2`
(CI: reconstruction workflow).

## 1. Production sync

- Prod branch = `feat/classic-riz3-cv2` (prod merge `e322f430`,
  PR #107). HEAD contains it — **0 commits behind**, all unrelated
  prod changes preserved (623 commits ahead of `origin/main`).
- Staging = Railway `hopeful-purpose` / `tournament-draft-bot-bot`,
  deployed via `railway up` from clean worktree @ `5840ce26`.
  Bot online (`r!z3 TEST#0731`), rss ~111MB, loop lag nominal.

## 2. Staging library state (real DB probe)

5 approved packs (prod clones 1,3 + 3 E2E packs), 6 V2 revisions,
421 classifiable questions. Category pools (question-level
classifier, playable+media):

| Category | Pool | Selected (count=30) | Violations |
|---|---|---|---|
| anime | 19 | 16 | 0 |
| memes | 1 | 0 | 0 |
| games | 6 | 4 | 0 |
| mobile | 0 | 0 | 0 |
| music | 18 | 16 | 0 |
| kz | 0 | 0 | 0 |
| movies | 107 | 30 | 0 |

- Default (no categories): 30/30 usable — random across library ✓
- Mixed `anime,memes,games` (seeded selection): eligible 20,
  selected 20, **shortage 10 reported, no substitution**;
  unsupported 7 excluded ✓
- Collections: fixture `E2E-Anime` (real question texts) →
  selected=1, all_matched=true; unknown name → empty →
  fail-closed `collection_pool_empty` ✓
- Exclusion probes: active_quiz/event detection, transient event
  create→detect→cancel clean ✓

## 3. Honest gaps

- **mobile/kz pools are empty on staging** — current 5 packs lack
  classified mobile/KZ content. Verified as insufficient-pool
  (shortage reported). Full mobile/kZ coverage needs targeted
  pack acquisition (subset analysis: mobile questions exist but
  scattered in солянки; dedicated mobile packs weren't in the
  66 validated bundles).
- Discord slash-command E2E pending owner action (see §5).
- Collection fixture covers 1 question (staging texts); prod
  review collections will be richer.

## 4. Production storage audit & import strategy

`/app/data` volume: **434MB total, 111MB free** (314MB used):

| Path | Size | Note |
|---|---|---|
| backups/ | 84MB | rotation candidates — offload locally |
| quiz_time_v2/prepared | 83MB | prod pack derivatives |
| quiz_time_v2_media | 48MB | |
| quiz_media | 48MB | V1 media — check overlap w/ V2 |
| quiz_packs | 46MB | original .siq |

**Zero-cost strategy (no paid upgrades):**
1. Move `backups/` off the volume (they exist locally in
   `prod-backups/`, 207MB) → frees ~84MB → **~195MB free**.
2. Dedup check `quiz_media` vs `quiz_time_v2_media` — if V1 media
   is superseded by V2 prepared assets, reclaim ~48MB → ~243MB.
3. Selective import in waves: test subset needs ~44MB prepared —
   fits after step 1 alone.
4. Long-term: external object storage for originals or volume
   upgrade — **requires owner approval (paid)**.

**Do NOT** upload the 4.5GB review catalog or bulk-import.
Import executor doesn't exist yet — `/api/quiz-review/import-plan`
computes storage only; actual import = new pipeline + approval.

## 5. Owner action — Discord E2E (staging guild only, ~5 min)

In staging server `1568311292329074798` as bot owner:

```
/quiz categories                              # counts per category
/quiz start packs=approved count=10 duration=20 pause=5 prize=0
/quiz start categories=anime count=10 duration=20 pause=5 prize=0
/quiz start categories=anime,memes count=10 duration=20 pause=5 prize=0
/quiz start categories=mobile count=5         # expect shortage msg
/quiz start collections=e2e-anime count=5     # fixture collection
/quiz stop
/forcedrop                                    # while quiz runs -> blocked msg
```

Expected: category-filtered quizzes contain only matching questions;
mixed quiz balances; mobile shows insufficient-pool error; event
blocked during quiz and vice versa. I'll verify outcomes in DB/logs.

## 6. Test subset artifact

`qt2-curate/test_subset.json`: 123 questions, all 7 categories
(anime30/memes20/games20/mobile15/music15/kz8/movies15), 162 unique
media files, **36.7MB originals / ~44MB prepared estimate**.
KZ exhausted at 8 (catalog thin). Mobile=15 only after classifier
fixes (солянка suppression + word-boundary needles).
