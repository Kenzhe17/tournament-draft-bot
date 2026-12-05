# Test Matrix — Agent 09 Selection & History

## Commands

```bash
# Unit (pure core + fingerprint, no DB):
python -m pytest tests/test_quiz_time_v2_selection.py -x -q

# PG (real PostgreSQL via pgserver + asyncpg):
python -m pytest tests/test_quiz_time_v2_selection_pg.py -x -q

# Both:
python -m pytest tests/test_quiz_time_v2_selection.py \
    tests/test_quiz_time_v2_selection_pg.py -q
```

Environment: Python 3.12.10, asyncpg 0.32.0, pgserver 0.1.4,
pytest 9.2.0, pytest-asyncio 1.4.1. Windows workstation.

## Results (this branch, 2026-12-05)

| Suite | Tests | Result |
|---|---|---|
| `test_quiz_time_v2_selection.py` | 37 | PASS (0.67s) |
| `test_quiz_time_v2_selection_pg.py` | 21 | PASS (~5–17s incl. pgserver boot) |

## Coverage matrix

| Requirement | Test(s) |
|---|---|
| Sequential deterministic mode / source order | `test_sequential_preserves_source_order`, `test_sequential_across_packs_stable_order` |
| Seeded reproducibility (same snapshot) | `test_seeded_reproducible_on_identical_snapshot`, `test_revalidate_passes_on_identical` |
| No cross-pool reproducibility claim | `test_seeded_does_not_promise_across_pool_change` (digest differs) |
| Mode/policy validation (no silent fallback) | `TestPolicyValidation` (5 tests) |
| Filters: theme/round/pack/collection | `test_filters_theme_round_pack`, `test_collection_filter_matches_nothing` |
| Manual ordered list (future Game Builder) | `test_manual_order_and_validation`, `test_manual_ineligible_key_counted` |
| Unsupported never selected + counted | `test_unsupported_counted_never_selected` |
| History blocks within window; explicit override | `test_history_blocks_within_window`, `test_history_override_is_explicit` |
| Reservation never overridable | `test_reservation_never_overridable`, `test_history_override_still_blocks_reservation` (PG) |
| Intra-plan dedup by fingerprint | `test_duplicate_fingerprint_within_pool`, `test_duplicate_in_plan_rejected` (PG) |
| Strict insufficient pool / shortage counts | `test_insufficient_pool_strict_counts` |
| Frozen snapshot digest sensitivity | `TestSnapshot` (5 tests: stable/history/reservation/stale/pass) |
| Fingerprint: normalization, media digest, media-only, order, fallback, answer semantics, same-answer-distinct, source-identity exclusion | `TestFingerprint` (10 tests) |
| Reserve all-or-nothing + idempotent replay | `test_reserve_plan_basic_and_idempotent` |
| Concurrent same-guild race (one winner) | `test_concurrent_reserve_same_guild_race` |
| Cross-guild independence | `test_cross_guild_independence` |
| Publish → history atomic + idempotent + fencing | `test_confirm_publication_writes_history`, `test_confirm_idempotent_and_fencing` |
| Cancel release; published untouched | `test_release_plan_cancel`, `test_release_never_touches_published` |
| Uncertain blocks; evidence-required resolve (both outcomes) | `test_uncertain_blocks_until_resolved`, `test_uncertain_resolve_published_writes_history`, `test_resolve_requires_evidence` |
| Crash/recovery reconcile (terminal vs live vs uncertain) | `test_reconcile_terminal_session_releases_reserved`, `test_reconcile_keeps_uncertain_and_live_session` |
| History 30-day cutoff (UTC published_at) | `test_history_window_cutoff` |
| Multi-publish counts; registry upsert | `test_history_status_multi_publish_counts`, `test_active_reservation_keys_and_duplicate_groups` |
| Bounded queries / no N+1 (5k history, 500-item blocked plan, 1k successful reserve) | `test_bounded_queries_5k_history_20k_pool`, `test_reserve_success_path_1k_items` |

## NOT covered here (requires runtime wiring — Agent 00)

- Engine publish path calling `confirm_publication` (seam defined,
  not wired).
- Host `start()` integration, preview command, cogs routing.
- Migration activation in startup runner.
- Agent 08 Library UI consumption of read-only APIs.
- Multi-PROCESS race beyond asyncpg pool concurrency (advisory
  xact lock + partial unique index provide the guarantee; tested
  via concurrent tasks on separate connections).
- V1 history backfill (documented as out of scope).

## Known limitations / risks

- `UNIQUE(session_id, seq)` + one-plan-per-session guard: a session
  cannot hold two plans; re-plan requires new session_id (matches
  session lifecycle).
- Fingerprint `qt2-fp/1` false-split across reimports when asset
  sha256 absent (source-bound fallback) — documented in
  FINGERPRINT.md; never false-merges.
- `history_status`/`reserve_plan` chunk at 5000 keys — fine for
  realistic guild pools; extremely large manual key lists still
  bounded.
- `resolve_uncertain` trusts caller-supplied evidence — the wiring
  layer must source it from durable publish reconciliation, not
  timeouts.
