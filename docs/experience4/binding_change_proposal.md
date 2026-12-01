# Binding change proposal (Session 01) — НЕ применено

Все предложения — для владельца конфигурации. Session 01 не меняет
env, БД, Discord-настройки или Control Center. Применение любого
пункта — через env на Railway / Control Center владельцем.

## Предлагаемые действия (по приоритету)

### B-1. `BR_ROLE_ID` → пересоздать или обнулить (warning)

- **Факт**: snapshot 404 — роль `1562753480878460938` не существует.
- **Before**: `BR_ROLE_ID=1562753480878460938` (мёртвая ссылка).
- **After (вариант A — если BR-роли нужны)**: пересоздать роль на
  сервере, прописать новый ID в env `BR_ROLE_ID`.
- **After (вариант B — если BR-роль не используется)**: `BR_ROLE_ID=0`
  + удалить из audit-allowlist при чистке.
- **Проверка**: `/admin server_audit` warnings исчезнут;
  `binding_diagnostics` → `ok` или `unset`.

### B-2. `MANAGER_ROLE_ID` → сконфигурировать или признать dead (warning/info)

- **Факт**: null. Используется только в `protected`-наборе
  `moderation_service.check_target` — роль «менеджер» сейчас не
  защищена от наказаний actor_level<3.
- **Before**: `MANAGER_ROLE_ID=0`.
- **After**: ID реальной роли менеджера, либо явное решение
  «роль упразднена» → убрать из `protected`/env (код-правка —
  patch request, не конфиг).
- **Проверка**: `check_target` блокирует warn/timeout на
  менеджере для модератора level 1.

### B-3. Мёртвые bindings — решение владельца (info)

| Атрибут | Факт | Варианты |
|---------|------|----------|
| `MATCH_FOUND_CHANNEL_ID` | 404 + нет consumers | удалить env или оставить для миграции (legacy) |
| `BR_DATA_CHANNEL_ID` | found, нет consumers | удалить env / подключить consumer (владелец фичи) |
| `ULT_ROLE_ID` | 404 + нет consumers | удалить env |
| `MUTE_ROLE_ID` | unset + нет consumers | удалить env (mute — через timeout) |
| `VOICE_CONTROL_ALLOWED_ROLE_IDS` | определён, НЕ импортируется `voice_control.py` | **вероятный баг**: либо подключить проверку доступа, либо удалить. Решение — Session 02 + владелец |

### B-4. `GAMES_CHANNEL_ID`, `INFO_CHANNEL_ID`, `PET_HUNGER_CHANNEL_ID` (unset)

- **Факт**: null — фичи деградируют gracefully (pet hunger
  уведомления, info-панель, games-канал не созданы).
- **After**: при необходимости фич — создать каналы и прописать ID;
  либо оставить unset (поведение «выключено»).
- Не блокер: связанный `feature.pet_enabled`/`feature.shop_enabled`
  флаги сейчас не имеют consumers (см. capabilities.md PR-01).

### B-5. `ACCESS_ROLE_ID` default == `ORG_ROLE_ID` (info)

- **Факт**: `ACCESS_ROLE_ID` имеет hardcoded default
  `1566949895078940672` — совпадает с configured `ORG_ROLE_ID`
  в snapshot. Либо роль Access Academy = орг-роль (осознанно),
  либо дефолт «протёк» в прод.
- **After**: подтвердить у владельца; если разные роли — задать
  `ACCESS_ROLE_ID` явно в env.

### B-6. discord.* PG-настройки — Scope Control Center

- `discord.squad_hub_channel_id`, `discord.recruitment_channel_id`,
  `discord.tournament_channels`, `discord.notification_*`,
  `discord.rep_log_channel_id`, `discord.welcome_channel_id`,
  `discord.organizer_role_ids` — runtime-значения из PG, их
  существование проверяется только `binding_diagnostics`
  (server_audit их не видит — patch request прилагается).
- Действие владельца: прогнать `/admin server_audit bindings`
  (после patch 08) или `tools/`-скрипт диагностики на staging
  и сверить со списком.

## Чего НЕ предлагается

- Авто-пересоздание/перепривязка каналов и ролей — только read-only
  диагностика; любые мутации — руками владельца.
- Изменение `ALLOWED_GUILD_IDS`, токенов, БД — вне scope.
