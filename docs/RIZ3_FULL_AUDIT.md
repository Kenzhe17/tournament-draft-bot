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

### Surface findings (code-level audit)

- **Shop 2.0** — PASS(code): SELL_RATE=0.5 single source (`models/shop_item.py`), sell payout + case duplicate compensation share `item.sell_price`; 4 cases (basic/premium/elite/special); 20 badges via `services/badge_catalog.py` (5/5/5/5 rarity). Badge/case prices await owner approval — not treated as approved.
- **Profile 3.0** — PASS(code): avatar thumbnail, ELO/SR (`skill_rating`), `last_elo_change`, match stats, ult ratings in `services/profile_card.py` + `panel_factories.py`.
- **Social REP/invites** — PASS(code): `REP_INVITE_AMOUNT=3` default, invite attribution + verification window, `/invites` stats (`cogs/reputation.py`).
- **Presence** — PASS(code, partial): first install free / switch 3 REP (`INSTALL_COST_REP`, `first_install_used`), session timer in `presence_tracker` (online_since, <60s same session). Per-card usage counters + r!z3 link live in external PRESENCE_SERVICE — BLOCKED for repo-side verification.
- **Games** — PASS(code): only guess_number/coin_flip/high_low/blackjack `status=ready` in `storage/games_config.py`; two coin faces heads/tails GIF assets; durable settlement via `game_rules`; old minigame commands commented out in tournament.py; dice_roll/roulette/math_quiz cogs not loaded.
- **Quiz Time V2** — PASS(code): `/quiz` GroupCog, DEFAULT_PAUSE_S=10 (clamp 5–120), aliases preserved verbatim, single_message render mode, PG session store.
- **Tournaments** — PASS(code): sizes 8/16/32, formation draft/balanced-sr/random (draft default), 4x4 match channels `cs-4x4-match-N`.
- **BR rooms** — PASS(code): crash-safe publication via pending_publication + adopt-on-restart, namespace custom_ids, notify-role ownership tracking.
- **Ultimatum** — PASS(code): double elimination solo/duo, persistent `ult2:*` custom_ids, bracket/matches/org views.
- **VAC** — PASS(code): fail-closed `VacCheckUnavailable` on PG outage (commit f7587cdc).
- **MM (hidden)** — OBSERVED: `cogs/mm.py` exists with MM_ENABLED + feature flag but is NOT loaded in bot.py → /mm unregistered. Per owner history (82d54547 removal, b6663b3e hide-flag) this matches 'hidden MM — do not remove'. Flagged for owner confirmation; no change made.
- **Whoami** — PASS(code): 2500-answer catalog, rarity weights, anti-repeat 50, 3h cooldown, atomic PG claim, careful publish/refund semantics.
- **Spontaneous chat events** — PASS(code): coin_drop cog loaded, `spontaneous_events` PG index, natural trigger + `/admin forcedrop`.
- **Voice Control 2.0** — PASS(code): persistent public panel (`vc_open_panel`), ephemeral personal panels w/ TTL, PG state, VOICE_CONTROL_ENABLED fail-closed for mutations.
- **Org card** — PARTIAL: OrgPanelView + ui_bindings slot 'org', access-role gating (`has_access_role`). 'REP-only rating' requirement could not be confirmed against a spec doc — BLOCKED pending approved reference.
- **Roles panel** — PASS vs approved source: catalog.json = approved I8.8 copy (15 regular + 5 booster color, 6 functional, 3 notification). Task text said '16 color, 6 booster' — discrepancy vs approved artifact noted; code follows approved catalog. Role IDs pending owner provisioning (fail-closed without role_map).
- **Info panel** — PASS(code): SOFT_INFO_COPY, real ticket link from live binding, rules/FAQ buttons, info.webp art.
- **Welcome** — PASS(code): real `member_count`, soft config verified routes, welcome.png banner.
- **Ticket lifecycle** — PASS(code): restore on ready (PR #128), archive ACL fail-closed, durable create/claim/close/reopen, panel reissue in PR #131.
- **Duplicate route check** — PASS: no duplicate command names within same scope (`/top` tournament vs `/quiz top` are different scopes).

### Blockers

- ticket.png artwork approval (PR #131) — draft only.
- Gojo/org artwork source missing.
- 64 Discord role/emoji IDs await owner provisioning (`tools/discord_provision.py --apply`).
- Case/badge prices await owner approval.
- Presence per-card usage counters + r!z3 link — external service, unverifiable from repo.
- Org 'REP-only rating' spec reference missing.
- Live Discord/Railway state unverifiable from this environment.
