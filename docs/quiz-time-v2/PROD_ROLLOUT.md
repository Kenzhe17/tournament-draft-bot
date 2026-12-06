# Quiz Time V2 — Production Rollout Runbook

Integration branch: `integration/qt2-prod-integration` (merge of
`092a2ffb` onto `feat/classic-riz3-cv2`). Production service: `core`
in `riz3-classic` (`SERVICE_ROLE=combined`, guild `1196165488565289012`).

## 1. Environment variables (production `core` service)

Set ONLY at activation time. Until then V2 stays off.

| Var | Value | Notes |
|---|---|---|
| `QUIZ_TIME_V2_ENABLED` | `1` | master flag; absent/`0` = V1 |
| `QUIZ_TIME_V2_ALLOW_PROD` | `1` | required — prod env guard |
| `QT2_ANSWER_CONTRACT` | `wm-2` | answer contract pin |
| `QT2_SELECTION_MODE` | `random` | valid: `random`/`sequential`/`seeded`/`off`; `random` = no seed |
| `QT2_SELECTION_HISTORY_DAYS` | `30` | publish-history protection window |
| `QT2_SELECTION_SEED` | — | DO NOT SET (seed requires `seeded` mode) |
| `QT2_SELECTION_HISTORY_OVERRIDE` | — | DO NOT SET |
| Smart Answers (`QT2_SMART_*`) | — | OFF, no vars |

Verified against `services/quiz_time/v2/selection_flow.py`
(`_MODES = {sequential, random, seeded}`; `off`/unset disables the
selection pipeline) and `config.py::quiz_time_v2_enabled()`.

## 2. Content import (idempotent, guild-scoped)

Content = approved `.siq` archives only. Sessions, scores, answers,
history, reservations, AutoMod state, test accounts are NOT
transferred (they are runtime data, not content).

Source artifacts (verified sha256 against staging `quiz_packs`):

| Pack | Staging id | .siq sha256 | V1 questions | V2 revision |
|---|---|---|---|---|
| «Хороший пак, не пизди» | 1 | `a4ff494babbf6b8d3c9ff5fbff2767790f049bf109f3b1ba2fa217bcb0b98ba4` | 256 | rev1 siq4, supported, 302 assets ~42.6MB |
| «Долгий пак от Толяна 3» | 3 | `b9c492aecca1b52a161daf713671fd310cb9560b749c25b00dd9becf5916fb42` | 144 | rev1 siq4, partial, 182 assets ~11.8MB |

Staging packs 4/5/6 («QT2 Media/Targeted E2E Pack») are development
test fixtures — excluded unless owner requests them.

Procedure (all steps use existing product paths; safe to re-run):

1. Transfer `.siq` files to the prod `core` volume
   `/app/data/quiz_packs/<sha256[:16]>/<name>.siq` — or keep them
   locally and use `/quiz import` upload.
2. In prod guild `1196165488565289012`, bot owner runs
   `/quiz import` per file. `import_pack` upserts on
   `(guild_id, zip_sha256)`; V1 questions/media extract to the volume.
3. `/quiz approve <pack_id>` per pack.
4. With `QUIZ_TIME_V2_ENABLED=1`: `/quiz v2_prepare <pack_id>` per
   pack (or auto-migrate on import). The prepare worker builds the
   immutable V2 revision — deterministic: same `.siq` +
   `parser_version` ⇒ identical IR/compat verdicts (proven: identical
   `artifact_sha256` across processes). Prepared media (ffmpeg
   derivatives) regenerates on prod; ffmpeg is in the image.
5. Verify in Quiz Library panel (`/api/quiz-library/packs`) and
   `/quiz packs` — admission counts must match staging
   (pack1 supported / pack3 partial with same reason codes).

Storage requirements: ~48MB `.siq` + extracted V1 media (~48MB) +
V2 canonical+prepared media (~56MB) ≈ **<200MB** on `core-volume`
(500MB quota — check headroom; staging uses ~290MB of 500MB).

## 3. Deploy procedure

1. Merge `integration/qt2-prod-integration` HEAD into
   `feat/classic-riz3-cv2` (owner approval required) — or point the
   `core` service at the integration branch for staged rollout.
2. Railway auto-deploy; verify `RAILWAY_GIT_COMMIT_SHA` =
   runtime startup `commit=` = GitHub HEAD.
3. Panel (`SERVICE_ROLE=combined` child) serves Quiz Library at the
   existing public URL — section «Quiz Library» in the Content group,
   perm `quiz.library` (admin/organizer/owner).
4. Run content import (§2) with V2 flag OFF first if desired, then
   enable §1 vars and `/quiz v2_prepare`.

## 4. Rollback

Flag semantics (verified in merged code):

- `QUIZ_TIME_V2_ENABLED` unset/`0` → `quiz_time_v2_enabled()` False →
  `/quiz` routes to **V1** engine (`cogs/quiz_time.py` runtimes,
  `quiz_packs`/`quiz_questions`). V1 is present post-merge.
- Previous-SHA rollback = redeploy `e5ecafcd` — removes Quiz Time
  entirely (V1+V2 absent on that SHA). DB changes are additive
  (`CREATE/ALTER … IF NOT EXISTS`); no down-migration needed; orphan
  `quiz_*` tables are inert.

Safe V2 shutdown:

- Graceful: `/quiz stop` (finishes session) or `/quiz emergency_unlock`
  (clears channel obligations; residual obligations go to recovery).
- Process stop: SIGTERM → `combined.py` SIGTERMs bot child →
  `QuizTimeV2Host.close()` marks runtimes stopped +
  `engine.request_stop("cog_unload")` + cancels tasks.
- On next boot `_recover_on_start` → `recover_session` per unfinished
  V2 session + `watchdog_pass`/`reconcile_automod_states` adopts or
  deletes stale/orphan AutoMod rules and restores slowmode
  obligations. No manual Discord cleanup needed.
- Mid-import rollback: prepare jobs are durable
  (`quiz_v2_prepare_jobs` lease/retry); cancelling = set jobs
  `cancelled` or simply leave — they are content-prep only.

## 5. Staging panel — status and blocker

`hopeful-purpose` has no panel service and the free plan rejects a
third service (`railway add` → resource limit). Attempted
`SERVICE_ROLE=combined` on the bot service: vars are set
(`CONTROL_CENTER_*` incl. copied OAuth client id/secret, staging
guild/owner ids, public URL) but the service has a **start-command
override** (`python bot.py`) that bypasses both Dockerfile CMD and
`nixpacks.toml` — PID1 stayed `python bot.py`; `SERVICE_ROLE` was
reverted to unset (bot-only restored, deploy `737df7b3`).

To enable the staging panel, owner action in Railway dashboard:
Service `tournament-draft-bot-bot` → Settings → Deploy → clear the
custom start command (or set it to the Dockerfile CMD), then set
`SERVICE_ROLE=combined` and redeploy. Panel then serves at
`https://tournament-draft-bot-bot-production.up.railway.app`.

OAuth caveat: Discord app `1282609823367823392` must whitelist
`https://tournament-draft-bot-bot-production.up.railway.app/auth/callback`
as a redirect URI (Discord Developer Portal) or login fails at the
Discord step. API wiring is already verified: `/api/quiz-library/packs`
exists in the deployed code (401 without session = auth gate working).

Note: `nixpacks.toml` now delegates to `start.sh`, which mirrors the
Dockerfile CMD — any future nixpacks-built service respects
`SERVICE_ROLE` (panel/combined/bot) identically to the image.
