# r!z3 Migration Plan — Social Experience 5.0

Статус: **foundation batch реализован**. Массовый редизайн интерфейсов не выполнялся; SESSION 11–19 выполняют поэтапную миграцию после SESSION 10 catalog/exclusions.

## 1. Цель

Единая визуальная идентичность r!z3 — Social Experience 5.0:

- Social First, Competitive Second.
- Approved tokens `SIGNATURE/PEARL/BLUSH/MIST/SAGE/CHAMPAGNE/ROSE/AMBER/NIGHT`.
- `rz_*` emoji registry с aliases, Unicode fallback, prod/staging env.
- Четыре card families: `social`, `utility`, `competitive`, `system`.
- Compact thumbnail social cards; никаких больших баннеров в повседневных сообщениях.
- Сохранение механик, прав, публичности, hidden MM, экономики/ELO/SR/XP/REP/ставок.

## 2. Non-goals

- Не менять экономику, ELO, SR, XP, REP, игровые правила, VAC, permissions.
- Не раскрывать скрытый MM.
- Не переименовывать каналы/роли, не удалять эмодзи без approval.
- Не проектировать новые интерфейсы для SESSION 10 exclusions.
- Не выполнять merge/deploy/production changes.

## 3. Governance / shared files

По `docs/experience4/SHARED_FILES.md` и `OWNERSHIP.md`:

- Shared files — только patch requests для Session 08: `bot.py`, `cogs/groups.py`, `services/settings_registry.py`, `services/settings_service.py`, `storage/db.py`, `utils/design/{meta,adapter}.py`, CI, `config.py`, `control_center/*`.
- `utils/design/{colors,emojis,components,card_families,__init__}.py`, `services/response_renderer.py`, `tests/test_social_design_foundation.py`, `docs/design/*` — foundation batch зоны SESSION 09.
- Конфликты SESSION 07 (welcome/info/help), SESSION 09 (design foundation), SESSION 10 (catalog/exclusions) фиксируются явно; welcome template sync обязателен.

## 4. Foundation batch — DONE

Реализовано:

1. `utils/design/colors.py` — Social 5.0 tokens + `FAMILY_ACCENTS` + legacy aliases.
2. `utils/design/emojis.py` — `RZ_EMOJI_SPECS` финальный каталог 104, `resolve_rz_emoji`/`resolve_legacy_emoji`/`resolve_emoji`/`rz_em`/`em`/`emoji_component`, env prod/staging/generic isolation, snowflake/animated validation, exact guild-cache checks.
3. `utils/design/components.py` — `emoji` param для `btn`/`option`.
4. `utils/design/card_families.py` — `family_view`, `CARD_FAMILIES`, `FAMILY_ACCENTS`.
5. `services/response_renderer.py` — `family`/`thumbnail`, family helpers, `status_result`, `UiAction.emoji`, generator-safe actions/`has_confirm`, serialization thumbnails/emoji/real payload checks.
6. `tests/test_social_design_foundation.py` + `tests/test_response_renderer.py` — tokens, legacy/rz emoji separation, env isolation, guild validation, components, renderer families, real component payloads, no mass pings.
7. `docs/design/*` — обновлены под Social Experience 5.0 и foundation hardening.

Проверки: targeted foundation/renderer suite green; `ruff` на изменённых файлах — clean; полный regression/panel build/docker — см. final report PR.

## 5. Следующие этапы

### Phase A — SESSION 10 dependencies

- Финальный emoji catalog и решения по exclusions.
- Sync welcome template с SESSION 07.
- При необходимости patch requests: `config.py` env aliases, `settings_registry.py` feature flags, `storage/db.py` bindings.

### Phase B — SESSION 11–19 implementation batches

Рекомендуемый порядок по `VISUAL_AUDIT.md`:

1. **P0 Social**: welcome/marriage/divorce/birthdays/rep log/info — compact thumbnail cards, sync SESSION 07.
2. **P0 Competitive**: BR public lifecycle, tournament phase embeds, errors/status coverage.
3. **P1 Utility**: daily/balance/shop/inventory/help/profile/rank/whoami/team/bet stats/leaderboard.
4. **P1 Competitive polish**: BR results, CASH CUP match card, matches/admin stats, tournament center.
5. **P2 Long tail**: Ultimatum polish, room card, mini-games общего стиля, admin/legacy при касании.
6. **P3 Excluded/legacy**: только compatibility; без новых макетов для SESSION 10 exclusions.

Каждый batch — отдельный PR, одна зона, без смешивания tokens + всех интерфейсов.

## 6. Migration rules для каждого PR

1. PR перечисляет файлы и patch requests для shared files.
2. `rz_*` сначала через Unicode fallback; реальные IDs — только после SESSION 10/owner.
3. Public message IDs, custom IDs, persistent views, feature flags не меняются без patch request/tests.
4. `storage/db.py` — additive only; no destructive migrations.
5. CI зелёный; serialization fixtures для новых RenderResult paths.
6. Production deploy/merge в `feat/classic-riz3-cv2` — только владелец после GO.

## 7. Testing & evidence

- Unit: tokens, legacy `em()` vs `rz_*` registry separation, aliases/fallback/env/animated/invalid/guild, renderer families, real `to_components()` payloads, `UiAction.emoji`, generator actions/`has_confirm`, error templates, no mass pings.
- Regression: полный `pytest`, PG tests, panel build, docker build/smoke.
- Staging live checks — только после обновления staging deploy владельцем/Session 08 и только на тестовом guild `1568311292329074798`.
- Evidence: `docs/experience4/evidence/` + visual fixtures/screenshots для approval.

## 8. Rollback

- Tokens/emoji resolver — env/feature flag или revert foundation commit; legacy aliases сохраняют старые ключи.
- UI batches — независимые PR; отключение через feature flag/legacy `compose()` для конкретной зоны.
- Persistent/public cards — не редактировать массово; новые рендеры для новых событий/обновлений.
- Emoji env — удалить `RZ3_EMOJI_*` → Unicode fallback; бот не падает.

## 9. Open questions / handoff

1. SESSION 10: финальный emoji catalog и exclusions.
2. SESSION 07: welcome template sync — одна реализация welcome.
3. Owner: реальные `rz_*` Discord emoji IDs для prod/staging (не коммитить, не менять Railway variables агентом).
4. Server identity: `SERVER_IDENTITY.md` proposals — отдельный approval до любых изменений Discord server.
5. Feature flag: нужен ли `feature.visual_identity_v5` для staged rollout или мигрируем по batch PR.

## 10. Handoff для SESSION 10–19

- Использовать `social_result`/`utility_result`/`competitive_result`/`system_result` вместо ad-hoc embeds.
- Новые интерфейсы: `rz_em()`/`em("rz_*")` для текста, `emoji_component()`/`UiAction.emoji` для buttons/select options; legacy `em()` не мигрировать массово.
- `family="social"` + `thumbnail` для compact social cards; без MediaGallery banners.
- `family="competitive"` для турниров/BR/Ultimatum/CASH CUP; сохранять custom_id/права/publicity.
- `family="system"`/`error_result`/`status_result` для ошибок/подтверждений/admin.
- Не трогать SESSION 10 exclusions и shared files без patch request.
