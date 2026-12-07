# Quiz Time V3 — Community Vote Mode

Ветка `feat/qt3-vote-mode` (worktree `qt3-vote`), база
`feat/quiz-library-review-center` @ `095717a3`. V2-движок расширен,
не переписан: vote mode — это `block_source` поверх существующего
`V2SessionEngine` + durable selection pipeline.

## 1. Режимы `/quiz start`

`mode`: `auto` (default, legacy) | `random` | `custom` | `vote`.

- `random` — весь eligible library; фильтры categories/collections/
  topics с random → `PreflightFailed("mode_random_no_filters")`.
- `custom` — organizer-selected categories/topics/packs/collections
  (существующий V2 selection path, без изменений).
- `vote` — community vote mode (см. ниже). `pack_ids`/`revision_ids`
  honoured как pool scope; `count` = target вопросов сессии.

Backward compatibility: `mode` не передан → `auto` → прежний код-путь
(bit-identical для существующих вызовов).

## 2. Жизненный цикл

```
announcement → [vote → block(≤5q) → intermission]* → results
```

- `VoteBlockSource.next_groups()` — источник блоков для engine
  run-loop; вызывается вместо frozen `plan.groups` когда
  `engine.block_source` задан.
- Блок = `min(block_size=5, remaining)` вопросов; финальный частичный
  блок — остаток. Голосование идёт ДО первого вопроса и между блоками;
  после последнего вопроса poll не создаётся.
- `engine.state="voting"` на время poll — AutoMod answer-rule в это
  время не активен (нет открытого вопроса), ответная WM-2-гарда
  применяется только внутри question window как раньше.
- Счёт/лидерборд единые на всю сессию — между блоками ничего не
  сбрасывается.

## 3. Voting options

`_eligible_options(block)`:

- Кандидаты — taxonomy topics (`services/quiz_taxonomy.py`), у которых
  ≥ `block` eligible+unreserved+unpublished вопросов (свежий snapshot
  истории/резерваций на каждый poll).
- Предпочтение 5 различным primary categories; anti-repeat: два
  последних winning topic исключаются, если alternatives ≥ 5.
- <5 eligible → меньше кнопок; ровно 1 → прямой выбор без poll;
  0 → `ended` + notice владельцу, сессия завершается с фактическими
  результатами (история не сбрасывается, silent substitute нет).

## 4. Persisted poll + atomic finalize

`quiz_v2_polls` / `quiz_v2_poll_votes` (`storage/quiz_time_v2_vote_store.py`):

- `open_poll(session_id, block_seq, options, deadline_at)` —
  идемпотентен по `(session_id, block_seq)` (restart-safe).
- `cast_vote` — одна транзакция: state+deadline перепроверяются под
  `FOR UPDATE`; change-vote до deadline = upsert; после deadline →
  `expired`; после close → `closed`.
- `finalize_poll_tx(conn, reserve=…)` — ATOMIC протокол «finalize +
  winning-block reserve»: poll row `FOR UPDATE` → winner из persisted
  votes → `reserve(conn, …)` = `_select_items` +
  `reserve_plan_tx(multi_plan=True)` в ТОЙ ЖЕ транзакции → `closed`
  UPDATE. Любой сбой reserve → rollback → poll остаётся open, winner
  не committed, вопросов не потреблено. Уже closed/cancelled →
  early return, reserve не вызывается (duplicate finalize безопасен).
  Publish winner в Discord — только ПОСЛЕ commit
  (`_edit_poll_result` в `next_groups`); `result_posted` флаг
  отделяет «winner committed» от «UI доставлен».
- `cancel_poll` / startup `sweep_stale_votes` — ВСЕ orphan polls
  без живого runtime: `state='open'` (любого deadline — включая
  unexpired) → cancelled + disabled UI; `result_posted=false`
  терминальные → доставляется записанный результат (committed
  winner не перерисовывается, tally/winner из poll row).

Discord UI (`qt3vote:{poll}:{choice}` custom_id →
`on_interaction` → `handle_vote_interaction`):

- Одно сообщение на poll, ≤5 кнопок `01..05`; edit-in-place после
  finalize (`Выбрано ・ … / Голосов ・ N` + tally); кнопки disabled.
- View не нужен для доставки — `on_interaction` ловит type-3
  component interactions и роутит по custom_id prefix; работает и
  после restart (poll row в PG).

## 5. Block-level selection (durable state machine)

Каждый блок — отдельный plan `qt2sel-{sid}-b{N}` через
`reserve_plan_tx(..., multi_plan=True)`:

- `multi_plan` — opt-in флаг, снимает ТОЛЬКО guard
  `session_has_other_plan`; `UNIQUE(session_id, seq)` сохраняется
  (seq глобальный сквозной 1..30), history/reservation fencing,
  plan_digest idempotency, fencing_token per block — без изменений.
- `VoteSelectionRuntime` — facade: `register_block(block_seq, rt)`,
  `reservation_for_seq`/`intent`/`confirm`/`uncertain` маршрутизируют
  по владельцу seq; `finalize`/`recover` — по всем блокам.
- Block reserve — all-or-nothing в транзакции; winning pool,
  исчерпанный между offer и finalize → честный конец сессии.
- Poll message bound через `bind_message` только для open polls.

Restart-семантика: engine in-memory (как V2) — после process restart
сессия не продолжается; `recover_session` финализирует DB-стейт
fail-closed, `_emergency_cleanup` снимает restrictions/AutoMod
мёртвых сессий (живые V2-правила не трогаются), open-polls и
unposted results подметаются `sweep_stale_votes` (committed winner
доставляется как есть). Mutual exclusion со спонтанными событиями —
на уровне `quiz_sessions` row (active всю сессию, включая voting) —
`create_session_tx`/`guild_busy_reason`. Committed winner (closed
poll) никогда не пересматривается.

## 6. AutoMod / spontaneous events

- WM-2 answer contract не тронут; coverage admission
  (`classify_admission`, `automod_uncoverable`) применяется к каждому
  вопросу до попадания в pool (playable-only).
- Mutual exclusion с spontaneous events — durable через
  `quiz_sessions.state` (`activity_exclusion.active_quiz`) на ВСЮ
  сессию включая voting/announcement/results; авторитетная проверка в
  `create_session_tx` — та же, что у V2.
- AutoMod answer-blocking rule живёт только внутри question window;
  во время poll активного answer-rule нет, голосования не блокируются.

## 7. Review Center

- `services/quiz_review_index.py` — `_taxonomy_annotate` пишет slim
  taxonomy в `payload->'taxonomy'` при индексации bundle.
- `storage/quiz_review_store.py` — `taxonomy_stats` (GROUP BY по
  category/topic/format/confidence/classified), `taxonomy_review_queue`,
  `set_taxonomy` (single+bulk correction, original content не
  трогается).
- Router `control_center/routers/quiz_review.py`:
  `GET /taxonomy/stats`, `GET /taxonomy/topic/{topic}` (preview очереди
  вопроса для owner), `GET /taxonomy/review-queue`,
  `POST /taxonomy/correct`, `POST /taxonomy/correct-bulk` — perm
  `quiz.library` как у остальных review endpoints.
- Panel `QuizReview.tsx` — секция Taxonomy: stats, topics ranked,
  topic preview, review queue, single/bulk corrections.

## 8. Offline classification

`scripts/quiz_v3_classify.py` — offline pipeline по 67 bundles /
11 549 вопросов (SIQ round+theme, text, answers/aliases, media meta,
pack tags). Результат: `docs/quiz-time-v3/classifications.jsonl` +
`classification_report.{json,md}`.

Classifier `qt3-taxonomy/1` (`services/quiz_taxonomy.py`):
word-boundary + Cyrillic prefix needles по topic/theme/text/pack;
category-level signal boost; format-phrase boosts; category-only
fallback. Low-confidence → `classified=false` → review queue.

Отчёт (актуальный):

- Classified 7 860 / 11 549 (68%); playable 6 889, playable
  classified 4 562.
- 41 voting topic; top: `game_trivia` 615, `movie_guess` 405,
  `cartoon_guess` 247, `brands` 145, `dorama_plot` 144,
  `anime_character` 144, `meme_guess` 142, `anime_frame` 137.
- Unclassified 3 689 — в review queue, НЕ force-classified.

Doramas/K-pop expansion: темы `dorama_*` (5), `kpop_*` (5) присутствуют
в taxonomy и ranked list; наполнение каталога — контентная задача
(новые bundles), классификатор их уже покрывает.

## 9. Discord UI preview (фактический render)

Открытый poll:

```
r!z3 ・ Quiz Time

Что играем дальше?

01 ・ Угадай аниме по кадру
02 ・ Продолжи мем
03 ・ Угадай дораму по сюжету
04 ・ Угадай игру по кадру
05 ・ Угадай песню

Голосование ・ 15 сек.
Вопросы ・ 1–5 / 30
```

Кнопки: `01 | 02 | 03 | 04 | 05` (custom_id `qt3:vote:{poll}:{i}`).

После finalize — то же сообщение:

```
r!z3 ・ Quiz Time

Выбрано ・ Угадай дораму по сюжету
Голосов ・ 12
01 ・ Угадай аниме по кадру — 3
02 ・ Продолжи мем — 2
03 ・ Угадай дораму по сюжету — 12 ✓
04 ・ Угадай игру по кадру — 4
05 ・ Угадай песню — 1
```

## 10. Storage / resource impact

- Новые таблицы: `quiz_v2_polls` (1 строка/блок), `quiz_v2_poll_votes`
  (≤ participants строк/poll, upsert по (poll,user)). На сессию 30q/6
  блоков ≈ 6 polls + ≤6×N голосов; пренебрежимо vs questions/reservations.
- `payload->'taxonomy'` в review store — slim dict на вопрос
  (~200B × 11.5k ≈ 2.3MB JSONB).
- Runtime: один extra SELECT-набор на poll (options eligibility) +
  poll wait; классификация — только offline, в live-игре нет.
- Платных API/инфраструктуры не добавлено.

## 11. Тесты

- `tests/test_qt3_taxonomy.py` — 8 unit (format/subject/lang/
  confidence/source, adapter IR→taxonomy).
- `tests/test_qt3_vote_pg.py` — 13 real-PostgreSQL:
  poll open idempotent, cast/change/expire/bad_choice, ties,
  zero-votes, cancel, single-topic no-poll, poll→reserve flow,
  history protection, pool exhaustion, target reached, facade
  seq-routing + finalize, **30-question / 6-block simulation**
  (30 unique questions, seq 1..30, all reserved, per-block topic
  coherence, ≤6 closed polls).
- Regression: `test_qt2_selection_*`, `test_quiz_time_v2_*_pg`,
  `test_quiz_review_api`, `test_quiz_library_api`,
  `test_quiz_categories` — 276 passed.
- Panel: `tsc -b` clean.

## 12. Known limitations / pending

- **P0 AutoMod corpus gate**: кодовый контракт equivalence
  (`[\W_]` separator class, `automod_uncoverable` fail-closed,
  `classify_admission`) влит в базу; `scripts/qt2_corpus_diff.py`
  требует production `DATABASE_URL` (Railway) — zero
  `misses_admitted` подтверждается только на prod-корпусе. Без
  prod-доступа gate не закрыть; vote-mode не меняет answer contract.
- Live Discord staging E2E — не выполнялся (нет staging-инфраструктуры
  в этой среде); component-interaction путь покрыт юнит-уровнем
  (`handle_vote`/`handle_vote_interaction` + custom_id routing).
- `classifications.jsonl` — артефакт pipeline; Review Center читает
  taxonomy из `payload` при индексации (reindex bundles для
  наполнения), corrections живут в review store поверх.
