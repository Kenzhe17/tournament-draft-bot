# character_guess — Auto Content Engine prep (KZ edition)

Catalog: `content/events/character_guess.json` · whitelist: `content/events/character_guess_whitelist.json` · gallery: `docs/CHARACTER_GUESS_KZ_GALLERY.md`.

## Schema (entry)
`id` (`cg_[a-f0-9]{16}`), `work_id`, `answer`, `accepted[]`, `franchise`, `media_type`, `category`, `difficulty`, `enabled`, `hint_type`, `question`, `explanation?`, `character_key?`, provenance optional (`source_refs`, `origin`, `review_status`).

## Whitelist / canonical work IDs
Only works in `character_guess_whitelist.json` (`work_id` snake_case). Current seed: 30 works — games/anime/cartoon/film/series popular with KZ 14–22 Free Fire Discord audience. Auto engine must map every new task to an existing `work_id`; new works require whitelist PR + validator update.

## Sources / media
- Text clues: official franchise/game/anime wikis, official sites, licensed synopsis databases only; no fan theories.
- Images/silhouette: only with confirmed rights; store under `content/events/media/character_guess/` + `manifest.json` (`MediaSpec`); never AI-generated/posters/test images. Until licensed assets exist, keep `hint_type="text"` and `spec.media=None`.

## Generation rules
1. Pick `work_id` from whitelist → pick canonical character → write one leak-free clue (no answer/alias as whole phrase).
2. `accepted` = canonical answer + verified RU/KK/EN names, nicknames, abbreviations; no actor/work titles.
3. Difficulty target for daily refresh: keep global mix near 60% easy / 30% medium / 10% hard; bundled seed is exactly 18/9/3.
4. Reject duplicates by `(normalize(answer), normalize(franchise), normalize(question))` and by `work_id + answer`; near-duplicates via same character_key.

## Validators
- `services/event_types/character_guess.py::validate_catalog` → `services/character_guess.validate_catalog` (structure, unique ids/questions, no answer leak, work_id regex, media fail-closed).
- Auto engine must run catalog validate + `spec.catalog.validate()` before import; quarantine failed entries instead of publishing.
- License gate: media entries require manifest asset with `rights.source/license`; text-only entries need `hint_type="text"` and no `media`.

## PostgreSQL replacement requirement (for integrator)
Bundled seed does **not** automatically replace PG `event_content` rows. Safe rollout: disable `character_guess` selection → import new catalog as a new `content_version`/batch → verify counts (30 entries, difficulty 18/9/3) → swap active catalog pointer/disable old entries → re-enable. Do not delete player stats; content rows are separate from user stats. Production PG must not be modified by content agents.
