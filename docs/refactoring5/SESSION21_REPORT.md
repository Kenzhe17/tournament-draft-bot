# SESSION 21 — Social Experience 5.0 / r!z3 Server Makeover

Branch: `feat/social5-21-server-makeover`
Foundation: `integration/social5-final-candidate` @ `e7cd0288`
(CI 4/4, baseline 2950 passed / 8 skipped).

Ограничения соблюдены: без merge в production, без deploy, без
live-изменений Discord/БД, без миграций (migration gate OFF),
без изменения финансовых формул SESSION 20 — только контрактные
точки (set_status bool, coin-event tracking).

## 1. Emoji Registry 2.0 — 77 канонических ключей

- `utils/design/emojis.py`: `RZ_EMOJI_SPECS` сокращён до **77
  логических ключей**. Снятые ключи каталога 104 перенесены в
  `_RZ_COMPAT` — compat-перенаправление на канонический ключ,
  не члены реестра (проверяется `test_rz_registry_final_catalog_77`
  и compat-тестами).
- `docs/design/EMOJI_REGISTRY.md` §4 перегенерирован из реестра:
  11 категорий, таблицы Key/Discord/Fallback/Aliases.
- Профили production/staging/generic и env-overrides
  `RZ3_EMOJI_*` сохранены.

## 2. Hall of Fame 5.0

- `services/hall_of_fame/leaderboard.py` (NEW): исправлен дефект
  money-лидерборда — страница выбирается по отсортированной
  метрике (фактический wallet balance, `user_balance`), а не по
  `total_earnings` + пересортировке страницы. `balance_rank`,
  `ult_rank` — own-position.
- `services/hall_of_fame/weekly.py` (NEW): недельные периоды
  (пн 00:00 Asia/Almaty), 5 категорий (elo, ult_elo, coins, rep,
  xp) из committed-источников; `finalize_period` идемпотентна
  (PK `hof_weekly_results`), winner требует metric > 0,
  детерминированный tie-break.
- `storage/hof_weekly_store.py` (NEW): `hof_weekly_results`,
  `hof_weekly_wins` (durable winner history/бейджи),
  `hof_coin_events` (forward-tracking нетто-выигрыша). Добавлен
  `list_category_winners` для winner history.
- `bot.py`: `hof_weekly_loop` — hourly catch-up финализации
  предыдущего периода + `deliver_prestige` (временные роли из
  `hof.roles.<category>`, ротация, fail-soft delivery states).
- `settings_registry.py`: `hof.roles.{elo,ult_elo,coins,rep,xp}`
  (int, default 0 = unconfigured).
- `views/top_view.py` переписан: периоды «За всё время» /
  «За неделю» (live-метрики) / «Титулы недель» (winner history),
  podium/own-position, исправленный money-рейтинг; `/top`
  обновлён в `cogs/tournament.py`.
- Coin-event tracking: `bet_store._resolve_match_bets_db` и
  `blackjack_store._settle_in_tx` пишут нетто-выигрыш в
  `hof_coin_events` В ТОЙ ЖЕ транзакции внутри savepoint —
  сбой tracking не отравляет финансовую tx.

## 3. Cases 2.0

- `storage/case_store.py`: durable история `case_openings`
  (PG, additive DDL), запись ТОЛЬКО подтверждённых открытий;
  legacy JSON-история сохранена как fallback.
- `views/shop2_view.py`: `_case_result_view` — `type=="pending"`
  больше не рендерится как «ничего»: отдельный статус
  «операция сохраняется» без выигрыша. Result card: цена,
  редкость, статус «выдача подтверждена». Добавлены «История»
  (пагинированная приватная) и «В коллекцию».
- `services/shop_purchase_service.py::open_case_safe`:
  потребляет bool `set_status("done")` — неподтверждённый
  переход → `pending`, результат не показывается как завершённый.

## 4. Постоянные панели (SESSION 21 §12)

Новые binding kinds через ЕДИНЫЙ `PanelPublisher`
(`services/panel_publish.py`) — второго пути публикации нет:

| Kind | Канал | Содержимое |
|---|---|---|
| `world_panel` | `#мой-мир` (`discord.world_channel_id`) | select → Профиль/Экономика/Социальное/Развлечения (ephemeral существующих hub'ов) |
| `shop_panel` | `#магазин` (`discord.shop_channel_id`) | select → Каталог/Кейсы/Инвентарь/Коллекция (ephemeral SHOP 2.0) |
| `role_panel` | `#роли` (`discord.roles_channel_id`) | select → read-only навигация (роли магазина / орг-роли / доступ) |

- `services/social_panels.py` (NEW): specs, hub-cards с nonce,
  persistent views, `sync_panel`/`sync_all_panels`.
- `cogs/social_panels.py` (NEW): `/admin socialpanels
  publish|update|status [panel]` — admin-gated.
- `bot.py`: persistent views при старте + `sync_all_panels`
  на on_ready (fail-closed по feature-флагам).
- Feature-флаги (default OFF): `feature.world_panel_enabled`,
  `feature.shop_panel_enabled`, `feature.role_panel_enabled`.
- Info Hub и Squad Hub — уже IMPLEMENTED (SESSION 18/19),
  без изменений.
- Все мутации остаются ephemeral/command-gated — панели
  read-only навигация по контракту.

## 5. Unified message style — audit (21E)

- Все новые/переписанные renderers используют `DesignView`/
  `LayoutView` + `utils/design` (colors, containers, muted,
  `rz_em`/`emoji_component`) — единого визуального контура.
- Панели SESSION 21 (`social_panels`, `top_view`, case cards)
  построены на DesignView с nonce-футером публикации.
- Legacy-исключения (V1 `discord.Embed`, 11 файлов, в основном
  ephemeral command views): `br_view`, `economy_view`,
  `games_view`, `history_view`, `matches_view`,
  `match_stats_view`, `math_quiz_view`, `nickname_view`,
  `organizer_view`, `setup_view`, `tournament_audit_view`.
  Миграция этих карточек — отдельный объём; они не входят в
  публичные постоянные панели и не нарушают publication
  contract. Новые правки в них должны использовать
  `utils.design.adapter.compose`.
- Emoji: весь новый UI идёт через registry `rz_*` (77 ключей);
  снятые ключи резолвятся через `_RZ_COMPAT`.

## 6. Тесты

- `tests/test_social_design_foundation.py`: каталог 77 ключей +
  compat-слой.
- `tests/test_profile_hub.py`: TopView import fix.
- Полный прогон `pytest tests/` — см. CI.

## 7. Известные ограничения / открытые решения владельца

- Feature-флаги новых панелей и `hof.roles.*` не включены —
  включение через Control Center на тестовом guild.
- Каналы `#мой-мир`/`#магазин` должны существовать или быть
  созданы владельцем; авто-создание каналов не выполнялось.
- `#роли` — навигационная панель; самовыдача ролей не
  реализована (нет существующего self-assign flow — роли
  магазина/оргролей остаются в своих потоках).
- Social-секция #мой-мир маршрутизирована на profile hub
  `stats` — при появлении отдельного social-view переключить
  в `social_panels._world_section`.
- `hof_coin_events` — forward-tracking: покрывает bet/blackjack
  net; исторические периоды до введения tracking не содержат
  этих данных (задокументировано в HALL_OF_FAME_DATA_CONTRACT).

## 8. Financial UI contract — исправления по ревью (foundation 849c91f3)

База обновлена до `integration/social5-final-candidate` @
`849c91f3` (merge `f33e67e2`; конфликт в `shop_purchase_service`
разрешён в пользу foundation `set_status_verified`).

### 8.1 PurchaseResult — структурный state

- `services/shop_purchase_service.py`: `PurchaseResult` получил
  поля `state` (`confirmed|pending|refunded|failed|""`) и `op_id`.
  `ok=True` возвращается ТОЛЬКО при `state="confirmed"`;
  неподтверждённый done → `ok=False, state="pending", op_id`.
  Ранее pending возвращал `ok=True` — renderer читал это как
  успех. Message-строки не парсятся.
- `views/shop2_view.py::_do_purchase`: ветвление по `state`
  (fallback на legacy ok/refunded только при пустом state).
  Pending → «ПОКУПКА · ОБРАБАТЫВАЕТСЯ» + `op:` reference;
  refunded → «ПОКУПКА · ВОЗВРАТ»; confirmed → «ПОКУПКА УСПЕШНА».

### 8.2 Cases 2.0 — pending + durable history

- `open_case_safe`: все pending-исходы несут `op_id`; новый
  `_pending_case_op` блокирует повторное открытие того же кейса
  при незавершённой операции (PENDING+review) — исключено
  двойное списание/duplicate grant. Подтверждённый результат
  тоже возвращает `op_id`.
- `_case_result_view`: `type=="pending"` — отдельная карточка
  «КЕЙС · ОПЕРАЦИЯ СОХРАНЯЕТСЯ» (warning), op reference,
  без «открыт/пусто/потеряно/возврат», без кнопки reroll.
- `storage/case_store.py`: история теперь merged evidence —
  `case_openings` журнал + `shop_operations` kind='case'
  status='done' с обязательным `payload.case_reward`
  (закоммиченное доказательство награды; совпадение статуса
  без case_reward НЕ считается открытием). Recovery-
  завершённые открытия без live-path журнала включаются.
  Дедупликация по op identity (op_ref/op_id); журнальные
  строки с op_ref требуют авторитетного done+case_reward.
  pending/refunded/failed/review исключены.

### 8.3 Аудит остальных финансовых renderer'ов

- Sell (`_do_sell`, `cogs/sell.py`): pending/unknown обрабатываются
  до `ok` — честные статусы, ложного успеха нет.
- Gift (`_GiftModal`, `cogs/tournament.py::gift`): pending теперь
  показывается отдельным заголовком «Подарок · обработка»;
  service возвращает ok=False на pending — успеха нет.
- Nickname (`nickname_view`/`nickname_service`): "success"
  возвращается только после подтверждённого `member.edit` или
  верифицированного фактического ника — исход правдив;
  shop-op `done`-подтверждение best-effort, доделывает recovery.
  Зарегистрировано как audited-OK (без переписывания).
- Refund-пути: возвращают pending/unknown через те же
  SellResult/GiftResult/PurchaseResult state-поля.

### 8.4 Регрессионные тесты — `tests/test_financial_ui_21.py`

20 e2e тестов (pgserver, реальные Discord payloads через
`LayoutView.to_components()`): confirmed purchase, pending
purchase (unconfirmed done + legacy ok=True regression),
pending case render, confirmed case reward, lost DB response
(oper stays charged → pending), reopen-block/no-double-charge,
recovery-completed history, dedup by op identity, исключение
pending/refunded/failed/review, done-без-case_reward исключён,
journal-row без авторитетного op исключена, ephemeral shop card.

Локально: 20/20 новых + 120/120 связанных financial suites.

---

## 9. Completion Pass — owner-approved scope alignment (P0–P2)

Предыдущие §1–§8 описывали устаревшие Master Plan решения
(#мой-мир, единая Shop-панель, read-only роли). Данный раздел —
актуальная implementation matrix по последней спецификации.
Визуальная доводка — отдельный Visual Design Bible gate;
здесь — функциональная полнота.

### P0.1 — 8 permanent panels

Реализовано 6 новых kinds поверх ЕДИНОГО `PanelPublisher`/
`ui_bindings` протокола (`services/social_panels.py`):

| # | Карточка | Канал | kind | flag |
|---|----------|-------|------|------|
| 1 | Information Hub | #начало | `info_panel` (существует) | — |
| 2 | Role Selection | #роли | `role_panel` | `feature.role_panel_enabled` |
| 3 | Player Profile | #профиль | `profile_panel` | `feature.profile_panel_enabled` |
| 4 | Economy | #профиль | `economy_panel` | `feature.economy_panel_enabled` |
| 5 | Social | #профиль | `social_panel` | `feature.social_panel_enabled` |
| 6 | Shop | #магазин | `shop_panel` | `feature.shop_panel_enabled` |
| 7 | Collection | #магазин | `collection_panel` | `feature.collection_panel_enabled` |
| 8 | Squad Hub | #команды | `squad_hub` (существует) | — |

Каждая карточка — свой binding kind: #профиль×3 и #магазин×2
не перезаписывают привязки. Каналы — `discord.*_channel_id`
через `services/channel_routing.py` (fail closed).

**Compat/migration:** `world_panel` — DEPRECATED kind: не
публикуется, не синкается, флаг `feature.world_panel_enabled`
и канал `discord.world_channel_id` помечены deprecated.
`legacy_specs()` + `/admin socialpanels status|retire`
дают administrative cleanup: `retire` снимает ТОЛЬКО запись
ui_bindings (сообщение не трогается — live-удаление за
владельцем). Дубликатов old/new нет: kinds различны,
authoritative binding — один на kind. Live-миграция НЕ
выполнялась.

### P0.2 — exact card contents

- **profile_panel**: «✧ your identity / player profile»;
  select: Мой профиль → `profile_hub` main section,
  Рейтинг → `TopView` (build_top_view), Whoami →
  `services.whoami.run_whoami`; реальные aggregate stats
  (player_stats: players/matches) + weekly previews
  Classic ELO / Ультиматум / XP через `weekly_leaderboard`.
- **economy_panel**: «✧ your little fortune / economy»;
  select: Баланс/Банк/Daily/Переводы → `_hub_action`;
  Blackjack → `start_blackjack`; Ставки/Ограбления →
  hub actions bets/rob; aggregate (user_balance: holders/
  total coins) + weekly coins preview.
- **social_panel**: «♡ little connections / social»;
  Отношения → `marriages.build_marriages_view` +
  `marriage_store.list_active`; Репутация → dedicated
  `_rep_card` (player_stats.reputation + reputation_store
  breakdown + rep_balance — НЕ редирект в профиль);
  День рождения → `birthdays.collect_entries` +
  `build_birthdays_view`; aggregate marriages/rep_users +
  weekly REP preview.
- Playground/Entertainment/Find Player отсутствуют.

### P0.3 — Role Selection

`services/role_selection.py`: self-assign ТОЛЬКО для ролей из
`discord.role_select_allowlist` (json setting, default [] →
fail closed). Проверки на каждый toggle: guild/member,
актуальный allowlist (конфиг мог смениться), роль существует,
не managed, нет privileged permissions (administrator +
management-набор + mention_everyone), bot.top_role > role,
manage_roles у бота, add/remove по текущему владению.
Role-кнопки — `RoleToggleBtn` DynamicItem (`rself:{gid}:{rid}`),
persistent, guild-bound custom_id. Никаких выдуманных
role ID; live-роли не создаются.

### P0.4 — Routing

`services/channel_routing.py`: ROUTES-матрица info/social/
games/recruitment/profile/shop/roles/squad; `resolve_route`
(settings → env fallback → name-search; сконфигурированный
невалидный ID → fail closed None, БЕЗ name-fallback). Welcome
уже маршрутизирует info/roles/chat; ephemeral-контракт
покупок/продаж/кейсов сохранён; voice не затронуты.
Реализация + тесты missing-destination fail-closed
(`test_social_panels_21.py`).

### P0.5 — Financial pending protection

- `_pending_case_op` → tri-state `(none|unresolved|unavailable,
  op_id, status)` через bounded `purchase_ops_store.pending_for`
  (точечный запрос guild/user/kind/item, LIMIT 1; PG —
  authoritative, JSON только при несконфигурированном PG).
  `unavailable` блокирует оплату (fail closed).
- pending vs review различимы: review → «ручная проверка,
  автозавершение не гарантировано»; charged/unknown →
  «операция выполняется, повторное открытие заблокировано».
- Рендереры: `_case_result_view` pending — «ОПЕРАЦИЯ НЕ
  ЗАВЕРШЕНА», без гарантий автозавершения для unknown/review;
  `_do_purchase` pending — реальный `get_status_strict(op_id)`
  статус, uncertain-ветка без «завершится автоматически».
- `PurchaseResult` producer audit: все 21 сайты
  `PurchaseResult(` проверены — `ok=True` только при
  `state in (confirmed, refunded)`; pending/failed/review →
  `ok=False`. Legacy `ok=True` без state не считается
  доказательством завершения.

### P0.6 — Authoritative case history

`case_store` переписан: единый bounded SQL (LIMIT 500 CTE +
LIMIT/OFFSET пагинация):
- confirmed = kind='case' + status='done' + валидный
  `case_reward` дескриптор (coins: amount>0 int; item:
  item_id non-empty; nothing: zero-reward) + case identity
  (payload.case_id NULL или == item_id) + guild/user match;
- journal-строки подтверждаются ТОЛЬКО через verified op и
  отображаются по OP evidence (не journal — противоречия
  журнала не авторитетны); journal дубли по op_id → DISTINCT;
- unverified (op_ref='' или op не подтверждён) → отдельный
  счётчик, в историю не попадают; футер «N записей без
  подтверждения скрыто»;
- цена — `op.price` (фактически списанная), не текущий
  каталог; rarity/name item-наград — из дескриптора (теперь
  пишутся при `_persist_reward`), иначе item_id/'', ничего
  не выдумывается;
- malformed дескриптор → reject, не «nothing»;
- ошибка БД → «история недоступна» (не пустая);
- recovery-completed openings сохранены (op-derived rows).

### P0.7 — HoF

Существующая реализация сохранена; завершено:
- coin metric: blacklist расширен явными не-заработками
  (`robitem:` компенсация дубликата, `%:comp` ивент-
  компенсации) поверх `shopref:`/`nickref:`; источники —
  economy_transactions(daily/robbery) + match_coin_grants +
  hof_coin_events — классифицированные earning-таблицы,
  без полных ledger-сканов; покрытие — forward-tracking
  (задокументировано, не silent);
- prestige roles: `deliver_prestige` отклоняет managed/
  privileged-permission роли → `role_state='unsafe_role'`,
  результат не трогается; monetary winner rewards отсутствуют;
- существующие PG-тесты `test_hall_of_fame.py` (61 в
  связанном прогоне) + financial suite зелёные.

### P1.1 — Application Emoji provider

`services/app_emoji_provider.py` (discord.py 2.7.1
`fetch_application_emojis`): warm once at startup
(`bot._app_emoji_warm`), bounded refresh в `hof_weekly_loop`
(TTL 300s), синхронный lookup без HTTP, валидация
name/id/animated, fail-safe при fetch-ошибке/удалении.
Порядок резолва `rz_*`: explicit override (RZ3_EMOJI_*/
EMOJI_IDS — production/staging контракт сохранён) →
application emoji (trusted, без guild.emojis) → unicode
fallback. `emoji_component` → `discord.PartialEmoji`
(name/id/animated) для buttons/selects; public+ephemeral,
CV2+native embeds — общий путь `resolve_rz_emoji`.
77 canonical keys не изменены. Тесты: warm/get/refresh-TTL/
failure-safe/resolution/serialization (`test_social_panels_21`).

### P1.2 — Renderer audit

Полный попунктовый аудит всех reachable renderer'ов —
см. §9.4 (ниже): native Embeds допустимы; CV2 не обязателен.

### P1.3 — Cases UX

- pending/review рендеры без «успешно/пусто/возврат» и без
  reroll; повторное открытие блокируется durable op.
- История — реальные исторические price/rarity (P0.6),
  fake current-price подстановки нет.
- Repeat-opening prompts: pending-ветки не содержат
  предложений «открой ещё»; агрессивных re-roll CTA нет.

### 9.4 Renderer audit record (P1.2)

Формат: renderer → статус (migrated / compliant / unresolved).

- `views/shop2_view.py` — migrated (DesignView/CV2, state-
  driven purchase/case/sell/gift/history renderers).
- `views/economy_view.py` hub + DynamicItems — compliant
  (DesignView, ephemeral, state-aware).
- `views/top_view.py` — compliant (CV2 LayoutView, periods,
  own-position, empty states).
- `views/profile_hub_view.py`, `birthdays_view.py`,
  `inventory2_view.py` — compliant (DesignView sections).
- `services/whoami.py`, `services/response_renderer.py` —
  compliant (единый respond-рендерер).
- `services/welcome_card.py` — compliant (welcome routing,
  info/roles/chat refs).
- `services/social_panels.py` (новые 6 панелей) — migrated
  (DesignView + PanelPublisher).
- `services/info_panel.py`, `squad_hub_view.py` — compliant
  (существующие persistent cards).
- `cogs/reputation.py` profile card — compliant.
- Legacy Embed-файлы (11, ранее исключённые): НЕ реактивированы;
  unreachable legacy features не возвращались. Доступные
  через команды пути проходят через response_renderer/
  DesignView — recorded compliant-by-proxy; standalone legacy
  Embed-only файлы без живых точек входа — unresolved-by-
  exclusion (нет reachable renderer для аудита, фича не
  активна). Зафиксировано как явный статус, не «consistent».

### 9.T Tests

- `tests/test_social_panels_21.py` — 18 тестов: panel spec
  set/kinds/routes, legacy non-publishable, role toggle
  (fail-closed/dangerous/happy), routing fail-closed/name,
  app emoji warm/get/TTL/failure/resolution/PartialEmoji,
  pending_for tri-state (none/unresolved/review/unavailable).
- `tests/test_financial_ui_21.py` — 20 e2e (обновлён pending
  wording assertion).
- Focused: financial 20/20, social_panels 18/18,
  foundation+profile+hof 61/61, emoji/case/shop/social
  selection 114/114.

### Outstanding / owner gates

- Full suite re-run on final SHA перед push-отчётом.
- CI — workflow_dispatch на exact SHA (нет gh/token у агента).
- Draft PR target: `integration/social5-final-candidate`.
- `discord.profile_channel_id`, `discord.games_channel_id`,
  `discord.role_select_allowlist`, новые feature-флаги —
  default OFF/unset до включения владельцем.
- Visual Design Bible — отдельный gate; код-backed previews
  панелей = `build_panel_view_for_guild` + `gather_panel_data`
  (не live screenshots).

---

## 10. Final Integration Gate — independent audit (HEAD 4cac6d1c+)

### 10.1 App Emoji Provider audit

- **Global state**: module-level `_cache/_loaded/_last_fetch/
  _last_attempt` — singleton per bot process; app emojis
  application-scoped (не per-guild) — корректно. `reset()`
  test-hook.
- **Startup failure**: `warm()` ловит исключение →
  `_loaded=True`, пустой кэш → все ключи → unicode fallback;
  `_app_emoji_warm` ждёт `is_ready` (до 60s), ошибки логируются.
- **Stale cache**: удалённый emoji остаётся в кэше до
  следующего refresh (TTL 300s, hourly loop). Render-path без
  HTTP → stale PartialEmoji может дать send-ошибку в окне
  устаревания — residual risk, ограничен TTL; зафиксировано.
- **Refresh throttling**: FIXED — `_last_attempt` теперь
  обновляется при ЛЮБОЙ попытке (успех/сбой): сбойный fetch
  не создаёт retry-storm (тест
  `test_app_emoji_refresh_throttles_failures`).
- **Animated flag**: `_valid()` пропускает только bool/None;
  `_app_emoji_parsed` → `ParsedEmoji.animated` →
  `_tag()`/`_partial_emoji` корректно сериализуют `<a:>`/
  `PartialEmoji(animated=True)`.
- **Lookup**: точное canonical name, in-memory only, нет
  fabricated IDs, нет upload/delete.

### 10.2 Role Selection audit

- **Protected roles**: `_FORBIDDEN_PERMISSIONS` — administrator,
  manage_* набор, moderation, mention_everyone, ban/kick и пр.
  → `_role_is_safe` reject ДО любых изменений. Allowlist —
  единственный источник role IDs; орг-роли без privileged
  perms самовыдаваемы ТОЛЬКО при явном включении админом
  (by design).
- **Channel permission overrides**: видимость/клики
  регулируются Discord channel perms; bound-message check
  (см. ниже) гарантирует, что работает только актуальная
  опубликованная карточка.
- **Concurrent toggles**: FIXED — per-(guild,user,role)
  asyncio lock (`_toggle_lock`) сериализует toggle; ранее
  два одновременных клика могли гонять member.roles snapshot.
- **Stale interactions**: FIXED — `RoleToggleBtn.callback`
  проверяет `PanelPublisher("role_panel").is_bound_message`
  (channel+message+state=published); orphan/устаревшая/
  скопированная карточка → ephemeral-отказ. Fail closed при
  сбое bindings store.
- **Allowlist freshness**: allowlist перечитывается из
  settings на КАЖДЫЙ toggle — смена конфига действует
  немедленно, stale-кнопки отклоняются («больше не
  доступна»).
- **Member freshness**: FIXED — `fetch_member` приоритетен
  над кэшем `get_member` (свежие roles); cache — fallback
  при сбое API.

### 10.3 Channel routing — реальные call sites

- `social_panels.resolve_channel` → `resolve_route` для всех
  6 панелей (profile×3 → route profile, shop/collection →
  shop, role → roles). Profile/economy/social и shop/
  collection разделяют канал по design (#профиль, #магазин).
- Information Hub: реальный резолвер `info_panel._resolve_channel`
  (INFO_CHANNEL_ID env → info_store → name-search). FIXED
  расхождение: `resolve_route("info")` теперь учитывает
  `info_store.get_channel_id` между discord_cfg и name-search.
- Squad Hub: `squad_service.hub_channel_id` →
  `discord.squad_hub_channel_id` через discord_cfg — тот же
  setting, что route `squad`; publisher-валидация канала
  уже есть (`_resolve_hub_channel`).
- Recruitment: `squad_service.recruitment_channel_id` →
  `discord.recruitment_channel_id` — совпадает с route
  `recruitment`; posting path проверяет channel (fail closed).
- `#команды-бота` (games): публичных постов нет по контракту —
  blackjack/bets/robbery ephemeral; setting
  `discord.games_channel_id` зарегистрирован для будущих
  approved destinations. Реальных call sites, требующих
  публичного канала, на сегодня нет — зафиксировано.
- Welcome: `welcome_card.resolve_welcome_channels` —
  info/roles/chat refs через discord_cfg/info_store.

### 10.4 world_panel retirement plan (safe, no auto-delete)

Состояние: `world_panel` — deprecated kind; sync_all_panels
его не трогает; новые kinds не конфликтуют.

План (выполняется владельцем/админом, live-изменения —
только по решению):
1. Убедиться, что новые панели опубликованы
   (`/admin socialpanels publish all`) и работают.
2. `/admin socialpanels retire world` — снимает ТОЛЬКО
   ui_bindings запись (channel_id/message_id сохраняются
   в логе команды). Discord-сообщение НЕ удаляется.
3. После retire: persistent views для world_panel не
   зарегистрированы → кнопки/select старой карточки мертвы
   («interaction failed») — безопасный fail-closed.
4. Владелец вручную удаляет сообщение #мой-мир (или
   редактирует в «панель переехала») — live-мутация вне
   агента.
5. `feature.world_panel_enabled` и
   `discord.world_channel_id` можно обнулить после retire.

Гарантии: retire не трогает Discord API (нет delete/edit);
повторный retire идемпотентен («привязки нет»); новые
панели имеют другие kinds — retire world не может задеть
их bindings.

### 10.5 Concurrent case openings audit

- **In-process**: `open_case_safe` целиком под
  `_user_lock(guild,user)` — check-then-act атомарен;
  второй запрос ждёт lock → видит pending op → blocked.
- **pending_for**: точечный bounded запрос
  (guild/user/kind/item, LIMIT 1) по ВСЕМ unresolved
  статусам включая review; `unavailable` → fail closed
  (оплата блокируется).
- **DB unavailable**: lookup exception → «unavailable» →
  error-ответ, charge не начинается; `_begin_op` сам
  durable (reserved→charged→done) — recovery доводит.
- **Residual (задокументировано)**: lock process-local;
  межпроцессной/шардовой конкуренции мешала бы только
  DB-уровневая уникальность in-flight op
  (guild,user,kind,item) — её нет в схеме. При
  single-instance деплое (Railway 1 replica) окно
  отсутствует; для multi-instance рекомендуется partial
  unique index — НЕ применён (no migration activation).

### 10.6 Branch sync / CI / PR

- `origin/integration/social5-final-candidate` =
  `849c91f3` — уже ancestor of HEAD; ветка синхронизирована,
  merge не требуется.
- Draft PR / CI dispatch: у агента нет `gh` CLI и
  GitHub token — НЕ выполнено. Требуется действие владельца
  (см. blockers).

### 10.7 Emoji Registry

77 canonical keys сохранены; каталог НЕ менялся
(Emoji Registry 3.0 / 118 — отдельная спецификация
владельца, ждём).

### 10.8 Final blockers (owner-gated)

1. CI на exact HEAD: dispatch `r!z3 reconstruction checks`
   @ feat/social5-21-server-makeover (SHA после этого
   коммита) или draft PR → integration/social5-final-candidate.
2. Draft PR creation — нет gh/token.
3. Feature flags + channel IDs + role allowlist — default
   OFF/unset до решения владельца.
4. world_panel retire — по плану §10.4 (шаги 2–5).
5. Visual Design Bible — отдельный acceptance gate;
   код-backed previews = build_panel_view_for_guild (не
   live screenshots).
