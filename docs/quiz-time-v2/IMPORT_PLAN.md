# Selective Content Import Plan — for owner approval (NOT executed)

Prod volume after backup offload + media hardlink dedup:
**434MB total / 242MB free** (was 66MB free before this release work).

## Proposed wave 1 — themed test subset (`qt2-curate/test_subset.json`)

123 playable questions covering all 7 categories, fingerprint-deduped,
162 unique media files:

| Category | Questions | Originals |
|---|---|---|
| anime | 30 | 14.0 MB |
| memes | 20 | 8.9 MB |
| games | 20 | 3.0 MB |
| mobile | 15 | 0.9 MB |
| music | 15 | 3.8 MB |
| kz | 8 | 1.1 MB |
| movies | 15 | 5.0 MB |
| **Total** | **123** | **36.7 MB** |

Estimated prepared derivatives (resize/convert, A/V only): **+10–30%**
→ **~40–48 MB total new storage**. Fits in 242MB free with ~194MB
headroom. Attribution preserved via bundle manifest (pack, author,
source_url carried into revision IR).

## Import mechanics (requires new executor + approval)

`/api/quiz-review/import-plan` already computes per-question storage
with shared-media dedup. The actual import pipeline does NOT exist
yet — needs: bundle → V2 IR revision + asset manifest + prepared
media into `quiz_time_v2/{originals,prepared}` + `quiz_packs`/
`quiz_v2_revisions` rows + pack approval. Estimated new code:
selective importer reusing `siq` importer + AssetPipeline per
question subset (not whole-pack).

## Proposed wave 2 — K-POP/Dorama pack (`sib13691`, firepacks 13691)

Local Review Center bundle `sib13691` — firepacks pack "K-POP"
(83 questions, **75 playable** after real admission pipeline,
~12 MB originals). Covers `kpop` (39 classified, 35 playable) and
`doramas` (25 classified, 22 playable) categories added in this
release — currently ZERO coverage in prod library.

- Whole-pack import (no subset needed — pack is small and fully
  on-topic); estimated prepared total **~13–16 MB**.
- Source: firepacks.net VK-doc, author superЖban, packDate
  2023-04-06; attribution carried via bundle meta.
- Can be combined with wave 1 (total still <60 MB).

## Not proposed

- 4.5GB Review Center catalog — stays local (`data/quiz_review_bundles`).
- Bulk pack imports — no free space justification; wave-based only.
- Paid volume upgrade — not needed at current plan size.

## Verification gates before any import

1. Owner approves subset composition (may trim categories).
2. Import executor implemented + tested on staging first.
3. Post-import: `/quiz categories` counts must match plan; spot-check
   5 questions per category in Discord; history/dedup unaffected
   (new fingerprints).
