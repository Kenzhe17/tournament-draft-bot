# API & SessionPlan Integration Contract (Agent 09)

Все seam'ы — предложения для Agent 00 review. Runtime wiring
(host/cogs/migrations activation) — отдельное ревью, здесь НЕ
реализовано и НЕ импортируется существующим кодом.

## 1. Candidate pool assembly (`selection/repository.py`)

Read-only сбор кандидатов для selection core. Композиция
существующих механизмов — ничего не дублирует:

```python
async def load_candidates(
    *, guild_id: int,
    pack_ids: list[int],               # resolved approved packs
    revision_ids: dict[int, int] | None = # explicit pins (как host)
    topic_filter: list[str] | None = None,
    filters: SelectionFilters | None = None,   # theme/round/collection
    v2store: QuizTimeV2Store | None = None,
) -> CandidatePool
```

- Для каждого pack: `latest_revision`/`get_revision` →
  `ir_package_from_dict` → `iter_questions`.
- Topic match — тот же `_topic_match`-контракт, что host
  (round_name/theme_name substring, case-insensitive).
- Admission: `preflight.admission_report(pkg, manifest,
  revision_id=…, config=…, prepared_dir=…)` — canonical gate;
  `verdict.playable` → eligible; остальные → `unsupported_reason`
  (стабильный `AdmissionStatus`/R_* код).
- Asset readiness: обязательные `media_asset_keys` + item asset_keys
  обязаны иметь manifest entry со `status=stored` — иначе
  `unsupported` (`asset_not_ready`). Store-check через
  `v2store.list_assets`/`set_asset_status` данные, не filesystem.
- Guild scoping: pack-level — `quiz_packs.guild_id IS NULL OR =
  guild_id` + `status='approved'` (V1 `candidate_questions`
  contract). Caller передаёт уже approved pack_ids; repository
  дополнительно проверяет scope через `quiz_time_store.get_pack`.
- Возвращает `CandidatePool{candidates: tuple[Candidate,...],
  per_pack_reports: ...}` — БЕЗ ответов, БЕЗ контента (только
  identity + theme/round names + counts).

## 2. Selection core (`selection/core.py`)

Pure, без I/O:

```python
select(candidates, *, policy: SelectionPolicy,
       history: Mapping[str, HistoryHit],       # fp -> last published
       reservations: AbstractSet[str],          # active fps
       ) -> SelectionResult
```

`SelectionResult{plan: SelectionPlan, counts: SelectionCounts,
rejections: tuple[RejectedItem,...]}`.

`SelectionPlan{plan_id, guild_id, mode, seed, count,
snapshot: CandidateSnapshot, snapshot_digest,
items: tuple[SelectionItem,...]}`.

`SelectionItem{seq, question_key, pack_id, revision_id, ordinal,
fingerprint, fingerprint_version, theme_name, round_name,
source_identity: dict}` — публично-безопасен (no answers).

`CandidateSnapshot` — frozen eligibility context:
`{algo_version, fingerprint_version, history_days,
allow_history_override, policy_fields, candidates:[…canonical…],
history_digest, reservations_digest}`; `.digest()` = sha256
canonical JSON. Digest history/reservations блок-списков делает
snapshot чувствительным к изменению eligibility context —
stale preview детектируется пересчётом digest на start.

## 3. Store (`storage/quiz_time_v2_selection_store.py`)

Async PG store, собственный `_ensure_ddl` (additive
`CREATE TABLE IF NOT EXISTS` — НЕ изменяет существующие таблицы;
активация миграции — отдельное решение Agent 00).

```python
class QuizTimeV2SelectionStore:
    async def reserve_plan(self, *, guild_id, session_id, plan_id,
        items: Sequence[ReservationItem], lease_owner="",
        lease_ttl_seconds=300, history_days=30,
        allow_history_override=False, max_attempts=3
        ) -> ReservationReceipt
    async def confirm_publication(self, *, reservation_id|…, 
        fencing_token, publication_seq=0, published_at, 
        publication_ref="") -> PublicationRecord
    async def mark_uncertain(self, *, …, reason) -> int
    async def release_plan(self, *, session_id, plan_id=None,
        reason, states=("reserved",)) -> int
    async def resolve_uncertain(self, *, reservation_id,
        outcome: "published"|"never_published", evidence: dict,
        fencing_token=None) -> None
    async def reconcile_session_reservations(self, session_id
        ) -> ReconcileReport
    # read-only (Agent 08 seam):
    async def history_status(self, *, guild_id, fingerprints
        ) -> dict[str, HistoryHit]
    async def active_reservations(self, *, guild_id
        ) -> list[dict]
    async def duplicate_groups(self, *, guild_id
        ) -> list[dict]           # fingerprint registry groups
    async def pool_counts(self, *, guild_id, history_days=30
        ) -> dict                  # eligible/blocked counts preview
```

Ошибки: `SelectionReservationError` (blocked plan —
all-or-nothing, `blocked` details), `ReservationConflict`
(fencing/state violation), `StalePreview` (snapshot digest
mismatch на revalidate).

## 4. Preview vs start

- **Preview** (`/quiz preview` future / Library UI):
  `load_candidates` + `select` + read-only store queries
  (`history_status`, `active_reservations`). Никаких writes,
  никаких reservations. Advisory: counts + plan digest.
- **Start**: пересборка candidates → `select` →
  `reserve_plan` (atomic, revalidates eligibility под lock) →
  только потом session wiring. Если digest snapshot'а preview ≠
  digest на start → `StalePreview` (явно, не silent). Обещание
  "identical set" — только при byte-identical snapshot
  (включая blocked-set digests); иначе честный пересчёт.

## 5. Agent 08 Library seam (read-only contract)

Agent 08 (`feat/qt2-08-library-readonly`) получает, поверх
существующего `quiz_library.py`, предлагаемые read-only функции
(implementer — Agent 08/00, НЕ эта ветка):

- `candidate_pool_summary(guild_id, pack_ids, filters)` → counts
  (eligible/unsupported/blocked_history/blocked_reservation/
  duplicate) через `pool_counts` + `load_candidates` — organizer
  only, guild-scoped.
- `question_history_status(guild_id, question_keys|fingerprints)`
  → last published_at/count — organizer only.
- `duplicate_groups(guild_id)` → fingerprint registry groups —
  organizer only (exact duplicates; near-dup не претендует).
- `preview_selection_plan(...)` → SelectionPlan public dict +
  counts + digest — organizer only, ephemeral, не резервирует.

Никаких answers/content leaks: все DTO — identity-поля только.
Обычные users не видят selection/history API. Нет raw answer logs.

## 6. SessionPlan integration (future wiring, НЕ здесь)

`host.load_revision_plan` сегодня берёт `admitted[:count]` —
sequential, без history/dedup. Целевой seam (Agent 00):

```
selection_items = await selection_flow.plan(...)   # Agent 09
questions = [ir_lookup(item) for item in selection_items]
plan = session.build_session_plan(questions, config=…, assets=…)
receipt = await sel_store.reserve_plan(... items=selection_items)
```

Порядок `build_session_plan` = порядок `selection_items`
(seq). `question_pins` — из item (pack_id, revision_id).
Reservations ключуются по `(session_id, seq)` где seq =
QuestionPlan.seq — прямое соответствие. `confirm_publication`
вызывается из publish-confirm пути engine'а (seam с
`record_publish_receipt`/reconcile) — Agent 00 wiring.
