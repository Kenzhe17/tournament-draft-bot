# Refactoring 5.0 — Owner Decisions (Session 10)

Источник: ТЗ «SESSION 10 — r!z3 Global Refactoring 5.0».
Этот файл фиксирует решения владельца и их статус на HEAD базы.

## Статус на момент аудита

| Решение | Статус в базе `integration/experience4@c24e69f8` |
|---|---|
| OCR-распознавание скриншотов | **Уже удалено** коммитом `212a23a0` («remove OCR/PNG pipeline»). Остатки: feature-флаг `feature.ocr_enabled`, поле `Tournament.ocr_sessions`, RBAC-ключ `ocr.manage`, dev-скрипты `tools/*ocr*`, документация. |
| Ranked Matchmaking | Активен: `cogs/mm.py`, `views/mm_*`, `storage/mm_search_store`, `ready_check_store`, `services/match_channel_pool`, `utils/smart_balance`, PG-таблицы `mm_queues`, `ready_checks`. |
| Питомцы | Активны: `cogs/pet.py`, `storage/pet_store.py`, `services/pet_*`, `models/pet*`, PG-таблицы `pets`, `pet_invitations`, JSON `data/pets*`. Глубоко интегрированы в rob/sell/case/tournament pay+gift/shop. |
| Гардероб Free Fire | Активен: `cogs/wardrobe.py`, `storage/wardrobe_store.py`, категория `wardrobe` в SHOP 2.0, purchase-kind `wardrobe`. `/ff` использует общий `services/ff_catalog.py` — сохраняется. |
| Модерация | Активна: `cogs/mod.py`, `cogs/moderation.py` (GIF-триггеры), `services/moderation_service.py`, `storage/moderation_store.py`, `views/mod_panel.py`, CC endpoints `/api/admin/moderation/cases|reports`, panel `Moderation.tsx`. **Пересечения с сохраняемым**: `voice_control` использует `moderation_store.voice_state`; `cashcup`/`cashcup_test` используют `moderation_service.is_admin`; `admin_actions` имеет `moderation.*` actions. |
| Мини-игры | `cogs/games/{coin_flip,dice_roll,guess_number,high_low,roulette,stats}.py`, `cogs/math_quiz.py`, `views/games_view.py` + `storage/games_config.py` (7 игр), legacy-пакет `games/` (~40 модулей, жив только blackjack). |
| Legacy `bot/` | Пакет `bot/` (12 файлов) — **ноль импортёров** в runtime; не копируется в Docker-образ (`Dockerfile` копирует только `bot.py`). REMOVE. |
| Squad purpose | Поле `purpose` в `teams`/`lfg_profiles` (PG), UI-фильтры в `views/squad_panels.py`. Удаляется только UI-фильтрация; колонка БД сохраняется. |
| Cash Cup | `cogs/cashcup.py` (3423 строки, `/cashcup` group — organizer tools), `cashcup_public.py` (публикации сетки), `cashcup_test.py` (env-gated). Скрыть из публичной навигации/справки. |

## Решения владельца (приоритет над Experience 4.0)

- MM: прежнее «скрыть» заменено на **полное удаление**.
- Все пункты «полностью удалить» / «скрыть, сохранив реализацию» /
  «сохранить» — см. ТЗ SESSION 10 §2. Данный файл — его каноническая
  фиксация; изменения решений фиксируются здесь же.

## Зафиксированные конфликты и примечания

1. `moderation_service.is_admin` — общий permission-helper, используется
   CASH CUP. При удалении mod-системы helper переносится/дублируется
   в `utils/permissions` (см. DEPENDENCY_MAP).
2. `moderation_store.voice_state` — нужен Voice Control Center
   (сохраняется). Store частично сохраняется; case/report/appeal API
   удаляются из активного кода.
3. `feature.minigames_enabled` после удаления MM-игр покрывает только
   Blackjack — флаг сохраняется.
4. Exp4-сессии 06 (Player Hub, PR #83) и 07 (Onboarding/Help, локальная
   ветка `c564ca3e`) **не влиты** в `integration/experience4` на момент
   старта Session 10. Данная ветка базируется на `c24e69f8` и не
   включает их работу; интеграция — отдельное решение Session 08 exp4.
