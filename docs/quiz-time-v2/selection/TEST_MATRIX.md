# Test Matrix — Agent 09 Selection & History (hardened)

## Commands

```bash
# Unit (pure core + fingerprint + repository fakes, no DB):
python -m pytest tests/test_quiz_time_v2_selection.py -x -q

# PG (real PostgreSQL via pgserver + asyncpg):
python -m pytest tests/test_quiz_time_v2_selection_pg.py -x -q

# Both:
python -m pytest tests/test_quiz_time_v2_selection.py \
    tests/test_quiz_time_v2_selection_pg.py -q
```

Environment: Python 3.12.10, asyncpg 0.32.0, pgserver 0.1.4,
pytest 9.2.0, pytest-asyncio. Windows workstation.

## Results (this branch, final hardening)

| Suite | Tests | Result |
|---|---|---|
| `test_quiz_time_v2_selection.py` | 46 | PASS |
| `test_quiz_time_v2_selection_pg.py` | 39 | PASS (~9s incl. pgserver boot) |
| **Total** | **85** | **PASS** |

PG suite drives the REAL V2 publish protocol
(`QuizTimeV2Store.record_publish_intent` / `mark_publish_sending` /
`claim_publish_message` / `record_message_receipt(s)` /
`record_message_failure` / `cancel_publish_event` /
`reconcile_publish_event`) + real `quiz_v2_session_revisions`
pins — no simplified mock schemas.

## Coverage matrix — acceptance blockers

| Blocker | Tests |
|---|---|
| **P0.1** revision/pack/guild/asset ownership | `test_p01_revision_substitution_rejected`, `test_p01_guild_scope_enforced`, `test_p01_unapproved_and_missing_pack`, `test_p01_shared_pack_guild_null_allowed`, `test_p01_assets_revision_scoped` (unit, fake stores) |
| **P0.2** plan identity / conflicting retry | `test_p02_conflicting_retry_fails`, `test_p02_released_plan_never_replayed`, `test_reserve_plan_basic_and_idempotent` |
| **P0.3** tx-aware + crash boundaries | `test_crash_boundary_intent_blocks_reselect`, `test_crash_boundary_unknown_send_stays_uncertain`, `test_crash_boundary_receipt_then_confirm`, `test_p0_never_published_requires_fence`, `test_p0_late_receipt_is_exposure`, `test_p0_partial_event_counts_as_exposure`, `test_uncertain_resolve_published_via_tx`, `test_concurrent_cancel_vs_confirm`, `test_concurrent_release_vs_confirm_reserved` |
| **P0.4** enforced transitions + fencing + verified evidence | `test_p04_release_cannot_touch_non_reserved`, `test_p04_evidence_identity_and_bare_dict_rejected`, `test_fencing_required_and_checked`, `test_p0_arbitrary_published_at_rejected` |
| **P0.5** history idempotency / publication identity | `test_p05_history_identity_and_conflicts`, `test_p05_same_delivery_seq_dedupe`, `test_p05_repost_new_delivery_records_separately`, `test_confirm_idempotent_and_fencing` |
| **P0-final** exact publication evidence | `test_confirm_publication_writes_history` (journal ts + round binding), `test_p0_confirm_requires_verified_publication`, `test_p0_intent_requires_real_event`, `test_p0_exact_evidence_binding` (revision mismatch, session_pin_missing) |
| **P0-final** failed/cancelled semantics | `test_p0_never_published_requires_fence` (failed+live reject → failed+terminal release; cancelled live release), `test_p0_late_receipt_is_exposure`, `test_p0_partial_event_counts_as_exposure` |
| **P1** fingerprint v2 continuity | `test_alias_edit_does_not_reset_identity`, `test_answer_kind_change_same_identity`, `test_text_normalization_case_sensitive`, `test_parallel_group_canonicalized_by_structure`, `test_media_fallback_bound_to_question_key`, `test_media_content_digest`, `test_media_only_questions`, `test_media_order_matters`, `test_same_answer_different_question`, `test_materially_different_content_distinguishable` |
| **P1** preview read-only / no implicit DDL | `test_p01_preview_reads_do_not_mutate_schema` |

## Coverage matrix — core requirements (retained)

| Requirement | Test(s) |
|---|---|
| Sequential deterministic / source order | `test_sequential_preserves_source_order`, `test_sequential_across_packs_stable_order` |
| Seeded reproducibility (frozen snapshot only) | `test_seeded_reproducible_on_identical_snapshot`, `test_seeded_changes_with_seed`, `test_seeded_does_not_promise_across_pool_change` |
| Mode/policy validation (no silent fallback) | `TestPolicyValidation` (5 tests) |
| Filters: theme/round/pack/collection | `test_filters_theme_round_pack`, `test_collection_filter_matches_nothing` |
| Manual ordered list | `test_manual_order_and_validation`, `test_manual_ineligible_key_counted` |
| Unsupported never selected + counted | `test_unsupported_counted_never_selected` |
| History window / explicit override | `test_history_blocks_within_window`, `test_history_override_is_explicit`, `test_history_window_cutoff` (PG) |
| Reservation never overridable | `test_reservation_never_overridable`, `test_history_override_still_blocks_reservation` (PG) |
| Intra-plan dedup | `test_duplicate_fingerprint_within_pool`, `test_duplicate_in_plan_rejected` (PG) |
| Strict insufficient pool / shortage | `test_insufficient_pool_strict_counts` |
| Frozen snapshot digest / StalePreview | `TestSnapshot` (6 tests) |
| All-or-nothing reserve, concurrent race | `test_reserve_blocked_by_active_reservation`, `test_concurrent_reserve_same_guild_race`, `test_reserve_blocked_by_history` |
| Cross-guild independence | `test_cross_guild_independence` |
| Release / reconcile lifecycle | `test_release_plan_cancel`, `test_reconcile_terminal_session_releases_reserved`, `test_reconcile_keeps_uncertain_and_live` |
| Registry / read-only APIs | `test_history_status_multi_publish_counts`, `test_active_reservation_keys_and_registry` |
| Bounded queries (5k history, 1k reserve) | `test_bounded_queries_5k_history_20k_pool`, `test_reserve_success_path_1k_items` |
| Public DTO has no answers | `test_public_dict_has_no_answers` |

## NOT covered here (requires runtime wiring — Agent 00)

- Engine publish path composing `record_publish_intent` (V2) +
  `record_publish_intent_tx` + receipts + `confirm_publication_tx`
  in ONE transaction (seam defined + tested against real tables,
  not wired).
- Host `start()` integration, preview command, cogs routing.
- `ensure_schema` invocation from startup migration runner.
- Agent 08 Library UI consumption of read-only APIs.
- Multi-PROCESS race beyond asyncpg pool concurrency (advisory
  xact lock + partial unique index provide the guarantee; tested
  via concurrent tasks on separate connections).
- V1 history backfill; `qt2-fp/1`→`qt2-fp/2` cross-version mapping
  (documented as versioned-contour decision).

## Known limitations / risks

- `UNIQUE(session_id, seq)` + plan-identity table: одна сессия =
  один план; re-plan требует нового session_id (соответствует
  session lifecycle).
- `qt2-fp/2` false-split: reimport в ДРУГОЙ пакет без media
  sha256 → новый fingerprint (source-bound fallback) —
  консервативно, не блокирует. Никогда false-merge.
- Сознательный merge: вопросы, различающиеся ТОЛЬКО AnswerSpec
  (включая aliases/kind/case_sensitive), имеют одинаковую
  anti-repeat identity — задокументировано в FINGERPRINT.md.
- `never_published` для `failed`-событий требует terminal
  session/round — если Agent 00 реализует retry failed-событий
  на terminal-сессии, контракт нужно пересмотреть (сейчас
  engine не должен этого делать: session_closed блокирует новые
  intents, но existing-key retry path в V2 store формально не
  перепроверяет closed-state — зафиксировано как integration
  risk для Agent 00).
- `resolve_uncertain`/`confirm` верифицируют против
  `quiz_v2_publish_events`/`_msgs`/`_journal` + session pin;
  wiring-слой ОБЯЗАН передавать реальный idempotency_key и
  (для repost) `alternate_delivery: true` — никогда timeout/
  guess.
- `step_seq`/`phase_index`/`generation` evidence-поля
  опциональны; Agent 00 должен прокидывать их из publish
  pipeline для максимально строгой привязки (контракт
  проверяет при наличии).
- History window проверяется на reserve по `published_at`;
  wall-clock changes между preview и start → `StalePreview`
  через snapshot digest (history_digest включён в snapshot).
