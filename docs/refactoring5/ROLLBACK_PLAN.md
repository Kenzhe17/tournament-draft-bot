# Rollback Plan — SESSION 10

## Код

- Ветка `feat/refactoring5-10-cleanup` изолирована; production (`feat/classic-riz3-cv2`, `main`) не тронута.
- Полный откат: не мержить ветку / `git revert` merge-коммита. Рабочий вариант — revert отдельных коммитов сессии.
- Частичный откат функций: каждый REMOVE — отдельные файлы; hidden-функции возвращаются добавлением `load_extension` + `status="ready"` в `games_config` + `is_active` в `minigames`.

## Данные

- PG: ни одна таблица/строка не удалена и не изменена → откат кода полностью восстанавливает поведение. `pets`, `pet_invitations`, `mm_*`, `ready_checks`, `wardrobes.json`, moderation cases/reports, `user_inventory` удалённых категорий — всё на месте.
- JSON: `data/wardrobes.json`, `data/pets*.json` не тронуты.
- Discord: каналы/роли не удалялись → ничего не нужно восстанавливать на стороне Discord.
- `progress_reset.py` больше не трогает `wardrobes.json` и не проверяет `mm_queues`/`ready_checks` — при откате кода старое поведение вернётся.

## После деплоя (если что-то пойдёт не так)

1. Откатить деплой (Railway — предыдущий образ/коммит).
2. Старые persistent views удалённых систем не восстановятся автоматически — при необходимости повторно запустить старую версию бота (views persistent по custom_id).
3. Данные не пострадали — повторный запуск новой версии безопасен (stores идемпотентны, сиды — upsert).

## Точки невозврата

- Нет. Все деструктивные операции отложены и помечены BLOCKED.
