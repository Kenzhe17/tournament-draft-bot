# Quiz Time V3 — Release Candidate

Branch: `feat/qt3-vote-mode` → base `feat/quiz-library-review-center`.
Status: **candidate, не production**. Никаких prod-импортов,
деплоев, Smart Answers.

## Состав релиза

1. **Vote Mode** (`/quiz start mode=vote`) — community voting
   блоками по 5 вопросов, atomic finalize+reserve, cumulative
   scoring, 30-day history protection. Дизайн:
   `VOTE_MODE.md`.
2. **Трёхмодный start** — `random` (default, backward-compat) /
   `vote` / `custom` (category/topic/pack/collection фильтры).
3. **Question taxonomy v2** (`qt3-taxonomy/2`) — per-question
   классификация, 41 voting topic, audit `topic_audit.json`.
4. **Review Center taxonomy UI** — per-topic counts
   (raw/playable/unique/imported/available), review queue,
   коррекции.
5. **`/quiztest`** — owner/admin ephemeral preview вопросов
   (CV2 MediaGallery parity, audio classic path, nav отдельно,
   read-only). Дизайн+ограничения: `QUIZ_TEST.md`.
6. **Content discovery** — 33 новых валидированных пакета
   (dorama/kpop/mobile), 5,121 вопросов, локально.
   `CONTENT_DISCOVERY.md`.

## Транзакционная целостность (P0 — done)

- `finalize_poll_tx` — poll `FOR UPDATE` → winner → 
  `reserve_plan_tx(multi_plan=True)` → closed UPDATE в одной
  транзакции; reserve failure → rollback, poll остаётся open,
  winner не публикуется до commit.
- `result_posted` отделяет commit от UI delivery;
  `sweep_stale_votes` на старте: open-поллы мёртвых сессий →
  cancelled + disabled UI; terminal + `result_posted=false` →
  доставка сохранённого результата (winner не перерисовывается).
- Recovery: `_recover_on_start` → `recover_session` +
  `_emergency_cleanup`; spontaneous events mutual exclusion
  через `quiz_sessions` row на всю сессию включая voting.

## Тесты

- `test_qt3_vote_pg.py`: 21 PG-тест — crash boundaries,
  pause-freeze, stop-cancel, duplicate finalize, exhausted
  pool, 30q/6-round simulation.
- Regression: **4042 passed, 8 skipped** — полный `pytest tests/`
  включая `test_presence_oauth_pg.py` (dep `cryptography`
  установлен в этой среде).
- Panel `tsc -b` clean (было проверено ранее в ветке).

## Открытые блокеры перед production (НЕ закрыты кодом)

1. ~~**WM-2 corpus gate: `misses_admitted=27`**~~ **ЗАКРЫТО** —
   все 27 промахов root-caused (17 уникальных ALIASES-спек,
   3 класса: engine over-accept на коротких/неоднозначных
   алиасах, translit/separator coverage gap, дефекты
   rev→file маппинга в корпус-тесте). Закрыто реестром
   `services/quiz_time/v2/answer_contract_exclusions.py`:
   fail-closed exclusion ТОЛЬКО под legacy-контрактом
   (wm-2 whole-message делает эти спеки безопасными).
   Разбор: `CORPUS_GATE.md`. Прогон prod-гейта — owner action
   (read-only DATABASE_URL), ожидаемо 0.
2. **AutoMod channel-isolation на prod topology** — код
   fail-closed и покрыт локальными topology-тестами, но
   верификация на реальном guild не выполнена (нет prod
   доступа из этой среды).
3. **Discord live E2E** — `/quiz start` все три режима,
   15-сек vote window, vote changes/ties/stale buttons,
   `/quiztest` ephemeral rendering desktop+mobile —
   **NOT VERIFIED**, нужен staging-бот.
4. **Контент-паки обработаны offline, НЕ импортированы в prod** —
   33 валидных .siq прогнаны через полный pipeline
   (import → AssetPipeline prepare → canonical WM-2 admission)
   в `scripts/qt3_build_review_bundles.py`: **32 review-бандла**
   в `data/quiz_review_bundles/` (gitignored), 4,941 вопросов,
   **3,587 playable**, **2,944 new unique playable** после
   cross-catalog fingerprint dedup. 2 пака отклонены importer'ом
   (`duplicate_entry` — те же, что в discovery validation).
   fp_13691/sib_20278/sib_20723/sib_23273 — полные дубликаты
   существующего каталога (new_uniq=0, корректно).
   Topic-эффект: `discovery_topic_counts.json` —
   pubgmobile +57, brawlstars +49, mobile_icon +18,
   mobile_other +20, dorama_* ≈ +140, kpop_song +45,
   kpop_idol +23, kpop_fandom +23, kpop_mv +30 new unique.
   Free Fire: контента не существует (0 hits).
   Импорт в prod — ТОЛЬКО через `scripts/qt3_selective_import.py`
   по owner-approved selection manifest (question-level filtered
   IR, guild-scoped pack, offline prepared assets — никакого
   ffmpeg в prod, destination-volume budgeting, original+prepared
   checksums, question fingerprint dedup vs prod+run, fsync
   journal `qt3_import_journal.jsonl`, transactional rollback с
   защитой referenced revisions). Dry-run default.
   `scripts/qt3_index_discovery_bundles.py` — локальная
   индексация в Review Center (pgserver, проверено: 32/32 OK).

## Session channel permissions

Во время активной V2-сессии игровой канал запрещает
`create_public_threads` / `create_private_threads` /
`send_voice_messages` — до announcement, на всю сессию, restore
по snapshot с сохранением admin-изменений. Все режимы
(random/custom/vote), все exit-paths + watchdog/emergency
recovery. `/quiztest` не затрагивается. Подробности:
`CHANNEL_PERMS.md`. Тесты: `test_qt3_channel_perms.py` (7).

## /quiztest — known limitations

- CV2 для image/video; audio → classic embed+attachment
  (inline player в клиентах). CV2 audio не существует и в бою.
- Ephemeral TTL ~15 мин; лимиты: 50 вопросов/снапшот,
  10 сессий глобально, 2 параллельных library-load.
- Pool cache: max 2 пула / 5 мин / 40k entries — RSS под
  concurrent previews НЕ измерен на живом контуре
  (bound консервативный, unverifiable здесь).

## Storage/resource impact

- `quiz_v2_polls` + votes: одна строка на poll (~5/block),
  votes per participant — пренебрежимо vs questions/publishes.
- Classification: `classifications.jsonl` 11.5k строк +
  review-store колонки — offline pipeline, не в runtime path.
- Preview: in-memory only, без DB writes.

## Рекомендуемый порядок релиза

1. ~~Owner: WM-2 corpus gate~~ — ВЫПОЛНЕНО read-only против prod
   (Railway tunnel): `QT2_ANSWER_CONTRACT=wm-2` подтверждён в prod
   env; gate на фактическом prod-корпусе (2 ревизии / 400 вопросов)
   → misses_admitted=0, coverage_miss=0. Артефакт:
   `corpus_gate_prod_wm2.json`.
2. Staging: Discord E2E трёх режимов + /quiztest.
3. Owner: Review Center → одобрить бандлы →
   `scripts/qt3_selective_import.py --apply` (dry-run сначала).
4. Merge PR → deploy → smoke `/quiz start` random.
