# Experience 4.0 — RELEASE_GATES (Session 00)

Условия GO/NO-GO для вывода Experience 4.0 в production. Production =
Railway `riz3-classic`/production/`core`, source branch
`feat/classic-riz3-cv2`. Любое отклонение — NO-GO.

## GO — обязательные условия (все должны быть PASS)

### G1. Код и CI
- [ ] Все PR сессий 01–08 влиты владельцем в `feat/classic-riz3-cv2`
  (или явно принятые в integration-ветку с последующим merge-PR).
- [ ] CI `reconstruction.yml` зелёный на финальном HEAD: полный pytest
  suite + реальные PostgreSQL-тесты + panel build. Skipped-тесты
  перечислены и объяснены в evidence.
- [ ] Lint/build/smoke пройдены там, где применимо (panel build,
  `python -m compileall`/import smoke по CI).

### G2. Безопасность и изоляция
- [ ] Guild-изоляция: каждый новый handler проверяет `guild_id`
  (allowlist `ALLOWED_GUILD_IDS`/`GUILD_ID`), custom_id парсится с
  проверкой guild, чужие сообщения/данные недоступны.
- [ ] Новые панели default OFF (`feature.*` flags, scope both,
  default False); включение — только на тестовом guild по решению
  владельца, по одной панели.
- [ ] Миграции только additive (`CREATE TABLE IF NOT EXISTS`,
  `ADD COLUMN IF NOT EXISTS`, записи в `db_migrations`-стиле);
  rollback проверен на изолированной БД.
- [ ] `AllowedMentions.none()` дефолт; нет новых пингов; секреты
  не в коде/логах/fixtures.

### G3. Сохранность существующего
- [ ] Старые slash/prefix команды работают (регрессионный прогон
  ключевых сценариев: classic 8/16/32, BR, Cash Cup, Ultimatum, MM,
  VAC, профиль, магазин, события, voice).
- [ ] Persistent views восстанавливаются после рестарта (evidence:
  restart-resilience тест +, при наличии staging, реальный рестарт).
- [ ] Нет изменений ELO/SR-формул, цен, правил режимов, VAC-доступа,
  экономических транзакций, публичных ID/custom_id существующих команд.
- [ ] Скрытые сущности (MM очереди и пр.) остаются скрытыми.

### G4. Evidence
- [ ] `docs/experience4/evidence/` (или эквивалент): скриншоты или
  serialized fixtures каждой новой панели с указанием, что проверено
  реально (unit/serialization/CI), честные NOT RUN там, где нет
  staging.
- [ ] P0-реестр закрыт или явно принят владельцем как риск.

## NO-GO — автоматические стоп-факторы

- N1. Нет подтверждённого тестового guild/окружения → live-проверки
  не проводились → статус PARTIAL, не GO.
- N2. Изменение production env/DB/Discord/токенов/ролей/каналов —
  запрещено агентам; делает только владелец.
- N3. Deploy из integration-ветки или любой ветки кроме
  `feat/classic-riz3-cv2` — стоп.
- N4. P0-дефект (потеря данных, обход прав, поломка активного
  турнира/матча, невозможность rollback) — стоп до исправления.
- N5. Тесты отключены/ослаблены ради зелёного CI.
- N6. Конфликтующие правки общих файлов (bot.py setup_hook,
  groups.py, settings_registry) без integration patch.

## Rollback-план (требования к каждой сессии)

- БД: только additive → rollback = деплой предыдущего SHA; новые
  таблицы/колонки можно оставить (старый код их игнорирует) или
  удалить отдельной additive-миграцией по решению владельца.
- Persistent views: новые custom_id изолированы префиксом
  (`hub:`, `phub:`, …) — при откате старые views продолжают работать;
  новые кнопки на старых сообщениях могут стать мёртвыми —
  фиксируется в known limitations, не удаляем чужие сообщения.
- Флаги: `feature.*_enabled=False` отключает новые панели без
  отката кода — предпочтительный первый шаг rollback.
- Сообщения: новые панели не редактируют старые сообщения без
  version-check (C-4); массовая замена — только по решению владельца.

## Условия по фазам

- **Phase A (01–04)**: GO = документы + read-path APIs + renderer
  контракты влиты, CI зелёный. Live не требуется.
- **Phase B (05–07)**: GO = fixtures + serialization tests зелёные;
  live-проверка на тестовом guild — после подтверждения staging.
- **Phase C (08)**: GO = полная тест-матрица PASS/NOT RUN с
  объяснениями, evidence checklist заполнен, P0 закрыт.
- **Release**: GO = все G1–G4 + владелец подтвердил staging-evidence
  или явно принял риск NOT RUN.
