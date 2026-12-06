# Auto Content Engine 1.0 — entertainment daily rotation

Scope: `anime_frame`, `movie_frame`, `cartoon_frame`, `plot_guess`,
`character_guess`, `emoji_quiz`.

## What is implemented

- Versioned PostgreSQL catalog publishing (`publish_version` /
  `activate_version`) in `storage/event_content_store.py`.
  Previous versions are snapshotted in `event_content_catalog_versions`
  and excluded from selection; rollback restores a snapshot without
  deleting draws/reservations/player history.
- Daily engine in `services/content_engine/`:
  - `run_daily()` — manual/idempotent daily run (`content_engine_runs`
    unique `(game, run_key)`), two batches × 15 per game = 30/game/day.
  - `run_forever()` — scheduler loop for 04:00 Asia/Almaty
    (`services/content_engine/scheduler.py`).
- Quality gate: contract `validate_catalog`, difficulty rebalancing to
  60/30/10, age-unsafe denylist, duplicate fingerprint/work rejection.
- Anti-repeat: `engine_fingerprint`, `semantic_key`,
  `canonical_work_id`, `content_engine_seen` (SHA256 fingerprints +
  work ids), runtime `pick()` now excludes entries shown within
  `no_repeat_days` (default 30). Published-but-unshown reserve entries
  (`times_shown=0`) remain eligible.
- Reserve: each publish keeps prior `provider='bundled_facts'`
  `daily-*` entries for `reserve_days` (default 7) inside the active
  catalog, so the pool grows toward a 7-day reserve instead of being
  replaced by only the newest batch.

## Configuration (env)

- `CONTENT_ENGINE_PROVIDER` — `bundled_facts` (default, offline) or
  `openai_compatible`.
- `CONTENT_ENGINE_ALLOW_FIXTURE_MEDIA=1` — allow fixture/project-
  original media rights for local PoC only. Default `0` rejects them.
- `CONTENT_ENGINE_MAX_COST_USD` — daily cost cap (default `5`).
- `CONTENT_ENGINE_LLM_BASE_URL`, `CONTENT_ENGINE_LLM_API_KEY`,
  `CONTENT_ENGINE_LLM_MODEL` — required for the LLM adapter.

Manual run:

```bash
python - <<'PY'
import asyncio
from services.content_engine import run_daily
print(asyncio.run(run_daily(dry_run=True)))
PY
```

Scheduler:

```python
asyncio.run(run_forever())  # 04:00 Asia/Almaty daily
```

## Provider status / blockers

- `bundled_facts`: deterministic MVP provider. Cost `$0/day`. It reuses
  verified bundled facts/media manifests only; it does **not** fetch
  new real frames or call an LLM.
- `openai_compatible`: implemented as a switchable adapter shell;
  `generate()` is intentionally not implemented offline. Needs
  `CONTENT_ENGINE_LLM_*` keys and a structured-JSON prompt/pipeline.
- `wikimedia_commons`: adapter shell only. Real use requires Commons
  API queries, license/attribution capture, download into the media
  store and manifest rights updates. Not enabled.
- `plot_guess`: **blocked** — no contract `GameSpec`/catalog/media.
- `anime_frame`: enabled bundled pool has only ~12 unique works / 32
  fixture assets, below the 30/game/day target; media rights are
  fixture/project-original, not real licensed frames.
- `movie_frame`: bundled Wikimedia Commons public-domain/PD-ish frames
  are the only currently legal real-frame source; growth requires the
  Commons adapter or another licensed provider.
- `cartoon_frame`: bundled media are project-original fixtures, not
  real cartoon frames — production use blocked until licensed assets.

## Cost of one day (MVP)

- API cost: `$0` with `bundled_facts`.
- Required keys for production text/media: LLM provider key
  (`CONTENT_ENGINE_LLM_API_KEY`) and, if Commons is enabled, no key but
  strict rate-limit/attribution handling.
- Source limits: anime/cartoon real-frame supply is the hard blocker;
  movie_frame can grow via Wikimedia Commons within API rate limits;
  character/emoji text can grow via LLM within `MAX_COST_USD`.

## Tests

- `tests/test_content_engine.py` — two-cycle uniqueness, idempotent
  same-day rerun, provider blockers (offline fake store).
- `tests/test_content_engine_pg.py` — real pgserver: publish → pick →
  second publish (reserve) → rollback → invalid publish rejected.
