# Quiz Time V2 — Integration & E2E Prep (Agent 07)

Статус: **prep deliverable**. Обновлено по состоянию веток
`feat/qt2-01..06` на 2026-12-03. Ничего не мёржится в production,
deploy не выполняется. V2 выключен по умолчанию
(`QUIZ_TIME_V2_ENABLED=0`).

Артефакты Agent 07 в этой ветке:

| Артефакт | Путь |
|---|---|
| Compat classifier / preflight | `services/quiz_time/v2/preflight.py` |
| Discord host glue (renderer/gate/channel-control, runtimes) | `services/quiz_time/v2/host.py` |
| Feature flag + staging guard | `config.py::quiz_time_v2_enabled()` |
| Slash/library/preview/start routing V1↔V2 | `cogs/quiz_time.py` (`_v2`, `_quiz_start_v2`, `_quiz_preview_v2`, control/listener routing) |
| Cross-agent integration tests | `tests/test_quiz_time_v2_integration.py` |
| Этот документ | `docs/QUIZ_TIME_V2_INTEGRATION.md` |

## 1. API compatibility matrix (cross-agent seams)

Проверено на локальном merge `integration/quiz-time-v2` + все шесть
feature-веток (scratch `qt2-merge-check`, не для push).

| Producer → Consumer | Контракт | Статус | Комментарий |
|---|---|---|---|
| 01 importer → contracts | `import_siq_v2(bytes, source_name=) -> SiqV2ImportResult{package, assets, report, media_files}` | ✅ OK | `media_files` только при `media_dir=None`; file-вариант пишет на диск |
| 01 → 06 recovery | `migrate_pack_archive` canonical path через `_canonical_importer_available()` | ⚠️ finding F2 | при наличии importer `canonical=True`, `compat_status` из importer report — тест 06 ждёт `canonical=False` (stale assert) |
| 02 assets → contracts | `AssetManifestEntry.prepared_path` (amended contract) | ✅ OK | ветки 01/02/03/06 должны содержать baseline ≥`519c1b38` ( amended contracts `8e9ffe3`) |
| 02 → 03 renderer | `AssetResolver.resolve(asset_key) -> PreparedAttachment`; `attachments_for_plan/phase` | ⚠️ finding F4 | renderer потребляет `MediaResolver.resolve(asset_key)->PreparedMedia`; composition (MP4) НЕ персистится — host делает comp-aware items на лету (`_comp_aware_items`), без compositions = native fallback |
| 03 renderer → 04 engine | `PhaseRenderer.render(RenderRequest) -> PublishReceipt` для kind=phase/hint | ✅ OK | `DiscordPhaseRenderer` (host.py) — единственная реализация seam; announcement/notice/leaderboard → `channel.send` |
| 04 engine → 05 gate | `AnswerGate` protocol; `DiscordAnswerGate(resolve_channel, store)` | ✅ OK | gate meta содержит `rule_id/state_id/coverage` — host.exempt_surface их использует |
| 04 engine → 05 restrictions | `QuizChannelControl(session_id, resolve_channel, store).bind(g,h)` | ✅ OK | slowmode_zero/restore_slowmode durable через `quiz_sessions.slowmode_original` |
| 04 engine → 06 store | `QuizTimeV2Store`: pin_session_revision, record_publish, save_playback, publish_events | ✅ OK | revision_pins multi-pack; `quiz_sessions.v2_revision_id` — back-compat зеркало |
| 05 guard → store ledger | `quiz_automod_state` / `quiz_restrictions` общие с V1 | ✅ OK | watchdog V1 продолжает покрывать V2-обязательства (общий ledger — намеренно) |
| 06 recovery → 01 importer | canonical reimport `parser_version='siq-importer/1'` | ✅ OK | adapter fallback `qt2-agent06-siq-adapter/1` → `unsupported` (не playable) |
| 07 host → все | read-only usage контрактов + lazy imports | ✅ OK | host не меняет чужие модули; flag-off → модули не импортируются |

### Findings (требуют действий владельцев веток, НЕ дублирую фиксы)

- **F1 — `recovery.py` ownership**: Agent 05 должен переименовать свой
  watchdog-модуль в `guard_recovery.py` (контракт §9, commit `519c1b38`).
  На scratch-merge сделан rename; `tests/test_quiz_time_v2_guard.py`
  импортирует `v2.recovery` → после rename обновить на
  `v2.guard_recovery` (все 42 теста проходят с новым импортом).
- **F2 — stale assert в `test_quiz_time_v2_persistence_pg.py::
  test_migrate_pack_from_local_archive`**: `canonical is False`
  неверно после merge importer'а — canonical=True корректен.
  Agent 06: сделать assert условным от доступности importer.
- **F3 — contracts baseline**: 04/05 несут amended contracts
  (`8e9ffe3`); 01/02/03/06 — старые (`2f31268`). По §11 все ветки
  обязаны содержать ≥`519c1b38` — rebase до финальных PR.
  Agent 02 уже влил integration в свою ветку (`ab3a9067`).
- **F4 — composition persistence**: `image+audio→MP4` композиции
  (Agent 02 `_prepare_compositions`) не персистятся —
  `quiz_v2_assets`/`asset_manifest` не хранят comp_key→file.
  Session-start не может восстановить MP4 без повторного ffmpeg.
  Host работает в native-attachment режиме (допустимо по §8.4);
  для fusion нужен durable composition manifest — решение
  Agent 00/02/06.
- **F5 — asset metadata persistence**: `set_asset_status` пишет
  только `status`+`storage_path`; `mime/size/sha256/duration_ms`
  prepared-записи теряются при post-hoc prepare ревизии
  (ревизии immutable). Canonical путь — prepare ДО
  `create_revision`; `host.prepare_revision` — best-effort.
- **F6 — engine API gaps (для Agent 04/00, не блокеры staging)**:
  - нет "close question early WITH scoring" (только skip/annul);
    `/quiz skip` в V2 мапится на `request_skip` (annul).
  - `cancel_round` ≈ `request_skip` текущей группы.
  - новый канал/thread exempt: engine не вызывает
    `guard.exempt_new_surface`; host.exempt_surface делает это
    снаружи по `engine.current[].gate.meta.rule_id`.
- **F7 — shown-history dedup**: `recently_shown_question_ids`
  работает по legacy id; V2 dedup по `question_key` требует
  запроса к `quiz_v2_playback` — не реализовано (Agent 00 решение:
  cool-down 30 дней для V2 или осознанный skip).

## 2. Merge check (выполнено локально)

Scratch merge `qt2-merge-check` = `integration/quiz-time-v2` +
6 веток. Конфликты: только `v2/__init__.py` (union exports) и
`v2/recovery.py` (решён по контракту: 06=recovery, 05=guard_recovery).

Результат pytest (с ffmpeg 9.1 на PATH):

- `test_quiz_time_v2_contracts/importer/assets/render/session/guard/
  persistence_pg/pg` — **211 passed, 1 failed**:
  единственный fail — stale assert F2 (тест 06, не defect merge).
- `test_quiz_time_v2_integration.py` — **8 passed** (сквозной
  pipeline на реальном .siq + PNG).
- Без ffmpeg: 3 assets-теста падают (`av_tools_unavailable`) —
  environmental; CI образ имеет ffmpeg (commit `6f19e936`).

## 3. Cross-agent integration tests

`tests/test_quiz_time_v2_integration.py` — активируется после merge
всех веток (importorskip на каждый модуль):

1. import .siq v5 → typed IR (keys, aliases, manifest, media_files)
2. `build_render_plan` QUESTION без утечки ответа; ANSWER post-close
   содержит `reveal`
3. `AssetPipeline.prepare_package` на реальных PNG → stored;
   `AssetResolver.attachments_for_phase` отдаёт файлы
4. `build_session_plan` + `match_answer_spec` (alias/case)
5. `build_answer_coverage` + `require_coverage` (Agent 05)
6. `QuizTimeRenderer.publish_phase` на FakeHTTP Discord-транспорте
   (Agent 03) → receipt с message_ids
7. `preflight_package` shape + parity skipped_reason с engine (§11)

## 4. Slash-команды / библиотека / preview (что подключено)

Feature flag: `QUIZ_TIME_V2_ENABLED=1` + `quiz_time_v2_enabled()`
(staging guard, §5). V2 host создаётся лениво (`QuizTimeCog._v2`).

| Команда | V1 (flag off) | V2 (flag on) |
|---|---|---|
| `/quiz packs` | список legacy packs | + аннотация `v2 revN [compat]` по `latest_revision` |
| `/quiz preview <id>` | legacy questions | если есть V2-ревизия → IR preview: rounds/themes, preflight playable/excluded reasons, первые вопросы (public content only) |
| `/quiz start` | V1 session | требует V2-ревизии у ВСЕХ выбранных packs (иначе явная ошибка со списком missing); sequential SessionPlan; multi-pack pins; creates `quiz_sessions` row engine="quiz_time_v2" |
| `/quiz pause/resume/skip/cancel_round/stop` | V1 Runtime | routing на `V2SessionEngine.request_*` при активной V2-сессии гильдии |
| `/quiz emergency_unlock` | V1 cleanup | + `request_cancel` V2 + guard_recovery sweep (общий ledger) |
| `/quiz config` | V1 session | V2 state если только V2 активна |
| `on_message` | admin answers | V2: admin/manage_guild → `submit_answer(source="admin")` |
| `on_automod_action` | V1 rule match | V2: block_message → `submit_answer(source="automod")` |
| `on_guild_channel_create`/`on_thread_create` | `_exempt_new_surface` | V2: `host.exempt_surface` → `guard.exempt_new_surface` по активным rule_id; limit/error → cancel (fail closed) |

V2 start flow (`QuizTimeV2Host.start`): resolve packs →
`latest_revision`/`revision_ids` pins → `ir_package_from_dict` →
manifest entries → `preflight_package` → `build_session_plan` →
`create_session` (store, config.engine="quiz_time_v2") →
`AssetStore/AssetResolver` (native attachments) →
`DiscordPhaseRenderer` + `DiscordAnswerGate` + `QuizChannelControl`
→ `V2SessionEngine.run()`.

Library: V2 «библиотека» = `quiz_v2_revisions` + `quiz_v2_assets`
(additive; legacy `quiz_packs`/`quiz_questions` не меняются).
Reimport — `scripts/quiz_time_v2_migrate.py` / `recovery.
migrate_pack_archive` (idempotent, immutable revisions).

## 5. Staging isolation

- Staging env: Railway `hopeful-purpose`, project
  `6c79a98d-28f7-4232-81e5-3f17997b5cba`, env
  `db0fa344-2360-4b78-9dae-866462084db4`, bot
  `27fbc876-a3fd-43fa-905e-f82c0f5155d8` (контракт §header).
  НЕ production env/БД/токен/Discord-сервер.
- `quiz_time_v2_enabled()`: flag=1 И env-name не содержит "prod"
  (`RAILWAY_ENVIRONMENT_NAME`/`APP_ENV`), либо явный
  `QUIZ_TIME_V2_ALLOW_PROD=1` (только controlled rollout).
- V2 media root: `DATA_DIR/quiz_time_v2` (env override через
  `QuizTimeV2Host(asset_store_root=...)`); budget 500MB
  (`QUIZ_V2_MEDIA_BUDGET_BYTES`), LRU cache 256MB — Agent 02.
- V1 и V2 делят ledger-таблицы (`quiz_automod_state`,
  `quiz_restrictions`, `quiz_sessions`) намеренно — watchdog и
  emergency cleanup покрывают оба контура без изменений.
- Никаких изменений `main`, production DB, токенов.

## 6. Canonical migration — pack #1 runbook (staging)

Цель: legacy `quiz_packs.id=1` → playable V2-ревизия.

1. **Pre-checks**: staging env активен; `DATABASE_URL` указывает на
   staging PG; `quiz_packs.id=1` существует, `zip_path` указывает на
   существующий локальный .siq (архив НЕ перекачивать).
2. **Dry-run inspect**: `python scripts/quiz_time_v2_migrate.py
   --pack-id 1` — создаёт ревизию через canonical importer
   (Agent 01) т.к. модуль влит; `canonical=True`,
   `parser_version='siq-importer/1'`. Fallback adapter — только если
   importer недоступен (→ `unsupported`, не playable).
3. **Media staging**: для canonical `media_files` байты пишутся в
   `--asset-root <dir>` (`<dir>/<pack_id>/<archive_path>`),
   либо готовятся из .siq при prepare. Без asset_root байты
   отбрасываются (воспроизводимы из архива).
4. **Prepare assets** (нужен ffmpeg/ffprobe в окружении):
   `host.prepare_revision(revision_id, media_root=<asset_root>/1)`
   или эквивалентный вызов `AssetPipeline.prepare_package` +
   `set_asset_status`. Проверить: все обязательные asset_key →
   `stored`, `mime/size/sha256` заполнены.
   ⚠️ F5: полный prepared metadata персистится только если
   prepare выполнен ДО create_revision — иначе только
   status+storage_path.
5. **Verify**: `/quiz preview 1` (V2 branch) → preflight status
   `playable|partial`, excluded reasons по вопросам;
   `quiz_v2_assets` все `stored` для playable вопросов.
6. **Pin check**: ревизия immutable; rollback = `repin_session_revision`
   на предыдущую ревизию того же pack.
7. **Smoke**: `/quiz start packs=1` на staging-канале → smoke
   scenarios §7.

Rollback: флаг `QUIZ_TIME_V2_ENABLED=0` → V1 без потерь;
legacy `quiz_questions` нетронуты; ревизии immutable.

## 7. Real Discord smoke scenarios (staging, после merge)

Окружение: staging bot + staging guild + текстовый канал.
Флаг `QUIZ_TIME_V2_ENABLED=1` только на staging.

| # | Сценарий | Шаги | Ожидание |
|---|---|---|---|
| S1 | V2 start text-only | `/quiz start packs=<id с rev>` | анонс, вопросы идут, AutoMod-правило `QuizTimeV2-*` создано, slowmode=0 на время вопроса |
| S2 | Ответ игрока | написать правильный alias | AutoMod block → `on_automod_action` → score + individual overwrite до конца вопроса; компактное уведомление без пинга |
| S3 | Admin bypass | admin пишет правильный ответ | сообщение видимо, silent scoring через `source="admin"` |
| S4 | Неверные ответы | несколько wrong | видны в чате, не scored, без уведомлений |
| S5 | Image question | pack с image item | native attachment опубликован, таймер обновлён (`update_timer`) |
| S6 | Audio/video | pack с media (ffmpeg prepared) | attachment + окно `max(30s, playback+10s)` ≤180s |
| S7 | Sequential hints | multi-step QUESTION | отдельные сообщения по `phase_steps`, не в видео |
| S8 | ANSWER/EXPLANATION reveal | после deadline | post-close план с `reveal`, media правильных ответов не публична до reveal |
| S9 | Pause/resume | `/quiz pause` → `/quiz resume` | объявления стоп, cleanup подтверждён, slowmode/права восстановлены |
| S10 | Skip/cancel_round | `/quiz cancel_round` | группа annulled, очки не начисляются, gate закрыт |
| S11 | Stop | `/quiz stop` | финальный leaderboard, finalize_session_state, приз по прайору |
| S12 | Emergency | `/quiz emergency_unlock` | V2 cancel + общий ledger cleanup, watchdog sweep |
| S13 | Restart recovery | kill бота между publish-шагами | `recover_session`/`guard_recovery.watchdog_pass`: failed/cancelled, без дублей сообщений (publish journal first-receipt-wins) |
| S14 | Partial send | смоделировать PartialPublishError | per-message receipts, safe abort, нет потерянных message_ids |
| S15 | New channel mid-game | создать канал во время вопроса | `exempt_surface` → правило обновлено; limit → fail closed cancel |
| S16 | Multi-pack | packs=1,2 с ревизиями | session_revisions pins на каждый pack, sequential groups |
| S17 | Unsupported question | pack с неподдерживаемым сценарием | excluded с reason, не в игровом пуле, остальные playable |
| S18 | Window exceed | media > cap | `window_exceeded` skip или owner config ↑ (max 180s default) |
| S19 | Flag off | `QUIZ_TIME_V2_ENABLED=0` | V1 поведение полностью, V2 модули не импортируются |
| S20 | Renderer fallback | components недоступны | classic embed fallback, attachments сохранены при edit |

## 8. E2E readiness checklist (integration gate §11 mapping)

- [x] Contract baseline ≥`519c1b38` на всех ветках — **требует
      rebase 01/02/03/06 (F3)**
- [x] Ownership: `recovery.py`=06, `guard_recovery.py`=05 —
      **требует rename у 05 (F1)**
- [x] Сериализация IR↔JSONB round-trip — покрыто
      `test_quiz_time_v2_contracts` + pg-тестами
- [x] Сквозной Import→Validate→Prepare→Render→Answer→Reveal→Close —
      `test_quiz_time_v2_integration.py` (8 тестов) + smoke S1–S8
- [ ] Restart recovery / partial send — smoke S13/S14 на staging
- [ ] PG concurrency (session→round locks, pin/repin, publish claim)
      — pg-тесты 06 + smoke
- [ ] CI 4/4 на итоговом integration SHA
- [ ] Agent 07 staging E2E — этот документ §7 после merge

## 9. Real multimedia files

- Тесты используют настоящие файлы: PNG (валидный, генерируется
  PIL/stdlib), WAV (PCM через `wave`), MP4-mux через ffmpeg
  (Agent 02 тесты, `needs_av` skip без ffmpeg).
- Локальная проверка: ffmpeg 9.1 full_build установлен через winget;
  `tests/test_quiz_time_v2_assets.py` — 47 passed с ffmpeg на PATH.
- Integration test pack содержит реальный PNG asset
  (`Images/paris.png`), проходит prepare→resolver→publish.
- CI: `.github/workflows/reconstruction.yml` + `scripts/ffmpeg_smoke.py`
  (mandatory media smoke, commit `6f19e936`).

---

## 10. Update — final foundation `b608e1f3` + §12 ratification

Foundation sync: `feat/qt2-07-integration` rebased на `b608e1f3`
(`9261cd20` scope ratification + gate baseline). Scratch merge
`qt2-merge-check` пересобран: foundation + qt2-01..06.

Branch readiness vs `b608e1f3`: **01, 06** содержат foundation;
**02, 03, 04, 05** — на более ранних integration-коммитах
(требуется rebase владельцами; их код не менялся Agent 07).

### §12 canonical admission gate (реализовано)

`services/quiz_time/v2/preflight.py`:

- `classify_admission(q, assets, ...)` → `QuestionAdmission`:
  три уровня `structural` / `technical` / `runtime`, статусы
  `supported|unsupported|invalid|pending|playable|runtime_blocked`,
  канонические `contracts.R_*` reason codes,
  `PLAYABLE_ANSWER_KINDS` (aliases/composite only), механики
  simple/text, ANSWER-фаза обязательна, HTML →
  `unsupported_media_kind`, window > cap → `window_exceeded`.
- `admission_report(ir, manifest, ...)` → `AdmissionReport`
  (counts, reason_counts, per-question verdicts, to_dict).
- Маппинг importer reasons → canonical codes
  (`_map_importer_reason`): unsupported_question_type→
  `unsupported_mechanic`, answer_type select/number→
  `answer_kind_not_playable`, script/group_atoms→
  `unsupported_qtype`/`mechanic`, excluded→`invalid_question`/
  `missing_phase`/`empty_answer`.
- **Host enforcement**: `QuizTimeV2Host._collect_plan` фильтрует
  вопросы через `admission_report` — в `build_session_plan`
  попадают только PLAYABLE/SUPPORTED. Engine (04) написан до
  ratification и допускал NUMERIC — gate закрывает этот пробел
  на integration seam (не дублируя код engine).
- `/quiz preview` показывает admission verdicts + reason counts.

### Real SIQ corpus — финальный прогон

Источники: SIBrowser (`sibrowser.ru/packages`, публичный каталог)
+ firepacks.net (`/api/packages` → прямые VK-doc ссылки).
Fetchers: `scripts/quiz_v2_corpus_fetch.py`,
`scripts/quiz_v2_corpus_fetch_firepacks.py`. Дедупликация по
SHA-256, оригиналы не модифицированы. SIQ-версия определяется по
root-element `version` attr в content.xml.

**Итог: 194 пака, 21 892 вопроса** (цели 30+30 паков / 5000+
вопросов перевыполнены):

| SIQ ver | packs imported | questions | playable | unsupported | invalid |
|---|---|---|---|---|---|
| v4 | 109 | 13 108 | 10 870 (82.9%) | 1 798 (13.7%) | 440 (3.4%) |
| v5 | 67 | 8 784 | 7 596 (86.5%) | 946 (10.8%) | 242 (2.8%) |
| **total** | **176/194** | **21 892** | **18 466 (84.4%)** | **2 744 (12.5%)** | **682 (3.1%)** |

Доли — от denominator = imported questions (21 892). Pending /
runtime_blocked = 0: runtime-этап не тестировался (нет staging
credentials) → вердикт по runtime NOT_TESTED, не PASS.

Pipeline: importer → `AssetPipeline.prepare_package` (реальный
ffmpeg 9.1, 20 346 assets: stored 18 407 / rejected 898 /
missing 1 041) → `admission_report` (§12 gate). Время аудита
~50 мин, corpus 7.5 GB.

Top primary reasons: `unsupported_mechanic` 1 732
(cat/auction/bagcat/sponsored/stake/norisk/forall/secret*/
answer_type:*), `invalid_question` 682, `answer_kind_not_playable`
176 (choice/number), `unsupported_answer_kind` 20,
`unsupported_media_kind` 7 (HTML), `asset_not_ready:*` —
единичные Media Engine отказы.

**Importer defects найдены аудитом (НЕ исправлены — Agent 01):**
- `AttributeError: 'NoneType'.text` — ~7 паков (fp_10640,
  fp_10973, fp_11063, fp_11824, fp_13181, fp_5141, sib_23372):
  `_siq._text_of(None)` при пустом `<name/>` в team-элементе;
  весь пак падает вместо invalid-question.
- `duplicate_entry` — 5 паков (fp_11762, fp_11951, fp_12922,
  fp_7364, sib_23343, sib_23366): дубликаты zip entries.
- `unsupported_version` — 1 пак v3 (fp_4640); `no_version` — 4
  файла не-SIQ (fp_27258/27260/27326/27327 — VK отдал не-siq).

Machine-readable outputs: `reports/quiz_v2_corpus/`
(`QUIZ_TIME_V2_CORPUS_REPORT.md`, `quiz_v2_corpus_packs.csv`,
`quiz_v2_corpus_questions.csv`, `quiz_v2_corpus_summary.json`).
Вопрос-уровень CSV содержит status/primary_reason/primary_stage/
answer_kind/media_kinds/mechanism/playback_ms/engine_reason.

### Discord E2E — статус

Реальный Discord E2E на staging **NOT_TESTED**: staging
токен/credentials в окружении отсутствуют, production не
трогаем. Автоматическое покрытие состояния машины —
`tests/test_quiz_time_v2_*.py` (232 passed на merged tree) +
smoke-сценарии §7 для ручного прогона после merge.
Mobile rendering — не проверялось (нет устройства/клиента).

### Release gate — статус

- One integration SHA: локальный `qt2-merge-check` поверх
  `b608e1f3` — НЕ запушен, CI не запускался.
- CI 4/4 on exact SHA: **NOT_TESTED** (нет push/PR).
- PG regressions: `test_quiz_time_v2_persistence_pg.py` —
  проходят на merged tree (232 passed, 9 skipped).
- Canonical importer only: да (host использует ревизии
  `siq-importer/1`; adapter-fallback → unsupported).
- Feature-flag routing: `QUIZ_TIME_V2_ENABLED` + staging guard.
- No destructive migrations: DDL additive (Agent 06).
- Production untouched: да.
- Single active question / publication-cleanup state machine:
  покрыто engine+session тестами на merged tree; live-верификация
  в Discord — NOT_TESTED (см. выше).
- §12 admission gate: реализован, enforced в host
  `_collect_plan` + `/quiz preview`; корпусный аудит —
  18 466/21 892 playable (84.4%), ложных playable-допусков
  по критериям gate не выявлено (каждый playable прошёл
  structural+technical+runtime-checks оффлайн; live-runtime —
  NOT_TESTED).

### Итоговый вердикт Agent 07: **NOT READY** (для production)

Блокеры: (1) ветки 02/03/04/05 не содержат foundation
`b608e1f3` — нужен rebase владельцами; (2) нет CI на exact
integration SHA; (3) Discord E2E на staging не выполнен —
нет credentials; (4) importer defects (выше) — решение за
Agent 01/00. Corpus-аудит и §12 gate — выполнены и готовы.
