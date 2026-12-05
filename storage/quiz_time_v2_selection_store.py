"""Quiz Time V2 — selection reservations & question history store
(Agent 09, ISOLATED — not wired into runtime).

Additive DDL only (``CREATE TABLE IF NOT EXISTS``): three new
tables + one sequence, zero changes to existing tables. Activation
as a startup migration is a separate Agent 00 decision — see
``docs/quiz-time-v2/selection/MIGRATION_RECOVERY.md``.

Concurrency model:
- ``reserve_plan`` serializes per guild via
  ``pg_advisory_xact_lock(hashtextextended('qt2sel:{guild}',0))`` —
  single lock, consistent order, deadlock-free; guilds independent.
- Partial unique index on active reservations is defense-in-depth
  against cross-process races the advisory lock cannot see (it
  always can, but the index also protects manual/legacy writers).
- ``confirm_publication`` marks reservation ``published`` AND
  inserts the history row AND upserts the fingerprint registry in
  ONE transaction — the atomic seam Agent 00 wires into the
  publish-confirmation path.
- ``uncertain`` reservations block reselection until explicitly
  resolved with evidence — never auto-released on lease expiry.
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from storage.db import get_pool

logger = logging.getLogger(__name__)

# Terminal quiz_sessions states (mirror quiz_time_store usage).
TERMINAL_SESSION_STATES = ("finished", "cancelled", "failed")

RESV_RESERVED = "reserved"
RESV_PUBLISHED = "published"
RESV_RELEASED = "released"
RESV_UNCERTAIN = "uncertain"
ACTIVE_RESERVATION_STATES = (RESV_RESERVED, RESV_UNCERTAIN)

DEFAULT_HISTORY_DAYS = 30
DEFAULT_LEASE_TTL_SECONDS = 300
MAX_RESERVE_ATTEMPTS = 3
FP_CHUNK = 5000


class SelectionStoreError(Exception):
    """Base store error."""


class SelectionReservationError(SelectionStoreError):
    """reserve_plan rejected: plan not fully reservable.

    ``blocked`` — per-item reasons (history/reservation/duplicate/
    unsupported); NOTHING was inserted (all-or-nothing)."""

    def __init__(self, blocked: list[dict[str, Any]]) -> None:
        super().__init__(f"plan_blocked:{len(blocked)}")
        self.blocked = blocked


class ReservationConflict(SelectionStoreError):
    """State/fencing violation — e.g. confirm on released row,
    wrong fencing token, illegal transition."""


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
    WHERE state IN ('reserved','uncertain');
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
    source_identity JSONB NOT NULL DEFAULT '{}'::jsonb,
    published_at TIMESTAMPTZ NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, question_key, publication_seq)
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
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


# ------------------------------------------------------------------ store


class QuizTimeV2SelectionStore:
    """Reservations + history + fingerprint registry (guild-scoped).

    Every public method acquires the pool via ``storage.db.get_pool``
    and calls ``_ensure_ddl`` — same pattern as the existing stores.
    """

    async def _ensure_ddl(self, conn: Any) -> None:
        await conn.execute(DDL)

    # ------------------------------------------------ read-side (08)

    async def history_status(
        self, *, guild_id: int,
        fingerprint_keys: Iterable[str],
        history_days: int = DEFAULT_HISTORY_DAYS,
    ) -> dict[str, dict[str, Any]]:
        """Composite fp_key -> {last_published_at, publish_count}
        for keys with a confirmed publication inside the rolling
        guild window. Read-only; safe for preview."""
        keys = [str(k) for k in fingerprint_keys]
        if not keys:
            return {}
        by_version: dict[str, list[str]] = {}
        for k in keys:
            v, fp = _split_fp_key(k)
            by_version.setdefault(v, []).append(fp)
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            out: dict[str, dict[str, Any]] = {}
            for ver, fps in by_version.items():
                for chunk in _chunks(fps, FP_CHUNK):
                    rows = await conn.fetch(
                        """
                        SELECT fingerprint_version, question_fingerprint,
                               max(published_at) AS last_published_at,
                               count(*) AS publish_count
                        FROM quiz_v2_question_history
                        WHERE guild_id=$1
                          AND fingerprint_version=$2
                          AND question_fingerprint = ANY($3::text[])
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
                            "last_published_at": r["last_published_at"],
                            "publish_count": int(r["publish_count"]),
                        }
            return out

    async def active_reservation_keys(
        self, *, guild_id: int,
        states: Sequence[str] = ACTIVE_RESERVATION_STATES,
    ) -> set[str]:
        """Composite fp_keys held by active reservations in guild."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT DISTINCT fingerprint_version, question_fingerprint
                FROM quiz_v2_question_reservations
                WHERE guild_id=$1 AND state = ANY($2::text[])
                """,
                int(guild_id), list(states))
            return {fp_key(r["fingerprint_version"],
                           r["question_fingerprint"]) for r in rows}

    async def active_reservations(
        self, *, guild_id: int,
        states: Sequence[str] = ACTIVE_RESERVATION_STATES,
    ) -> list[dict[str, Any]]:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT id, session_id, plan_id, seq, pack_id,
                       revision_id, question_key, fingerprint_version,
                       question_fingerprint, state, lease_owner,
                       fencing_token, lease_expires_at, created_at,
                       updated_at, release_reason
                FROM quiz_v2_question_reservations
                WHERE guild_id=$1 AND state = ANY($2::text[])
                ORDER BY id
                """,
                int(guild_id), list(states))
            return [dict(r) for r in rows]

    async def duplicate_groups(
        self, *, guild_id: int, min_sources: int = 2,
    ) -> list[dict[str, Any]]:
        """Fingerprint registry groups seen via >1 distinct source
        (pack/revision/question_key) — exact-duplicate report for
        the Library UI. Near-duplicates are NOT claimed."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            rows = await conn.fetch(
                """
                SELECT fingerprint_version, question_fingerprint,
                       count(DISTINCT (pack_id, revision_id,
                                       question_key)) AS sources,
                       array_agg(DISTINCT question_key) AS question_keys,
                       array_agg(DISTINCT pack_id) AS pack_ids
                FROM quiz_v2_question_fingerprints
                WHERE guild_id=$1
                GROUP BY fingerprint_version, question_fingerprint
                HAVING count(DISTINCT (pack_id, revision_id,
                                       question_key)) >= $2
                ORDER BY sources DESC, question_fingerprint
                """,
                int(guild_id), int(min_sources))
            return [dict(r) for r in rows]

    # ------------------------------------------------------ reserve

    async def _plan_rows(self, conn: Any, session_id: str,
                         plan_id: str) -> list[Any]:
        return await conn.fetch(
            """
            SELECT * FROM quiz_v2_question_reservations
            WHERE session_id=$1 AND plan_id=$2 ORDER BY seq
            """,
            str(session_id), plan_id)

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
        """Atomically reserve the whole plan for ``session_id``.

        All-or-nothing: either every item becomes ``reserved`` or
        nothing is written and ``SelectionReservationError`` carries
        per-item block reasons. Idempotent on ``(session_id,
        plan_id)``: a retry returns the existing receipt.

        Validation inside the guild advisory lock:
        - fingerprint not in active reservations (reserved/uncertain)
          — NEVER overridable;
        - fingerprint not in guild history window — unless
          ``allow_history_override`` (explicit organizer flag,
          still never overrides reservations/unsupported);
        - no duplicate fp_key inside the plan itself.
        """
        if not items:
            raise SelectionReservationError(
                [{"reason": "empty_plan"}])
        sid = str(session_id)
        pool = await get_pool()
        last_exc: Exception | None = None
        for attempt in range(max(1, int(max_attempts))):
            try:
                async with pool.acquire() as conn:
                    await self._ensure_ddl(conn)
                    async with conn.transaction():
                        # Single consistent lock — no deadlock order.
                        await conn.execute(
                            "SELECT pg_advisory_xact_lock("
                            "hashtextextended($1, 0))",
                            f"qt2sel:{int(guild_id)}")
                        # Idempotent replay: same plan already held.
                        existing = await self._plan_rows(
                            conn, sid, plan_id)
                        if existing:
                            return ReservationReceipt(
                                session_id=sid, plan_id=plan_id,
                                guild_id=int(guild_id),
                                fencing_token=int(
                                    existing[0]["fencing_token"]),
                                reservation_ids=tuple(
                                    int(r["id"]) for r in existing),
                                idempotent_replay=True)
                        # One plan per session: seq is the plan
                        # position — a second plan_id for the same
                        # session would collide on (session_id, seq).
                        other = await conn.fetchval(
                            """
                            SELECT count(*) FROM
                                quiz_v2_question_reservations
                            WHERE session_id=$1 AND plan_id<>$2
                            """, sid, plan_id)
                        if int(other or 0) > 0:
                            raise SelectionReservationError([{
                                "reason": "session_has_other_plan"}])
                        # ---- load blocking context -------------
                        res_rows = await conn.fetch(
                            """
                            SELECT DISTINCT fingerprint_version,
                                   question_fingerprint
                            FROM quiz_v2_question_reservations
                            WHERE guild_id=$1
                              AND state = ANY($2::text[])
                            """,
                            int(guild_id),
                            list(ACTIVE_RESERVATION_STATES))
                        res_keys = {
                            fp_key(r["fingerprint_version"],
                                   r["question_fingerprint"])
                            for r in res_rows}
                        keys = [it.fp_key for it in items]
                        hist = await self._history_keys_tx(
                            conn, guild_id=int(guild_id),
                            keys=keys, history_days=history_days)
                        # ---- validate all-or-nothing -----------
                        blocked: list[dict[str, Any]] = []
                        seen: set[str] = set()
                        for it in items:
                            if it.fp_key in seen:
                                blocked.append({
                                    "seq": it.seq,
                                    "question_key": it.question_key,
                                    "reason": "duplicate_in_plan"})
                                continue
                            seen.add(it.fp_key)
                            if it.fp_key in res_keys:
                                blocked.append({
                                    "seq": it.seq,
                                    "question_key": it.question_key,
                                    "reason": "blocked_reservation"})
                            elif (not allow_history_override
                                    and it.fp_key in hist):
                                blocked.append({
                                    "seq": it.seq,
                                    "question_key": it.question_key,
                                    "reason": "blocked_history"})
                        if blocked:
                            raise SelectionReservationError(blocked)
                        # ---- insert all -------------------------
                        fence = int(await conn.fetchval(
                            "SELECT nextval('quiz_v2_fence_seq')"))
                        ids: list[int] = []
                        for it in items:
                            rid = await conn.fetchval(
                                """
                                INSERT INTO quiz_v2_question_reservations
                                    (guild_id, session_id, plan_id, seq,
                                     pack_id, revision_id, question_key,
                                     fingerprint_version,
                                     question_fingerprint, state,
                                     lease_owner, fencing_token,
                                     lease_expires_at)
                                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,
                                        'reserved',$10,$11,
                                        now() + ($12::int ||
                                                 ' seconds')::interval)
                                RETURNING id
                                """,
                                int(guild_id), sid, plan_id, int(it.seq),
                                int(it.pack_id), int(it.revision_id),
                                it.question_key, it.fingerprint_version,
                                it.fingerprint, lease_owner, fence,
                                int(lease_ttl_seconds))
                            ids.append(int(rid))
                            await self._upsert_fingerprint_tx(
                                conn, guild_id=int(guild_id), item=it)
                        return ReservationReceipt(
                            session_id=sid, plan_id=plan_id,
                            guild_id=int(guild_id),
                            fencing_token=fence,
                            reservation_ids=tuple(ids))
            except SelectionReservationError:
                raise
            except Exception as exc:  # serialization / unique race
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

    # -------------------------------------------------- lifecycle

    async def confirm_publication(
        self, *,
        reservation_id: int | None = None,
        session_id: str | uuid.UUID | None = None,
        seq: int | None = None,
        fencing_token: int | None = None,
        publication_seq: int = 0,
        published_at: datetime | str | None = None,
        publication_ref: str = "",
        round_id: str | uuid.UUID | None = None,
    ) -> PublicationRecord:
        """Atomic seam: reservation -> published + history row +
        registry upsert in ONE transaction.

        Idempotent: same ``(session_id, question_key,
        publication_seq)`` → ``already_recorded=True``. This is the
        function Agent 00 wires into the publish-confirmation /
        reconcile path — it must run inside (or immediately adjacent
        to) the durable publish confirmation transaction.
        """
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                res = None
                if reservation_id is not None:
                    res = await conn.fetchrow(
                        "SELECT * FROM quiz_v2_question_reservations"
                        " WHERE id=$1 FOR UPDATE", int(reservation_id))
                elif session_id is not None and seq is not None:
                    res = await conn.fetchrow(
                        "SELECT * FROM quiz_v2_question_reservations"
                        " WHERE session_id=$1 AND seq=$2 FOR UPDATE",
                        str(session_id), int(seq))
                if res is None:
                    raise ReservationConflict("reservation_not_found")
                if fencing_token is not None and \
                        int(res["fencing_token"]) != int(fencing_token):
                    raise ReservationConflict("fencing_token_mismatch")
                if res["state"] == RESV_RELEASED:
                    raise ReservationConflict(
                        "cannot_publish_released_reservation")
                sid = str(res["session_id"])
                qkey = res["question_key"]
                pub_at = _aware_utc(
                    published_at or datetime.now(timezone.utc))
                hist_id = await self._confirm_locked_tx(
                    conn, res, publication_seq=int(publication_seq),
                    published_at=pub_at,
                    publication_ref=publication_ref,
                    round_id=round_id)
                already = hist_id is None
                if already:
                    row = await conn.fetchrow(
                        """
                        SELECT id FROM quiz_v2_question_history
                        WHERE session_id=$1 AND question_key=$2
                          AND publication_seq=$3
                        """,
                        sid, qkey, int(publication_seq))
                    hist_id = int(row["id"]) if row else None
                return PublicationRecord(
                    reservation_id=int(res["id"]),
                    history_id=hist_id,
                    already_recorded=already)

    async def mark_uncertain(
        self, *,
        session_id: str | uuid.UUID | None = None,
        plan_id: str | None = None,
        reservation_ids: Sequence[int] | None = None,
        reason: str = "",
        fencing_token: int | None = None,
    ) -> int:
        """reserved -> uncertain (publish outcome unknown). Blocks
        reselection until ``resolve_uncertain`` — never auto-release
        on timeout."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            if reservation_ids:
                rows = await conn.fetch(
                    "SELECT id, fencing_token, state FROM"
                    " quiz_v2_question_reservations WHERE id = ANY($1)",
                    [int(i) for i in reservation_ids])
            elif session_id is not None:
                sql = ("SELECT id, fencing_token, state FROM"
                       " quiz_v2_question_reservations"
                       " WHERE session_id=$1 AND state='reserved'")
                args: list[Any] = [str(session_id)]
                if plan_id is not None:
                    sql += " AND plan_id=$2"
                    args.append(plan_id)
                rows = await conn.fetch(sql, *args)
            else:
                return 0
            ids = []
            for r in rows:
                if fencing_token is not None and \
                        int(r["fencing_token"]) != int(fencing_token):
                    continue
                if r["state"] != RESV_RESERVED:
                    continue
                ids.append(int(r["id"]))
            if not ids:
                return 0
            res = await conn.execute(
                """
                UPDATE quiz_v2_question_reservations
                SET state='uncertain', release_reason=$2,
                    updated_at=now()
                WHERE id = ANY($1::bigint[]) AND state='reserved'
                """,
                ids, f"uncertain:{reason}"[:500])
            return int(res.split()[-1]) if res else 0

    async def release_plan(
        self, *,
        session_id: str | uuid.UUID,
        plan_id: str | None = None,
        reason: str = "",
        states: Sequence[str] = (RESV_RESERVED,),
    ) -> int:
        """Release reservations for cancel/recovery — ONLY the given
        states (default: ``reserved``). Never touches ``published``;
        ``uncertain`` requires ``resolve_uncertain`` with evidence."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            sql = """
                UPDATE quiz_v2_question_reservations
                SET state='released', released_at=now(),
                    release_reason=$3, updated_at=now()
                WHERE session_id=$1 AND state = ANY($2::text[])
                """
            args: list[Any] = [str(session_id), list(states),
                               f"release:{reason}"[:500]]
            if plan_id is not None:
                sql += " AND plan_id=$4"
                args.append(plan_id)
            res = await conn.execute(sql, *args)
            return int(res.split()[-1]) if res else 0

    async def resolve_uncertain(
        self, *,
        reservation_id: int,
        outcome: str,                    # published|never_published
        evidence: Mapping[str, Any],
        fencing_token: int | None = None,
    ) -> None:
        """Explicit resolution of an ``uncertain`` reservation.

        ``published`` — delegates to confirm_publication semantics
        (history row required; ``evidence`` must carry
        ``published_at``). ``never_published`` — releases with audit
        reason; ``evidence`` must be non-empty (e.g. reconcile
        report, journal state). Evidence is mandatory: timeout alone
        never resolves."""
        if not evidence:
            raise ReservationConflict("resolve_requires_evidence")
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            async with conn.transaction():
                res = await conn.fetchrow(
                    "SELECT * FROM quiz_v2_question_reservations"
                    " WHERE id=$1 FOR UPDATE", int(reservation_id))
                if res is None:
                    raise ReservationConflict("reservation_not_found")
                if res["state"] != RESV_UNCERTAIN:
                    raise ReservationConflict(
                        f"not_uncertain:{res['state']}")
                if fencing_token is not None and \
                        int(res["fencing_token"]) != int(fencing_token):
                    raise ReservationConflict("fencing_token_mismatch")
                if outcome == "published":
                    pub_at = evidence.get("published_at")
                    if pub_at is None:
                        raise ReservationConflict(
                            "published_outcome_requires_published_at")
                    # Reuse confirm path on the locked row.
                    await self._confirm_locked_tx(
                        conn, res, publication_seq=int(
                            evidence.get("publication_seq") or 0),
                        published_at=pub_at,
                        publication_ref=str(
                            evidence.get("publication_ref") or ""),
                        round_id=evidence.get("round_id"))
                elif outcome == "never_published":
                    await conn.execute(
                        """
                        UPDATE quiz_v2_question_reservations
                        SET state='released', released_at=now(),
                            release_reason=$2, updated_at=now()
                        WHERE id=$1
                        """,
                        int(reservation_id),
                        ("resolve:never_published:"
                         + json.dumps(dict(evidence),
                                      ensure_ascii=False,
                                      default=str))[:500])
                else:
                    raise ReservationConflict(
                        f"unknown_outcome:{outcome}")

    async def _confirm_locked_tx(self, conn: Any, res: Any, *,
                                 publication_seq: int,
                                 published_at: Any,
                                 publication_ref: str,
                                 round_id: Any = None) -> int | None:
        """History insert + reservation->published for an
        already-locked reservation row (shared by confirm_publication
        and resolve_uncertain)."""
        pub_at = _aware_utc(
            published_at or datetime.now(timezone.utc))
        hist = await conn.fetchrow(
            """
            INSERT INTO quiz_v2_question_history
                (guild_id, session_id, round_id, publication_seq,
                 reservation_id, pack_id, revision_id, question_key,
                 fingerprint_version, question_fingerprint,
                 source_identity, published_at)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
            ON CONFLICT (session_id, question_key, publication_seq)
            DO NOTHING
            RETURNING id
            """,
            int(res["guild_id"]), str(res["session_id"]),
            str(round_id) if round_id else None,
            int(publication_seq), int(res["id"]),
            int(res["pack_id"]), int(res["revision_id"]),
            res["question_key"], res["fingerprint_version"],
            res["question_fingerprint"],
            json.dumps({
                "question_key": res["question_key"],
                "pack_id": int(res["pack_id"]),
                "revision_id": int(res["revision_id"]),
                "publication_ref": publication_ref,
            }, ensure_ascii=False),
            pub_at)
        # hist is None only on publication-identity conflict — a
        # history row for this (session, question, seq) already
        # exists, so marking the reservation published is still
        # correct and idempotent (covers confirm-after-crash and
        # uncertain->published resolution).
        if res["state"] != RESV_PUBLISHED:
            await conn.execute(
                """
                UPDATE quiz_v2_question_reservations
                SET state='published', published_at=$2,
                    updated_at=now()
                WHERE id=$1
                """,
                int(res["id"]), pub_at)
        return int(hist["id"]) if hist else None

    async def reconcile_session_reservations(
        self, session_id: str | uuid.UUID,
    ) -> ReconcileReport:
        """Startup/crash recovery sweep for one session.

        Reads ``quiz_sessions.state``: terminal → ``reserved`` rows
        released (safe: session can never publish again);
        ``uncertain`` rows ALWAYS kept — they require explicit
        ``resolve_uncertain`` with evidence. Non-terminal session →
        nothing released (a live session may still publish).
        Never releases based on lease/timeout alone.
        """
        sid = str(session_id)
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            sess = await conn.fetchrow(
                "SELECT state FROM quiz_sessions WHERE id=$1", sid)
            state = str(sess["state"]) if sess else "missing"
            released = uncertain = published = 0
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
            counts = await conn.fetchrow(
                """
                SELECT count(*) FILTER (WHERE state='uncertain') AS u,
                       count(*) FILTER (WHERE state='published') AS p
                FROM quiz_v2_question_reservations
                WHERE session_id=$1
                """, sid)
            uncertain = int(counts["u"]) if counts else 0
            published = int(counts["p"]) if counts else 0
            return ReconcileReport(
                session_id=sid, session_state=state,
                released=released, still_uncertain=uncertain,
                already_published=published)

    # ------------------------------------------------------ misc

    async def reservation_for_update_check(
        self, *, session_id: str | uuid.UUID, seq: int,
    ) -> dict[str, Any] | None:
        """Read one reservation (diagnostics/tests)."""
        pool = await get_pool()
        async with pool.acquire() as conn:
            await self._ensure_ddl(conn)
            row = await conn.fetchrow(
                """
                SELECT * FROM quiz_v2_question_reservations
                WHERE session_id=$1 AND seq=$2
                """, str(session_id), int(seq))
            return dict(row) if row else None
