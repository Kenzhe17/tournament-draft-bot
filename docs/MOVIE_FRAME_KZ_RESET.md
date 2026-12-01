# movie_frame — Kazakhstan Edition (content reset) + Auto Content Engine prep

`content_version`: **2.0.0**. Catalog: exactly **30 tasks / 30 works**
(18 easy / 9 medium / 3 hard), all real film stills from Wikimedia
Commons with per-asset license + attribution in
`content/events/media/movie_frame/manifest.json`.

## Content decision — important

Wikimedia Commons has **no usable licensed film frames** for the
beloved Soviet cartoons/films most familiar to the KZ audience
(«Ну, погоди!», «Винни-Пух», «Крокодил Гена», «Буратино», «Ирония судьбы»,
«Кавказская пленница», «Бриллиантовая рука», «Место встречи изменить
нельзя», «Семнадцать мгновений весны», etc.). Their Commons categories
contain only stamps, coins, cosplay, monuments, props, title cards and
posters — all rejected by policy (no posters, no non-frames, no
test/ambiguous images). Per the reset rules the catalog was therefore
built from **recognizable public-domain Western features** that the
target audience still knows (Universal monsters, silent comedy classics,
film noir, cult B-horror): Frankenstein, Dracula, Night of the Living
Dead, Plan 9, Keaton/Chaplin/Lloyd silents, Phantom of the Opera,
Metropolis, Gilda, The Third Man, Manos, etc.

**Blocker note for the integrator/owner:** if Soviet/RU-language works
are a hard requirement, a licensed source for real frames is needed
(e.g. official press kits, studio archives, or a paid stills library).
Commons cannot supply them today.

## Catalog replacement (integrator requirement)

`event_content_store.seed_bundled()` seeds PG `event_content_catalog`
**only when no meta row exists** — it will NOT overwrite an existing
PostgreSQL catalog. After deploying this branch the integrator must
replace the movie_frame catalog in production manually via
**Control Center → content import** (or SQL) — do NOT touch production
PostgreSQL from this branch. Old 160-task entries must not remain
selectable; verify `event_content_catalog` rows for `game='movie_frame'`
are replaced wholesale (delete + insert or import with replace), keeping
player statistics untouched.

## Structured content schema (per entry)

```json
{
  "id": "mf_<16 hex>",
  "film_key": "film_<16 hex>",          // stable per work: sha256(norm(en)+year)[:16]
  "answer": "<canonical RU title>",
  "accepted": ["<answer>", "<kk>", "<en>", "<aliases...>"],  // <=30, [0]==answer normalized
  "prompt": "Кадр из фильма <year> года. Жанр: <label>. Назовите фильм.",
  "original_title": "<en title>",
  "year": 1921, "genre": "<one of 18 GENRES>", "difficulty": "easy|medium|hard",
  "enabled": true,
  "media": {"frame": "<asset_id>"},
  "source_label": "Wikimedia Commons",
  "license_label": "<license short name>",
  "credit": "<attribution>",
  "asset_pool": "strict"
}
```

Media manifest (`content/events/media/movie_frame/manifest.json`)
carries per-asset `source`, `license`, `license_url`, `attribution`,
`commons_file`, `commons_category`, `mime`, `sha256`, `bytes` (<=2.5 MB).

## Canonical work IDs & dedup rules

- `film_key` = `"film_" + sha256(normalize(en_title) + "\x1f" + year)[:16]`.
  One work → one `film_key`; remakes share nothing because year differs.
- `content_fingerprint` = sha256(`id:media_ref:answer`)[:16] — used by
  the engine to detect content drift.
- Dedup rules for Auto Content Engine:
  1. Same normalized `film_key` → same work; never two entries per work
     per catalog snapshot.
  2. Same `asset_id` across entries is a validation error.
  3. `accepted[]` normalized must not collide with another entry's
     accepted set (alias overlap check).
  4. A work may re-enter only with a *different* still (`asset_id`
     differs) and bumped `content_version`.

## Verified whitelist (current 30)

Universal monsters & horror icons: Frankenstein (1931), Dracula (1931),
Night of the Living Dead (1968), The Phantom of the Opera (1925),
The Wolf Man (1941), The Little Shop of Horrors (1960), Carnival of
Souls (1962), House on Haunted Hill (1959), Manos (1966), The Old Dark
House (1932). Silent comedy: The General (1926), The Gold Rush (1925),
Sherlock Jr. (1924), Safety Last! (1923), The Kid (1921), City Lights
(1931), The Circus (1928), Grandma's Boy (1922), Girl Shy (1924),
The Cat and the Canary (1927), The Bat (1926). Other: Plan 9 (1959),
It's a Wonderful Life (1946), Metropolis (1927), Gilda (1946),
The Third Man (1949), Notorious (1946), It Happened One Night (1934),
Santa Claus Conquers the Martians (1964), Abbott and Costello Meet
Frankenstein (1948).

Recommended *expansion* pool (PD, Commons stills verified to exist):
The Invisible Man (1933), The Mummy (1932), King Kong (1933), Nosferatu
(1922), Steamboat Bill Jr. (1928), The Fly (1958), Tormented (1960),
The Seventh Victim (1943), The Mad Monster (1942), The Monster Walks
(1932), The Snake Pit (1948), Mildred Pierce (1945), Leave Her to
Heaven (1946), The Lost Weekend (1945), Johnny Belinda (1948), Adam's
Rib (1949), The Bells of St. Mary's (1945), The Razor's Edge (1946),
The Heiress (1949), Experiment Perilous (1944), The Spiral Staircase
(1946), I Walked with a Zombie (1943), Abbott and Costello Meet the
Killer, Boris Karloff/Chaney/Lugosi/Basil Rathbone catalog titles.
Each needs a fresh still audit before promotion (see validators).

## Recommended sources

- **Media:** Wikimedia Commons categories per work
  (`Category:<Title> (<year> film)`); license filter = `license_ok()`
  in `tools/build_movie_frame_catalog.py` (PD / CC0 / CC-BY / CC-BY-SA
  only; rejects NC/ND/fair-use/non-free). Thumb URL width 960, re-encode
  JPEG, <=2.5 MB, min side >=240 px.
- **Metadata:** Wikidata (work Q-item → original title, year, genre,
  director, cast) for canonical titles/aliases; DBpedia for RU/KK label
  variants. Manual curation required for `ru`/`kk` answer strings —
  never machine-translate titles blindly.

## Auto-generation rules (for Agent 24)

1. Pick next work from the verified whitelist (or reviewed expansion
   pool); one entry per `film_key` per day.
2. Discover category: `direct_categories()` then `search_categories()`,
   gated by `category_title_ok` (title words must match after dropping
   qualifiers/years; contradictory year ⇒ reject).
3. Candidate stills must pass: image ext, license_ok, year-consistency
   on filename+description, still-signal (strict pool preferred),
   size bounds.
4. Curated hand-verification remains mandatory for pool=`maybe` and for
   any title outside the whitelist — the 2025-12 build showed the
   maybe-pool yields monument/photo/stamp junk at ~60% rate.
5. Compose prompt with year + genre label; `accepted` = dedup
   normalized [answer, kk, en, aliases]; bump `content_version`.
6. Emit builder-format entries → `convert_movie_frame_contract.py` →
   commit catalog+manifest together (atomic swap).

## Quality validators (run before publish)

- `mf.validate_catalog()` — schema, unique ids/film media, prompt has
  year, accepted[0]==answer normalized, asset_id pattern.
- `event_media.verify_entry_assets()` — every `media.frame` resolves in
  manifest; sha256/bytes match.
- `mf.catalog_stats()` — difficulty split must equal the release target
  (currently 18/9/3); `is_ready()` floor: >=15 tasks / >=10 films.
- License audit: every manifest asset `license` ∈
  {Public domain, CC0, CC-BY, CC-BY-SA} and `license_url`/`source`
  non-empty; attribution non-empty.
- Manual/spot visual audit of 100% of frames before rollout (model-side
  review cannot see images; use `tools/movie_frame_gallery_kz.html`).

## Files

- Catalog: `content/events/movie_frame.json` (content_version 2.0.0)
- Media: `content/events/media/movie_frame/` (manifest + 30 JPEGs)
- Gallery: `tools/movie_frame_gallery_kz.html`
- Builders: `tools/build_kz_catalog.py` (Commons sweep),
  `tools/build_kz_final.py` (hand-picked stills → builder catalog),
  `tools/probe_kz_categories.py` (category inventory)
- Contract tests: `tests/test_event_movie_frame.py`
