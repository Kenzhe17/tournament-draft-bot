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
- Regression: **329 quiz-тестов green** (selection/session/
  render/contracts/vote/taxonomy/review API).
- Полный `pytest tests/` в этой среде: collection error на
  `test_presence_oauth_pg.py` — отсутствует модуль
  `cryptography` (pre-existing env issue, не связано с V3).
- Panel `tsc -b` clean (было проверено ранее в ветке).

## Открытые блокеры перед production (НЕ закрыты кодом)

1. **WM-2 corpus gate: `misses_admitted=27`** — локальный прогон
   полного корпуса (194 пакета → 181 revision, 22,417 вопросов).
   Точные блокеры: `corpus_misses.json`, разбор `CORPUS_GATE.md`.
   Классы: translit gaps, over-accepting short aliases,
   separator variants, long-message subsequence. Требует
   отдельного P0-ревью V2 matcher'а — НЕ регрессия V3.
2. **AutoMod channel-isolation на prod topology** — код
   fail-closed и покрыт локальными topology-тестами, но
   верификация на реальном guild не выполнена (нет prod
   доступа из этой среды).
3. **Discord live E2E** — `/quiz start` все три режима,
   15-сек vote window, vote changes/ties/stale buttons,
   `/quiztest` ephemeral rendering desktop+mobile —
   **NOT VERIFIED**, нужен staging-бот.
4. **Новые контент-паки не импортированы** — 33 валидированных
   .siq лежат в `data/qt3_content_discovery/packs/` (gitignored,
   ~1.9GB + media). Импорт — owner action через Review Center.
   Free Fire контента не найдено нигде (0 hits).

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

1. Owner: прогнать WM-2 corpus gate против prod DB
   (read-only) → подтвердить misses_admitted=0 или принять
   задокументированные 27 blockers как отдельный P0.
2. Staging: Discord E2E трёх режимов + /quiztest.
3. Owner: импорт контент-паков через Review Center
   (после playable admission проверить counts).
4. Merge PR → deploy → smoke `/quiz start` random.
