# ARCHIVE INDEX — r!z3 pre-minimal

Архивная ветка: `archive/pre-minimal-2026-12-15`
Зафиксированный HEAD: `4431d35701fac87ea6d7bb17e9ec3de56e8b62ed`
Рабочая ветка: `feat/riz3-minimal`

Полный исходный код (включая все удалённые из активной загрузки
функции) сохранён в архивной ветке. Восстановление:

```bash
git checkout archive/pre-minimal-2026-12-15
# или
git checkout feat/riz3-minimal -- <path>   # точечное восстановление файла
```

## Удалённые из активной версии функции

| Функция | Файлы (архив) | Замена в minimal |
|---|---|---|
| Экономика (монеты, bank, rob, sell, coin drop, магазин, инвентарь) | `cogs/bank.py`, `cogs/rob.py`, `cogs/sell.py`, `cogs/coin_drop.py`, `cogs/wardrobe.py`, `storage/user_balance_store.py`, `storage/user_bank_store.py`, `storage/shop_*`, `views/*shop*`, `views/bank_wallet_view.py` | нет |
| REP / репутация | `cogs/reputation.py`, `storage/rep_*`, `storage/reputation_store.py`, `services/rep_log.py`, `ratings_board` kind `rep` | нет |
| Игры (blackjack, coin flip, high-low, guess number, quiz, math, pets, marriage, birthdays) | `cogs/games/`, `cogs/pet.py`, `cogs/team.py`, `games/`, `ultimatum/`, `views/*game*`, `cogs/math_quiz.py`, `cogs/quiz_time.py` | нет |
| Ставки на турниры | `views/bet_views.py`, `views/betting_view.py`, `views/bet_modal.py`, `storage/bet_store.py`, `storage/betting_stats_store.py`, `cogs/tournament.py` (betting timer) | удалены кнопки/секции; код в архиве |
| BR / CashCup / Ultimatum / MM | `cogs/br.py`, `cogs/cashcup*.py`, `cogs/ultimatum.py`, `cogs/mm.py`, `views/br_*`, `services/br_*` | нет |
| Тикеты, соц-панели, D8 hub/shop/ticket slots | `cogs/social_tickets.py`, `cogs/social_panels.py`, `services/social_*` | `cogs/d8_panels.py` урезан до info/roles/org/ratings_voice/ratings_msgs |
| `/status` slash-команда, REP-стоимость Presence | `cogs/presence.py` (старая версия), `storage/presence_cost_store.py` | `cogs/presence.py` переписан: бесплатное переключение, карточка `#статусы` |
| ORG-3 | `views/org_role_view.py`, `utils/permissions.py` | удалён слот; остались ORG-1/ORG-2 |
| Прочие команды/петли | `bot.py` setup_hook (betting/birthday/shop loops, economy bridge, ~30 extensions) | `bot_minimal.py` — минимальный setup_hook |
| Slash-команда `/info` (инфо-центр, publish/update/status/validate) | `archive/info_command/cogs_info.py` (копия `cogs/info.py`), `cogs/groups.py` (`info_group` — не регистрируется) | удалена из дерева; Info Card и кнопка «Правила» живут в `cogs.d8_panels` + `services/info_*` |

## Сохранённые функции

- Info Card: `cogs/d8_panels.py` (`/d8panel info`), `services/info_*` (контент/рендер), `storage/info_store.py`; slash `/info` — в `archive/info_command/`
- Role Card: `services/role_catalog.py`, `services/role_selects.py`, D8 slot `roles`
- Status Card: `cogs/presence.py` (новый), presence-сервис `presence/`, канал `STATUS_CHANNEL_ID`
- Welcome Card: `services/welcome_card.py`, `on_member_join` в `bot.py`
- Tournament: `models/tournament.py`, `storage/json_store.py`, `views/{setup,draft,matches,final,teams,room}_view.py`, `services/tournament_*`, `cogs/tournament.py` (делегируется через `cogs/riz3.py`)
- Randomizer: `cogs/riz3.py`, `storage/randomizer_store.py`, `views/randomizer_view.py`
- VAC: `cogs/vac.py`, `storage/vac_store.py`
- Voice Control: `cogs/voice_control.py`, `services/voice_*`
- Рейтинги Voice/Chat: `services/ratings_board.py` (KINDS=voice,msgs), `storage/message_activity_store.py`, `banner_voice_daily`, voice-scan в `cogs/banner.py` (см. замечание ниже)
- Организаторы: `views/org_role_view.py` (ORG-1/2), `utils/permissions.py`

## Замечания

- `cogs/banner.py` (daily banner) в минимальной загрузке не участвует;
  voice-активность для рейтинга требует либо переноса scan-loop,
  либо отдельного решения (см. отчёт о зависимостях).
- Турнирный флоу сохранён "как есть"; K/D-ввод капитанов остался
  частью подтверждения результата (см. отчёт — известное отклонение
  от спеки, требует отдельного рефакторинга WinnerConfirmation).
