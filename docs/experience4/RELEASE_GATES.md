# Experience 4.0 — RELEASE_GATES (Session 00, rev.2 — STRICT)

Условия GO/NO-GO. Production = Railway `riz3-classic`/production/`core`,
deploy source `feat/classic-riz3-cv2`. **Merge в production-ветку =
production deployment — агентам запрещён; выполняет только владелец.**

## Главный принцип (rev.2)

**Отсутствие подтверждённого staging или обязательного E2E evidence =
NO-GO.** Никаких обходов через «принятие риска владельцем» для
критических проверок. Решение владельца может принять риск только
для НЕкритических пунктов (косметика, P2).

## GO — обязательные условия (все PASS)

### G1. Код и CI
- [ ] Все одобренные PR сессий влиты Session 08 в
  `integration/experience4`; конфликтов нет.
- [ ] CI `reconstruction.yml` зелёный на **точном integration HEAD**:
  `python-and-postgres`, `panel-build`, `docker-smoke`, `docker-build`
  (push-trigger на integration-ветке). Проверки на устаревшем SHA
  сессии не засчитываются.
- [ ] Полный pytest suite зелёный; skipped-тесты перечислены
  и объяснены. Тесты не ослаблены/не отключены.

### G2. Безопасность и изоляция
- [ ] Guild-изоляция во всех новых handlers: guild_id проверяется,
  custom_id парсится с guild-check, чужие данные недоступны.
- [ ] Новые панели default OFF + guild-allowlist; флаг проверяется
  в каждом callback (UI_CONTRACT F-2); обход через старые
  custom_id невозможен (F-3); деактивация карточек работает (F-4).
- [ ] Миграции additive only; rollback без DROP проверен на
  изолированной БД (UI_CONTRACT F-6).
- [ ] `AllowedMentions.none()` дефолт; секреты не в коде/логах/
  fixtures.

### G3. Сохранность существующего
- [ ] Регрессия ключевых сценариев зелёная: classic 8/16/32,
  BR, Cash Cup, Ultimatum, MM, VAC, профиль, магазин, события,
  voice.
- [ ] Persistent views восстанавливаются после рестарта
  (restart-resilience тест + evidence).
- [ ] Нет изменений ELO/SR, цен, правил режимов, VAC-доступа,
  экономики, публичных ID/custom_id существующих команд.
- [ ] Скрытые сущности (MM очереди и пр.) остаются скрытыми.

### G4. Staging / E2E evidence (ОБЯЗАТЕЛЬНО для GO)
- [ ] Staging окружение подтверждено изолированным
  (STAGING_VERIFICATION.md) И обновлено до проверяемого SHA.
- [ ] Live-проверка на тестовом guild `1568311292329074798`:
  каждая новая панель открыта реальным клиентом, callbacks
  пройдены, флаг OFF/ON проверен, рестарт-restore проверен.
- [ ] `docs/experience4/evidence/` содержит скриншоты/записи
  реальных проверок с указанием SHA и окружения. Утверждения
  «работает» без evidence — не принимаются.
- [ ] P0-реестр закрыт полностью. Открытый P0 = NO-GO.

## NO-GO — абсолютные стоп-факторы (не подлежат принятию риска)

- N1. Нет подтверждённого staging или E2E evidence → NO-GO.
- N2. P0-дефект: потеря данных, обход прав/ACL, поломка активного
  турнира/матча, невозможность rollback → NO-GO.
- N3. Deploy/merge из integration-ветки или любой ветки кроме
  `feat/classic-riz3-cv2`; merge в production-ветку агентом → стоп.
- N4. Тесты отключены/ослаблены ради зелёного CI.
- N5. Конфликтующие правки shared-файлов вне Session 08.
- N6. Изменение production env/DB/Discord/токенов/ролей/каналов
  агентом.
- N7. Новые панели включены на production guild до GO.

## Rollback-план (требования, проверяются до GO)

1. **Flags-first**: `feature.*_enabled=False` деактивирует новые
   карточки без битых кнопок (UI_CONTRACT F-4/F-6) — проверено на
   staging.
2. **Binary rollback**: deploy предыдущего SHA `abe1509c`;
   старый код игнорирует additive-таблицы/колонки.
3. **Запрещено в rollback**: DROP TABLE/COLUMN, удаление чужих
   сообщений, изменение существующих custom_id/message_id.
4. **Persistent views**: новые custom_id изолированы префиксами —
   при откате старые views работают; новые кнопки на старых
   сообщениях → deactivated-ответ (F-3), не ошибки.
5. Проверка rollback выполняется на staging до production GO.

## Условия по фазам

- **Phase A (01–04)**: GO = docs + read-path APIs + renderer
  контракты влиты в integration, CI зелёный на integration HEAD.
  Live не требуется.
- **Phase B (05–07)**: GO = fixtures + serialization tests
  зелёные + staging обновлён до integration HEAD + базовые
  live-проверки пройдены.
- **Phase C (08)**: GO = полная тест-матрица PASS (NOT RUN только
  для явно неприменимых), evidence полный, P0 закрыт, rollback
  проверен на staging.
- **Release**: GO = все G1–G4 PASS без исключений + владелец
  выполняет merge PR и подтверждает deploy.
