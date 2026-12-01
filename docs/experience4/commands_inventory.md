# Experience 4.0 — Commands Inventory (Session 01)

Baseline: `integration/experience4` @ `2a41d63e`.
Метод: статический скан `@*.command(...)` декораторов в `cogs/`
(рекурсивно, включая `cogs/games/`). Ручная сверка decorators:
`guild_only`, `default_permissions`, `has_permissions`,
settings/env-ссылки в теле команды.

## Сводка

| Тип | Кол-во | Примечание |
|-----|--------|------------|
| Slash (`app_commands`) | **145** | все команды `cogs/`, включая подкоманды групп |
| Prefix (`commands.command`) | **1** | `!elo`, `cogs/tournament.py:2028` |
| Итого активно загружаемых | **146** | `bot.py setup_hook` грузит ~30 cogs |
| Legacy-пакет `bot/` | 6 slash | **НЕ загружается** root `bot.py` — отдельный
| | | legacy-бот (`bot/bot.py` + `bot.cogs.*`), мёртвый код |

**Расхождение с BASELINE §3** (~98 prefix + ~91 slash): на HEAD
`2a41d63e` prefix-команд практически нет — интерфейс мигрирован на
slash-группы (`cogs/groups.py` + локальные `app_commands.Group`).
BASELINE-числа, видимо, считались по старому дереву или включали
legacy `bot/`; фактическая классификация ниже — по текущему коду.

## Классификация

- **active** — команда загружается и синхронизируется; доступность
  дополнительно ограничена `guild_allowed` (sync только на
  `ALLOWED_GUILD_IDS`), env-гейтами (`CASHCUP_*`, `VOICE_CONTROL_*`,
  `BR_TEST_*`, `MM_ENABLED`) и `feature.*` флагами там, где
  consumer проверяет их (см. capabilities.md).
- **hidden** — команды без `default_permissions`, но с
  внутренними проверками (`has_permissions`, owner-check,
  `guild_allowed`, `BR_TEST_GUILD_IDS`): видны в списке, но
  отказ внутри handler'а.
- **legacy** — `!elo` (prefix) и весь пакет `bot/` — кандидаты на
  удаление/документирование, решение за владельцем.

## Полная таблица

| Команда | Тип | Файл:строка | Аудитория | Гейты/флаги |
|---------|-----|-------------|-----------|-------------|
| `/admin access-status` | slash | `cogs/access.py:358` | admin | guild_only |
| `/admin access-rotate` | slash | `cogs/access.py:408` | admin | guild_only |
| `/admin access-exempt` | slash | `cogs/access.py:458` | admin | guild_only |
| `/economy bank` | slash | `cogs/bank.py:55` | player | — |
| `/banner preview` | slash | `cogs/banner_admin.py:39` | admin | — |
| `/banner update` | slash | `cogs/banner_admin.py:68` | admin | — |
| `/banner status` | slash | `cogs/banner_admin.py:88` | admin | — |
| `/banner leaderboard` | slash | `cogs/banner_admin.py:119` | admin | — |
| `/banner auto` | slash | `cogs/banner_admin.py:151` | admin | — |
| `/server off` | slash | `cogs/bot_settings.py:26` | admin | feature.coin_drop_enabled, feature.welcome_enabled |
| `/br create` | slash | `cogs/br.py:88` | feature | — |
| `/br delete` | slash | `cogs/br.py:205` | feature | — |
| `/br test_fill` | slash | `cogs/br.py:248` | feature | — |
| `/br test_teams` | slash | `cogs/br.py:289` | feature | — |
| `/br test_stats` | slash | `cogs/br.py:345` | feature | — |
| `/cardrepair scan` | slash | `cogs/card_repair.py:36` | admin | — |
| `/cardrepair repair` | slash | `cogs/card_repair.py:69` | admin | — |
| `/cashcup create` | slash | `cogs/cashcup.py:1973` | feature | — |
| `/cashcup panel` | slash | `cogs/cashcup.py:1992` | feature | — |
| `/alert` | slash | `cogs/cashcup.py:2010` | admin | guild_only |
| `/open-panel` | slash | `cogs/cashcup_test.py:404` | admin | — |
| `/admin force-drop` | slash | `cogs/coin_drop.py:3143` | admin | — |
| `/player ulti` | slash | `cogs/elo.py:32` | player | — |
| `/player ulti_history` | slash | `cogs/elo.py:69` | player | — |
| `/getemojiid` | slash | `cogs/emoji.py:19` | admin | default_permissions(admin), perm-check |
| `/ff info` | slash | `cogs/freefire.py:110` | feature | — |
| `/ff stats` | slash | `cogs/freefire.py:150` | feature | — |
| `/games coin_flip` | slash | `cogs/games/coin_flip.py:507` | player | feature.minigames_enabled |
| `/games dice_roll` | slash | `cogs/games/dice_roll.py:259` | player | — |
| `/games guess_number` | slash | `cogs/games/guess_number.py:329` | player | — |
| `/games high_low` | slash | `cogs/games/high_low.py:313` | player | — |
| `/games roulette` | slash | `cogs/games/roulette.py:441` | player | — |
| `/games stats` | slash | `cogs/games/stats.py:23` | player | perm-check |
| `/info publish` | slash | `cogs/info.py:147` | admin | — |
| `/info update` | slash | `cogs/info.py:187` | admin | — |
| `/info status` | slash | `cogs/info.py:227` | admin | — |
| `/info validate` | slash | `cogs/info.py:266` | admin | — |
| `/admin isolate` | slash | `cogs/isolate.py:32` | admin | — |
| `/games mathquiz` | slash | `cogs/math_quiz.py:251` | player | — |
| `/mm squad` | slash | `cogs/mm.py:162` | feature | perm-check, discord.notification_channel_id, discord.notification_role_id |
| `/mm mm-freechannel` | slash | `cogs/mm.py:168` | feature | perm-check, discord.notification_channel_id, discord.notification_role_id |
| `/mm delete` | slash | `cogs/mm.py:257` | feature | perm-check, discord.notification_channel_id, discord.notification_role_id |
| `/mm test` | slash | `cogs/mm.py:285` | feature | perm-check, discord.notification_channel_id, discord.notification_role_id |
| `/setup-server` | slash | `cogs/mod.py:81` | moderator | — |
| `/configure` | slash | `cogs/mod.py:101` | moderator | — |
| `/panel` | slash | `cogs/mod.py:131` | moderator | — |
| `/warn` | slash | `cogs/mod.py:139` | moderator | — |
| `/timeout` | slash | `cogs/mod.py:149` | moderator | — |
| `/untimeout` | slash | `cogs/mod.py:162` | moderator | — |
| `/kick` | slash | `cogs/mod.py:173` | moderator | — |
| `/ban` | slash | `cogs/mod.py:182` | moderator | — |
| `/unban` | slash | `cogs/mod.py:191` | moderator | — |
| `/revoke` | slash | `cogs/mod.py:204` | moderator | — |
| `/note` | slash | `cogs/mod.py:212` | moderator | — |
| `/history` | slash | `cogs/mod.py:222` | moderator | — |
| `/case` | slash | `cogs/mod.py:232` | moderator | — |
| `/reports` | slash | `cogs/mod.py:246` | moderator | — |
| `/appeals` | slash | `cogs/mod.py:252` | moderator | — |
| `/delete-message` | slash | `cogs/mod.py:258` | moderator | — |
| `/purge` | slash | `cogs/mod.py:287` | moderator | — |
| `/evidence` | slash | `cogs/mod.py:305` | moderator | — |
| `/voicemute` | slash | `cogs/mod.py:348` | moderator | — |
| `/voiceunmute` | slash | `cogs/mod.py:352` | moderator | — |
| `/voicedeafen` | slash | `cogs/mod.py:356` | moderator | — |
| `/voiceundeafen` | slash | `cogs/mod.py:360` | moderator | — |
| `/voicemove` | slash | `cogs/mod.py:364` | moderator | — |
| `/slowmode` | slash | `cogs/mod.py:383` | moderator | — |
| `/stats` | slash | `cogs/mod.py:402` | moderator | — |
| `/report` | slash | `cogs/mod.py:468` | moderator | — |
| `/appeal` | slash | `cogs/mod.py:485` | moderator | — |
| `/pet profile` | slash | `cogs/pet.py:115` | feature | — |
| `/pet release` | slash | `cogs/pet.py:120` | feature | — |
| `/pet coowner` | slash | `cogs/pet.py:154` | feature | — |
| `/pet coowner_remove` | slash | `cogs/pet.py:223` | feature | — |
| `/pet catalog` | slash | `cogs/pet.py:293` | feature | — |
| `/pet top` | slash | `cogs/pet.py:307` | feature | — |
| `/reputation profile` | slash | `cogs/reputation.py:437` | player | — |
| `/reputation history` | slash | `cogs/reputation.py:509` | player | — |
| `/reputation stats` | slash | `cogs/reputation.py:550` | player | — |
| `/reputation rep-adjust` | slash | `cogs/reputation.py:578` | player | — |
| `/tag claim` | slash | `cogs/reputation.py:647` | player | — |
| `/invites` | slash | `cogs/reputation.py:706` | player | — |
| `/reputation invites-debug` | slash | `cogs/reputation.py:731` | player | — |
| `/crime rob` | slash | `cogs/rob.py:600` | player | perm-check |
| `/crime robgroup` | slash | `cogs/rob.py:672` | player | perm-check |
| `/economy sell` | slash | `cogs/sell.py:147` | player | — |
| `/admin server-audit` | slash | `cogs/server_audit.py:32` | admin | guild_only, default_permissions(admin), perm-check |
| `/team create` | slash | `cogs/team.py:33` | feature | — |
| `/team delete` | slash | `cogs/team.py:39` | feature | — |
| `/team status` | slash | `cogs/team.py:65` | feature | — |
| `/team admin` | slash | `cogs/team.py:114` | feature | — |
| `/admin delete_thread` | slash | `cogs/thread.py:29` | admin | — |
| `/tournament create` | slash | `cogs/tournament.py:262` | feature | discord.tournament_channels, feature.tournaments_enabled |
| `/tournament delete` | slash | `cogs/tournament.py:525` | feature | — |
| `/tournament deleteall` | slash | `cogs/tournament.py:582` | feature | — |
| `/tournament log` | slash | `cogs/tournament.py:636` | feature | — |
| `/tournament test` | slash | `cogs/tournament.py:651` | feature | — |
| `/top` | slash | `cogs/tournament.py:910` | mixed | — |
| `/help` | slash | `cogs/tournament.py:927` | mixed | — |
| `/economy balance` | slash | `cogs/tournament.py:938` | player | — |
| `/server check2fa` | slash | `cogs/tournament.py:966` | admin | perm-check |
| `/shop` | slash | `cogs/tournament.py:1036` | mixed | — |
| `/inventory` | slash | `cogs/tournament.py:1044` | mixed | — |
| `/games list` | slash | `cogs/tournament.py:1087` | player | — |
| `/games blackjack` | slash | `cogs/tournament.py:1215` | player | — |
| `/player profile` | slash | `cogs/tournament.py:1368` | player | — |
| `/player set bio` | slash | `cogs/tournament.py:1384` | player | — |
| `/player set player-set-birthday` | slash | `cogs/tournament.py:1406` | player | — |
| `/player history` | slash | `cogs/tournament.py:1492` | player | — |
| `/rep` | slash | `cogs/tournament.py:1524` | mixed | — |
| `/marry` | slash | `cogs/tournament.py:1606` | mixed | — |
| `/player divorce` | slash | `cogs/tournament.py:1646` | player | — |
| `/birthdays` | slash | `cogs/tournament.py:1672` | mixed | — |
| `/браки` | slash | `cogs/tournament.py:1692` | mixed | — |
| `/birthdaytest` | slash | `cogs/tournament.py:1716` | mixed | — |
| `/welcometest` | slash | `cogs/tournament.py:1727` | mixed | default_permissions(admin), perm-check |
| `/player rank` | slash | `cogs/tournament.py:1746` | player | — |
| `/economy bet` | slash | `cogs/tournament.py:1811` | player | — |
| `/booyah` | slash | `cogs/tournament.py:1996` | mixed | — |
| `/elo` | prefix | `cogs/tournament.py:2028` | legacy | — |
| `/admin edit` | slash | `cogs/tournament.py:2044` | admin | — |
| `/admin fix_userid` | slash | `cogs/tournament.py:2121` | admin | default_permissions(admin), perm-check |
| `/admin fix` | slash | `cogs/tournament.py:2144` | admin | default_permissions(admin), perm-check |
| `/economy pay` | slash | `cogs/tournament.py:2388` | player | — |
| `/economy gift` | slash | `cogs/tournament.py:2476` | player | — |
| `/admin debug_emoji` | slash | `cogs/tournament.py:2643` | admin | — |
| `/whoami` | slash | `cogs/tournament.py:2694` | mixed | — |
| `/daily` | slash | `cogs/tournament.py:2775` | mixed | — |
| `/server role` | slash | `cogs/tournament.py:2863` | admin | — |
| `/server welcome` | slash | `cogs/tournament.py:2888` | admin | — |
| `/admin reset` | slash | `cogs/tournament.py:2925` | admin | — |
| `/admin resetprogress` | slash | `cogs/tournament.py:2957` | admin | — |
| `/ультиматум создать` | slash | `cogs/ultimatum.py:210` | feature | — |
| `/ультиматум удалить` | slash | `cogs/ultimatum.py:259` | feature | — |
| `/ультиматум сетка` | slash | `cogs/ultimatum.py:279` | feature | — |
| `/ультиматум статус` | slash | `cogs/ultimatum.py:298` | feature | — |
| `/ультиматум история` | slash | `cogs/ultimatum.py:340` | feature | — |
| `/ультиматум исправить` | slash | `cogs/ultimatum.py:370` | feature | — |
| `/ультиматум test_fill` | slash | `cogs/ultimatum.py:391` | feature | — |
| `/ультиматум test_sim` | slash | `cogs/ultimatum.py:471` | feature | — |
| `/vac` | slash | `cogs/vac.py:229` | admin | — |
| `/unvac` | slash | `cogs/vac.py:339` | admin | — |
| `/vacs` | slash | `cogs/vac.py:383` | admin | — |
| `/voice` | slash | `cogs/voice_control.py:375` | admin | VOICE_CONTROL_ENABLED |
| `/voice-emergency` | slash | `cogs/voice_control.py:1923` | admin | — |
| `/player wardrobe` | slash | `cogs/wardrobe.py:614` | player | — |

## Примечания по группам

- `/admin` — 13 команд: access-*, debug_emoji, delete_thread,
  edit, fix, fix_userid, force-drop, isolate, reset,
  resetprogress, server-audit. Все admin/owner-gated внутри.
- `/server` — off (feature.coin_drop+welcome), check2fa,
  role, welcome.
- `/mm` — squad, mm-freechannel, delete, test — все
  `has_permissions(administrator)` + MM_ENABLED/feature.matchmaking.
- `/cashcup create|panel`, `/alert`, `/open-panel` —
  грузятся только при `CASHCUP_ENABLED` (+`CASHCUP_TEST_ENABLED`
  для open-panel); `bot.py:359-364`.
- `/voice`, `/voice-emergency` — `VOICE_CONTROL_ENABLED` env.
- `/br test_*` — `BR_TEST_ENABLED` + guild ∈ `BR_TEST_GUILD_IDS`.
- `/ff info|stats` — `FREEFIRE_API_KEY` (env, проверка внутри).
- `/cardrepair scan|repair` — служебные, admin-facing.
- `/pet *`, `/team *`, `/tournament *`, `/ультиматум *` —
  Squad Hub сценарии; связаны с P0-01 (team_store).
- `cogs/mod.py` — `ModeratorCog(GroupCog, 'mod')`, но команды
  объявлены `@app_commands.command` → регистрируются как
  top-level slash (`/setup`, `/warn`, `/ban`, …), а не `!mod warn`.
  `group_name='mod'` фактически не используется для slash;
  внутри — `_require(interaction, minimum_level)` (RBAC).
- Legacy `bot/` пакет: `bot/bot.py` + 4 cogs, 6 slash-команд
  (tournament create/delete/replace, captains add, players add,
  draft start). Root `bot.py` его не импортирует → **dead code**;
  классифицирован как legacy, удаление — решение владельца.
