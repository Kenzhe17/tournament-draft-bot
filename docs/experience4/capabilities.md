# Experience 4.0 — Capabilities & config consumer-map (Session 01)

Baseline: `integration/experience4` @ `2a41d63e`.
Реализация: `services/capabilities.py` (новый файл, Session 01 zone).

## 1. API-контракт

```python
async def resolve_capabilities(guild_id: int | None) -> frozenset[str]
async def diagnose_capabilities(guild_id: int | None) -> CapabilitiesDiagnostics
```

- `resolve_capabilities` — эффективный набор capability-ключей для
  UI `UiAction.requires` (UI_CONTRACT C-3). **Fail closed**: пустой
  frozenset покрывает и явный OFF, и недоступность конфигурации,
  и чужой guild.
- `diagnose_capabilities` — тот же расчёт + типизированные статусы
  (`CapabilityStatus.source`: `setting` / `setting+env` / `env` /
  `unregistered` / `degraded` / `error` / `guild_blocked`), чтобы
  отличать «выключено флагом» от «не удалось прочитать конфиг».
- Кэшей в модуле нет — `settings_service` уже кэширует и
  инвалидирует через PG LISTEN/NOTIFY + 30s poll.

### Правила fail-closed (проверено тестами `tests/test_capabilities.py`)

| Условие | Результат |
|---------|-----------|
| `guild_id` задан и ∉ `ALLOWED_GUILD_IDS` | пустой набор, `guild_permitted=False` |
| `settings_service.available == False` | ни одна `feature.*` не выдаётся; `degraded=True` |
| Ключ не в `_REGISTRY` | `unregistered`, capability не выдаётся |
| `get()` бросил исключение | `error`, capability не выдаётся |
| `guild_id=None` | global-scope чтение (без guild_blocked) |
| env-гейт OFF при feature-флаге ON | capability не выдаётся (`setting+env`) |

### Capability-ключи

Имена выводятся из реестра динамически: каждый
`feature.<name>_enabled` (type=bool) → capability `<name>`.
Сейчас зарегистрировано 10: `tournaments`, `matchmaking`,
`minigames`, `shop`, `ocr`, `welcome`, `coin_drop`, `pet`,
`betting`, `betting_odds`.

Env-only capabilities (deployment kill-switch, без feature-флага):

| Capability | Источник | Семантика |
|------------|----------|-----------|
| `voice_control` | `VOICE_CONTROL_ENABLED` | `/voice`, `/voice-emergency` |
| `cashcup` | `CASHCUP_ENABLED` | `/cashcup`, cog грузится условно |
| `cashcup_test` | `CASHCUP_TEST_ENABLED` ∧ `CASHCUP_ENABLED` | `/open-panel` (staging) |
| `br_test` | `BR_TEST_ENABLED` ∧ guild ∈ `BR_TEST_GUILD_IDS` | `/br test_*` |
| `freefire` | `FREEFIRE_API_KEY` непустой | `/ff info|stats` |

Feature+env: `matchmaking` = `feature.matchmaking_enabled` ∧
`MM_ENABLED` (env читает `cogs/mm.py:128` — тот же config-attr).

## 2. Consumer-map: `feature.*` флаги

Полный grep по `cogs/ services/ games/ utils/ storage/ views/` на
integration HEAD. «Потребитель» = реальное чтение значения в
runtime (не registry, не тесты).

| Ключ | Реестр | Runtime-потребители | Статус |
|------|--------|---------------------|--------|
| `feature.tournaments_enabled` | bool, default=True | `cogs/tournament.py:275` — `/tournament create` (peek, fail-open try/except) | **active** |
| `feature.matchmaking_enabled` | bool, default=True | `cogs/mm.py:124-136` — `_mm_enabled(guild_id)`: env `MM_ENABLED` + peek (fail-open) | **active** |
| `feature.minigames_enabled` | bool, default=True | `cogs/games/coin_flip.py:518` (`/games coin_flip`); `games/blackjack.py:92` (`/games blackjack` через `tournament.py:1215`) | **active, частично** |
| `feature.welcome_enabled` | bool, default=True | `services/welcome_card.py:87` — on_member_join welcome-card; legacy fallback `LEGACY_SETTINGS_KEYS` → `welcome_enabled` | **active** |
| `feature.coin_drop_enabled` | bool, default=True | `services/event_config.py:82` `feature_enabled()` → `cogs/coin_drop.py:720,3138`; legacy fallback `coin_drop_enabled` | **active** |
| `feature.shop_enabled` | bool, default=True | **нет** — `/shop`, `/inventory`, `/economy sell` не проверяют флаг | **consumers_pending=False, но consumer отсутствует** |
| `feature.ocr_enabled` | bool, default=True | **нет** — OCR-кода в integration нет (см. fix_verification: `fix/ocr-worker-rss` NEEDED) | forward-looking |
| `feature.pet_enabled` | bool, default=True | **нет** — `cogs/pet.py` грузится безусловно (`bot.py:347`) | **consumers_pending=False, consumer отсутствует** |
| `feature.betting_enabled` | bool, default=True | **нет** — `/economy bet`, `bet_store`, `cogs/tournament.py:1811` не проверяют | **consumers_pending=False, consumer отсутствует** |
| `feature.betting_odds_enabled` | bool, default=True | **нет** — odds-логика не читает флаг | **consumers_pending=False, consumer отсутствует** |

### Выводы consumer-map

1. **5 флагов — «мёртвые»**: `shop`, `ocr`, `pet`, `betting`,
   `betting_odds` хранятся и редактируются в Control Center, но ни
   один runtime-путь их не читает → включение/выключение в панели
   не даёт эффекта (P0-02 в DEPENDENCIES). При этом у них
   `consumers_pending=False` — реестр врёт о готовности.
   → **patch request PR-01**: выставить `consumers_pending=True`
   для этих 5 ключей (S3, additive-правка атрибута).
2. **`feature.minigames_enabled` покрывает не все мини-игры**:
   проверяется только `coin_flip` и `blackjack`; `dice_roll`,
   `guess_number`, `high_low`, `roulette`, `mathquiz`, `/games list`
   флаг не читают → «выключение мини-игр» частичное.
   → patch request PR-02 (после одобрения 00): добавить проверку
   в остальные games-cogs.
3. **Fail-open паттерн в существующих consumer'ах**: все текущие
   проверки обёрнуты в `try/except: pass` и при ошибке чтения
   пропускают команду (tournament.py:275, mm.py, coin_flip.py:518).
   `capabilities.resolve_capabilities` — fail-closed и предназначен
   для НОВЫХ UI-checks; миграция существующих consumer'ов —
   отдельное решение (изменение поведения при сбое БД).
4. `feature.tournaments_enabled` проверяется только в
   `/tournament create` — остальные tournament-команды
   (delete/deleteall/log/test) флаг не читают.

## 3. Consumer-map: env-флаги

| Env | Тип | Consumers | Capability |
|-----|-----|-----------|------------|
| `MM_ENABLED` | bool (default on) | `cogs/mm.py:128`, bot.py sync | `matchmaking` (∧ feature) |
| `CASHCUP_ENABLED` | bool (default off) | `bot.py:359,363` — условная загрузка `cogs.cashcup`, `cogs.cashcup_public` | `cashcup` |
| `CASHCUP_TEST_ENABLED` | bool (default off) | `bot.py:361` — `cogs.cashcup_test` | `cashcup_test` |
| `VOICE_CONTROL_ENABLED` | bool (default off) | `cogs/voice_control.py:380,627,712` — внутри handler'ов; cog грузится всегда (`bot.py:377`) | `voice_control` |
| `BR_TEST_ENABLED` + `BR_TEST_GUILD_IDS` | bool+set | `cogs/br.py:13,32,66-69` — test_fill/test_teams/test_stats | `br_test` |
| `FREEFIRE_API_KEY` | secret | `services/freefire_service.py` (os.getenv live) | `freefire` |
| `ALLOWED_GUILD_IDS` / `guild_allowed()` | set | `bot.py` sync + runtime checks, `cogs/access.py`, capabilities | — (gate, не capability) |
| `JSON_STORE_MODE` | enum | storage-слой | — (infra) |
| `ENABLE_PERF_METRICS` | bool | `utils/perf_metrics.py` | — (diagnostics) |
| `PNG_RENDER_WORKERS`, `PNG_RENDER_MAX_INFLIGHT` | int | `services/banner/renderer.py` | — (infra) |
| `ECONOMY_BRIDGE_*` | token/port/flags | `services/economy_bridge.py` | — (infra) |
| `DATABASE_URL`, `REDIS_URL`, `DATA_DIR` | infra | `storage/db.py`, config | — (infra) |

## 4. Patch requests (для Session 08)

### PR-01 — `consumers_pending` для мёртвых feature-флагов

```
Target: S3 services/settings_registry.py — feature-флаги цикл L71-88
Change: добавить consumers_pending=True для ключей
  feature.shop_enabled, feature.ocr_enabled, feature.pet_enabled,
  feature.betting_enabled, feature.betting_odds_enabled
  (сейчас default False → реестр заявляет «готово», consumer'а нет)
Reason: P0-02 — флаг включается в Control Center без эффекта;
  capabilities.py выдаст capability, но UI/команды его не читают.
Tests: tests/test_capabilities.py::test_registered_capabilities_*
Rollback: revert атрибута; значения в БД не затрагиваются.
```

### PR-02 — единообразие проверки feature.minigames_enabled

```
Target: cogs/games/{dice_roll,guess_number,high_low,roulette}.py,
  cogs/math_quiz.py, cogs/tournament.py (/games list)
Change: добавить тот же peek-check "feature.minigames_enabled",
  что в coin_flip.py:518 / blackjack.py:92
Reason: частичное покрытие — флаг не выключает все мини-игры.
Tests: ручной staging-check + существующие game-тесты.
Rollback: revert; поведение возвращается к частичному.
```

### PR-03 — SettingDef для будущих панелей (05/06/07)

```
Target: S3 services/settings_registry.py
Change: additive регистрация feature.tournament_hub_enabled,
  feature.player_hub_enabled, feature.info_panel_enabled
  (имена — после согласования ключей с Session 00)
Reason: capabilities.py подхватит их автоматически
  (registered_capabilities() читает реестр динамически).
Tests: tests/test_capabilities.py.
Rollback: удалить SettingDef; capabilities просто не выдаст ключ.
```

## 5. Ограничения и non-goals Session 01

- Не мигрируем существующие consumer'ы на fail-closed resolver —
  это меняет поведение при сбое БД, требует решения владельца.
- Не добавляем consumer'ов для мёртвых флагов (код фич за пределами
  зоны 01; pet/shop/betting — отдельные сессии/PR).
- `diagnose_capabilities` — для диагностических выгрузок
  (server_audit patch request, tools/); runtime UI использует
  `resolve_capabilities`.
