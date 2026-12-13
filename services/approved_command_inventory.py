"""I9.8 native 4x4 preview, help.entries; reference only, not live registration.

Source: riz3_full_native_4x4_preview.html, section help, 134 paths.
Four conditional paths are intentionally separate; economy gift is disabled.
"""
APPROVED_PATHS = tuple("""/player profile
/player history
/player rank
/player set bio
/player set birthday
/rep
/reputation profile
/reputation stats
/tag claim
/invites
/marry
/player divorce
/birthdays
/браки
/status
/shop
/inventory
/economy balance
/economy bank
/economy pay
/economy sell
/economy bet
/daily
/crime rob
/crime robgroup
/games list
/games blackjack
/games coin_flip
/games high_low
/games guess_number
/whoami
/quiz top
/quiz stats
/quiz history
/tournament hub
/top
/booyah
/player ulti
/player ulti_history
/tournament ультиматум сетка
/tournament ультиматум статус
/tournament ультиматум история
/team status
/vacs
/help
/tournament create
/tournament delete
/tournament log
/tournament br create
/tournament br delete
/tournament ультиматум создать
/tournament ультиматум удалить
/tournament ультиматум исправить
/team create
/team delete
/team admin
/vac
/unvac
/voice
/quiz import
/quiz packs
/quiz v2_prepare
/quiz preview
/quiz approve
/quiz archive
/quiz question
/quiz start
/quiz pause
/quiz resume
/quiz skip
/quiz cancel_round
/quiz stop
/quiz emergency_unlock
/quiz config
/d8panel
/socialpanel
/info publish
/info update
/info status
/info validate
/server role
/server welcome
/server check2fa
/server off
/banner preview
/banner update
/banner status
/banner leaderboard
/banner auto
/getemojiid
/boosterstrip
/voice_emergency
/cardrepair scan
/cardrepair repair
/welcometest
/birthdaytest
/presenceops
/presenceopresolve
/tournament deleteall
/tournament test
/tournament br test_fill
/tournament br test_teams
/tournament br test_stats
/tournament ультиматум test_fill
/tournament ультиматум test_sim
/games stats
/admin edit
/admin fix_userid
/admin fix
/admin debug_emoji
/admin reset
/admin resetprogress
/admin delete_thread
/admin forcedrop
/admin isolate
/admin server_audit
/admin access_status
/admin access_rotate
/admin access_exempt
/admin games_status
/admin game_off
/admin game_on
/admin game_abort
/admin games_stuck
/reputation history
/reputation adjust
/reputation invites_debug
/cashcup create
/cashcup panel
/alert
/тест
/ff info
/ff stats
/economy gift""".splitlines())
CONDITIONAL = frozenset(("/cashcup create", "/cashcup panel", "/alert", "/тест"))
DISABLED = frozenset(("/economy gift",))
GROUP_CHILDREN = {"/economy bank": ("/economy bank status", "/economy bank deposit",
                                    "/economy bank withdraw")}
