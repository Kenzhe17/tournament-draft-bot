# r!z3 Full Experience Audit Matrix

Static command inventory from loaded cogs (bot.py `setup_hook`). Status: INVENTORIED — audit pending. Deployed SHA verified separately.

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
| 17 | `/cardrepair (local group) repair` | `cogs/card_repair.py` | INVENTORIED | — | — | — |
| 18 | `/cardrepair (local group) scan` | `cogs/card_repair.py` | INVENTORIED | — | — | — |
| 19 | `/(root) alert` | `cogs/cashcup.py` | INVENTORIED | — | — | — |
| 20 | `/cashcup (local group) create` | `cogs/cashcup.py` | INVENTORIED | — | — | — |
| 21 | `/cashcup (local group) panel` | `cogs/cashcup.py` | INVENTORIED | — | — | — |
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
| 48 | `/quiztest (local group) start` | `cogs/quiz_test.py` | INVENTORIED | — | — | — |
| 49 | `/(root) approve` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 50 | `/(root) archive` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 51 | `/(root) cancel_round` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 52 | `/(root) categories` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 53 | `/(root) config` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 54 | `/(root) emergency_unlock` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 55 | `/(root) history` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 56 | `/(root) import` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 57 | `/(root) packs` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 58 | `/(root) pause` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 59 | `/(root) preview` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 60 | `/(root) question` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 61 | `/(root) resume` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 62 | `/(root) skip` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 63 | `/(root) start` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 64 | `/(root) stats` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 65 | `/(root) stop` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 66 | `/(root) top` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
| 67 | `/(root) v2_prepare` | `cogs/quiz_time.py` | INVENTORIED | — | — | — |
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
| 80 | `/team (local group) admin` | `cogs/team.py` | INVENTORIED | — | — | — |
| 81 | `/team (local group) create` | `cogs/team.py` | INVENTORIED | — | — | — |
| 82 | `/team (local group) delete` | `cogs/team.py` | INVENTORIED | — | — | — |
| 83 | `/team (local group) status` | `cogs/team.py` | INVENTORIED | — | — | — |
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
