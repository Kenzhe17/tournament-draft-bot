# r!z3 Full Experience Audit Matrix

Static command inventory from loaded cogs (bot.py `setup_hook`). quiz_time is a GroupCog → all its commands are under `/quiz`. Status: AUDIT IN PROGRESS.

| # | Command path | Source file | Status | Fix commit | Test | Live evidence |
|---|---|---|---|---|---|---|
| 1 | `/admin access_exempt` | `cogs/access.py` | INVENTORIED | — | — | — |
| 2 | `/admin access_rotate` | `cogs/access.py` | INVENTORIED | — | — | — |
| 3 | `/admin access_status` | `cogs/access.py` | INVENTORIED | — | — | — |
| 4 | `/economy bank` | `cogs/bank.py` | INVENTORIED | — | — | — |
| 5 | `/banner auto` | `cogs/banner_admin.py` | INVENTORIED | — | — | — |
| 6 | `/banner leaderboard` | `cogs/banner_admin.py` | INVENTORIED | — | — | — |
| 7 | `/banner preview` | `cogs/banner_admin.py` | INVENTORIED | — | — | — |
| 8 | `/banner status` | `cogs/banner_admin.py` | INVENTORIED | — | — | — |
| 9 | `/banner update` | `cogs/banner_admin.py` | INVENTORIED | — | — | — |
| 10 | `/(root) boosterstrip` | `cogs/booster_roles.py` | INVENTORIED | — | — | — |
| 11 | `/server off` | `cogs/bot_settings.py` | INVENTORIED | — | — | — |
| 12 | `/tournament br create` | `cogs/br.py` | INVENTORIED | — | — | — |
| 13 | `/tournament br delete` | `cogs/br.py` | INVENTORIED | — | — | — |
| 14 | `/tournament br test_fill` | `cogs/br.py` | INVENTORIED | — | — | — |
| 15 | `/tournament br test_stats` | `cogs/br.py` | INVENTORIED | — | — | — |
| 16 | `/tournament br test_teams` | `cogs/br.py` | INVENTORIED | — | — | — |
| 17 | `/cardrepair repair` | `cogs/card_repair.py` | INVENTORIED | — | — | — |
| 18 | `/cardrepair scan` | `cogs/card_repair.py` | INVENTORIED | — | — | — |
| 19 | `/(root) alert` | `cogs/cashcup.py` | INVENTORIED | — | — | — |
| 20 | `/cashcup create` | `cogs/cashcup.py` | INVENTORIED | — | — | — |
| 21 | `/cashcup panel` | `cogs/cashcup.py` | INVENTORIED | — | — | — |
| 22 | `/(root) тест` | `cogs/cashcup_test.py` | INVENTORIED | — | — | — |
| 23 | `/admin forcedrop` | `cogs/coin_drop.py` | INVENTORIED | — | — | — |
| 24 | `/(root) d8panel` | `cogs/d8_panels.py` | INVENTORIED | — | — | — |
| 25 | `/player ulti` | `cogs/elo.py` | INVENTORIED | — | — | — |
| 26 | `/player ulti_history` | `cogs/elo.py` | INVENTORIED | — | — | — |
| 27 | `/(root) getemojiid` | `cogs/emoji.py` | INVENTORIED | — | — | — |
| 28 | `/freefire info` | `cogs/freefire.py` | INVENTORIED | — | — | — |
| 29 | `/freefire stats` | `cogs/freefire.py` | INVENTORIED | — | — | — |
| 30 | `/games coin_flip` | `cogs/games/coin_flip.py` | INVENTORIED | — | — | — |
| 31 | `/admin game_abort` | `cogs/games/control.py` | INVENTORIED | — | — | — |
| 32 | `/admin game_off` | `cogs/games/control.py` | INVENTORIED | — | — | — |
| 33 | `/admin game_on` | `cogs/games/control.py` | INVENTORIED | — | — | — |
| 34 | `/admin games_status` | `cogs/games/control.py` | INVENTORIED | — | — | — |
| 35 | `/admin games_stuck` | `cogs/games/control.py` | INVENTORIED | — | — | — |
| 36 | `/games guess_number` | `cogs/games/guess_number.py` | INVENTORIED | — | — | — |
| 37 | `/games high_low` | `cogs/games/high_low.py` | INVENTORIED | — | — | — |
| 38 | `/games stats` | `cogs/games/stats.py` | INVENTORIED | — | — | — |
| 39 | `/info publish` | `cogs/info.py` | INVENTORIED | — | — | — |
| 40 | `/info status` | `cogs/info.py` | INVENTORIED | — | — | — |
| 41 | `/info update` | `cogs/info.py` | INVENTORIED | — | — | — |
| 42 | `/info validate` | `cogs/info.py` | INVENTORIED | — | — | — |
| 43 | `/admin isolate` | `cogs/isolate.py` | INVENTORIED | — | — | — |
| 44 | `/(root) softinstall` | `cogs/owner_soft_migration.py` | INVENTORIED | — | — | — |
| 45 | `/(root) presenceopresolve` | `cogs/presence.py` | INVENTORIED | — | — | — |
| 46 | `/(root) presenceops` | `cogs/presence.py` | INVENTORIED | — | — | — |
| 47 | `/(root) status` | `cogs/presence.py` | INVENTORIED | — | — | — |
| 48 | `/quiztest start` | `cogs/quiz_test.py` | INVENTORIED | — | — | — |
| 49 | `/quiz approve` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 50 | `/quiz archive` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 51 | `/quiz cancel_round` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 52 | `/quiz categories` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 53 | `/quiz config` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 54 | `/quiz emergency_unlock` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 55 | `/quiz history` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 56 | `/quiz import` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 57 | `/quiz packs` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 58 | `/quiz pause` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 59 | `/quiz preview` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 60 | `/quiz question` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 61 | `/quiz resume` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 62 | `/quiz skip` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 63 | `/quiz start` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 64 | `/quiz stats` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 65 | `/quiz stop` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 66 | `/quiz top` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 67 | `/quiz v2_prepare` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 68 | `/reputation adjust` | `cogs/reputation.py` | INVENTORIED | — | — | — |
| 69 | `/tag claim` | `cogs/reputation.py` | INVENTORIED | — | — | — |
| 70 | `/reputation history` | `cogs/reputation.py` | INVENTORIED | — | — | — |
| 71 | `/(root) invites` | `cogs/reputation.py` | INVENTORIED | — | — | — |
| 72 | `/reputation invites_debug` | `cogs/reputation.py` | INVENTORIED | — | — | — |
| 73 | `/reputation profile` | `cogs/reputation.py` | INVENTORIED | — | — | — |
| 74 | `/reputation stats` | `cogs/reputation.py` | INVENTORIED | — | — | — |
| 75 | `/crime rob` | `cogs/rob.py` | INVENTORIED | — | — | — |
| 76 | `/crime robgroup` | `cogs/rob.py` | INVENTORIED | — | — | — |
| 77 | `/economy sell` | `cogs/sell.py` | INVENTORIED | — | — | — |
| 78 | `/admin server_audit` | `cogs/server_audit.py` | INVENTORIED | — | — | — |
| 79 | `/(root) socialpanel` | `cogs/social_panels.py` | INVENTORIED | — | — | — |
| 80 | `/team admin` | `cogs/team.py` | INVENTORIED | — | — | — |
| 81 | `/team create` | `cogs/team.py` | INVENTORIED | — | — | — |
| 82 | `/team delete` | `cogs/team.py` | INVENTORIED | — | — | — |
| 83 | `/team status` | `cogs/team.py` | INVENTORIED | — | — | — |
| 84 | `/admin delete_thread` | `cogs/thread.py` | INVENTORIED | — | — | — |
| 85 | `/economy balance` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 86 | `/economy bet` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 87 | `/player set bio` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 88 | `/player set birthday` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 89 | `/(root) birthdays` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 90 | `/(root) birthdaytest` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 91 | `/games blackjack` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 92 | `/(root) booyah` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 93 | `/server check2fa` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 94 | `/tournament create` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 95 | `/(root) daily` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 96 | `/admin debug_emoji` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 97 | `/tournament delete` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 98 | `/tournament deleteall` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 99 | `/player divorce` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 100 | `/admin edit` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 101 | `!(prefix) elo` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 102 | `/admin fix` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 103 | `/admin fix_userid` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 104 | `/economy gift` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 105 | `/(root) help` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 106 | `/player history` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 107 | `/tournament hub` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 108 | `/(root) inventory` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 109 | `/games list` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 110 | `/tournament log` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 111 | `/(root) marry` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 112 | `/economy pay` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 113 | `/player profile` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 114 | `/player rank` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 115 | `/(root) rep` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 116 | `/admin reset` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 117 | `/admin resetprogress` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 118 | `/server role` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 119 | `/(root) shop` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 120 | `/tournament test` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 121 | `/(root) top` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 122 | `/server welcome` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 123 | `/(root) welcometest` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 124 | `/(root) whoami` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 125 | `/(root) браки` | `cogs/tournament.py` | INVENTORIED | — | — | — |
| 126 | `/tournament ultimatum test_fill` | `cogs/ultimatum.py` | INVENTORIED | — | — | — |
| 127 | `/tournament ultimatum test_sim` | `cogs/ultimatum.py` | INVENTORIED | — | — | — |
| 128 | `/tournament ultimatum исправить` | `cogs/ultimatum.py` | INVENTORIED | — | — | — |
| 129 | `/tournament ultimatum история` | `cogs/ultimatum.py` | INVENTORIED | — | — | — |
| 130 | `/tournament ultimatum сетка` | `cogs/ultimatum.py` | INVENTORIED | — | — | — |
| 131 | `/tournament ultimatum создать` | `cogs/ultimatum.py` | INVENTORIED | — | — | — |
| 132 | `/tournament ultimatum статус` | `cogs/ultimatum.py` | INVENTORIED | — | — | — |
| 133 | `/tournament ultimatum удалить` | `cogs/ultimatum.py` | INVENTORIED | — | — | — |
| 134 | `/(root) unvac` | `cogs/vac.py` | INVENTORIED | — | — | — |
| 135 | `/(root) vac` | `cogs/vac.py` | INVENTORIED | — | — | — |
| 136 | `/(root) vacs` | `cogs/vac.py` | INVENTORIED | — | — | — |
| 137 | `/(root) voice` | `cogs/voice_control.py` | INVENTORIED | — | — | — |
| 138 | `/(root) voice_emergency` | `cogs/voice_control.py` | INVENTORIED | — | — | — |

Total static command definitions: 138

## Audit log

- PR #131 CI: all checks green (panel-build, docker-build, docker-smoke, python-and-postgres).

### Surface findings (code-level audit, feat/riz3-panel-reissue)

| Surface | Status | Evidence / notes |
|---|---|---|
| Permanent panels (info/roles/profile/shop/social/ticket/ratings×3) | PASS(code) | CV2 builders in `services/d8_panels.py` + `social_panel_style.py`; reissue migration in PR #131; info ticket-link resolves live binding |
| Ticket lifecycle | PASS(code) | PR #128 restore-on-ready + archive ACL fail-closed + durable create/claim/close/reopen (`cogs/social_tickets.py`) |
| Ticket panel artwork | BLOCKED(owner) | `assets/panels/ticket.png` is generated draft — approval pending |
| Shop 2.0 | PASS(code) | `SELL_RATE=0.5` single source; sell + case-duplicate share `item.sell_price`; 4 cases; 20 badges (5/5/5/5). Prices await owner approval |
| Profile 3.0 | PASS(code) | avatar, ELO/SR, last change, stats (`profile_card.py`, `panel_factories.py`) |
| Social (REP/birthdays/relationships/invites) | PASS(code) | `REP_INVITE_AMOUNT=3`, invite attribution+verification, birthdays/marriages/proposal services, social panel buttons |
| Presence | PASS(code)/BLOCKED(external) | first install free, switch 3 REP, session timer (`presence_tracker`); per-card usage counters + r!z3 link live in external PRESENCE_SERVICE — unverifiable from repo |
| Games (Blackjack/coin_flip/High-Low/guess_number) | PASS(code) | only 4 `status=ready`; G3.0 frozen economics (`game_rules.py`); two coin-face GIFs; retired games not loaded |
| Quiz Time V2 | PASS(code) | `/quiz` GroupCog; DEFAULT_PAUSE_S=10; aliases verbatim; single_message mode; PG sessions |
| Tournaments 4x4 8/16/32 | PASS(code) | sizes + draft/balanced-sr/random formation; `cs-4x4-match-N` channels; captain draft 60s picks |
| Draft/teams/results | PASS(code) | FormationMode.DRAFT default; team_store; final views; covered by draft/tournament tests |
| BR room system | PASS(code) | crash-safe pending_publication + adopt-on-restart; namespace custom_ids; notify-role ownership |
| Ultimatum | PASS(code) | double elimination solo/duo; persistent `ult2:*` ids |
| VAC | PASS(code) | fail-closed `VacCheckUnavailable` (f7587cdc) |
| Hidden MM | PASS(hidden) | `cogs/mm.py` exists but is NEVER `load_extension`'d in `bot.py` — MMCog never registers, `/mm` commands absent, `bot.mm_cog` unset (tournament guards are dead-but-safe). `LOCKED_CHANNELS` still importable for channel-lock cleanup. Matches 'hidden, do not remove'. `MM_ENABLED` env + retired `feature.matchmaking_enabled` flag are moot while cog unloaded |
| Whoami | PASS(code) | 2500 catalog, rarity weights, anti-repeat, 3h cooldown, atomic PG, publish/refund semantics |
| Spontaneous chat events | PASS(code) | coin_drop cog; `spontaneous_events` PG; natural trigger + `/admin forcedrop` |
| Voice Control 2.0 | PASS(code) | persistent public panel, ephemeral TTL panels, PG state, mutation fail-closed flag |
| Org card | PARTIAL/BLOCKED | OrgPanelView + 'org' binding + access-role gate; 'REP-only rating' spec reference missing; Gojo artwork missing |
| Roles panel | PASS vs approved source | catalog.json = approved I8.8 (15 regular + 5 booster + 6 functional + 3 notification). Task text '16 color/6 booster' conflicts with approved artifact — code follows artifact. 64 Discord IDs pending (fail-closed) |
| Info/FAQ | PASS(code) | FAQ resolves real published info sections; rules = channel link |
| Welcome | PASS(code) | real member_count; verified soft routes; welcome.png |
| /help (native_help) | FAIL→FIXED | `/economy bank status|deposit|withdraw` advertised nonexistent paths (bank is single cmd + action param). Fixed in 25bbdb3e + regression test |
| Command inventory | PASS | 138 static defs; no duplicate names within scope (`/top` vs `/quiz top` distinct); GroupCog/cogs verified |
| Dead/unloaded cogs (hygiene) | OBSERVED | never `load_extension`'d in `bot.py`: `cogs/mm.py` (hidden MM — intended), `cogs/mod.py`, `cogs/moderation.py`, `cogs/pet.py`, `cogs/wardrobe.py` (retired categories per `personal_inventory`), `cogs/math_quiz.py`, `cogs/games/dice_roll.py`, `roulette.py` (retired per `game_rules.RETIRED_GAMES`), `cogs/games_view.py`. `bot/` package = legacy shadow (only TYPE_CHECKING imports). No user-facing impact; do not revive |
| `/admin delete_thread` | OBSERVED | no admin gate, but scoped to own thread + own game state cleanup — likely intended QoL |
| Admin/owner gating | PASS(code) | quiztest/d8panel/socialpanel/boosterstrip admin; isolate/card_repair/bot_settings owner; access/banner_admin owner; cashcup+casshcup_test env-gated OFF |

| `ticket_hub` slot | RESOLVED(owner) | Owner decision 2026-12-10: retired from new publication — `PUBLISHABLE_SLOTS` excludes it from `/d8panel` choices; `ALL_SLOTS` keeps it for legacy binding recovery. See "Owner decision — legacy ticket_hub" below |
| Native payload previews | PASS(tooling) | `tools/native_payload_preview.py` dumps real `to_components()` JSON for all 10 permanent panels + org + ephemeral factories → `docs/native_payloads/`; HTML preview renderer fixed for discord.py 2.7 (`docs/d8_panels_preview.html` regenerated, all slots render) |
| Full local test suite | PASS | `pytest tests/` → **4333 passed, 7 skipped** (918s). One env-portability defect found+fixed: `test_cgroup_v2_and_disk_stats` failed on Windows (`os.statvfs` absent) → `utils/perf_metrics.py` now falls back to `shutil.disk_usage` (commit b60366de); test passes 4/4 locally, CI Linux unaffected |


## I9.9 — Reissue failure-recovery audit (2026-12-10)

Scope: `/softinstall reissue` per-slot pipeline — snapshot → journal
intent → send → receipt → payload verify → CAS bind → TicketService
sync → exact-ID delete → cleanup journal. Commit `5a41534c`.

### Defect found and fixed

| Defect | Before | After |
|---|---|---|
| Uncertain send (Discord accepted, client timeout/HTTP error) left journal `intent`/`NULL` → every re-run `InstallBlocked("Неопределённый результат")` forever; delivered card orphaned, manual journal surgery required | Permanent manual block | `recover=send_or_adopt`: resume scans channel history (≤50 pages × 100, newest→oldest to snapshot snowflake boundary) for a bot-authored message passing static panel-shape checks (`check_ticket_link=False`). Exactly 1 → adopt receipt; 0 in proven window → one resend; >1 → `InstallBlocked("Неоднозначная")`; history `HTTPException` → `InstallBlocked` (never proves absence) |
| `_reissue_preflight` did not verify bindings for all 9 slots → missing `ratings_*` binding discovered only mid-loop after earlier slots already reissued | Late partial failure | Preflight now requires active binding matching route channel for every `REISSUE_SLOT` before the first send |
| CAS `BindingConflict` raced between check and `bind()` propagated raw | Generic error, unclear diagnostics | Kept as `BindingConflict` (owner's concurrent test `test_reissue_cas_conflict_never_deletes_old_message` pins this contract; conflict still blocks before any delete, send receipt stays durable) |

### Scenario results (all verified by executed tests)

| Scenario | Result | Test |
|---|---|---|
| Discord accepted, client timeout → resume | PASS — adopts msg 101, CAS gen 3→4, old 50 deleted, idempotent re-run | `test_reissue_panel_adopts_proven_uncertain_delivery` |
| Send never delivered (persistent error) | PASS — history proves absence → exactly one resend attempt per resume; never blind-retries, binding/old untouched | `test_reissue_panel_uncertain_send_never_retried` |
| Receipt saved, payload verify fails transiently | PASS — journal keeps receipt, resume verifies + completes, no resend | `test_reissue_transient_verify_failure_keeps_receipt` |
| Crash after CAS, before journal fix | PASS — `recover=bind` sees `binding_matches(new)`, skips CAS, completes cleanup | `test_reissue_resume_after_cas_before_journal_fix` |
| CAS rejected (generation drift) | PASS — `InstallBlocked`, old card kept, new card left unbound (safer than touching live binding) | `test_reissue_cas_conflict_is_blocked_not_retried` |
| Two parallel reissue of one slot | PASS — command-level `pg_try_advisory_lock(GUILD_ID)` + journal PK `(guild,version,step)`; concurrent `once()` → single action | `test_journal_send_step_single_dispatch_under_race` |
| New bound, old delete failed | PASS — `recover=cleanup` retries delete of exact snapshotted ID only | `test_reissue_cleanup_delete_failure_resumes` |
| Old message already deleted pre-resume | PASS — `fetch_old(missing=True)`→None, absence proven, completes | `test_reissue_old_message_already_deleted` |
| Discord fetch temporarily unavailable | PASS — `HTTPException` propagates (never mapped to absence); intent/receipt rows preserved; resume retries verify | covered by transient-verify + history-failure tests |
| Two exact-match candidates in channel | PASS — `InstallBlocked("Неоднозначная отправка")`, no guess | `test_reissue_panel_ambiguous_delivery_blocks` |
| History fetch fails on resume | PASS — `InstallBlocked("История канала недоступна")`, no resend | `test_reissue_panel_history_failure_never_proves_absence` |
| TicketService after restart | PASS — `ensure_service` builds from live `ui_panel_bindings` (new id); in-run `bind()` repoints `panel_message_id`/`panel_channel_id` when config matches; stale-config service → `verify_bound` blocks (fail-closed), self-heals on restart | `test_reissue_ticket_panel_updates_service` + `test_ticket_services_restore_when_gateway_becomes_ready` |
| Re-run creates no duplicates / never deletes live card | PASS — completed cleanup → early return; partial states resume per-step; cleanup deletes only `old["id"]` after `verify_old_message` + `verify_bound` | `test_reissue_panel_new_message_id_and_cleanup` + all resume tests |

### TicketService consistency notes

- `bind()` updates `service.panel_channel_id/panel_message_id` only when
  `service.config == _resolve_config(guild.id)`; `verify_bound` raises
  `InstallBlocked` if a live service still points at the old card —
  binding can never be ahead of the service silently.
- After bot restart, `restore_services()` → `ensure_service` reads the
  current binding → service always converges to the canonical card.
- Old card buttons go inert at CAS time (`is_current` requires
  `message_id == binding`), before physical deletion — overlap window
  is safe.
- Legacy bindings: service created with `panel_message_id=None`
  (migration bootstrap) is updated by `publish_for_migration`, not by
  reissue — reissue requires an existing active binding (preflight).

### Test runs

- `pytest tests/test_owner_soft_install.py` — **43 passed** (16
  reissue/journal cases: 8 added here + owner's concurrent
  `cas_succeeded_but_journal_finish_failed` and
  `cas_conflict_never_deletes_old_message` from e4c9e39f)
- `pytest tests/test_owner_soft_install.py tests/test_social_tickets_pg.py
  tests/test_d8_panels.py` — **74 passed**
- `pytest tests/test_owner_native_design.py tests/test_owner_layout_plan.py
  tests/test_owner_soft_live.py tests/test_owner_only_admin_cmds.py` —
  **39 passed**
- Full `pytest tests/` on rebased HEAD `fb6b33af` — **4346 passed,
  7 skipped** (947s)
- CI on `fb6b33af` — **all 4 checks success** (python-and-postgres,
  panel-build, docker-build, docker-smoke)

### Remaining blockers (unchanged)

- `ticket.png` artwork approval; Gojo/org art; 64 Discord
  role/emoji IDs; case/badge pricing — owner decisions pending.
- ~~`ticket_hub` owner decision~~ RESOLVED by owner (retired from publication, legacy recovery kept)
- Live Discord verification only after authorized deploy.

### Remaining verification (release gate — not yet done)

- ~~Native payload previews~~ DONE: `docs/native_payloads/` real to_components() JSON for all permanent panels
- Desktop/mobile Discord screenshots of persistent cards (payload JSON verified; visual check needs live client)
- ~~Full local pytest~~ DONE: 4333 passed / 7 skipped; Windows-only statvfs gap fixed (b60366de)
- Docker build/smoke — no local Docker; rely on CI `docker-build`+`docker-smoke` (green on PR #131 HEAD; re-check after latest commits)
- Docker build/smoke (CI green; local smoke pending)
- Live Discord/Railway verification — impossible from this environment
- Audit matrix live-evidence column — pending deployment

### Blockers

- ticket.png artwork approval (PR #131) — draft only.
- Gojo/org artwork source missing.
- 64 Discord role/emoji IDs await owner provisioning (`tools/discord_provision.py --apply`).
- Case/badge prices await owner approval.
- Presence per-card usage counters + r!z3 link — external service, unverifiable from repo.
- Org 'REP-only rating' spec reference missing.
- Live Discord/Railway state unverifiable from this environment.
- MM loaded-state needs owner confirmation (currently hidden/unloaded — matches 'do not remove' but /mm unavailable).

### Progress journal (for next session)

- Branch `feat/riz3-panel-reissue` in worktree `C:\Users\2006k\Downloads\tdb-pr128`, on top of PR #128 head + test fix.
- Commits: `1f015293` CV2 ticket card + reissue migration; `04340994` audit inventory; `25bbdb3e` help bank fix.
- PR #131 open → base `feat/classic-riz3-cv2`; CI all green at `25bbdb3e`-era HEAD (recheck after latest push).
- PR #128 CI green after `57ef2e6e`.
- Local test runs: owner_soft_install 32, social_tickets_pg+d8_panels 32, social_panels/views/org/owner_soft_live/access_panel 61, owner_native_design 10 — all pass.
- Inventory artifact: `/tmp/cmd_inventory_uniq.json` (AST extraction script was inline; regenerate if needed).


### Owner decision — legacy ticket_hub (2026-12-10)

- Decision: retire `ticket_hub` from new publication through `/d8panel`; do not delete its builder or binding compatibility.
- Implementation: `services/d8_panels.PUBLISHABLE_SLOTS` excludes only `ticket_hub`; `cogs/d8_panels.py` uses that allowlist for slash-command choices.
- Compatibility: `ALL_SLOTS` still includes `ticket_hub`, so startup binding scan and persistent-view registration can recover existing legacy messages. Existing bindings/messages are not deleted or rewritten by this change.
- Canonical ticket surface remains `ticket_panel`, managed by TicketService and `/softinstall reissue`.
- Regression test: `test_ticket_hub_is_legacy_only_not_publishable`.
- Safety: code-only change on `feat/riz3-panel-reissue`; no merge, deploy, Railway, or Discord action performed.


### Reissue failure-recovery audit — 2026-12-10

- Reviewed `reissue_panel`, `reissue_panels`, `Journal.once/_run_action/_finish`, `ui_bindings_store.bind` CAS semantics, and TicketService restoration from the durable `ticket_panel` binding.
- Code-level PASS: send intent is journaled before Discord send; an ambiguous send with no receipt remains blocked and is not resent; a confirmed send receipt survives verification/journal interruptions; bind requires the old generation and recognizes an already-switched new binding on recovery; cleanup verifies the new binding and deletes only the exact snapshotted old message; a missing old message is treated as already-cleaned on recovery.
- Code-level PASS: TicketService is pointed at the new panel when an already-active service is present; after process restart, `ensure_service` reconstructs it from the durable active `ticket_panel` binding.
- Coverage gap found: existing reissue tests covered happy-path/idempotent rerun and ambiguous send, but not (a) a crash after successful CAS and before the journal marks bind done, or (b) a stale-generation CAS conflict proving the old card is retained.
- Regression tests added: `test_reissue_recovers_when_cas_succeeded_but_journal_finish_failed` and `test_reissue_cas_conflict_never_deletes_old_message`.
- Verification status: source and test changes committed to `feat/riz3-panel-reissue`; these new tests have not been executed in this session. Await CI on the updated PR head; do not report them as passing until CI confirms.
- Safety: no merge, deploy, Production, Railway, or Discord action.


### I-9 integration — PR #131 reissue onto PR #129 base (2026-12-10)

- Integration branch `feat/i9-integrate-131-onto-129`, worktree `tdb-i9-integration`, based on PR #129 head `63cc92a6` (`feat/soft-ui-recreate-v2`). Merge-base of the two PRs: `69accdb1`.
- Transport method: cherry-pick of all 19 commits unique to `feat/riz3-panel-reissue` (`9442ddeb` head); 18 applied, `57ef2e6e` skipped as superseded (PR #129 already contains equivalent `config_objects` stub + fail-closed coverage in `test_social_tickets_pg.py`).
- Conflict resolutions (owner's PR #129 work preserved):
  - `services/d8_panels.py`, `cogs/social_tickets.py`: kept #129 CV2 ticket card (`ticket.webp`, `thumb=` param, legacy `TicketView` fallback, `_services.get(i.guild_id)` safe callback). Dropped #131 `ticket.png` draft and `TICKET_CARD_TEXT` — superseded by approved `ticket.webp` artwork; `assets/panels/ticket.png` and its manifest entry NOT ported.
  - `services/owner_soft_install.py`: kept #129 `verify_ui_message`/`verify_ui_refresh` refactor and `owner_ui_recreate.recreate_all` path; ported reissue section with `_panel_content_ok` delegating to `verify_ui_message` (added `check_ticket_link` kwarg, default True — backward compatible).
  - `Journal` gained `version=VERSION` param (same change as #131) so reissue journals under `soft-20261210-v2` separately; all existing callers unchanged.
  - `tests/test_owner_native_design.py`: kept BOTH added tests (wallet gift label + economy bank help fix).
  - `cogs/owner_soft_migration.py`: merged cleanly — #129 `audit` phase + #131 `reissue` phase coexist.
- Preserved #131 guarantees: 9 REISSUE_SLOTS with all-slot preflight, journal intent before send, durable receipt, payload verify, CAS bind (`BindingConflict` contract unwrapped), TicketService `panel_message_id` sync, exact-snapshot-ID delete only, idempotent resume, `recover=send_or_adopt` uncertain-send handling (1 candidate → adopt, 0 in proven window → one resend, >1 → InstallBlocked, history error → InstallBlocked), `PUBLISHABLE_SLOTS` ticket_hub lockout (legacy binding/recovery kept via `ALL_SLOTS`).
- Regenerated `docs/native_payloads/*` and `docs/d8_panels_preview.html` on the integrated tree (ticket_panel now shows `attachment://ticket.webp`).
- Verification on integration HEAD: `test_owner_soft_install.py` 43 passed (all reissue failure-recovery scenarios), `test_social_tickets_pg`+`test_d8_panels`+`test_owner_native_design`+`test_owner_ui_recreate`+`test_owner_ui_audit` 53 passed, journal/migration/recovery files 32 passed. Full `pytest tests/` on integration HEAD: **4359 passed, 7 skipped** (845s). CI on `030b76e9` (PR #132): panel-build, python-and-postgres, docker-build, docker-smoke — all success.
- Artwork status: `ticket.webp` is the authoritative approved illustration (PR #129, commit `12878537`); `ticket.png` draft intentionally not carried over. Gojo/org art, 64 Discord IDs, case/badge pricing remain owner-pending.
- Safety: no merge, no force-push, no Production/Railway/Discord actions; PR #129 work untouched (integration is a separate branch).
