# Selection Policy (Agent 09)

## Режимы

| Mode | Семантика | Детерминизм |
|---|---|---|
| `random` | eventual product default. Shuffle stable-ordered eligible candidates через `random.SystemRandom`-эквивалент (`secrets`-seeded `random.Random`) | не воспроизводим по seed; план замораживается snapshot'ом после выбора |
| `sequential` | исходный порядок источника: stable order = `(pack_id, revision_id, ordinal, question_key)` | полностью детерминирован — для E2E fixtures |
| `seeded` | `random.Random(f"qt2-selection/1:{seed}")` поверх stable order | воспроизводим ТОЛЬКО на идентичном frozen candidate snapshot; НЕ гарантируется при изменении пула/history/резерваций |
| `manual` | явный упорядоченный список `question_key` (future Game Builder) | порядок = порядок списка; каждый key обязан быть eligible |

Никакого silent mode change: невалидный mode → `SelectionError`, а не
fallback. Seed без mode=`seeded` → `SelectionError` (seed игнорировать
нельзя — явная ошибка лучше скрытого поведения).

## Eligibility composition

Кандидат eligible ⇔ все условия:

1. **Admission**: вопрос прошёл существующий `preflight.admission_report`
   (playable/supported по canonical gate). Unsupported/invalid/missing
   required assets (`AssetStatus != stored`) → `unsupported` count,
   никогда не выбираются.
2. **Scope**: `pack_ids` ∩ approved packs; `guild_id` scoping —
   `quiz_questions.guild_id IS NULL OR = guild` (как V1
   `candidate_questions`); packs `status='approved'`.
3. **Revision pin**: каждый кандидат привязан к immutable
   `(pack_id, revision_id)` — pin делается при сборке пула
   (latest или явный revision_ids), никогда не "latest на момент
   вопроса".
4. **Filters**: theme/round/pack/collection (collection — seam,
   сейчас только ключи, без CRUD).
5. **History**: `question_fingerprint` не публиковался в этом guild
   за `history_days` (default 30, UTC `published_at`).
6. **Reservations**: fingerprint не занят active reservation
   (`reserved`/`publishing`/`uncertain`) в этом guild. Никогда не
   override.
7. **Duplicates within plan**: fingerprint уникален внутри плана —
   повтор того же fingerprint (другой question_key/revision) →
   `duplicate` count, не выбирается.

`allow_history_override` (explicit organizer override, future UI):
снимает только history-блокировку. Никогда не снимает reservation
блокировку, unsupported, дубликаты в плане.

## Counts / insufficient pool

`SelectionResult.counts`: `eligible`, `blocked_history`,
`blocked_reservation`, `duplicate`, `unsupported`, `selected`,
`shortage = count - selected`, `requested`.

Строго: без silent history-window shortening, без silently smaller
game, без repeat fill. Если `selected < requested` — план
возвращается с явным shortage; caller (future UI) предлагает
организатору альтернативы: уменьшить count, изменить scope, или
explicit history override. Override — только явный флаг, аудитируется.

## Reproducibility contract

- Stable candidate ordering: `(pack_id, revision_id, ordinal,
  question_key)` — полностью детерминированный порядок до shuffle.
- Versioned algorithm: `SELECTION_ALGO_VERSION = "qt2-selection/1"`
  входит в seed material и в snapshot digest. Смена алгоритма = новый
  version string → digest меняется → старые snapshot'ы невалидны.
- Seeded: `sha256`-стабильный `random.Random` seeded с
  `f"{ALGO}|{seed}"`; shuffle применяется к stable-ordered списку.
- Frozen candidate snapshot: `CandidateSnapshot` = canonical JSON
  всех кандидатов (key, pack, revision, ordinal, fingerprint,
  fingerprint_version, theme/round) + policy + blocked-set digests.
  `snapshot.digest()` = sha256. `SelectionPlan` хранит
  `snapshot_digest` + упорядоченные выбранные элементы.
- НЕ заявляется: "same seed → same set" при изменении пула,
  history-окна, резерваций или algo/fingerprint версии. Revalidation
  на start пересчитывает eligibility; при расхождении digest —
  stale preview → явная ошибка/пересчёт, не silent подмена.

## Privacy

Seed/plan до старта игры — приватны (organizer-only). Plan не
содержит ответов: `SelectionItem` хранит только identity-поля
(question_key, revision, fingerprint, theme/round, ordinal). Ответы
живут в immutable revision IR и подгружаются engine'ом как раньше.
Никаких answer/content leaks в selection API.
