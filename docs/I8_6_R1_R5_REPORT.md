# I8.6 — Full R1–R5 Integration: отчёт

Ветка `integration/presence-social-i8`. База I8.5: `cb1fd9d1`.
Финальный SHA интеграции R1–R5: `ef80054c` (коммиты ниже).
Bundle: `riz3_I8_3_integration_bundle` — review-only, применён вручную
с адаптацией anchors под Presence+D8 HEAD. Production deploy,
изменения балансов, компенсации, публикация панелей и серверные
роли не выполнялись.

## Коммиты этапов

| Этап | SHA | Содержание |
|---|---|---|
| R1.3 | `5e7bed89` | cashcup/wardrobe admission gates; purchase() retired_item; shop2_view фильтрация категорий |
| R2.3 | `00385a7a` | /tournament hub, приватные Classic/BR/Ultimatum views, squad catalog (фильтр до LIMIT, 8/стр до 50, сохранение страницы/фильтров, update-only, cross-guild защита, SR cache) |
| R3.7 | `3e8080be` | Control Center 2.0: games is_active, owner-only shop CRUD, economy adjustments (durable idempotency), feature flags vs runtime, диагностика RAM/CPU/PG/Redis/Gateway, SHA-256 backups→staging, server statistics + ServerStatistics.tsx |
| R4.6 | `f53c370c` | Wallet/bank card (Modal→confirm→once→ledger), Inventory 2.0, item_gifts (флаг выключен), analytics reports, /bank status + /economy balance → open_private |
| R5.1 | `8bc9e790` | perf_metrics, tournament_update_cache (LiveLocks/LRU/fingerprint/message_signature) |
| R5.2 | `64f3304f` | PG pool lifecycle, Redis client hardening |
| R5.3 | `80cc4279` | RecoveryTasks (один READY pass, named loops), recovery card guild check, bot.py lifecycle + R1.3 retirement cogs |
| R5.4+R2.3+R4.6 | `474abb09` | pay_key ledger, expected_quote, shop2 retired+quote, tournament hub+wallet |
| R5.5 | `1cb17b61` | access_panel pilot guard, squad configured-ID routing |
| R5.6 | `0dfa811b` | blackjack async render budget + text fallback, log_hygiene |
| R5.7 | `4d13a65f` | reconstruction_plan read-only dry-run + inverse plan |
| D8 overlay | `2e44bde8` | 13 social_overlay файлов + org verify_org_press |
| D8↔R wiring | `b7d09b5c` | shop_hub «Инвентарь», wallet→bank_wallet_view, server_statistics из panel_message_daily/banner_voice_daily, flush-on-unload + retry-merge счётчика |
| Regression | `ef80054c` | доступ «Доступ» fail-closed, LiveLocks.clear, тесты под новые контракты |

Примечание: однострочный fix `social_panel_style.py` (3-я кнопка
«Инвентарь») попал в пользовательский коммит `3a00b71e` — содержимое
корректно, атрибуция смешанная; историю не переписывал.

## Матрица R1–R5

| Требование | Статус | Комментарий |
|---|---|---|
| R1.1–R1.2 фильтры/отключение Squad | integrated | squad_store purpose-filter cleanup (в составе R2.3, не применён дважды) |
| R1.3 retirement & cleanup | integrated | pets/eggs/wardrobe/frames/bundles: новые покупки закрыты, recovery и исторические данные сохранены, R1.4 с компенсациями НЕ применялся |
| R2.3 Tournament & Squad | integrated | hub + private views + catalog + guards; Player Hub не создавался |
| R3.1 games is_active | integrated | games_api, только is_active editable |
| R3.2 shop/services owner CRUD | integrated | shop_api owner-only, архив без реактивации retired |
| R3.3 economy adjustments | integrated | durable idempotency, UUID action_id, честный статус |
| R3.4 feature flags | integrated | settings_panel_policy: saved vs runtime, protected/pending/read-only |
| R3.5 диагностика | integrated | runtime_diagnostics + ops_api/system_api |
| R3.6 backups | integrated | tools/riz3_backup.py, SHA-256, staging restore, owner-only status |
| R3.7 статистика | integrated | server_statistics + ServerStatistics.tsx; messages_7d/voice_seconds_7d из источников I8.5 |
| R4.1–R4.3 аналитика | integrated | economy_flow/game/shop analytics reports + panel страницы |
| R4.4 Inventory 2.0 | integrated | коллекция/архив/фильтры/избранное/история/экипировка; подключена к D8 «Инвентарь» |
| R4.5 подарки предметов | partial | item_gifts реализован, `RIZ3_ITEM_GIFTS_SINGLE_WRITER` выключен по умолчанию — до транзакционной защиты отключён, как требовано |
| R4.6 wallet/bank | integrated | bank_wallet_view подключён к D8 «Кошелёк» (fallback — статическая карточка) |
| R5.1 perf | integrated | fingerprint/LRU/LiveLocks, таймеры не замедлены |
| R5.2 PG/Redis | integrated | pool_lifecycle, bounded waits, reconnect |
| R5.3 recovery | integrated | RecoveryTasks, no duplicate recovery, guild guard на карточке |
| R5.4 идемпотентность | integrated | pay_key, expected_quote, one-time confirm, owner/guild guards |
| R5.5 panel bindings | integrated | текущие ui_panel_bindings/D8 publishers сохранены, не заменены |
| R5.6 blackjack render | integrated | async budget, text fallback, log hygiene; G1.1 визуал — I8.7 |
| R5.7 reconstruction | integrated | read-only dry-run + inverse plan, без авто-мутаций |

## Закрытие требований I8.5 (контрольная проверка)

- 15 Presence-оформлений и счётчики: сохранены (коммит 3a00b71e —
  REP-стоимость смены оформлений, работа владельца ветки).
- Все D8 панели, реальные источники рейтингов, persistent dispatchers,
  CAS, fail-closed, настройки профиля/ELO delta, ORG-роли — без изменений.
- Счётчик сообщений: рестарт → финальный flush в cog_unload;
  ошибка flush → счётчики возвращаются в pending (retry); конкурентные
  записи — один event loop + executemany в одной tx; guild isolation —
  ключ (guild_id, day) + WHERE guild_id; границы недели — day в
  Asia/Almaty как у banner_voice_daily. Неизвестная история не выдаётся
  за нулевую: leaderboard читает только реально записанные строки.
- Магазин/коллекция/кошелёк: SHOP 2.0 + Inventory 2.0 + bank_wallet_view
  R4.6 подключены к D8 «боты» (Магазин/Кошелёк/Инвентарь).
  gift_service (деньги) и item_gifts (предметы) разделены; «Ограбление»
  в панельном интерфейсе отсутствует.

## Проверки на финальном SHA

- pytest tests/ (real-PG pgserver), финальный прогон на `f18aba27`:
  **3995 passed, 8 skipped, 19 errors, 0 failed** (~16 мин).
  Все 19 errors — в `tests/test_presence_rep_cost_pg.py`, незакоммиченном
  WIP владельца ветки (presence REP-стоимость): fixture не создаёт
  таблицу `shop_operations` в своём pg-инстансе. К коду I8.6 отношения
  не имеет; committed-код полностью зелёный. Ранее падавшие 18F+38E
  исправлены (см. коммит `ef80054c`).
- React/Vite: `npm run build` (tsc -b && vite build) — OK,
  dist 322 kB JS / 17 kB CSS.
- Native Discord serialization: `View.to_components()` для
  profile_hub/shop_hub/ticket_hub/roles — JSON-safe; ratings cards
  проверены pg-тестами (LayoutView тот же механизм).
- Docker build/smoke: **не выполнено — docker недоступен в окружении**;
  Dockerfile не менялся этапами I8.6.
- Аудит повторов/восстановления: idempotency тесты (shop_ops,
  admin_finance_ops, game_sessions, bank card Once) — green.

## Известные блокеры / остатки

1. `RIZ3_ITEM_GIFTS_SINGLE_WRITER` — выключен (требование). Item gifts
   ждут подтверждённой транзакционной защиты.
2. `cogs/social_tickets.py` — НЕ зарегистрирован: overlay требует
   миграцию `sql/social_tickets.sql` и guild-specific config. Кнопка
   «Создать тикет» D8 ведёт на реальный канал тикетов, не на этот cog.
3. Docker smoke — нет docker в окружении.
4. G1.x (Games Experience 2.0): кандидаты G1.1–G1.7 прочитаны; все
   pinned к старым base (83ea263/24aa6db) — потребуют ручной сверки
   anchors с текущим HEAD (R5.6 blackjack, R2 tournament, G1.3/1.4
   recovery-hunk совместимость с R5.3 уже отмечена в HANDOFF).
   Флаги art/animation по умолчанию выключены; production не трогаем.
5. Пользовательский WIP в working tree (presence REP-стоимость,
   5 файлов) — не закоммичен и не проверен этим этапом.
