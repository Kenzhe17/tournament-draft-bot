# Social Experience 5.0 — SESSION OWNERSHIP

База для параллельной разработки SESSION 11–19.
Интеграционная ветка: `integration/social-experience5`.

## File ownership

| Область | Файлы | Owner |
|---------|-------|-------|
| Design tokens/emojis/colors | `utils/design/*` | S09 foundation → наследуют 11+ |
| Response renderer | `services/response_renderer.py` | shared — изменения через integrator |
| Feature flags | `services/settings_registry.py` | shared — новые ключи только через integrator |
| UI bindings | `storage/ui_bindings_store.py` | shared — CAS-контракт стабилен |
| Shop/catalog/policy | `storage/shop_*`, `services/shop_*`, `services/collection_policy.py` | S10 владелец; redesign через новые сессии |
| Migration gate | `services/migration_gate.py` | integrator-only |
| Minigame sessions | `storage/minigame_store.py`, `games/blackjack*` | S10; новые мини-игры — только через games_config status |
| Cogs (команды) | `cogs/*.py` | per-session |
| Control Center | `control_center/**` | shared — authz-правила не ослаблять |
| Compensation | `tools/compensation_dryrun.py` | read-only; расширения — через integrator |

## Общие сервисы — правила

- `settings_service`: новые ключи регистрируются в
  `settings_registry` с `default OFF` для feature-флагов;
  migration-ключи — только `settings.manage`, scope=global.
- `purchase_ops_store`/`shop_purchase_service`: любой новый
  durable-op kind → добавить в dispatch `recover_pending`;
  migration-specific kinds → `MIGRATION_OP_KINDS`.
- `response_renderer`: RenderResult/response routing контракт
  C-1..C-5 стабилен; persistent custom_id — без коллизий
  (проверено S10 на удалённые namespaces).
- `collection_policy.item_allowed` — единый фильтр
  purchase/grant; fail-closed на present-but-unknown.
- Persistent views: регистрация только через
  `PHASE_B_HANDOFF.md` §правила; re-auth на sensitive callbacks.

## Удалённые системы — НЕ возвращать

Ranked MM, OCR, pets, wardrobe, moderation panel, Coin Flip,
Dice Roll, удалённая косметика (frames/colors), legacy games/*.
Возврат — только через новое дизайн-решение и OWNER_DECISION.

## Точки интеграции для 11–19

- Визуальные карточки: `utils/design/card_families.py` +
  `services/response_renderer.py` (renderer API v1).
- Новые панели: `ui_bindings_store` publish/repair протокол
  (renderer_handoff.md §2.6).
- Экономика: только через `shop_purchase_service` durable-ops;
  новые kind → recovery dispatch.
- Фоновые задачи: lifecycle policy — sweep'ы не воскрешают
  удалённые функции; `minigame_store` runtime фильтрует
  launchable через games_config.
