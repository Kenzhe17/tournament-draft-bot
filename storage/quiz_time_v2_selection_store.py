"""Quiz Time V2 — selection reservations & question history store
(Agent 09, ISOLATED — not wired into runtime, hardened).

Additive DDL only. Schema activation is EXPLICIT: call
``ensure_schema()`` from the startup migration path (Agent 00
decision). No method performs implicit DDL — preview/read paths are
strictly read-only (P1).

Concurrency & lifecycle model (P0):

- ``reserve_plan`` serializes per guild via
  ``pg_advisory_xact_lock(hashtextextended('qt2sel:{guild}',0))`` —
  single lock, consistent order, deadlock-free; guilds independent.
  Plan identity is IMMUTABLE: ``quiz_v2_selection_plans`` stores
  ``plan_digest`` + ``policy_digest``; an identical retry returns
  the original receipt, a conflicting retry fails explicitly
  (P0.2). ``UNIQUE(session_id, seq)`` + one-plan-per-session guard.
- Publication state machine on each reservation:

      reserved --intent--> publishing --receipt--> published
          |                    |                        |
          |                    +--verified never-pub---> released
          +--> released (cancel, reserved only)         |
          +--> uncertain (unknown outcome) --resolve--> published
                              |                          |
                              +--verified never-pub-----> released

  ``publishing``/``uncertain`` ALWAYS block reselection
  (``ACTIVE_RESERVATION_STATES``). ``release_plan`` may ONLY
  transition ``reserved`` rows — published/uncertain/publishing
  can never pass through it (P0.4). ``uncertain`` resolves only via
  ``resolve_uncertain`` with EVIDENCE VERIFIED against durable
  ``quiz_v2_publish_events`` state — never a bare dict, never a
  timeout (P0.3/P0.4).
- ``confirm_publication`` is transaction-aware: the ``*_tx``
  variants accept an existing asyncpg connection so Agent 00 can
  compose reservation-transition + history + publish-journal in
  ONE atomic transaction (P0.3). Public wrappers open their own
  transaction for standalone use/tests.
- Publication evidence is EXACT (final review): every confirm /
  resolve verifies the durable ``quiz_v2_publish_events`` row by
  idempotency key AND binds it to the reservation via
  ``publish_ref``, ``session_id``, ``question_key``,
  ``revision_id``, the ``quiz_v2_session_revisions`` pack→revision
  pin, the question publication phase, and optional
  round/step/phase_index/generation. ``quiz_v2_publish_journal``
  and per-message ``quiz_v2_publish_event_msgs`` states (incl.
  ``late`` receipts) decide visibility — a bare ``published_at``
  or unrelated event NEVER substitutes for verified durable
  evidence. ``never_published`` additionally requires a fenced
  event (``cancelled`` — protocol-terminal — or ``failed`` with a
  terminal session/round so no retry can fire) AND every message
  in a proven-unsent state AND no journal/message_id. Partial or
  late-visible content resolves ``published`` — exposure counts.
- Confirm identity: ``publication_ref`` is canonicalized to the
  publish-event ``idempotency_key``; caller refs that disagree are
  rejected, empty refs are impossible on the verified path, and
  the same delivery (same idempotency key) can never produce a
  second history row regardless of ``publication_seq``.
- History uniqueness is publication-identity scoped:
  ``(session_id, pack_id, revision_id, question_key,
  publication_seq)`` — two packs sharing a question_key, or two
  revisions of one pack, cannot collide (P0.5). ``publication_ref``
  is stored; a conflicting retry (same identity, different ref)
  raises ``ReservationConflict`` — the original row and its
  ``published_at`` are never rewritten.
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import asyncpg

from storage.db import get_pool

logger = logging.getLogger(__name__)

# Terminal quiz_sessions states (mirror quiz_time_store usage).
TERMINAL_SESSION_STATES = ("finished", "cancelled", "failed")

RESV_RESERVED = "reserved"
RESV_PUBLISHING = "publishing"
RESV_PUBLISHED = "published"
RESV_RELEASED = "released"
RESV_UNCERTAIN = "uncertain"
# States that block reselection of the same fingerprint in guild.
ACTIVE_RESERVATION_STATES = (
    RESV_RESERVED, RESV_PUBLISHING, RESV_UNCERTAIN)
# States from which a confirmed publication may be recorded.
CONFIRMABLE_STATES = (
    RESV_RESERVED, RESV_PUBLISHING, RESV_PUBLISHED, RESV_UNCERTAIN)

DEFAULT_HISTORY_DAYS = 30
DEFAULT_LEASE_TTL_SECONDS = 300
MAX_RESERVE_ATTEMPTS = 3
FP_CHUNK = 5000

# Question publication phase: the publish_events.phase_kind that
# carries player-visible question content for a reservation.
QUESTION_PHASE = "question"

# Per-message states proving the Discord send provably did NOT
# happen (vs. 'published' incl. late receipts = proven exposure,
# and 'intent'/'sending'/'unknown' = unproven -> stays blocked).
MSG_UNSENT_STATES = ("failed", "cancelled")
MSG_INFLIGHT_STATES = ("intent", "sending", "unknown")

# publish_events states after which NO future send is possible for
# the same idempotency_key: 'cancelled' is protocol-terminal
# (re-publication requires a NEW key/generation); 'failed' is
# retryable, so it only fences when the owning session/round is
# itself closed (engine cannot start a new send).
EVENT_TERMINAL_UNSENT = "cancelled"
EVENT_RETRYABLE_UNSENT = "failed"


class SelectionStoreError(Exception):
    """Base store error."""


class SchemaNotInitialized(SelectionStoreError):
    """Selection schema not yet created — call ``ensure_schema()``
    from the explicit startup migration path. Read/preview paths
    raise this instead of mutating schema (P1)."""


class SelectionReservationError(SelectionStoreError):
    """reserve_plan rejected: plan not fully reservable OR a
    conflicting retry of an existing plan identity.

    ``blocked`` — per-item reasons (history/reservation/duplicate);
    ``plan_error`` — plan-level conflict (digest mismatch, released
    plan, session_has_other_plan). NOTHING was inserted
    (all-or-nothing)."""

    def __init__(self, blocked: list[dict[str, Any]] | None = None,
                 *, plan_error: str = "") -> None:
        super().__init__(
            f"plan_blocked:{len(blocked or [])}"
            + (f":{plan_error}" if plan_error else ""))
        self.blocked = list(blocked or [])
        self.plan_error = plan_error


class ReservationConflict(SelectionStoreError):
    """State/fencing/evidence violation — illegal transition,
    fencing mismatch, unverified or conflicting evidence."""


class StalePreview(SelectionStoreError):
    """Snapshot digest mismatch between preview and start."""


# ------------------------------------------------------------------ DTOs


@dataclass(frozen=True)
class ReservationItem:
    """One plan element to reserve. ``fp_key`` is the composite
    ``fingerprint_version:fingerprint`` used for blocking."""

    seq: int
    question_key: str
    pack_id: int
    revision_id: int
    fingerprint: str
    fingerprint_version: str
    source_identity: Mapping[str, Any] = field(default_factory=dict)

    @property
    def fp_key(self) -> str:
        return f"{self.fingerprint_version}:{self.fingerprint}"

    def canonical(self) -> dict[str, Any]:
        return {
            "seq": int(self.seq),
            "qk": self.question_key,
            "p": int(self.pack_id),
            "r": int(self.revision_id),
            "fpv": self.fingerprint_version,
            "fp": self.fingerprint,
        }


@dataclass(frozen=True)
class ReservationReceipt:
    session_id: str
    plan_id: str
    guild_id: int
    fencing_token: int
    reservation_ids: tuple[int, ...]
    idempotent_replay: bool = False


@dataclass(frozen=True)
class PublicationRecord:
    reservation_id: int | None
    history_id: int | None
    already_recorded: bool = False


@dataclass(frozen=True)
class ReconcileReport:
    session_id: str
    session_state: str
    released: int
    still_uncertain: int
    still_publishing: int
    already_published: int


# ------------------------------------------------------------------ DDL

DDL = """
CREATE TABLE IF NOT EXISTS quiz_v2_question_fingerprints (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    fingerprint_version TEXT NOT NULL,
    question_fingerprint TEXT NOT NULL,
    question_key TEXT NOT NULL,
    pack_id BIGINT NOT NULL,
    revision_id BIGINT NOT NULL,
    ordinal INTEGER,
    source_identity JSONB NOT NULL DEFAULT '{}'::jsonb,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (guild_id, fingerprint_version, question_fingerprint,
            pack_id, revision_id, question_key)
);
CREATE INDEX IF NOT EXISTS quiz_v2_qfp_guild_idx
    ON quiz_v2_question_fingerprints (guild_id, question_fingerprint);

-- Immutable plan identity for idempotent reserve (P0.2).
CREATE TABLE IF NOT EXISTS quiz_v2_selection_plans (
    session_id UUID NOT NULL,
    plan_id TEXT NOT NULL,
    guild_id BIGINT NOT NULL,
    plan_digest TEXT NOT NULL,
    policy_digest TEXT NOT NULL,
    fencing_token BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, plan_id)
);

CREATE TABLE IF NOT EXISTS quiz_v2_question_reservations (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    session_id UUID NOT NULL,
    plan_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    pack_id BIGINT NOT NULL,
    revision_id BIGINT NOT NULL,
    question_key TEXT NOT NULL,
    fingerprint_version TEXT NOT NULL,
    question_fingerprint TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'reserved',
    lease_owner TEXT NOT NULL DEFAULT '',
    fencing_token BIGINT NOT NULL DEFAULT 0,
    lease_expires_at TIMESTAMPTZ,
    publish_ref TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    released_at TIMESTAMPTZ,
    published_at TIMESTAMPTZ,
    release_reason TEXT NOT NULL DEFAULT '',
    UNIQUE (session_id, seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS quiz_v2_resv_active_fp_idx
    ON quiz_v2_question_reservations
       (guild_id, fingerprint_version, question_fingerprint)
    WHERE state IN ('reserved','publishing','uncertain');
CREATE INDEX IF NOT EXISTS quiz_v2_resv_guild_state_idx
    ON quiz_v2_question_reservations (guild_id, state);
CREATE INDEX IF NOT EXISTS quiz_v2_resv_lease_idx
    ON quiz_v2_question_reservations (state, lease_expires_at);
CREATE INDEX IF NOT EXISTS quiz_v2_resv_session_idx
    ON quiz_v2_question_reservations (session_id, plan_id);

CREATE TABLE IF NOT EXISTS quiz_v2_question_history (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    session_id UUID NOT NULL,
    round_id UUID,
    publication_seq INTEGER NOT NULL DEFAULT 0,
    reservation_id BIGINT,
    pack_id BIGINT NOT NULL,
    revision_id BIGINT NOT NULL,
    question_key TEXT NOT NULL,
    fingerprint_version TEXT NOT NULL,
    question_fingerprint TEXT NOT NULL,
    publication_ref TEXT NOT NULL DEFAULT '',
    source_identity JSONB NOT NULL DEFAULT '{}'::jsonb,
    published_at TIMESTAMPTZ NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, pack_id, revision_id, question_key,
            publication_seq)
);
CREATE INDEX IF NOT EXISTS quiz_v2_hist_fp_idx
    ON quiz_v2_question_history
       (guild_id, fingerprint_version, question_fingerprint,
        published_at DESC);
CREATE INDEX IF NOT EXISTS quiz_v2_hist_guild_time_idx
    ON quiz_v2_question_history (guild_id, published_at DESC);

CREATE SEQUENCE IF NOT EXISTS quiz_v2_fence_seq;
"""


def fp_key(fingerprint_version: str, fingerprint: str) -> str:
    return f"{fingerprint_version}:{fingerprint}"


def _split_fp_key(key: str) -> tuple[str, str]:
    v, _, fp = str(key).partition(":")
    return v, fp


def _chunks(seq: Sequence[Any], n: int) -> Iterable[Sequence[Any]]:
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _aware_utc(value: datetime | str) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _canon(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _canon(v) for k, v in sorted(
            value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_canon(v) for v in value]
    return value


def plan_digest(items: Sequence[ReservationItem], *,
                history_days: int,
                allow_history_override: bool) -> str:
    """Immutable plan identity digest (P0.2): ordered canonical
    items + reservation-policy context. Identical retry -> same
    digest; ANY change (order, identity, fingerprint version,
    history policy) -> different digest -> conflicting retry."""
    payload = {
        "items": [it.canonical() for it in items],
        "policy": {
            "history_days": int(history_days),
            "allow_history_override": bool(allow_history_override),
        },
    }
    blob = json.dumps(_canon(payload), ensure_ascii=False,
                      separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def policy_digest(*, history_days: int,
                  allow_history_override: bool) -> str:
    payload = {"history_days": int(history_days),
               "allow_history_override": bool(allow_history_override)}
    blob = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ store


class QuizTimeV2SelectionStore:
    """Reservations + history + fingerprint registry (guild-scoped).

    Schema is explicit (``ensure_schema``); all methods are
    read-only or transactional writes — no implicit DDL.
    """

    async def ensure_schema(self, conn: Any | None = None) -> None:
        """Explicit schema activation — call from the startup
        migration path only. Never invoked by read/preview paths."""
        if conn is not None:
            await conn.execute(DDL)
            return
        pool = await get_pool()
        async with pool.acquire() as acq:
            await acq.execute(DDL)

    @staticmethod
    def _schema_guard(exc: Exception) -> Exception:
        if isinstance(exc, asyncpg.exceptions.UndefinedTableError):
            return SchemaNotInitialized(
                "quiz_time_v2_selection schema not initialized; "
                "call ensure_schema() from startup migration")
        return exc

    # ------------------------------------------------ read-side (08)

    async def history_status(
        self, *, guild_id: int,
        fingerprint_keys: Iterable[str],
        history_days: int = DEFAULT_HISTORY_DAYS,
    ) -> dict[str, dict[str, Any]]:
        """Composite fp_key -> {last_published_at, publish_count}
        for keys with a confirmed publication inside the rolling
        guild window. Strictly read-only (P1)."""
        keys = [str(k) for k in fingerprint_keys]
        if not keys:
            return {}
        by_version: dict[str, list[str]] = {}
        for k in keys:
            v, fp = _split_fp_key(k)
            by_version.setdefault(v, []).append(fp)
        pool = await get_pool()
        try:
            async with pool.acquire() as conn:
                out: dict[str, dict[str, Any]] = {}
                for ver, fps in by_version.items():
                    for chunk in _chunks(fps, FP_CHUNK):
                        rows = await conn.fetch(
                            """
                            SELECT fingerprint_version,
                                   question_fingerprint,
                                   max(published_at)
                                       AS last_published_at,
                                   count(*) AS publish_count
                            FROM quiz_v2_question_history
                            WHERE guild_id=$1
                              AND fingerprint_version=$2
                              AND question_fingerprint
                                  = ANY($3::text[])
                              AND published_at >
                                  now() - ($4 || ' days')::interval
                            GROUP BY fingerprint_version,
                                     question_fingerprint
                            """,
                            int(guild_id), ver, list(chunk),
                            str(int(history_days)))
                        for r in rows:
                            out[fp_key(r["fingerprint_version"],
                                       r["question_fingerprint"])] = {
                                "last_published_at":
                                    r["last_published_at"],
                                "publish_count":
                                    int(r["publish_count"]),
                            }
                return out
        except asyncpg.exceptions.UndefinedTableError as e:
            raise self._schema_guard(e) from e

    async def active_reservation_keys(
        self, *, guild_id: int,
        states: Sequence[str] = ACTIVE_RESERVATION_STATES,
    ) -> set[str]:
        """Composite fp_keys held by active reservations in guild.
        Strictly read-only."""
        pool = await get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT DISTINCT fingerprint_version,
                           question_fingerprint
                    FROM quiz_v2_question_reservations
                    WHERE guild_id=$1 AND state = ANY($2::text[])
                    """,
                    int(guild_id), list(states))
                return {fp_key(r["fingerprint_version"],
                               r["question_fingerprint"])
                        for r in rows}
        except asyncpg.exceptions.UndefinedTableError as e:
            raise self._schema_guard(e) from e

    async def active_reservations(
        self, *, guild_id: int,
        states: Sequence[str] = ACTIVE_RESERVATION_STATES,
    ) -> list[dict[str, Any]]:
        """Active reservation rows (organizer diagnostics)."""
        pool = await get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT id, session_id, plan_id, seq, pack_id,
                           revision_id, question_key,
                           fingerprint_version, question_fingerprint,
                           state, lease_owner, fencing_token,
                           lease_expires_at, publish_ref, created_at,
                           updated_at, release_reason
                    FROM quiz_v2_question_reservations
                    WHERE guild_id=$1 AND state = ANY($2::text[])
                    ORDER BY id
                    """,
                    int(guild_id), list(states))
                return [dict(r) for r in rows]
        except asyncpg.exceptions.UndefinedTableError as e:
            raise self._schema_guard(e) from e

    async def duplicate_groups(
        self, *, guild_id: int, min_sources: int = 2,
    ) -> list[dict[str, Any]]:
        """Fingerprint registry groups seen via >1 distinct source
        (pack/revision/question_key) — exact-duplicate report for
        the Library UI. Near-duplicates are NOT claimed."""
        pool = await get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT fingerprint_version, question_fingerprint,
                           count(DISTINCT (pack_id, revision_id,
                                           question_key)) AS sources,
                           array_agg(DISTINCT question_key)
                               AS question_keys,
                           array_agg(DISTINCT pack_id) AS pack_ids
                    FROM quiz_v2_question_fingerprints
                    WHERE guild_id=$1
                    GROUP BY fingerprint_version,
                             question_fingerprint
                    HAVING count(DISTINCT (pack_id, revision_id,
                                           question_key)) >= $2
                    ORDER BY sources DESC, question_fingerprint
                    """,
                    int(guild_id), int(min_sources))
                return [dict(r) for r in rows]
        except asyncpg.exceptions.UndefinedTableError as e:
            raise self._schema_guard(e) from e

    # ------------------------------------------------------ reserve

    async def _existing_plan(self, conn: Any, session_id: str,
                             plan_id: str
                             ) -> tuple[dict[str, Any] | None,
                                        list[Any]]:
        plan = await conn.fetchrow(
            "SELECT * FROM quiz_v2_selection_plans"
            " WHERE session_id=$1 AND plan_id=$2",
            session_id, plan_id)
        rows = await conn.fetch(
            """
            SELECT * FROM quiz_v2_question_reservations
            WHERE session_id=$1 AND plan_id=$2 ORDER BY seq
            """, session_id, plan_id) if plan else []
        return plan, rows

    @staticmethod
    def _receipt_from(rows: Sequence[Any], plan: Mapping[str, Any],
                      session_id: str, plan_id: str,
                      guild_id: int) -> ReservationReceipt:
        return ReservationReceipt(
            session_id=session_id, plan_id=plan_id,
            guild_id=guild_id,
            fencing_token=int(plan["fencing_token"]),
            reservation_ids=tuple(int(r["id"]) for r in rows),
            idempotent_replay=True)

    async def reserve_plan_tx(
        self, conn: Any, *,
        guild_id: int,
        session_id: str | uuid.UUID,
        plan_id: str,
        items: Sequence[ReservationItem],
        lease_owner: str = "",
        lease_ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
        history_days: int = DEFAULT_HISTORY_DAYS,
        allow_history_override: bool = False,
    ) -> ReservationReceipt:
        """Transaction-aware reserve — caller MUST be inside
        ``conn.transaction()``. Acquires the per-guild advisory
        xact lock itself (idempotent within the same tx).

        Idempotency (P0.2): ``(session_id, plan_id)`` identity is
        immutable. Identical retry (same ordered items + same
        policy digests) returns the original receipt — including
        rows already ``published``/``publishing``/``uncertain``.
        ANY divergence — different items, order, fingerprints,
        history policy, or a fully ``released`` plan — raises
        ``SelectionReservationError``; released/terminal rows are
        never returned as a valid active plan.
        """
        if not items:
            raise SelectionReservationError(
                [{"reason": "empty_plan"}], plan_error="empty_plan")
        sid = str(session_id)
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
            f"qt2sel:{int(guild_id)}")
        p_digest = plan_digest(
            items, history_days=history_days,
            allow_history_override=allow_history_override)
        pol_digest = policy_digest(
            history_days=history_days,
            allow_history_override=allow_history_override)

        plan_row, existing = await self._existing_plan(conn, sid,
                                                       plan_id)
        if plan_row is not None:
            same = (
                int(plan_row["guild_id"]) == int(guild_id)
                and str(plan_row["plan_digest"]) == p_digest
                and str(plan_row["policy_digest"]) == pol_digest)
            if not same:
                raise SelectionReservationError(
                    plan_error="conflicting_retry")
            # Released rows are never a valid active plan —
            # partially released plans fail explicitly too.
            if not existing or any(
                    r["state"] == RESV_RELEASED for r in existing):
                raise SelectionReservationError(
                    plan_error="plan_released_or_empty")
            return self._receipt_from(existing, plan_row, sid,
                                      plan_id, int(guild_id))

        # One plan per session: seq is the plan position.
        other = await conn.fetchval(
            """
            SELECT count(*) FROM quiz_v2_question_reservations
            WHERE session_id=$1 AND plan_id<>$2
            """, sid, plan_id)
        if int(other or 0) > 0:
            raise SelectionReservationError(
                plan_error="session_has_other_plan")

        # ---- load blocking context -----------------------------
        res_rows = await conn.fetch(
            """
            SELECT DISTINCT fingerprint_version, question_fingerprint
            FROM quiz_v2_question_reservations
            WHERE guild_id=$1 AND state = ANY($2::text[])
            """,
            int(guild_id), list(ACTIVE_RESERVATION_STATES))
        res_keys = {
            fp_key(r["fingerprint_version"], r["question_fingerprint"])
            for r in res_rows}
        keys = [it.fp_key for it in items]
        hist = await self._history_keys_tx(
            conn, guild_id=int(guild_id), keys=keys,
            history_days=history_days)
        # ---- validate all-or-nothing ---------------------------
        blocked: list[dict[str, Any]] = []
        seen: set[str] = set()
        for it in items:
            if it.fp_key in seen:
                blocked.append({
                    "seq": it.seq, "question_key": it.question_key,
                    "reason": "duplicate_in_plan"})
                continue
            seen.add(it.fp_key)
            if it.fp_key in res_keys:
                blocked.append({
                    "seq": it.seq, "question_key": it.question_key,
                    "reason": "blocked_reservation"})
            elif (not allow_history_override and it.fp_key in hist):
                blocked.append({
                    "seq": it.seq, "question_key": it.question_key,
                    "reason": "blocked_history"})
        if blocked:
            raise SelectionReservationError(blocked)

        # ---- insert plan identity + all reservations ------------
        fence = int(await conn.fetchval(
            "SELECT nextval('quiz_v2_fence_seq')"))
        await conn.execute(
            """
            INSERT INTO quiz_v2_selection_plans
                (session_id, plan_id, guild_id, plan_digest,
                 policy_digest, fencing_token)
            VALUES ($1,$2,$3,$4,$5,$6)
            """,
            sid, plan_id, int(guild_id), p_digest, pol_digest, fence)
        ids: list[int] = []
        for it in items:
            rid = await conn.fetchval(
                """
                INSERT INTO quiz_v2_question_reservations
                    (guild_id, session_id, plan_id, seq, pack_id,
                     revision_id, question_key, fingerprint_version,
                     question_fingerprint, state, lease_owner,
                     fencing_token, lease_expires_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,'reserved',$10,$11,
                        now() + ($12::int || ' seconds')::interval)
                RETURNING id
                """,
                int(guild_id), sid, plan_id, int(it.seq),
                int(it.pack_id), int(it.revision_id), it.question_key,
                it.fingerprint_version, it.fingerprint, lease_owner,
                fence, int(lease_ttl_seconds))
            ids.append(int(rid))
            await self._upsert_fingerprint_tx(
                conn, guild_id=int(guild_id), item=it)
        return ReservationReceipt(
            session_id=sid, plan_id=plan_id, guild_id=int(guild_id),
            fencing_token=fence, reservation_ids=tuple(ids))

    async def reserve_plan(
        self, *,
        guild_id: int,
        session_id: str | uuid.UUID,
        plan_id: str,
        items: Sequence[ReservationItem],
        lease_owner: str = "",
        lease_ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
        history_days: int = DEFAULT_HISTORY_DAYS,
        allow_history_override: bool = False,
        max_attempts: int = MAX_RESERVE_ATTEMPTS,
    ) -> ReservationReceipt:
        """Public wrapper: own connection + transaction + bounded
        retry on serialization/unique races."""
        pool = await get_pool()
        last_exc: Exception | None = None
        for attempt in range(max(1, int(max_attempts))):
            try:
                async with pool.acquire() as conn, conn.transaction():
                    return await self.reserve_plan_tx(
                        conn, guild_id=guild_id,
                        session_id=session_id, plan_id=plan_id,
                        items=items, lease_owner=lease_owner,
                        lease_ttl_seconds=lease_ttl_seconds,
                        history_days=history_days,
                        allow_history_override=
                        allow_history_override)
            except SelectionReservationError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt + 1 >= max(1, int(max_attempts)):
                    raise
                continue
        raise SelectionStoreError(
            f"reserve_plan exhausted retries: {last_exc}")

    async def _history_keys_tx(self, conn: Any, *, guild_id: int,
                               keys: Sequence[str],
                               history_days: int
                               ) -> set[str]:
        by_version: dict[str, list[str]] = {}
        for k in keys:
            v, fp = _split_fp_key(str(k))
            by_version.setdefault(v, []).append(fp)
        found: set[str] = set()
        for ver, fps in by_version.items():
            for chunk in _chunks(list(dict.fromkeys(fps)), FP_CHUNK):
                rows = await conn.fetch(
                    """
                    SELECT DISTINCT fingerprint_version,
                           question_fingerprint
                    FROM quiz_v2_question_history
                    WHERE guild_id=$1 AND fingerprint_version=$2
                      AND question_fingerprint = ANY($3::text[])
                      AND published_at >
                          now() - ($4 || ' days')::interval
                    """,
                    int(guild_id), ver, list(chunk),
                    str(int(history_days)))
                for r in rows:
                    found.add(fp_key(r["fingerprint_version"],
                                     r["question_fingerprint"]))
        return found

    async def _upsert_fingerprint_tx(self, conn: Any, *,
                                     guild_id: int,
                                     item: ReservationItem) -> None:
        await conn.execute(
            """
            INSERT INTO quiz_v2_question_fingerprints
                (guild_id, fingerprint_version, question_fingerprint,
                 question_key, pack_id, revision_id, ordinal,
                 source_identity)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
            ON CONFLICT (guild_id, fingerprint_version,
                         question_fingerprint, pack_id, revision_id,
                         question_key) DO NOTHING
            """,
            int(guild_id), item.fingerprint_version,
            item.fingerprint, item.question_key, int(item.pack_id),
            int(item.revision_id),
            int((item.source_identity or {}).get("ordinal") or 0),
            json.dumps(dict(item.source_identity or {}),
                       ensure_ascii=False))

    # -------------------------------------------- lifecycle (tx-aware)

    @staticmethod
    def _check_fence(res: Mapping[str, Any],
                     fencing_token: int) -> None:
        if int(res["fencing_token"]) != int(fencing_token):
            raise ReservationConflict("fencing_token_mismatch")

    async def _lock_reservation(self, conn: Any, *,
                                reservation_id: int | None = None,
                                session_id: str | uuid.UUID | None = None,
                                seq: int | None = None
                                ) -> Any:
        if reservation_id is not None:
            res = await conn.fetchrow(
                "SELECT * FROM quiz_v2_question_reservations"
                " WHERE id=$1 FOR UPDATE", int(reservation_id))
        elif session_id is not None and seq is not None:
            res = await conn.fetchrow(
                "SELECT * FROM quiz_v2_question_reservations"
                " WHERE session_id=$1 AND seq=$2 FOR UPDATE",
                str(session_id), int(seq))
        else:
            raise ReservationConflict("reservation_selector_required")
        if res is None:
            raise ReservationConflict("reservation_not_found")
        return res

    async def record_publish_intent_tx(
        self, conn: Any, *,
        reservation_id: int | None = None,
        session_id: str | uuid.UUID | None = None,
        seq: int | None = None,
        fencing_token: int,
        publish_ref: str = "",
    ) -> None:
        """Pre-send intent (P0.3): CAS ``reserved -> publishing``
        and pin ``publish_ref`` — the durable publish-event
        idempotency key.

        ``publish_ref`` is MANDATORY and must already resolve to a
        ``quiz_v2_publish_events`` row visible in this transaction:
        the publish-event intent is written FIRST (Agent 00
        composition order — event intent -> reservation intent ->
        mark_publish_sending -> sends -> receipts -> confirm), so
        the reservation can never claim a send that has no durable
        intent behind it. Terminal events (published/cancelled/
        partial) are rejected — a finished step is never re-armed.

        Only ``reserved`` rows may enter ``publishing``; a second
        intent on ``publishing``/``uncertain`` is a conflict —
        retry must go through reconcile."""
        res = await self._lock_reservation(
            conn, reservation_id=reservation_id,
            session_id=session_id, seq=seq)
        self._check_fence(res, fencing_token)
        if res["state"] != RESV_RESERVED:
            raise ReservationConflict(
                f"intent_requires_reserved:{res['state']}")
        pub_ref = str(publish_ref or "").strip()
        if not pub_ref:
            raise ReservationConflict("publish_ref_required")
        await self._load_publish_event_for_intent(
            conn, publish_ref=pub_ref, res=res)
        row = await conn.fetchrow(
            """
            UPDATE quiz_v2_question_reservations
            SET state='publishing', publish_ref=$2, updated_at=now()
            WHERE id=$1 AND state='reserved'
            RETURNING id
            """, int(res["id"]), pub_ref)
        if row is None:
            raise ReservationConflict("intent_cas_failed")

    async def _load_publish_event_for_intent(
        self, conn: Any, *, publish_ref: str, res: Any,
    ) -> dict[str, Any]:
        """Bind ``publish_ref`` to the durable publish event at
        intent time: exact session/question/revision association and
        a non-terminal state (send still possible)."""
        try:
            ev = await conn.fetchrow(
                """
                SELECT id, session_id, question_key, revision_id,
                       state
                FROM quiz_v2_publish_events
                WHERE idempotency_key=$1
                """, publish_ref)
        except asyncpg.exceptions.UndefinedTableError as e:
            raise ReservationConflict(
                "publish_events_unavailable") from e
        if ev is None:
            raise ReservationConflict("publish_event_not_found")
        ev = dict(ev)
        if str(ev["session_id"]) != str(res["session_id"]) or \
                str(ev.get("question_key") or "") != \
                str(res["question_key"]):
            raise ReservationConflict("publish_event_identity_mismatch")
        ev_rev = ev.get("revision_id")
        if ev_rev is None or int(ev_rev) != int(res["revision_id"]):
            raise ReservationConflict("publish_event_revision_mismatch")
        estate = str(ev.get("state") or "")
        if estate in ("published", "cancelled", "partial"):
            raise ReservationConflict(
                f"publish_event_terminal:{estate}")
        return ev

    async def record_publish_intent(
        self, *,
        reservation_id: int | None = None,
        session_id: str | uuid.UUID | None = None,
        seq: int | None = None,
        fencing_token: int,
        publish_ref: str = "",
    ) -> None:
        pool = await get_pool()
        async with pool.acquire() as conn, conn.transaction():
            await self.record_publish_intent_tx(
                conn, reservation_id=reservation_id,
                session_id=session_id, seq=seq,
                fencing_token=fencing_token,
                publish_ref=publish_ref)

    async def confirm_publication_tx(
        self, conn: Any, *,
        reservation_id: int | None = None,
        session_id: str | uuid.UUID | None = None,
        seq: int | None = None,
        fencing_token: int,
        publication_seq: int = 0,
        published_at: datetime | str | None = None,
        publication_ref: str = "",
        round_id: str | uuid.UUID | None = None,
        evidence: Mapping[str, Any] | None = None,
    ) -> PublicationRecord:
        """Atomic confirm INSIDE the caller's transaction (P0.3):
        reservation -> ``published`` + history row + registry upsert
        commit or roll back together with the caller's publish
        journal writes.

        Publication identity is VERIFIED against durable V2 publish
        state (final review): the confirm is only accepted when
        ``publish_ref`` (or ``evidence.idempotency_key``) resolves
        to a ``quiz_v2_publish_events`` row exactly bound to this
        reservation — same session/question/revision, pack→revision
        session pin, question phase — with PROVEN player-visible
        content (event ``published`` or any published message,
        including ``late`` receipts). ``released`` can NEVER be
        confirmed; ``reserved`` without verifiable evidence is
        rejected — the only ``reserved`` confirm is the documented
        evidence-verified recovery path. ``published_at`` is taken
        from durable rows (journal / message receipts); the caller
        argument is only a fallback when no durable timestamp
        exists."""
        res = await self._lock_reservation(
            conn, reservation_id=reservation_id,
            session_id=session_id, seq=seq)
        self._check_fence(res, fencing_token)
        if res["state"] == RESV_RELEASED:
            raise ReservationConflict(
                "cannot_publish_released_reservation")
        pub_ref_arg = str(publication_ref or "")[:500]
        ev = dict(evidence or {})

        if res["state"] == RESV_PUBLISHED:
            # Idempotent replay: the stored publication identity is
            # canonical — publish_ref, else the history row's ref.
            row = await conn.fetchrow(
                """
                SELECT id, publication_ref
                FROM quiz_v2_question_history
                WHERE session_id=$1 AND pack_id=$2 AND revision_id=$3
                  AND question_key=$4 AND publication_seq=$5
                """,
                str(res["session_id"]), int(res["pack_id"]),
                int(res["revision_id"]), res["question_key"],
                int(publication_seq))
            if row is not None:
                stored = str(row["publication_ref"] or "")
                canon = stored or str(res["publish_ref"] or "") \
                    or pub_ref_arg
                if not canon:
                    raise ReservationConflict(
                        "publication_ref_required")
                if pub_ref_arg and stored and pub_ref_arg != stored:
                    raise ReservationConflict(
                        "conflicting_publication_ref")
                if pub_ref_arg and not stored and \
                        str(res["publish_ref"] or "") and \
                        pub_ref_arg != str(res["publish_ref"]):
                    raise ReservationConflict(
                        "conflicting_publication_ref")
                return PublicationRecord(
                    reservation_id=int(res["id"]),
                    history_id=int(row["id"]), already_recorded=True)
            # published without a history row — torn state; fall
            # through to the verified path to heal it.

        # ---- verified publication path --------------------------
        # Explicit evidence.idempotency_key wins (alternate verified
        # delivery / repost); otherwise the pinned publish_ref is
        # the canonical delivery identity.
        ikey = str(ev.get("idempotency_key") or "") or \
            str(res["publish_ref"] or "")
        if not ikey:
            raise ReservationConflict(
                "confirm_requires_verified_publication")
        if pub_ref_arg and pub_ref_arg != ikey:
            raise ReservationConflict("conflicting_publication_ref")
        d = await self._load_delivery(
            conn, res=res, idempotency_key=ikey, evidence=ev)
        if not d["visible"]:
            raise ReservationConflict(
                "confirm_requires_visible_publication")
        if d["has_inflight_msgs"]:
            raise ReservationConflict(
                "confirm_blocked_inflight_msgs")
        if round_id is not None and \
                str(round_id) != str(d["round_id"]):
            raise ReservationConflict("round_id_mismatch")
        return await self._record_confirmed_tx(
            conn, res,
            publication_seq=int(publication_seq),
            published_at=d["published_at"] or published_at,
            publication_ref=ikey,
            round_id=d["round_id"])

    async def confirm_publication(
        self, *,
        reservation_id: int | None = None,
        session_id: str | uuid.UUID | None = None,
        seq: int | None = None,
        fencing_token: int,
        publication_seq: int = 0,
        published_at: datetime | str | None = None,
        publication_ref: str = "",
        round_id: str | uuid.UUID | None = None,
        evidence: Mapping[str, Any] | None = None,
    ) -> PublicationRecord:
        """Public wrapper — own transaction. For production atomicity
        prefer ``confirm_publication_tx`` inside the publish-confirm
        transaction (Agent 00 seam)."""
        pool = await get_pool()
        async with pool.acquire() as conn, conn.transaction():
            return await self.confirm_publication_tx(
                conn, reservation_id=reservation_id,
                session_id=session_id, seq=seq,
                fencing_token=fencing_token,
                publication_seq=publication_seq,
                published_at=published_at,
                publication_ref=publication_ref,
                round_id=round_id, evidence=evidence)

    async def _check_history_conflict(
        self, conn: Any, *, res: Any, publication_seq: int,
        publication_ref: str,
    ) -> int:
        """Idempotent-retry validation (P0.5): the existing history
        row for this publication identity must carry a compatible
        ``publication_ref`` — a conflicting ref raises, the original
        row and its ``published_at`` are never rewritten."""
        row = await conn.fetchrow(
            """
            SELECT id, publication_ref, published_at
            FROM quiz_v2_question_history
            WHERE session_id=$1 AND pack_id=$2 AND revision_id=$3
              AND question_key=$4 AND publication_seq=$5
            """,
            str(res["session_id"]), int(res["pack_id"]),
            int(res["revision_id"]), res["question_key"],
            int(publication_seq))
        if row is None:
            raise ReservationConflict("history_identity_missing")
        existing_ref = str(row["publication_ref"] or "")
        if existing_ref and publication_ref \
                and existing_ref != publication_ref:
            raise ReservationConflict("conflicting_publication_ref")
        return int(row["id"])

    async def _record_confirmed_tx(
        self, conn: Any, res: Any, *,
        publication_seq: int,
        published_at: Any,
        publication_ref: str,
        round_id: Any = None,
    ) -> PublicationRecord:
        """Shared confirm writer (P0.5 + final review): reservation
        -> ``published`` + history insert, idempotent.

        ``publication_ref`` is the canonical delivery identity (the
        publish-event idempotency key). The SAME delivery — same
        ``publication_ref`` — can never produce a second history row
        regardless of the caller's ``publication_seq`` bookkeeping:
        a repost is a NEW publish event (new idempotency key), which
        lands as a distinct ``publication_seq`` row. A same-identity
        retry preserves the original row and ``published_at``; a
        conflicting ref on the same publication identity raises."""
        pub_ref = str(publication_ref or "")[:500]
        if not pub_ref:
            raise ReservationConflict("publication_ref_required")
        sid = str(res["session_id"])
        # Same-delivery dedupe FIRST: one Discord delivery = one
        # history row, whatever publication_seq the caller claims.
        dup = await conn.fetchrow(
            """
            SELECT id FROM quiz_v2_question_history
            WHERE session_id=$1 AND pack_id=$2 AND revision_id=$3
              AND question_key=$4 AND publication_ref=$5
            LIMIT 1
            """,
            sid, int(res["pack_id"]), int(res["revision_id"]),
            res["question_key"], pub_ref)
        pub_at = _aware_utc(
            published_at or datetime.now(UTC))
        if dup is not None:
            if str(res["state"]) != RESV_PUBLISHED:
                await conn.execute(
                    """
                    UPDATE quiz_v2_question_reservations
                    SET state='published', published_at=$2,
                        publish_ref=COALESCE(NULLIF(publish_ref,''),$3),
                        updated_at=now()
                    WHERE id=$1
                    """,
                    int(res["id"]), pub_at, pub_ref)
            return PublicationRecord(
                reservation_id=int(res["id"]),
                history_id=int(dup["id"]), already_recorded=True)
        hist = await conn.fetchrow(
            """
            INSERT INTO quiz_v2_question_history
                (guild_id, session_id, round_id, publication_seq,
                 reservation_id, pack_id, revision_id, question_key,
                 fingerprint_version, question_fingerprint,
                 publication_ref, source_identity, published_at)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)
            ON CONFLICT (session_id, pack_id, revision_id,
                         question_key, publication_seq)
            DO NOTHING
            RETURNING id
            """,
            int(res["guild_id"]), sid,
            str(round_id) if round_id else None,
            int(publication_seq), int(res["id"]),
            int(res["pack_id"]), int(res["revision_id"]),
            res["question_key"], res["fingerprint_version"],
            res["question_fingerprint"],
            pub_ref,
            json.dumps({
                "question_key": res["question_key"],
                "pack_id": int(res["pack_id"]),
                "revision_id": int(res["revision_id"]),
                "publication_ref": pub_ref,
            }, ensure_ascii=False),
            pub_at)
        if str(res["state"]) != RESV_PUBLISHED:
            await conn.execute(
                """
                UPDATE quiz_v2_question_reservations
                SET state='published', published_at=$2,
                    publish_ref=COALESCE(NULLIF(publish_ref,''),$3),
                    updated_at=now()
                WHERE id=$1
                """,
                int(res["id"]), pub_at, pub_ref)
        if hist is not None:
            return PublicationRecord(
                reservation_id=int(res["id"]),
                history_id=int(hist["id"]), already_recorded=False)
        # Same publication identity, different outcome path —
        # validate ref compatibility, never rewrite the row.
        hid = await self._check_history_conflict(
            conn, res=res, publication_seq=int(publication_seq),
            publication_ref=pub_ref)
        return PublicationRecord(
            reservation_id=int(res["id"]), history_id=hid,
            already_recorded=True)

    async def delete_history_for_session(
            self, session_id: str | uuid.UUID) -> int:
        """Удалить publication-history строки конкретной сессии.

        Только для quiztest: тестовые прогоны не должны потреблять
        реальный history pool. Не трогает резервации и другие
        сессии. Возвращает число удалённых строк."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            res = await conn.execute(
                "DELETE FROM quiz_v2_question_history "
                "WHERE session_id=$1",
                str(session_id))
        try:
            return int(str(res).split()[-1])
        except (ValueError, IndexError):
            return 0

    async def mark_uncertain_tx(
        self, conn: Any, *,
        fencing_token: int,
        reservation_id: int | None = None,
        session_id: str | uuid.UUID | None = None,
        seq: int | None = None,
        plan_id: str | None = None,
        reason: str = "",
    ) -> int:
        """CAS ``reserved|publishing -> uncertain`` for ONE locked
        reservation (publish outcome unknown). Blocks reselection
        until ``resolve_uncertain`` with verified evidence."""
        res = await self._lock_reservation(
            conn, reservation_id=reservation_id,
            session_id=session_id, seq=seq)
        self._check_fence(res, fencing_token)
        if plan_id is not None and str(res["plan_id"]) != str(plan_id):
            raise ReservationConflict("plan_id_mismatch")
        if res["state"] not in (RESV_RESERVED, RESV_PUBLISHING):
            raise ReservationConflict(
                f"uncertain_requires_inflight:{res['state']}")
        row = await conn.fetchrow(
            """
            UPDATE quiz_v2_question_reservations
            SET state='uncertain',
                release_reason=$2, updated_at=now()
            WHERE id=$1 AND state IN ('reserved','publishing')
            RETURNING id
            """, int(res["id"]), f"uncertain:{reason}"[:500])
        if row is None:
            raise ReservationConflict("uncertain_cas_failed")
        return 1

    async def mark_uncertain(
        self, *,
        fencing_token: int,
        reservation_id: int | None = None,
        session_id: str | uuid.UUID | None = None,
        seq: int | None = None,
        plan_id: str | None = None,
        reason: str = "",
    ) -> int:
        pool = await get_pool()
        async with pool.acquire() as conn, conn.transaction():
            return await self.mark_uncertain_tx(
                conn, fencing_token=fencing_token,
                reservation_id=reservation_id,
                session_id=session_id, seq=seq, plan_id=plan_id,
                reason=reason)

    async def release_plan_tx(
        self, conn: Any, *,
        session_id: str | uuid.UUID,
        fencing_token: int,
        plan_id: str | None = None,
        reason: str = "",
    ) -> int:
        """Release ONLY ``reserved`` rows (P0.4): published,
        publishing and uncertain reservations can NEVER pass through
        this method. Fencing token is mandatory — every row of the
        plan shares the plan fencing token, verified per row."""
        sid = str(session_id)
        sql = """
            SELECT id, fencing_token, state
            FROM quiz_v2_question_reservations
            WHERE session_id=$1 AND state='reserved'
            """
        args: list[Any] = [sid]
        if plan_id is not None:
            sql += " AND plan_id=$2"
            args.append(plan_id)
        rows = await conn.fetch(sql, *args)
        releasable = []
        for r in rows:
            self._check_fence(r, fencing_token)
            releasable.append(int(r["id"]))
        if not releasable:
            return 0
        res = await conn.execute(
            """
            UPDATE quiz_v2_question_reservations
            SET state='released', released_at=now(),
                release_reason=$2, updated_at=now()
            WHERE id = ANY($1::bigint[]) AND state='reserved'
            """,
            releasable, f"release:{reason}"[:500])
        return int(res.split()[-1]) if res else 0

    async def release_plan(
        self, *,
        session_id: str | uuid.UUID,
        fencing_token: int,
        plan_id: str | None = None,
        reason: str = "",
    ) -> int:
        """Public wrapper — own transaction."""
        pool = await get_pool()
        async with pool.acquire() as conn, conn.transaction():
            return await self.release_plan_tx(
                conn, session_id=session_id,
                fencing_token=fencing_token, plan_id=plan_id,
                reason=reason)

    async def _load_delivery(
        self, conn: Any, *, res: Any, idempotency_key: str,
        evidence: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Verify durable publication evidence with EXACT
        association (final review). Returns a delivery bundle:

        - ``event``   — the ``quiz_v2_publish_events`` row, bound by
          idempotency key AND by session_id + question_key +
          revision_id + (non-empty) reservation ``publish_ref``;
        - ``msgs``    — ``quiz_v2_publish_event_msgs`` rows
          (per-ordinal states incl. ``late`` receipts);
        - ``journal`` — ``quiz_v2_publish_journal`` confirmed
          receipt row for the same (session, round, phase, step),
          cross-checked against question_key/revision/key;
        - ``visible`` — player-visible content proven (event
          ``published`` OR any ``published`` message, incl. late);
        - ``published_at`` — durable confirmed timestamp
          (journal -> latest published msg -> event), NEVER a
          caller-supplied value;
        - ``round_id``/``has_inflight_msgs`` helpers.

        Optional ``evidence`` fields ``round_id``, ``phase_kind``
        (default ``'question'``), ``step_seq``, ``phase_index``,
        ``generation`` are verified against the event when present.
        The ``quiz_v2_session_revisions`` pack→revision pin MUST
        exist and equal the reservation's ``revision_id`` — the
        exact pinned plan item."""
        ev = dict(evidence or {})
        ikey = str(idempotency_key or "").strip()
        if not ikey:
            raise ReservationConflict("publication_ref_required")
        try:
            event = await conn.fetchrow(
                "SELECT * FROM quiz_v2_publish_events"
                " WHERE idempotency_key=$1", ikey)
        except asyncpg.exceptions.UndefinedTableError as e:
            raise ReservationConflict(
                "publish_events_unavailable") from e
        if event is None:
            raise ReservationConflict("publish_event_not_found")
        event = dict(event)
        # ---- exact identity binding -------------------------------
        if str(event["session_id"]) != str(res["session_id"]) or \
                str(event.get("question_key") or "") != \
                str(res["question_key"]):
            raise ReservationConflict("publish_event_identity_mismatch")
        ev_rev = event.get("revision_id")
        if ev_rev is None or int(ev_rev) != int(res["revision_id"]):
            raise ReservationConflict("publish_event_revision_mismatch")
        pref = str(res["publish_ref"] or "")
        # ``publish_ref`` is the reservation's PRIMARY delivery. An
        # explicitly named ``evidence.idempotency_key`` may bind an
        # ALTERNATE verified delivery (a repost uses a new
        # idempotency key/generation per the V2 protocol) — but only
        # when the caller sets ``alternate_delivery``; otherwise a
        # ref diverging from the pinned publish_ref is rejected.
        if pref and pref != ikey and \
                not ev.get("alternate_delivery"):
            raise ReservationConflict("publish_ref_mismatch")
        # ---- question publication phase + step/generation ---------
        phase = str(ev.get("phase_kind") or QUESTION_PHASE)
        if str(event.get("phase_kind") or "") != phase:
            raise ReservationConflict("publish_event_phase_mismatch")
        for col, key, cast in (
                ("round_id", "round_id", str),
                ("step_seq", "step_seq", int),
                ("phase_index", "phase_index", int),
                ("generation", "generation", int)):
            want = ev.get(key)
            if want is None:
                continue
            have = event.get(col)
            if have is None or cast(have) != cast(want):
                raise ReservationConflict(
                    f"publish_event_{key}_mismatch")
        # ---- exact pinned reservation: session pack→revision pin ---
        try:
            pin = await conn.fetchval(
                "SELECT revision_id FROM quiz_v2_session_revisions"
                " WHERE session_id=$1 AND pack_id=$2",
                str(res["session_id"]), int(res["pack_id"]))
        except asyncpg.exceptions.UndefinedTableError as e:
            raise ReservationConflict(
                "session_pins_unavailable") from e
        if pin is None:
            raise ReservationConflict("session_pin_missing")
        if int(pin) != int(res["revision_id"]):
            raise ReservationConflict("session_pin_mismatch")
        # ---- per-message states + confirmed journal ----------------
        try:
            msg_rows = await conn.fetch(
                "SELECT * FROM quiz_v2_publish_event_msgs"
                " WHERE event_id=$1 ORDER BY ordinal",
                int(event["id"]))
            jrow = await conn.fetchrow(
                """
                SELECT * FROM quiz_v2_publish_journal
                WHERE session_id=$1 AND round_id=$2
                  AND phase_kind=$3 AND step_index=$4
                """,
                str(res["session_id"]), event["round_id"],
                str(event["phase_kind"]), int(event["step_seq"]))
        except asyncpg.exceptions.UndefinedTableError as e:
            raise ReservationConflict(
                "publish_journal_unavailable") from e
        msgs = [dict(m) for m in msg_rows]
        journal = dict(jrow) if jrow else None
        if journal is not None and (
                str(journal.get("question_key") or "")
                != str(res["question_key"])
                or int(journal.get("revision_id") or 0)
                != int(res["revision_id"])
                or str(journal.get("idempotency_key") or "") != ikey):
            raise ReservationConflict("publish_journal_mismatch")
        pub_msgs = [m for m in msgs
                    if str(m["state"]) == "published"]
        published_at = None
        if journal is not None:
            published_at = journal.get("published_at")
        elif pub_msgs:
            published_at = max(m["updated_at"] for m in pub_msgs)
        elif str(event.get("state")) == "published":
            published_at = event.get("updated_at")
        return {
            "event": event, "msgs": msgs, "journal": journal,
            "idempotency_key": ikey,
            "visible": bool(pub_msgs)
            or str(event.get("state")) == "published",
            "published_at": published_at,
            "round_id": str(event["round_id"]),
            "has_inflight_msgs": any(
                str(m["state"]) in MSG_INFLIGHT_STATES
                for m in msgs),
        }

    async def _publication_fenced(self, conn: Any, *,
                                  event: Mapping[str, Any]
                                  ) -> bool:
        """Can NO future send still happen for this idempotency key?
        ``cancelled`` is protocol-terminal. ``failed`` is retryable —
        it only fences when the owning session is terminal or the
        round is cancelled (engine cannot start a new send)."""
        est = str(event.get("state") or "")
        if est == EVENT_TERMINAL_UNSENT:
            return True
        if est != EVENT_RETRYABLE_UNSENT:
            return False
        sess_state = await conn.fetchval(
            "SELECT state FROM quiz_sessions WHERE id=$1",
            str(event["session_id"]))
        if sess_state in TERMINAL_SESSION_STATES:
            return True
        round_state = await conn.fetchval(
            "SELECT state FROM quiz_rounds WHERE id=$1",
            str(event["round_id"]))
        return round_state == "cancelled"

    async def resolve_uncertain_tx(
        self, conn: Any, *,
        reservation_id: int,
        fencing_token: int,
        outcome: str,                    # published|never_published
        evidence: Mapping[str, Any],
    ) -> None:
        """Evidence-verified resolution of an ``uncertain`` (or
        stale ``publishing``) reservation — INSIDE caller's tx.

        ``evidence.idempotency_key`` is REQUIRED and must resolve to
        a durable publish event exactly bound to this reservation
        (``_load_delivery``). A bare dict, an unrelated event, or a
        nonempty ``published_at`` alone NEVER resolves anything.

        ``never_published`` requires ALL of:
          - fenced event — ``cancelled`` (protocol-terminal) or
            ``failed`` with terminal session/cancelled round;
          - no journal row, no event ``message_id``;
          - EVERY message in ``failed``/``cancelled`` — any
            ``published`` msg (incl. ``late`` receipts after
            cancel) is proven exposure and rejects this outcome.

        ``published`` requires proven visibility (event
        ``published`` with its journal row, or any ``published``
        message — partial/late counts as exposure) and NO
        in-flight/unknown messages. ``published_at`` comes only
        from durable rows (journal -> message receipts -> event)."""
        res = await self._lock_reservation(
            conn, reservation_id=reservation_id)
        self._check_fence(res, fencing_token)
        if res["state"] not in (RESV_UNCERTAIN, RESV_PUBLISHING):
            raise ReservationConflict(
                f"resolve_requires_uncertain:{res['state']}")
        if not evidence:
            raise ReservationConflict("resolve_requires_evidence")
        ikey = str(evidence.get("idempotency_key") or "")
        d = await self._load_delivery(
            conn, res=res, idempotency_key=ikey, evidence=evidence)
        event = d["event"]
        est = str(event.get("state") or "")

        if outcome == "never_published":
            all_unsent = bool(d["msgs"]) and all(
                str(m["state"]) in MSG_UNSENT_STATES
                for m in d["msgs"])
            clean = (d["journal"] is None
                     and event.get("message_id") is None
                     and all_unsent)
            if not clean or not await self._publication_fenced(
                    conn, event=event):
                raise ReservationConflict(
                    f"never_published_unverified:{est}")
            await conn.execute(
                """
                UPDATE quiz_v2_question_reservations
                SET state='released', released_at=now(),
                    release_reason=$2, updated_at=now()
                WHERE id=$1
                """,
                int(reservation_id),
                ("resolve:never_published:"
                 + json.dumps({
                     "idempotency_key": d["idempotency_key"],
                     "event_state": est},
                     ensure_ascii=False, default=str))[:500])
        elif outcome == "published":
            if est in MSG_INFLIGHT_STATES or d["has_inflight_msgs"]:
                raise ReservationConflict(
                    f"published_unverified:{est or 'inflight'}")
            if not d["visible"]:
                raise ReservationConflict(
                    f"published_unverified:{est or 'no_event'}")
            if est == "published" and d["journal"] is None:
                raise ReservationConflict(
                    "published_unverified:journal_missing")
            ref_arg = str(evidence.get("publication_ref") or "")
            if ref_arg and ref_arg != d["idempotency_key"]:
                raise ReservationConflict(
                    "conflicting_publication_ref")
            await self._record_confirmed_tx(
                conn, res,
                publication_seq=int(
                    evidence.get("publication_seq") or 0),
                published_at=d["published_at"],
                publication_ref=d["idempotency_key"],
                round_id=d["round_id"])
        else:
            raise ReservationConflict(f"unknown_outcome:{outcome}")

    async def resolve_uncertain(
        self, *,
        reservation_id: int,
        fencing_token: int,
        outcome: str,
        evidence: Mapping[str, Any],
    ) -> None:
        """Public wrapper — own transaction."""
        pool = await get_pool()
        async with pool.acquire() as conn, conn.transaction():
            await self.resolve_uncertain_tx(
                conn, reservation_id=reservation_id,
                fencing_token=fencing_token, outcome=outcome,
                evidence=evidence)

    async def reconcile_session_reservations_tx(
        self, conn: Any, session_id: str | uuid.UUID,
    ) -> ReconcileReport:
        """Recovery sweep INSIDE caller's tx. Terminal/missing
        session -> ``reserved`` released; ``publishing``/``uncertain``
        ALWAYS kept for explicit evidence-based resolution — durable
        publish-event state is the arbiter, never timeout alone."""
        sid = str(session_id)
        sess = await conn.fetchrow(
            "SELECT state, created_at FROM quiz_sessions WHERE id=$1",
            sid)
        state = str(sess["state"]) if sess else "missing"
        released = 0
        if state in TERMINAL_SESSION_STATES or state == "missing":
            res = await conn.execute(
                """
                UPDATE quiz_v2_question_reservations
                SET state='released', released_at=now(),
                    release_reason=$2, updated_at=now()
                WHERE session_id=$1 AND state='reserved'
                """,
                sid, f"reconcile:session_{state}")
            released = int(res.split()[-1]) if res else 0
        elif state == "created":
            # Session row + reservations committed but the engine
            # never reached 'preparing' — the start was abandoned
            # (process crash between commit and run). 'reserved'
            # rows past their lease can never be armed for publish
            # by a dead owner; fencing makes any later takeover safe
            # (the stale owner's intent CAS would fail anyway).
            res = await conn.execute(
                """
                UPDATE quiz_v2_question_reservations
                SET state='released', released_at=now(),
                    release_reason='reconcile:created_lease_expired',
                    updated_at=now()
                WHERE session_id=$1 AND state='reserved'
                  AND lease_expires_at IS NOT NULL
                  AND lease_expires_at < now()
                """, sid)
            released = int(res.split()[-1]) if res else 0
        counts = await conn.fetchrow(
            """
            SELECT count(*) FILTER (WHERE state='uncertain') AS u,
                   count(*) FILTER (WHERE state='publishing') AS p,
                   count(*) FILTER (WHERE state='published') AS pub
            FROM quiz_v2_question_reservations
            WHERE session_id=$1
            """, sid)
        return ReconcileReport(
            session_id=sid, session_state=state, released=released,
            still_uncertain=int(counts["u"]) if counts else 0,
            still_publishing=int(counts["p"]) if counts else 0,
            already_published=int(counts["pub"]) if counts else 0)

    async def reconcile_session_reservations(
        self, session_id: str | uuid.UUID,
    ) -> ReconcileReport:
        """Public wrapper — own transaction."""
        pool = await get_pool()
        async with pool.acquire() as conn, conn.transaction():
            return await self.reconcile_session_reservations_tx(
                conn, session_id)

    # ------------------------------------------------------ misc

    async def reservation_for_update_check(
        self, *, session_id: str | uuid.UUID, seq: int,
    ) -> dict[str, Any] | None:
        """Read one reservation (diagnostics/tests). Read-only."""
        pool = await get_pool()
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT * FROM quiz_v2_question_reservations
                    WHERE session_id=$1 AND seq=$2
                    """, str(session_id), int(seq))
                return dict(row) if row else None
        except asyncpg.exceptions.UndefinedTableError as e:
            raise self._schema_guard(e) from e
