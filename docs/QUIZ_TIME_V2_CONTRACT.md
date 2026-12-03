# Quiz Time 2.0 — Foundation Contract (Agent 00)

Статус: **FROZEN для Agents 01–07**. Изменения — только через Agent 00
(coordinator) и только аддитивно. Ветка foundation:
`integration/quiz-time-v2` от `feat/quiz-time-1.0` @
`16d92fa64aef0568cf5ccad730a8e78f91bb50a3` (PR #85 HEAD, draft).
Base integration: `integration/events-expansion` @
`6d69ee73d1a227b08cb40846793ba51c12a88ac1`.

Владелец одобрил: универсальный проигрыватель SIQ внутри обычного
Discord-чата. Не merge/deploy в production. Никаких изменений `main`,
его БД, токенов, Discord-сервера. Staging — отдельный проект
`6c79a98d-28f7-4232-81e5-3f17997b5cba`, env
`db0fa344-2360-4b78-9dae-866462084db4`, bot
`27fbc876-a3fd-43fa-905e-f82c0f5155d8`. Не перепутать с production env.

## 1. Утверждённая игровая механика (не пересматривать)

- Один обычный текстовый чат; без регистрации и лимита участников.
- Неограниченные попытки; неверные ответы видны.
- Верные ответы обычных игроков блокирует нативный AutoMod **до
  публикации**; очки — один раз на участника/раунд; публичное
  компактное уведомление без пинга.
- После верного ответа — индивидуальный channel overwrite до конца
  вопроса (НЕ timeout, НЕ смена ролей).
- Админы/Manage Guild обходят AutoMod; их сообщения видимы; начисление
  скрытное, без live-уведомления; Administrator обходит overwrite.
  Полной секретности админских ответов не обещаем.
- Полное время вопроса — даже если все угадали.
- Базовые 30с вопрос, пауза 15с (диапазон 10–15с), только после
  подтверждённого восстановления; прежний slowmode и права сохраняются.
- Скоринг 1000→100 линейно от фактического окна ответов; SIQ `cost`
  НЕ влияет на скоринг.
- Приз по умолчанию 0; прежняя экономика и идемпотентность.
- Никаких ставок, выбора отвечающего, игрового табло SIGame,
  автоматического скачивания пакетов.
- Не ломать legacy spontaneous events.

## 2. Компоненты foundation (уже в ветке)

| Артефакт | Путь |
|---|---|
| Typed IR + контракты + typed failures | `services/quiz_time/v2/contracts.py` |
| Публичный API-пакет | `services/quiz_time/v2/__init__.py` |
| Additive PG-слой | `storage/quiz_time_v2_store.py` (`V2_DDL`) |
| Unit-тесты IR | `tests/test_quiz_time_v2_contracts.py` |
| PG-регрессия | `tests/test_quiz_time_v2_pg.py` |
| Этот документ | `docs/QUIZ_TIME_V2_CONTRACT.md` |

`SCHEMA_VERSION = "quiz-time-v2.ir/1"`. Изменение схемы IR — bump
версии + миграция, не редактирование на месте.

## 3. IR (Intermediate Representation)

Иерархия: `PackageIR -> RoundIR -> ThemeIR -> QuestionIR`.

- **Стабильная идентичность**: `package_key` (`@id` пакета, иначе
  `sha256:{source_digest}`); `question_key = "{package_key}#{ordinal}"`;
  `ordinal` — исходный порядковый номер из пакета, не пересчитывается
  при reimport/фильтрации/исключении.
- **Оригинальные метаданные**: authors/sources с linked-ref семантикой
  `@id`/`#spec` (`SourceRef`), comments, showman_comments, tags,
  difficulty, publisher, restriction, date, language, logo.
- **Фазы**: `Phase.kind ∈ {QUESTION, ANSWER, EXPLANATION}` в
  `QuestionIR.phases`, порядок фиксирован `PHASE_ORDER`. ANSWER и
  EXPLANATION — серверные фазы: публикуются только после закрытия
  вопросного окна и никогда не попадают в `RenderPlan` QUESTION.
- **Content items** (`ContentItem`): `kind ∈ {text,image,audio,video,html}`,
  `value` (текст или исходная ссылка), `asset_key` (ключ манифеста),
  `duration_ms`, `placement ∈ {screen,replic,background}`,
  `wait_for_finish` (default true), `parallel_group`, `options`,
  `extra` (неизвестные атрибуты).
- **siq4 vs siq5**: `source_format` различает их. Для siq4 исходные
  `scenario/atom` сохраняются в `QuestionIR.scenario_atoms` — marker-
  атомы это граница question/answer, не мусор. Для siq5 структура
  `params` сохраняется в `QuestionIR.extra["params"]`.
- **Ответы** (`AnswerSpec`, серверное): `kind ∈ {aliases, composite,
  choice, numeric}`; `aliases`, `composite` (упорядоченные части),
  `choices`, `NumericRule{minimum,maximum,step,tolerance,unit}`,
  `case_sensitive`, `extra`.
- **Неизвестные поля**: все `from_dict` сливают неизвестные ключи в
  `extra` (`_extra_from`). Семантика не выдумывается.
- **Диагностика**: `QuestionIR.diagnostics`, `CompatIssue{code,
  severity, detail, question_key}`, `CompatReport{status, issues}`.
  Статусы: `supported | partial | unsupported`. Неизвестный/невыразимый
  сценарий — `unsupported` с причиной; **no silent truncation**.
- **RenderPlan**: `build_render_plan(question, phase)` — публичный
  план одной фазы. По построению не содержит `AnswerSpec`, ответов и
  содержимого будущих фаз; `_assert_no_answer_leak` + `plan_is_public`
  — защита инварианта (проверяется тестом).
- **PublishReceipt**: подтверждение публикации фазы
  (`channel_id`, `message_id`, `published_at_ms`, `idempotency_key`,
  `generation`). До receipt состояние `publishing`, не `published`.

## 4. Хранение (additive PostgreSQL)

Legacy `quiz_*` таблицы не меняются. V2-слой (`V2_DDL`):

- `quiz_v2_revisions` — immutable ревизия: `pack_id`, `revision`
  (max+1 на пакет), `source_format`, `source_digest`, `ir` JSONB,
  `asset_manifest` JSONB, `compat_status`, `compat_reasons` JSONB,
  `created_by`. UNIQUE `(pack_id, revision)` и `(pack_id,
  source_digest)` → повторный reimport того же архива идемпотентен.
  **Ревизии не обновляются и не удаляются** — rollback = repin.
- `quiz_v2_assets` — строки манифеста на ревизию (key, kind,
  source_ref, archive_path, storage_path, mime, size, sha256, status
  `pending|stored|missing|rejected`), пишутся в той же транзакции.
- `quiz_v2_playback` — прогресс на `(session_id, round_id)` PK:
  revision, question_key, phase_index/kind/state
  (`pending|publishing|published|failed|done`), published_message_id,
  deadline_at, idempotency_key, last_error. Upsert — повторная
  публикация шага не создаёт дублей.
- `quiz_sessions.v2_revision_id` — **immutable pin** активной сессии
  (`pin_session_revision`: ставится один раз, конфликт →
  `RevisionConflict`; `repin_session_revision` — admin rollback между
  ревизиями того же pack, история playback сохраняется).

Store: `storage/quiz_time_v2_store.py::QuizTimeV2Store`. Все
multi-write — в одной транзакции. Глобальный asyncpg codec не трогаем;
JSONB декодируется локальным `_j` (как в legacy store). Реальная PG
регрессия — `tests/test_quiz_time_v2_pg.py` (pgserver).

Reimport по стабильным `(pack_id, ordinal)` **не удаляет** legacy
`quiz_questions` и историю: V2 хранит IR в ревизиях; legacy-строки
продолжают жить для Quiz Time 1.0. Миграция — из локального архива,
без повторной ссылки.

## 5. Контракт на операции

- **Assets**: только доверенные ручные импорты. Внешние URL в пакете
  не скачиваются (как в siq.py). Media отдаётся только через
  контролируемый media-эндпоинт и **не раньше reveal-фазы** —
  правильные ответы/медиа ответа закрыты до конца вопроса.
- **Readiness/fallback**: вопрос playable только если все обязательные
  `asset_key` имеют status `stored`; иначе `AssetNotReady` → вопрос
  исключается с причиной, не «публикуется без картинки».
- **Typed failures**: `UnsupportedScenario`, `AssetNotReady`,
  `PreflightFailed`, `PublishFailed`, `PlaybackCancelled`,
  `RevisionConflict` — все наследуют `V2Error`, несут `reason`/`detail`.
- **Publish receipts**: renderer публикует фазу → получает
  `PublishReceipt` → `save_playback(phase_state="published",
  published_message_id=...)` с `idempotency_key`. Таймер вопроса
  стартует **только после подтверждённой публикации** QUESTION-фазы.
- **Cancellation/cleanup**: `PlaybackCancelled` → обязательный cleanup:
  восстановить slowmode/права, удалить индивидуальные overwrite,
  снять AutoMod-правило, записать `failed/cancelled` в playback.
  Существующий `_safety_abort`/`_cleanup_round` в cogs/quiz_time.py —
  образец; V2 адаптер обязан вызывать тот же cleanup-контур.
- **Deadlines**: `deadline_at` в `quiz_v2_playback` — источник истины
  дедлайна раунда наряду с `quiz_rounds.deadline_at`.
- **Idempotency keys**: формат `qt2:{session_id}:{round_seq}:
  {question_key}:{phase}:{generation}`. Одна публикация = один ключ;
  retry с тем же ключом не дублирует сообщения/очки.

## 6. Политики (зафиксированы, не обсуждаются повторно)

1. Неизвестные/невыразимые сценарии → `unsupported` с причиной.
2. No silent truncation: всё невыразимое — в `compat_reasons`/`issues`.
3. Пользовательское воспроизведение аудио/видео **не**
   синхронизируется ботом; `placement=background` — только показ/ссылка.
4. Последовательные подсказки публикуются сервером отдельными
   сообщениями, не «запечены» в перематываемое видео.
5. Таймер ответа — после подтверждения публикации вопроса; для
   sequential/AV-фаз окно ответов = подтверждённое окно после
   завершения обязательных медиа (`wait_for_finish`). Fairness: все
   игроки видят одинаковый RenderPlan и одинаковый deadline.
6. 30с минимум по умолчанию; для длинных медиа окно увеличивается по
   согласованной политике (≥ max duration_ms обязательных
   wait_for_finish items + базовые 30с, capped согласованным максимумом
   — финальное значение утверждает Agent 04 на staging).
7. Preflight проверяет лимиты Discord (длина сообщений, attachments,
   components) и AutoMod до старта; **нет гарантии 100% пакетов** —
   unsupported честно маркируется.
8. Ресурсные бюджеты: staging volume **500 MB** на пакеты+медиа;
   нехватка места — безопасный отказ (`AssetNotReady`/import error),
   не частичная запись. Лимиты siq.py (ZIP bomb/slip, размеры,
   defusedxml) наследуются; HTML из пакета — только неисполняемый
   контекст, **никакого HTML/JS исполнения**.
9. SSRF/DNS pinning: импорт только из локального файла/owner-URL через
   существующий `fetch.py` (SSRF-safe); внешние медиа-ссылки в пакете
   не резолвятся в загрузки.
10. Секретность: media-URL правильных ответов не публичны до reveal;
    у admin-сообщений секретности нет (см. механику).

## 7. Ownership и API seams (Agents 01–07)

Foundation branch: `integration/quiz-time-v2` @ foundation SHA (см.
коммит). Каждый агент — своя ветка `feat/qt2-XX-*` **от foundation
SHA**, PR в `integration/quiz-time-v2`. Никаких параллельных правок
одних файлов: пересечения согласуются через Agent 00.

| Agent | Владеет | Не трогает |
|---|---|---|
| **00** Coordinator | этот контракт, `contracts.py` schema bumps, merge в integration | чужие ветки |
| **01 Importer** | `services/quiz_time/v2/importer.py` (siq4/siq5 → IR), маппинг scenario/atom→phases, AnswerSpec | store, renderer, engine |
| **02 Assets** | `services/quiz_time/v2/assets.py`, media-эндпоинт, manifest fill, sandbox/лимиты | importer, contracts schema |
| **03 Renderer** | `services/quiz_time/v2/render.py` (RenderPlan→Discord CV2), publish receipts | engine, store |
| **04 Session engine** | `services/quiz_time/v2/session.py` — фазы, таймеры, скоринг через существующий `QuizTimeStore`/`engine.py` | automod, renderer internals |
| **05 AutoMod/restrictions** | адаптер `automod.py`/`restrictions.py` под V2-раунды | engine, store |
| **06 Persistence/recovery** | `storage/quiz_time_v2_store.py` расширения, миграции, reimport-оркестрация | contracts, renderer |
| **07 Preflight/staging** | `services/quiz_time/v2/preflight.py`, compat-классификатор, staging smoke/E2E | production anything |

**Seams (read-only зависимости)**:
- 01→contracts: производит `PackageIR`/`AssetManifestEntry`/
  `CompatReport`.
- 02→contracts+store: `AssetManifestEntry`, `set_asset_status`,
  media endpoint.
- 03→contracts: потребляет только `RenderPlan` (+`PublishReceipt`).
- 04→contracts+store+engine: `QuestionIR` (server side),
  `quiz_v2_playback`, `QuizTimeStore` timers/scoring/rewards.
- 05→store: restrictions/automod ledger по `round_id`.
- 06→store: ревизии/pin/playback.
- 07→все read-only контракты + staging env.

V2 **выключен по умолчанию** (feature flag `QUIZ_TIME_V2_ENABLED=0`);
включение на staging не удаляет legacy-данные и не переключает
production. Переключение V1↔V2 — только через pin/revision, без
потери сессий.

## 8. Открытые места для согласования (зафиксированы до старта)

1. **Components V2 hotfix**: Quiz Time 1.0 уже использует
   `discord.py>=2.7` `discord.ui.LayoutView` (CV2). На момент foundation
   worktree `feat/quiz-time-1.0` чист @ `16d92fa6`; незавершённого
   hotfix в коде не обнаружено. Если у владельца есть WIP по CV2 —
   прислать до старта Agents 01–07; V2 renderer (Agent 03) обязан
   использовать тот же CV2-подход и не ломать fallback на classic
   components там, где CV2 недоступен.
2. Точный cap увеличения окна для длинных медиа (политика §6.6) —
   предложить на staging, утвердить до merge Agent 04.
3. Формат media-эндпоинта (Agent 02) и TTL signed URL — утвердить
   совместно с §6.10 до публичного доступа.
4. Нужен ли `parallel_group` UI (несколько screen-items одновременно)
   в MVP или откладываем — решение Agent 03/04 на staging.

## 9. Критерии приёмки foundation

- [x] HEAD проверен: `16d92fa6` = PR #85 HEAD, worktree чист.
- [x] `contracts.py` typed IR + `from_dict`/`to_dict` + unknown-preserve.
- [x] `RenderPlan` без ответов/подсказок + leak-тест.
- [x] Additive `V2_DDL`, legacy таблицы не изменены.
- [x] PG regression: revision lifecycle, idempotent reimport,
      immutable pin/repin, playback upsert, legacy intact.
- [x] Контракт + ownership + политики + бюджеты зафиксированы.
- [x] CI зелёный (pytest, включая pgserver PG-тесты — 3160 passed,
      7 skipped на foundation SHA).
- [ ] Smoke в Discord — **не заявляем** до реального прогона Agent 07.
