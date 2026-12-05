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

- Для каждого pack: `get_revision` (explicit pins) /
  `latest_revision` → **P0.1 validation**: `revision.pack_id ==
  requested pack_id` ОБЯЗАТЕЛЬНО (иначе `SelectionRepositoryError`)
  + approved-pack guild scope (`guild_id IS NULL`=shared или
  `= guild_id`, `status='approved'`) → `ir_package_from_dict` →
  `iter_questions`. Foreign-revision подстановка между паками/
  гильдиями отклоняется до admission.
- Topic match — тот же `_topic_match`-контракт, что host
  (round_name/theme_name substring, case-insensitive).
- Admission: `preflight.admission_report(pkg, manifest,
  revision_id=…, config=…, prepared_dir=…)` — canonical gate;
  `verdict.playable` → eligible; остальные → `unsupported_reason`
  (стабильный `AdmissionStatus`/R_* код).
- Asset readiness: revision-scoped asset identities —
  обязательные `media_asset_keys` + item asset_keys обязаны иметь
  manifest entry со `status=stored` И принадлежать этой ревизии
  (asset_key namespace revision'а) — иначе `unsupported`
  (`asset_not_ready`). Store-check через `v2store.list_assets`/
  `set_asset_status` данные, не filesystem.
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
    async def ensure_schema(self, conn=None) -> None
        # explicit DDL init — ЕДИНСТВЕННОЕ место создания таблиц;
        # read-пути её НЕ вызывают (preview = no mutations, P1).

    # Plan reservation (P0.2): immutable plan identity.
    async def reserve_plan(self, *, guild_id, session_id, plan_id,
        items: Sequence[ReservationItem], lease_owner="",
        lease_ttl_seconds=300, history_days=30,
        allow_history_override=False, max_attempts=3
        ) -> ReservationReceipt
    async def reserve_plan_tx(self, conn, *, ...) -> ReservationReceipt
        # tx-aware: Agent 00 компонует с session/publish writes.

    # Publication intent (P0.3, final): ДО Discord send, CAS
    # reserved -> publishing + publish_ref = publish_events
    # idempotency_key. publish_ref ОБЯЗАТЕЛЕН и должен резолвиться
    # в существующий event row в ТОЙ ЖЕ tx (порядок: V2 event
    # intent -> reservation intent). Terminal events rejected.
    async def record_publish_intent[_tx](self, *, reservation_id|
        session_id+seq, fencing_token, publish_ref) -> None

    # confirm: verified durable publication ONLY. publication_ref
    # canonicalized to idempotency_key; evidence.idempotency_key
    # names the delivery (publish_ref default); alternate_delivery
    # flag required for verified reposts (new ikey). reserved
    # confirm без evidence -> reject. published_at — из durable
    # rows (journal/msgs), caller arg только fallback.
    async def confirm_publication[_tx](self, *, reservation_id|
        session_id+seq, fencing_token, publication_seq=0,
        published_at=None, publication_ref="",
        round_id=None, evidence=None) -> PublicationRecord

    async def mark_uncertain[_tx](self, *, reservation_id|
        session_id+seq, fencing_token, reason) -> int

    # release ТОЛЬКО state='reserved' (P0.4); fencing_token
    # проверяется по каждой строке; published/publishing/uncertain
    # НИКОГДА не release'ятся этим методом.
    async def release_plan[_tx](self, *, session_id, plan_id=None,
        reason, fencing_token) -> int

    # uncertain|publishing -> published|released ТОЛЬКО по
    # verified evidence против durable quiz_v2_publish_events
    # + _msgs + _journal + session_revisions pin (exact
    # association: session/question/revision/publish_ref/phase/
    # round/step/generation). never_published: fenced event
    # (cancelled | failed+terminal session/round) + all msgs
    # failed|cancelled + no journal/message_id. published:
    # proven visibility (published event+journal | any published
    # msg incl. late/partial) + no inflight msgs. Голый dict /
    # arbitrary published_at / unrelated event -> reject.
    async def resolve_uncertain[_tx](self, *, reservation_id|
        session_id+seq, fencing_token, outcome:
        "published"|"never_published", evidence: dict) -> None

    async def reconcile_session_reservations[_tx](self,
        session_id) -> ReconcileReport
        # terminal/missing session: reserved -> released;
        # publishing/uncertain ВСЕГДА сохраняются (P0.3/P0.4).

    # read-only (Agent 08 seam) — без DDL, без writes:
    async def history_status(self, *, guild_id, fingerprints)
        -> dict[str, HistoryHit]
    async def active_reservations(self, *, guild_id)
        -> list[dict]
    async def duplicate_groups(self, *, guild_id)
        -> list[dict]
    async def pool_counts(self, *, guild_id, history_days=30)
        -> dict
```

Ошибки: `SelectionReservationError` (blocked plan —
all-or-nothing; `plan_error`: `conflicting_retry` /
`session_has_other_plan` / `plan_released_or_empty`, `blocked`
details), `ReservationConflict` (fencing/state/evidence
violation), `StalePreview` (snapshot digest mismatch на
revalidate), `SelectionRepositoryError` (P0.1 ownership/scope
violation).

## 4. Preview vs start

- **Preview** (`/quiz preview` future / Library UI):
  `load_candidates` + `select` + read-only store queries
  (`history_status`, `active_reservations`). Никаких writes,
  никаких reservations, НИКАКОГО DDL — store читает существующую
  схему; `ensure_schema` вызывается только из startup/migration
  init (P1). Advisory: counts + plan digest.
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
Publish-confirm path (Agent 00 wiring, P0.3):

```
# Publish-confirm path (Agent 00 wiring, P0.3 + final review):
# 1) V2 event intent FIRST (same tx preferred):
v2store.record_publish_intent(session_id, round_id,
    idempotency_key=ikey, question_key=…, phase_kind='question',
    step_seq=…, revision_id=…, message_ordinals=[...])
# 2) reservation intent — publish_ref MUST resolve to that event:
sel_store.record_publish_intent_tx(conn, reservation_id=…,
    fencing_token=…, publish_ref=ikey)
# 3) mark_publish_sending -> per-msg claim -> Discord send ->
#    record_message_receipt(s) / record_message_failure(ambiguous=…)
#    (event -> published + quiz_v2_publish_journal atomically)
# 4) atomic confirm — same tx as journal/receipt writes:
sel_store.confirm_publication_tx(conn, reservation_id=…,
    fencing_token=…, publication_seq=…,
    publication_ref=ikey)   # evidence={"idempotency_key": ikey}
#    для alternate verified delivery (repost):
#    evidence={"idempotency_key": new_ikey,
#              "alternate_delivery": True}
# ambiguous outcome:
sel_store.mark_uncertain_tx(conn, …, reason="send_outcome_unknown")
# recovery resolve — evidence.idempotency_key обязателен,
# верифицируется против events+msgs+journal+session pin:
sel_store.resolve_uncertain_tx(conn, …, outcome=…,
    evidence={"idempotency_key": ikey, …})
# never_published допустим ТОЛЬКО для fenced events:
#   event 'cancelled' (protocol-terminal), либо 'failed' +
#   terminal session/cancelled round — И все msgs proven-unsent,
#   нет journal/message_id/late-published.
```

`confirm_publication` вызывается из publish-confirm пути engine'а
(после receipts, в одной tx с journal writes) — Agent 00 wiring;
здесь только tx-aware API и тесты на РЕАЛЬНОМ протоколе
(pgserver + QuizTimeV2Store methods, без mock-схем).
