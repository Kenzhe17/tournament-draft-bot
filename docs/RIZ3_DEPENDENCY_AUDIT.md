# RIZ3 MINIMAL — Dependency Audit

Ветка: `feat/riz3-minimal` · Архив: `archive/pre-minimal-2026-12-15` (`4431d357`)

## Активная загрузка (bot_minimal.py → MinimalBot.setup_hook)

| Extension | Команды | Назначение |
|---|---|---|
| `cogs.riz3` | `/create draft`, `/create random`, `/tournament delete`, `/tournament deleteall`, `/tournament log`, `/randomizer` | Турнир + Randomizer |
| ~~`cogs.info`~~ → `archive/info_command/` | `/info` архивирована; Info Card живёт в `cogs.d8_panels` | `/d8panel info` |
| `cogs.vac` | `/vac`, `/unvac`, `/vacs` | VAC-блокировка участия |
| `cogs.voice_control` | `/voice`, `/voice_emergency` | Voice Control Center (owner) |
| `cogs.presence` | — (карточка в #статусы) | Status Card, 15 активностей |
| `cogs.d8_panels` | `/d8panel <slot>` | Публикация карточек: info, roles, org, ratings_voice, ratings_msgs |

Фоновые задачи: `draft_timer_loop`, voice-activity scan (banner_voice_daily),
message counter flush (chat activity), status card loop, audit flush,
settings sync, tournament journal/room recovery, org panel restore,
match card refresh.

## Удалено из активной загрузки

Экономика/REP (`bank, rob, sell, coin_drop, wardrobe, reputation, shop_*`),
игры (`cogs/games/*, pet, team, math_quiz, quiz_time, games/*`),
BR/CashCup/Ultimatum/MM (`br, cashcup*, ultimatum, mm, elo, freefire, bot_settings,
emoji, isolate, server_audit, thread, card_repair, access, banner, banner_admin,
social_panels, social_tickets, booster_roles`), presence REP-контур
(`presence_cost_store`, `/status`, `/presenceops*`).

Файлы удалённых систем НЕ стёрты — доступны в archive-ветке и остаются
в рабочем дереве, но не загружаются.

## Оставшиеся зависимости (проверено)

- `TournamentCog` делегируется из `cogs/riz3.py` — его команды НЕ
  регистрируются (ког не добавляется через add_cog).
- `utils/embeds.py`: `format_player_name` (cosmetics) и `role_badge_for`
  (role_catalog badge_<key>) — read-only отображение; ELO/SR/AVG удалены.
- `views/matches_view.py`: `process_match_result` вызывается с
  `temp_kd_data={}` → ELO/XP/монеты не начисляются (no-op по пустому
  roster); winner flow, audit, journal, room cards сохранены.
- `AdminStats*`/`match_stats_view`/`kd_input_modal` — мёртвый код в
  файлах, недостижимый из UI (fill_stats убран из AdminPanelSelect,
  CaptainFillButton убран из всех Views).
- `player_stats_store` остаётся включённым (DB) — используется
  draft/историей/journal read-path; записи статистики матча отключены
  пустым temp_kd_data.
- `bet_store`, `user_balance_store`, `betting_stats_store` — НЕ
  enable_db в minimal; bet views не загружаются.
- `presence/` сервис: `op_id` опционален — publish без op_id работает;
  `presence_cost_store` не используется.
- `cogs/banner.py`: загружается только `voice_scan_loop`
  (BannerCog инстанцируется вручную, daily banner НЕ стартует).

## Slack-риск / известные отклонения

1. AdminStats-модалки и K/D-код физически остались в `views/` —
   unreachable, кандидат на удаление файлов в следующей итерации.
2. `tournament_journal` показывает K/D-секцию только если
   `temp_match_stats` заполнена (для старых турниров) — для новых
   турниров секция пуста.
3. `match_history_store` пишет записи с kills/deaths=0 — нужно для
   per-player истории; агрегированных таблиц статистики нет.
4. `setup_view` содержит legacy ELO/SKILL-ветки (FormationMode.ELO/
   SKILL) — недостижимы: /create принимает только draft|random.
