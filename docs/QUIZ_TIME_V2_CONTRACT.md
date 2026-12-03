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
  `extra` (неизвестные атрибуты). `parallel_group` объединяет
  items **одного вопроса** в один одновременный шаг показа —
  это НЕ параллельные вопросы/раунды: в одном чате одновременно
  активен максимум один вопрос (см. §6.11).
- **siq4 vs siq5**: `source_format` различает их. Для siq4 исходные
  `scenario/atom` сохраняются в `QuestionIR.scenario_atoms` — marker-
  атомы это граница question/answer, не мусор. Для siq5 структура
  `params` сохраняется в `QuestionIR.extra["params"]`.
- **Ответы** (`AnswerSpec`, серверное): `kind ∈ {aliases, composite,
  choice, numeric}`; `aliases`, `composite` (упорядоченные части),
  `choices` — typed `Choice{id,text,correct,asset_key}` (reveal
  читает `correct=True`, не позицию; без метки — `empty_answer_reveal`),
  `NumericRule{minimum,maximum,step,tolerance,unit}`,
  `case_sensitive`, `extra`.
- **Неизвестные поля**: все `from_dict` сливают неизвестные ключи в
  `extra` (`_extra_from`). Семантика не выдумывается.
- **Диагностика**: `QuestionIR.diagnostics`, `CompatIssue{code,
  severity, detail, question_key}`, `CompatReport{status, issues}`.
  Статусы: `supported | partial | unsupported`. Неизвестный/невыразимый
  сценарий — `unsupported` с причиной; **no silent truncation**.
- **RenderPlan**: `build_render_plan(question, phase, step_index)` —
  публичный план **одного разрешённого шага** одной фазы
  (`phase_steps` группирует items по `parallel_group`; items без
  группы — отдельные шаги). Будущие шаги и фазы в план не попадают.
  **Фазовый leak guard** (структурная изоляция, не substring):
  `reveal` существует только у ANSWER-фазы — post-close план обязан
  содержать правильный ответ (`answer_display_text`); QUESTION и
  EXPLANATION всегда имеют `reveal=None`. ANSWER-фаза обязательна
  post-close **даже без answer-scenario**: отсутствующая ANSWER-фаза
  даёт reveal-only шаг (`items=()`, `extra.reveal_only=True`), а не
  `missing_phase`. Совпадение текста вопроса с alias — не утечка:
  легитимный контент не исключается. Защита:
  `_assert_public_invariants` + `plan_is_public` (тесты).
- **PublishReceipt**: multi-message подтверждение публикации шага —
  `messages: tuple[PublishMessage]` (текст + attachments и т.п.),
  `step_index`, `idempotency_key`, `generation`. Выдаётся только после
  успешной публикации ВСЕХ сообщений шага; до этого `publishing`.
  Каждый шаг дополнительно фиксируется в durable
  `quiz_v2_publish_journal` (per-step, message_ids, first-receipt
  wins) — восстановление после рестарта не дублирует сообщения.

## 4. Хранение (additive PostgreSQL)

Legacy `quiz_*` таблицы не меняются. V2-слой (`V2_DDL`):

- `quiz_v2_revisions` — immutable ревизия: `pack_id`, `revision`
  (max+1 на пакет), `source_format`, `source_digest`,
  `parser_version` (default `siq-importer/1`), `ir` JSONB,
  `asset_manifest` JSONB, `compat_status`, `compat_reasons` JSONB,
  `created_by`. UNIQUE `(pack_id, revision)`; идемпотентность reimport —
  `(pack_id, source_digest, parser_version)`: повтор тем же парсером
  возвращает существующую ревизию, **новый parser_version для того же
  digest создаёт новую ревизию** без удаления истории.
  **Ревизии не обновляются и не удаляются** — rollback = repin.
- `quiz_v2_assets` — строки манифеста на ревизию (key, kind,
  source_ref, archive_path, storage_path, prepared_path, mime, size,
  sha256, status `pending|stored|missing|rejected`), пишутся в той же
  транзакции. Path contract — §8.8 (source_ref/archive_path —
  importer; storage_path/prepared_path — Media Engine).
- `quiz_v2_session_revisions` — **multi-pack immutable pin**:
  `(session_id, pack_id) → revision_id`; сессия с несколькими
  пакетами имеет отдельный pin на каждый. `quiz_sessions.v2_revision_id`
  — back-compat зеркало первой pin-ревизии, не перезаписывается.
- `quiz_v2_publish_journal` — durable per-step журнал
  **подтверждённых** публикаций: `(session_id, round_id,
  phase_kind, step_index)` UNIQUE, `message_ids` JSONB,
  `idempotency_key`, `published_at`. `record_publish` —
  first-receipt-wins (повтор не затирает).
- `quiz_v2_publish_events` (PR #91, Agent 06) — журнал **intents/
  recovery**: state machine `intent → sending → published | failed |
  unknown | cancelled` на каждый шаг ДО Discord-вызова, UNIQUE
  `idempotency_key` + claim через `mark_publish_sending`.
  Закрывает окно «send ушёл, receipt не записан»:Tables разделены
  осознанно — events = намерения/восстановление, journal =
  подтверждённые receipts. Никогда не сливать в одну таблицу.
- `quiz_v2_playback` — прогресс на `(session_id, round_id)` PK:
  revision, question_key, phase_index/kind/state
  (`pending|publishing|published|failed|done`), published_message_id,
  deadline_at, idempotency_key, last_error. Upsert — повторная
  публикация шага не создаёт дублей.
- Session pin API: `pin_session_revision(session_id, pack_id,
  revision_id)` — один раз на (session, pack), конфликт →
  `RevisionConflict`; `repin_session_revision` — admin rollback между
  ревизиями того же pack (pack обязан входить в `pack_ids` сессии);
  `session_revisions()` — полный mapping.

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
  не скачиваются (как в siq.py). **В первой версии публичный
  медиасервер НЕ создаётся**: медиа публикуется как native Discord
  attachments из подготовленных локальных файлов; резерв — fallback
  рендерер. Хранение: Railway volume **500 MB**; storage quota, asset
  leases, bounded cache, cleanup. Оригинальные .siq и используемые
  assets **не удаляются автоматически**; подготовленные производные
  файлы чистятся по безопасной LRU-политике; файлы активной игры не
  удаляются никогда. Media правильных ответов не публична до reveal
  (см. §6.10).
- **Readiness/fallback**: вопрос playable только если все обязательные
  `asset_key` имеют status `stored`; иначе `AssetNotReady` → вопрос
  исключается с причиной, не «публикуется без картинки».
- **Typed failures**: `UnsupportedScenario`, `AssetNotReady`,
  `PreflightFailed`, `PublishFailed`, `PlaybackCancelled`,
  `RevisionConflict` — все наследуют `V2Error`, несут `reason`/`detail`.
- **Publish receipts**: renderer публикует шаг (может быть несколько
  сообщений) → `PublishReceipt{messages[]}` → `record_publish` в
  `quiz_v2_publish_journal` (first-receipt-wins) +
  `save_playback(phase_state="published")` с `idempotency_key`.
  Шаги публикуются последовательно; таймер вопроса стартует **только
  после подтверждённой публикации всех обязательных QUESTION-шагов**.

### 5.1 Multi-message publication / recovery contract (Agents 03/04/06)

Единый контракт, обязателен для всех трёх агентов:

1. **Intent**: engine (04) открывает шаг — `publish_events` row
   `intent → sending` (claim по UNIQUE `idempotency_key`,
   `step_seq` = порядок sequential steps).
2. **Publish**: renderer (03) шлёт все сообщения шага; каждый
   `PublishMessage` получает `message_id`.
3. **Confirm**: `PublishReceipt` → `publish_journal` (first-receipt-
   wins, все `message_ids`) + `publish_events → published` +
   `save_playback`.
4. **Failure**: `failed`/`unknown` в events + `last_error`.
   **Exactly-once Discord delivery НЕ гарантируется**: UNIQUE
   `idempotency_key` + CAS claim предотвращают лишь конкурентную
   повторную *отправку*, но не доставку после crash/HTTP timeout —
   сообщение могло уйти, а receipt потерян.
5. **Crash-окно / reconciliation**: `sending`/`unknown` при рестарте
   → reconciliation ДО любой повторной отправки. `unknown`/`sending`
   без достоверного подтверждения отсутствия сообщения **нельзя
   автоматически resend** — только reconcile: recovery (06) сверяет
   `publish_journal.message_ids` и состояние Discord; `published`
   ставится лишь при подтверждённых `message_ids`.
   **Partial success**: receipts хранятся **per-message**
   (`PublishReceipt.messages[]` → `message_ids` JSONB) — частично
   опубликованный шаг фиксирует уже полученные `message_id`, а не
   теряет их. Если reconciliation невозможен (не удалось достоверно
   установить, какие сообщения дошли) — **безопасный abort с
   cleanup**: шаг/раунд помечается `failed`/`cancelled`, частичные
   сообщения удаляются или помечаются, playback не продолжается.
   Автоматический безусловный retry multi-message шага запрещён.
6. `payload_digest` в events — защита от подмены payload между
   intent и confirm.
- **Cancellation/cleanup**: `PlaybackCancelled` → обязательный cleanup:
  восстановить slowmode/права, удалить индивидуальные overwrite,
  снять AutoMod-правило, записать `failed/cancelled` в playback.
  Существующий `_safety_abort`/`_cleanup_round` в cogs/quiz_time.py —
  образец; V2 адаптер обязан вызывать тот же cleanup-контур.
- **Deadlines**: `deadline_at` в `quiz_v2_playback` — источник истины
  дедлайна раунда наряду с `quiz_rounds.deadline_at`.
- **Idempotency keys**: формат `qt2:{session_id}:{round_seq}:
  {question_key}:{phase}:{step_index}:{generation}`. Одна публикация
  шага = один ключ; retry с тем же ключом не дублирует сообщения/очки.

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
   Синхронное воспроизведение на клиентах Discord **не обещается**.
   **Без двойного учёта длительности**: в формулу окна ответа входит
   только фактическая длительность обязательных медиа QUESTION-фазы
   (`wait_for_finish`); длительности ANSWER/EXPLANATION-фаз,
   background/replic-контента и пост-игровых шагов в окно НЕ входят.
   Окно ответа = подтверждённая публикация последнего обязательного
   QUESTIONшага → `deadline_at`; `elapsed_ms` для скоринга меряется
   один раз от этого момента до ответа/дедлайна.
6. **Media window (утверждено)**: базовые 30с; для мультимедиа —
   `max(configured_duration, playback_duration + 10с)`; default
   maximum window **180с**, расширяется owner-only настройкой.
   Последовательные сценарии суммируют фактическую длительность всех
   обязательных этапов. Необходимый контент ради лимита не обрезается:
   превышение окна → explicit compatibility reason либо изменение
   настройки владельцем. Начисление очков нормализуется
   относительно **фактического** окна ответа.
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
   не резолвятся в загрузки. **DNS rebinding закрыт**:
   `_PinnedPublicResolver` фильтрует приватные адреса на этапе
   connect (вторая линия после `_check_url`), результат пинится на
   сессию; SNI/Host сохраняются от исходного URL.
10. Секретность: media-URL правильных ответов не публичны до reveal;
    у admin-сообщений секретности нет (см. механику).
11. **Один активный вопрос на чат**: параллельных активных
    вопросов/раундов в одном чате нет и не вводится.
    `parallel_group` — только группировка items **одного вопроса**
    для одновременного шага показа (§3); одновременные раунды или
    вопросы в разных каналах одной сессии не поддерживаются.

## 7. Ownership и API seams (Agents 01–07)

Foundation branch: `integration/quiz-time-v2` @ foundation SHA (см.
коммит). Каждый агент — своя ветка `feat/qt2-XX-*` **от foundation
SHA**, PR в `integration/quiz-time-v2`. Никаких параллельных правок
одних файлов: пересечения согласуются через Agent 00.

| Agent | Владеет | Не трогает |
|---|---|---|
| **00** Coordinator | этот контракт, `contracts.py` schema bumps, merge в integration | чужие ветки |
| **01 Importer** | `services/quiz_time/v2/importer.py` (siq4/siq5 → IR), маппинг scenario/atom→phases, AnswerSpec | store, renderer, engine |
| **02 Assets** | `services/quiz_time/v2/assets.py`, prepared-files pipeline (native attachments), manifest fill, sandbox/лимиты, storage quota/leases/bounded LRU cache | importer, contracts schema |
| **03 Renderer** | `services/quiz_time/v2/render.py` (RenderPlan→Discord CV2), publish receipts | engine, store |
| **04 Session engine** | `services/quiz_time/v2/session.py` — фазы, таймеры, скоринг через существующий `QuizTimeStore`/`engine.py` | automod, renderer internals |
| **05 AutoMod/restrictions** | адаптер `automod.py`/`restrictions.py` под V2-раунды, **`guard_recovery.py`** (watchdog/orphan sweep — бывший `recovery.py` переименован) | engine, store, `recovery.py` (имя закреплено за Agent 06) |
| **06 Persistence/recovery** | `storage/quiz_time_v2_store.py` расширения, миграции, reimport-оркестрация, **`recovery.py`** (reimport/publish-recovery — имя закреплено за Agent 06) | contracts, renderer, AutoMod guard-recovery |
| **07 Integration/staging** | `services/quiz_time/v2/preflight.py`, compat-классификатор, **интеграция в `cogs/quiz_time.py`** (slash-команды, библиотека вопросов, реальный preview, feature-flag routing V1↔V2), staging E2E/smoke | production anything, contracts schema |

**Seams (read-only зависимости)**:
- 01→contracts: производит `PackageIR`/`AssetManifestEntry`/
  `CompatReport`.
- 02→contracts+store: `AssetManifestEntry`, `set_asset_status`,
  prepared media files для native attachments.
- 03→contracts: потребляет только `RenderPlan` (+`PublishReceipt`).
- 04→contracts+store+engine: `QuestionIR` (server side),
  `quiz_v2_playback`, `QuizTimeStore` timers/scoring/rewards.
- 05→store: restrictions/automod ledger по `round_id`.
- 06→store: ревизии/pin/playback.
- 07→все read-only контракты + staging env + единоличный владелец
  интеграционного seam в `cogs/quiz_time.py` (остальные агенты
  поставляют модули, 07 подключает их к командам/preview/flag).
  Feature flag `QUIZ_TIME_V2_ENABLED` routing — только через 07.

V2 **выключен по умолчанию** (feature flag `QUIZ_TIME_V2_ENABLED=0`);
включение на staging не удаляет legacy-данные и не переключает
production. Переключение V1↔V2 — только через pin/revision, без
потери сессий.

## 8. Утверждённые решения финализации (owner, замена открытых вопросов)

1. **Components V2 — без отдельного legacy hotfix.** WIP по CV2 в
   `feat/quiz-time-1.0` отсутствует (HEAD `16d92fa6` чист, PR #85 без
   новых коммитов). Известные проблемы CV2 переносятся в исправления
   **Universal Renderer** (Agent 03):
   - empty TextDisplay;
   - attachment filename mismatch;
   - attachment preservation on edit;
   - media-only questions;
   - native Discord fallback.
   Components V2 **не обязателен** для воспроизведения вопроса:
   renderer обязан иметь рабочий classic/native fallback.
2. **Media window** — см. §6.6 (утверждённая формула, cap 180с
   owner-configurable, sequential = сумма обязательных этапов,
   скоринг от фактического окна, без обещания клиентской синхронизации).
3. **Media endpoint / storage** — см. §5 Assets (без публичного
   медиасервера в v1; native attachments + prepared files + fallback;
   500 MB volume; quota/leases/bounded cache/LRU cleanup; исходные
   SIQ и используемые assets не удаляются; файлы активной игры не
   трогаем).
4. **Parallel groups — MVP объём (утверждено)**: text+image;
   multiple images; text+audio; image+audio; text+video;
   последовательные группы; несколько одновременно отображаемых
   статических элементов; при необходимости компоновка image+audio в
   MP4. Для сложных синхронных сценариев — безопасная адаптация либо
   explicit `unsupported` reason. **Будущие подсказки и ответы не
   помещаются в доступное для перемотки видео.**

**Поправки по независимому review (ратифицированы централизованно,
аддитивно, без расширения scope механики)**: фазовый leak guard вместо
substring (ANSWER post-close обязан содержать ответ; совпадение
текста вопроса с alias — не утечка); RenderPlan = один текущий шаг,
не все будущие подсказки; multi-message `PublishReceipt` + durable
per-step `quiz_v2_publish_journal`; multi-pack immutable revision
mapping (`quiz_v2_session_revisions`); `parser_version` для новой
ревизии того же `source_digest`; media playback vs scoring window без
двойного учёта (§6.5); DNS rebinding закрыт в `fetch.py`; Agent 07 —
владелец интеграции в `cogs/quiz_time.py`, slash-команд, библиотеки,
preview, feature-flag routing и staging E2E. Контрактные правки —
только через Agent 00; несовместимые правки агентов не допускаются.

5. **Publish tables (PR #91)** — остаются **две раздельные** таблицы:
   `quiz_v2_publish_events` (intents/recovery state machine) и
   `quiz_v2_publish_journal` (подтверждённые receipts). Слияние
   запрещено; единый publication/recovery контракт — §5.1.
6. **Canonical import pipeline** — единственный основной путь
   миграции пакетов, **обязателен и для Agent 06**:
   `Original SIQ → Universal Importer (Agent 01) → Typed IR →
   Media Engine (Agent 02) → immutable revision → preflight (07) →
   playable`. Reimport-оркестрация Agent 06 вызывает importer 01 как
   canonical path; legacy-адаптер (`recovery.py`, SiqPack→IR
   migration-quality) — **не основной путь**: он консервативен и
   теряет семантику SIGame; только fallback/recovery для пакетов,
   которые importer 01 ещё не покрывает. Новых параллельных
   реализаций импорта не создавать.
7. **Сериализация — два уровня locks, фиксированный порядок**
   (все locks только через `QuizTimeV2Store`, Agent 06):
   - **Session-level** `pg_advisory_xact_lock(hashtext('quiz_v2_session'),
     hashtext(session_id))` — для revision pin/repin, round creation,
     active playback binding. Round-ID lock недостаточен: repin vs
     new round start — разные ресурсы, гонка возможна.
   - **Round-level** `pg_advisory_xact_lock(hashtext('quiz_round'),
     hashtext(round_id))` — сохраняется для answer/close операций
     (существующий контракт `record_answer`/`begin_round_close`).
   - **Порядок захвата фиксирован: session → round.** Обратный
     порядок запрещён (deadlock). Store-методы, трогающие оба
     ресурса, обязаны брать session-lock первым; методы только
     round-scope берут только round-lock.
   - pin/repin — только `pin_session_revision`/
     `repin_session_revision`; round creation и playback binding —
     store-методы под session-lock. Агентам 03/04 **запрещено**
     реализовывать собственные lock/repin механизмы.
8. **Contract fixes по ревью PR #94 (ратифицированы, additive)**:
   - ANSWER-фаза обязательна post-close **независимо от наличия
     answer-scenario/медиа**: `build_render_plan` для вопроса без
     ANSWER-фазы строит reveal-only шаг (`items=()`, `steps_total=1`,
     `extra.reveal_only=True`). QUESTION/EXPLANATION по-прежнему
     требуют явной фазы.
   - `AnswerSpec.choices` — typed `Choice{id,text,correct,asset_key}`:
     `answer_display_text` возвращает текст варианта с `correct=True`,
     а не `choices[0]`; без корректной метки — пустой reveal →
     `empty_answer_reveal` (честный отказ, не угадывание).
   - `AssetManifestEntry` — единый path contract для Agents 01/02/06:
     `source_ref` (как в SIQ, importer, иммутабельно) /
     `archive_path` (нормализованный путь в архиве, importer) /
     `storage_path` (оригинал в media_dir, Agent 02, не удаляется) /
     `prepared_path` (производный файл, Agent 02, LRU-cleanable;
     пусто = используется `storage_path`).
9. **Module naming — `recovery.py` conflict resolved**: Agent 05
   переименовывает свой AutoMod watchdog/orphan-sweep модуль в
   **`guard_recovery.py`**; Agent 06 сохраняет **`recovery.py`**
   (reimport/publish-recovery orchestration). Других модулей с
   этими именами в `v2/` быть не должно.
10. **AnswerSpec alignment (Importer 01 / Engine 04 / AutoMod 05)**:
    - `kind=numeric`: `NumericRule{minimum,maximum,step,tolerance,
      unit}` — авторитетный источник правил приёма; `aliases`
      хранят канонические строковые формы для display/equivalence.
      Engine валидирует по NumericRule + aliases; reveal —
      `answer_display_text` (диапазон/единица).
    - `kind=choice`: **что видят игроки** — варианты из
      QUESTION-фазы (`Phase.items`/`options`, публичный контент).
      `AnswerSpec.choices` — серверная карта корректности:
      стабильный `id`, `text` = каноническая метка для reveal,
      `correct=True` — принимаемые варианты (может быть несколько),
      `asset_key` — вариант-картинка. Engine принимает ответ по
      `id`/`text` совпадению с correct-вариантами; reveal показывает
      `text` всех correct-вариантов.
    - **AutoMod не интерпретирует AnswerSpec**: для guard/restrictions
      весь answer-bearing контент opaque — AutoMod применяет только
      rate/channel правила, семантику ответов не парсит и не хранит.
    - Importer 01 обязан заполнять `correct`/`NumericRule` из
      исходного SIQ; отсутствие корректной метки — не importer bug,
      а explicit `empty_answer_reveal` на reveal-стадии.
11. **parallel_group scope** — см. §6.11: группирует items одного
    вопроса; параллельные активные вопросы/раунды в одном чате не
    поддерживаются и не вводятся.

Открытых блокеров для старта Agents 01–06 нет; оставшиеся риски —
в §9 (smoke только после реального прогона Agent 07).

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

## 10. Question compatibility matrix (обязательный deliverable)

**Совместный артефакт Agents 01 (Importer) + 04 (Engine)**, публикуется
в PR-описании или `docs/` до открытия финальных PR. По каждому типу
вопроса SIQ:

| Поле | Содержание |
|---|---|
| исходный тип SIQ | сырое имя типа/атрибута из пакета |
| способ определения | как importer классифицирует (scenario/atom/params) |
| обязательные поля | что должно присутствовать для playable |
| поддерживаемые форматы медиа | image/audio/video/html-допустимость |
| способ воспроизведения | phases/items/parallel_group/placement |
| приём и проверка ответа | AnswerSpec.kind + правила Engine |
| раскрытие ответа | answer_display_text / reveal-only |
| причины отклонения | стабильные коды `UnsupportedScenario.reason` |

Классификация: **SUPPORTED / UNSUPPORTED / INVALID**, с тремя
уровнями совместимости и каноническими reason codes — §12.2/§12.3.
Матрица обязана включать version-specific default mappings
механик `simple`/`forAll` (§12.1). Неподдерживаемые и некорректные
вопросы **не попадают в игровой пул** (`status=excluded|unsupported` + `exclude_reason`). Запрещено:
молча преобразовывать в другой тип вопроса, угадывать правильный
ответ, терять медиаэлементы без compat-issue. Новые игровые механики
на этом этапе не добавляются.

## 11. Integration gate (финальная проверка перед merge)

Зелёные agent PR по отдельности **не являются** доказательством
работоспособности системы. Integration принимается только при:

- [ ] **Contract baseline**: все agent-ветки содержат минимум
      `9261cd20` (final scope ratification) — merge/rebase до
      финальных PR.
- [ ] **Ownership**: ни один файл не изменён двумя агентами
      (`recovery.py`=06, `guard_recovery.py`=05 и т.д.).
- [ ] **Сериализация**: IR↔store JSONB round-trip идентичен
      (`ir_package_to_dict`/`from_dict`, asdict-совместимость).
- [ ] **Сквозной тест** Import → Validate → Prepare → Render →
      Answer → Reveal → Close на реальном пакете.
- [ ] **Restart recovery**: kill между publish-шагами →
      reconciliation без дублей и без lost receipts (§5.1).
- [ ] **Partial Discord send**: multi-message шаг, часть сообщений
      ушла → per-message receipts + safe abort path.
- [ ] **Unknown/unsupported types**: вопросы вне matrix →
      excluded с причиной, пул не загрязняется.
- [ ] **PostgreSQL concurrency**: session→round lock ordering,
      pin/repin vs round start, publish claim races.
- [ ] **Joint publication pipeline test (03+04+06)**: реальный
      прогон intent → CAS claim → Discord send → per-message
      receipt → confirmation → recovery на одном SHA — не сумма
      модульных тестов.
- [ ] **Joint Answer Engine ↔ AutoMod test (04+05)**: equivalence
      принятия ответов и channel isolation (ноль влияния на
      другие каналы) на реальном gate.
- [ ] **CI 4/4** на итоговом integration SHA (python-and-postgres,
      panel-build, docker-smoke, docker-build).
- [ ] **Agent 07 E2E** на staging: реальный preview, feature-flag
      routing, smoke в Discord.
- [ ] **Финальный integration audit** — один SHA, все worktrees
      чисты, ownership files проверен, нет foreign changes.

## 12. Final scope ratification (owner, действует поверх всего выше)

Quiz Time V2 — **универсальный проигрыватель совместимых SIQ v4/v5
пакетов внутри одного текстового канала Discord**. Это сужение scope
существующего проекта, не новая разработка. Критерий качества —
корректность каждого playable вопроса, а не максимальное покрытие SIQ.

### 12.1 Разрешённый контент и воспроизведение

- **Content**: text; image (single/multiple); GIF, animated WebP и
  прочие корректно сохраняемые анимации; audio; video; любые
  совместимые комбинации.
- **Playback**: single; sequential; parallel items **внутри одного
  вопроса**; mixed; progressive text/image hints.
- **Механики**: только `simple` и `forAll` с документированными
  version-specific default mappings.
- **Ответы**: только open free-text aliases. Точные числа — обычные
  текстовые строки. `AnswerKind.COMPOSITE` допустим только как
  свободный текст (упорядоченные части склеиваются в один ответ);
  специальные composite-правила запрещены.
- **Запрещены в playable**: special numeric rules (NumericRule/
  tolerance/ranges), choices, coordinates, matching, специальные
  composite rules и прочие механики; HTML и интерактивный контент.
- **Сохранение IR**: `NumericRule`, `Choice` и прочие поля НЕ
  удаляются — исходная семантика сохраняется для diagnostics,
  backward compatibility и immutable revision history, но
  **playable admission их отклоняет** (`answer_kind_not_playable`).
- **Reveal**: поддерживает все разрешённые media types и
  explanation phases.

### 12.2 Три уровня совместимости (вместо одного статуса)

Каждый вопрос/пакет классифицируется на трёх независимых уровнях:

1. **Structural compatibility** — выразим ли вопрос в IR вообще
   (фазы, items, answer spec, scenario_atoms). Не зависит от медиа.
2. **Prepared technical compatibility** — пройдут ли assets
   sandbox/лимиты/подготовку (Media Engine). Провал → excluded с
   причиной, не silent drop.
3. **Runtime readiness** — playable ли вопрос в конкретной сессии
   (active status, assets stored, window <= cap, answer kind
   playable, gate coverage).

Итоговый `CompatStatus`/`status` вопроса = пересечение уровней;
каждый отказ фиксируется каноническим reason code (§12.3).

### 12.3 Канонические reason codes

Единые коды поддерживаемости (определены в `contracts.py`,
экспортированы): `unsupported_qtype`, `unsupported_answer_kind`,
`unsupported_media_kind` (html/interactive), `unsupported_mechanic`,
`invalid_question`, `answer_kind_not_playable`, `missing_phase`,
`empty_phase`, `empty_answer`, `asset_not_ready`, `window_exceeded`,
`step_out_of_range`. Новые коды — только через Agent 00.

### 12.4 Timeline contract (единый для Engine/Renderer/Store)

- **Pre-answer stages**: все обязательные QUESTION-шаги
  (`wait_for_finish`) публикуются последовательно с соблюдением
  межшаговых задержек/длительностей исходного сценария; timer
  ответов НЕ стартует до подтверждения последнего обязательного
  шага (publish receipt).
- **Answer window**: открывается после последнего обязательного
  QUESTIONшага; длительность — §6.6 media window formula;
  `deadline_at` един для всех игроков сессии.
- **Scheduled hints**: `publish_after_ms` items публикуются сервером
  по offset от publish receipt, внутри answer window, не входят в
  playback и не раскрывают ответы.
- **Post-close**: ANSWER (всегда, reveal-only допустим) →
  EXPLANATION; только после закрытия окна.
- **Parallel group duration**: параллельные items шага длятся
  `max(duration)` группы, не суммой.
- **No double counting**: в окно ответа входит только фактическая
  длительность обязательных QUESTION-медиа (§6.5); ANSWER/
  EXPLANATION/background/replic не входят; `elapsed_ms` меряется
  один раз от последнего обязательного шага до ответа/дедлайна.
- **Scoring**: нормализация относительно фактического окна
  (`answer_span_ms`); механика simple/forAll — §1, без изменений.

### 12.5 Инварианты всех слоёв

- **Один активный вопрос на канал** — обязательный invariant на
  ВСЕХ слоях (Importer не группирует вопросы, Engine не планирует
  parallel QuestionIR, Renderer не получает второй вопрос,
  Store/session — один активный playback на канал). Нарушение —
  blocker интеграции.
- **Public-only boundary**: renderer получает только `RenderPlan` +
  `public_question`-проекцию; полный `QuestionIR` с AnswerSpec
  renderer'у не передаётся.

### 12.6 AutoMod safety (приоритет — ноль влияния на другие каналы)

- **API limits**: AutoMod KEYWORD rules — max 6 на guild;
  regex patterns — max 10 на rule; regex length — 260; exempt
  channels — 50. Превышение — `PreflightFailed`, не silent
  truncation.
- **Fail-closed**: любой сбой вычисления exempt surfaces/
  isolation → запрет открытия gate (нет empty-exemption fallback).
- **Topology**: проверяются threads, forum posts, category
  inheritance и dynamic channel topology; admin bypass
  учитывается; **абсолютная изоляция при произвольном изменении
  topology не гарантируется** — это документируется, а не
  замалчивается.
- **Чужие rules**: мутации только собственных `QuizTimeV2-*` rules
  (creator_id); чужие moderation rules/overwrite/slowmode не
  трогаются.
- **Retries**: никаких опасных автоматических retries;
  неподтверждённое восстановление ≠ успех.
- **Answer Engine ↔ AutoMod**: единая политика — gate строится из
  playable AnswerSpec (aliases free-text); numeric/choice вопросы
  не playable → gate для них не открывается; покрытие проверяется
  реальными тестами, не предположением.
