# I9.8 — Staging E2E: подготовка

Staging НЕ production: отдельный Discord-сервер, отдельный
токен бота, отдельная PostgreSQL, отдельный `DATA_DIR`.
Production token/DB/сервер не использовать.

## 1. Окружение

| Параметр | Значение |
|---|---|
| Ветка/SHA | `integration/presence-social-i8` @ `d5e73d14` (или новее) |
| `DISCORD_TOKEN` | токен staging-бота (НЕ production) |
| `DATABASE_URL` | отдельная staging-БД (pgserver/контейнер) |
| `DATA_DIR` | пустой каталог staging-данных |
| `RIZ3_BOOSTER_STRIP_ENABLED` | `0` (OFF — не активировать) |
| `EMOJI_BADGE_*`, `EMOJI_ASSET_*` | пусто на старте → Unicode fallback; заполнить после provisioning |
| `discord.role_map` | пусто → roles-панель fail-closed (проверить!) |

## 2. Provisioning staging-сервера (владелец)

`python tools/discord_provision.py --snapshot snap.json` —
offline план; `--live` — read-only проверка staging-гильдии;
`--apply` — только на staging, никогда на production.
Ожидается: 29 ролей + 35 эмодзи = 64 назначения.
После создания — записать ID в `discord.role_map` и
`EMOJI_BADGE_*`/`EMOJI_ASSET_*`.

## 3. Сценарии проверки

1. **Панели**: `/d8panel` publish всех слотов; info/roles с
   утверждёнными webp; ticket_panel за гейтом.
2. **Роли**: заполнить role_map → selects выдают ровно одну
   цветовую роль, смена снимает предыдущую; бустер-гейт;
   9 доп. ролей; admin/organizer/bot/member не через select.
3. **Эмодзи**: 35 custom emoji отображаются; читаемость
   16–20px на light/dark темах; Unicode fallback до загрузки.
4. **Presence**: установка оформления — 3 REP (первая бесплатно),
   повтор последнего бесплатно.
5. **Инвайты**: +3 REP за подтверждённое приглашение.
6. **Магазин/коллекция**: покупка badge_*, экипировка, продажа
   за `sell_price` (50%), дубликат в кейсе = 50%.
7. **Кейсы**: 4 стандартных — шансы из drop_rates; кастомные
   кейсы не затронуты; шансы в UI совпадают с расчётом.
8. **Игры**: blackjack/coin_flip/guess_number/high_low —
   лимиты G3, GIF монеты, recovery после рестарта.
9. **Badge-reset (staging only!)**: `tools/badge_catalog_reset.py
   --apply --data-dir <staging>` → `post_check.clean == true`;
   инвентарь/избранное/кейсы консистентны; финансовая история
   цела. Проверить идемпотентность повторным запуском.
10. **Рестарт**: persistent views (кнопки работают после
    перезапуска), booster lifecycle sweep, game session recovery.
11. **Экономика**: `/economy sell` — продажа за `sell_price`
    (50%), без pet-бонусов; `/economy pay` и `/economy gift` —
    комиссия 10%, pet-способности (Щедрый перевод/Торговый нюх)
    остаются — утверждённая механика, зафиксировать фактическое
    поведение в отчёте.
12. **Desktop + mobile**, ephemeral-флоу, Control Center.

## 4. Критерии выхода

- Все сценарии §3 без дефектов; fail-closed состояния
  задокументированы.
- `post_check.clean == true` после badge-reset на staging.
- Отчёт по gradient/role-icons при реальном premium_tier.
- Список отклонений → решение владельца до production.
