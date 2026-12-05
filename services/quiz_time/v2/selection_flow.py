"""Agent 00 runtime wiring for Agent 09 selection & history.

FEATURE-FLAGGED: ``QT2_SELECTION_MODE`` env — ``off`` (default,
legacy sequential ``admitted[:count]`` untouched) | ``sequential``
| ``random`` | ``seeded``. ``QT2_SELECTION_SEED`` (seeded only),
``QT2_SELECTION_HISTORY_DAYS`` (default 30),
``QT2_SELECTION_HISTORY_OVERRIDE`` (``1``/``true`` — explicit
history bypass for E2E fixtures; reservations still block).

Lifecycle per session:

- start: ``load_candidates``-equivalent pool (built inside
  ``host.load_revision_plan`` from the SAME admission verdicts) →
  ``core.select`` → ``reserve_plan`` (all-or-nothing, per-guild
  advisory lock) → questions ordered by frozen ``SelectionItem.seq``.
- publish: QUESTION-phase steps only —
  ``record_publish_intent`` (CAS reserved→publishing,
  publish_ref = durable publish_events idempotency_key) before send;
  ``confirm_publication`` after durable 'published' receipt;
  ``mark_uncertain`` on ambiguous outcome.
- end/cancel/crash: ``release_plan`` frees 'reserved' rows;
  ``reconcile_session_reservations`` keeps publishing/uncertain
  blocked pending evidence-based ``resolve_uncertain``.

Residual atomicity note: v2store publish-event writes and selection
writes run as sequential durable transactions (each step commits
before the next). A crash between publish-confirm and
selection-confirm leaves the reservation 'publishing' — fail-closed,
resolved via ``resolve_uncertain`` evidence, never silently released.
True single-transaction composition requires v2store ``*_tx``
variants (Agent 06 seam) — tracked as integration follow-up.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

from services.quiz_time.v2.selection import core as SC
from storage.quiz_time_v2_selection_store import (
    RESV_PUBLISHING,
    QuizTimeV2SelectionStore,
    ReservationConflict,
    ReservationItem,
    ReservationReceipt,
)

logger = logging.getLogger(__name__)

_ENV_MODE = "QT2_SELECTION_MODE"
_ENV_SEED = "QT2_SELECTION_SEED"
_ENV_HISTORY_DAYS = "QT2_SELECTION_HISTORY_DAYS"
_ENV_HISTORY_OVERRIDE = "QT2_SELECTION_HISTORY_OVERRIDE"

_MODES = frozenset({"sequential", "random", "seeded"})


@dataclass(frozen=True)
class SelectionConfig:
    """Resolved selection policy for one session start."""

    mode: str = "sequential"
    seed: int | str | None = None
    history_days: int = SC.DEFAULT_HISTORY_DAYS
    allow_history_override: bool = False
    lease_ttl_seconds: int = 300

    @classmethod
    def from_env(cls) -> SelectionConfig | None:
        """None → selection pipeline disabled (legacy path)."""
        mode = (os.environ.get(_ENV_MODE) or "off").strip().lower()
        if mode in ("", "off", "0", "false", "disabled"):
            return None
        if mode not in _MODES:
            raise SC.SelectionError(f"unknown_selection_mode:{mode}")
        seed_raw = (os.environ.get(_ENV_SEED) or "").strip()
        seed: int | str | None = None
        if seed_raw:
            try:
                seed = int(seed_raw)
            except ValueError:
                seed = seed_raw
        try:
            days = int(os.environ.get(_ENV_HISTORY_DAYS)
                       or SC.DEFAULT_HISTORY_DAYS)
        except ValueError:
            days = SC.DEFAULT_HISTORY_DAYS
        override = (os.environ.get(_ENV_HISTORY_OVERRIDE)
                    or "").strip().lower() in ("1", "true", "yes", "on")
        return cls(mode=mode, seed=seed, history_days=days,
                   allow_history_override=override)


def policy_from_config(cfg: SelectionConfig,
                       count: int) -> SC.SelectionPolicy:
    return SC.SelectionPolicy(
        mode=cfg.mode, count=int(count), seed=cfg.seed,
        history_days=int(cfg.history_days),
        allow_history_override=cfg.allow_history_override)


@dataclass
class SelectionRuntime:
    """Per-session selection context handed to the engine.

    ``items_by_seq`` maps QuestionPlan.seq (1-based) ->
    ReservationItem; ``fencing_token`` fences every transition.
    All methods are no-ops-safe only when ``enabled`` — callers
    check ``is not None`` before use.
    """

    session_id: str
    guild_id: int
    plan_id: str
    fencing_token: int
    receipt: ReservationReceipt
    items_by_seq: dict[int, ReservationItem]
    store: QuizTimeV2SelectionStore = field(
        default_factory=QuizTimeV2SelectionStore)
    history_days: int = SC.DEFAULT_HISTORY_DAYS
    allow_history_override: bool = False

    def reservation_for_seq(self, seq: int) -> ReservationItem | None:
        return self.items_by_seq.get(int(seq))

    # ------------------------------------------------ publish hooks

    async def intent(self, item: ReservationItem, *,
                     publish_ref: str) -> None:
        """CAS reserved->publishing + pin publish_ref (= durable
        publish_events idempotency_key). Called BEFORE Discord send,
        after the durable publish intent committed.

        Idempotent replay is permitted ONLY when the reservation is
        already ``publishing`` pinned to THIS ``publish_ref``
        (crash between intent-commit and send). ``released`` /
        ``uncertain`` / conflicting publish identities raise — the
        caller must never reach Discord send."""
        try:
            await self.store.record_publish_intent(
                reservation_id=None, session_id=self.session_id,
                seq=int(item.seq), fencing_token=self.fencing_token,
                publish_ref=publish_ref)
        except ReservationConflict as exc:
            if not str(exc).startswith("intent_requires_reserved:"):
                raise
            row = await self.store.reservation_for_update_check(
                session_id=self.session_id, seq=int(item.seq))
            if (row is None
                    or str(row.get("state") or "") != RESV_PUBLISHING
                    or str(row.get("publish_ref") or "")
                    != str(publish_ref)):
                raise
            logger.info(
                "qt2 selection intent replay session=%s seq=%s",
                self.session_id, item.seq)

    async def confirm(self, item: ReservationItem, *,
                      publish_ref: str,
                      publication_seq: int = 0) -> None:
        """reservation->published + history row after durable
        'published' receipt. Idempotent on replay."""
        await self.store.confirm_publication(
            session_id=self.session_id, seq=int(item.seq),
            fencing_token=self.fencing_token,
            publication_seq=int(publication_seq),
            publication_ref=publish_ref)

    async def mark_uncertain(self, item: ReservationItem, *,
                             reason: str) -> None:
        await self.store.mark_uncertain(
            session_id=self.session_id, seq=int(item.seq),
            fencing_token=self.fencing_token, reason=reason)

    # -------------------------------------------- shared-tx hooks
    # Agent 00 P0: compose with v2store publish journal inside ONE
    # conn.transaction() — Discord network stays outside.

    async def intent_tx(self, conn: Any, item: ReservationItem, *,
                        publish_ref: str) -> None:
        await self.store.record_publish_intent_tx(
            conn, reservation_id=None, session_id=self.session_id,
            seq=int(item.seq), fencing_token=self.fencing_token,
            publish_ref=publish_ref)

    async def confirm_tx(self, conn: Any, item: ReservationItem, *,
                         publish_ref: str,
                         publication_seq: int = 0) -> None:
        await self.store.confirm_publication_tx(
            conn, session_id=self.session_id, seq=int(item.seq),
            fencing_token=self.fencing_token,
            publication_seq=int(publication_seq),
            publication_ref=publish_ref)

    async def uncertain_tx(self, conn: Any, item: ReservationItem, *,
                           reason: str) -> None:
        await self.store.mark_uncertain_tx(
            conn, fencing_token=self.fencing_token,
            session_id=self.session_id, seq=int(item.seq),
            reason=reason)

    # ------------------------------------------------ session end

    async def recover(self) -> dict[str, int]:
        """Durable automatic recovery: resolve this session's
        ``publishing``/``uncertain`` reservations from actual
        ``quiz_v2_publish_events`` journal evidence via
        ``resolve_uncertain`` (which re-verifies event identity,
        visibility and fencing itself — fail-closed on mismatch).

        Outcome mapping from durable event state:
        - visible exposure (published/partial event or any published
          msg, incl. late receipts) and nothing in-flight →
          ``published``;
        - terminal unsent (cancelled, or failed with no exposure)
          → ``never_published`` → released;
        - anything else (intent/sending/unknown msgs) stays blocked.
        """
        from storage.quiz_time_v2_store import QuizTimeV2Store
        out = {"published": 0, "released": 0, "skipped": 0,
               "errors": 0}
        v2 = QuizTimeV2Store()
        for seq in sorted(self.items_by_seq):
            try:
                row = await self.store.reservation_for_update_check(
                    session_id=self.session_id, seq=seq)
            except Exception:  # noqa: BLE001 — recovery is
                # best-effort per row; failures stay blocked.
                out["errors"] += 1
                continue
            if row is None:
                continue
            state = str(row.get("state") or "")
            if state not in ("publishing", "uncertain"):
                continue
            ikey = str(row.get("publish_ref") or "")
            if not ikey:
                out["skipped"] += 1
                continue
            try:
                ev = await v2.publish_event(ikey)
            except Exception:  # noqa: BLE001 — recovery is
                # best-effort per row; failures stay blocked.
                out["errors"] += 1
                continue
            if ev is None:
                out["skipped"] += 1
                continue
            msgs = ev.get("messages") or []
            est = str(ev.get("state") or "")
            visible = est in ("published", "partial") or any(
                str(m.get("state")) == "published" for m in msgs)
            inflight = est in ("intent", "sending") or any(
                str(m.get("state")) in ("intent", "sending",
                                        "unknown")
                for m in msgs)
            try:
                if visible and not inflight:
                    await self.store.resolve_uncertain(
                        reservation_id=int(row["id"]),
                        fencing_token=self.fencing_token,
                        outcome="published",
                        evidence={"idempotency_key": ikey})
                    out["published"] += 1
                elif not visible and est in ("cancelled", "failed"):
                    await self.store.resolve_uncertain(
                        reservation_id=int(row["id"]),
                        fencing_token=self.fencing_token,
                        outcome="never_published",
                        evidence={"idempotency_key": ikey})
                    out["released"] += 1
                else:
                    out["skipped"] += 1
            except Exception:
                # lookup failure leaves reservation blocked.
                out["errors"] += 1
                logger.exception(
                    "qt2 selection recover resolve failed "
                    "session=%s seq=%s", self.session_id, seq)
        return out

    async def finalize(self, *, reason: str = "session_end"
                       ) -> dict[str, Any]:
        """Evidence-recover publishing/uncertain, release still-
        'reserved' rows + reconcile report."""
        out: dict[str, Any] = {}
        try:
            out["recovered"] = await self.recover()
        except Exception:
            logger.exception("qt2 selection recover failed "
                             "session=%s", self.session_id)
        try:
            out["released"] = await self.store.release_plan(
                session_id=self.session_id,
                fencing_token=self.fencing_token,
                plan_id=self.plan_id, reason=reason)
        except Exception:
            logger.exception("qt2 selection release_plan failed "
                             "session=%s", self.session_id)
            out["released"] = -1
        try:
            rep = await self.store.reconcile_session_reservations(
                self.session_id)
            out["reconcile"] = {
                "session_state": rep.session_state,
                "still_uncertain": rep.still_uncertain,
                "still_publishing": rep.still_publishing,
                "already_published": rep.already_published,
            }
        except Exception:
            logger.exception("qt2 selection reconcile failed "
                             "session=%s", self.session_id)
        return out


async def ensure_selection_schema() -> None:
    """Startup migration hook — explicit DDL activation only."""
    await QuizTimeV2SelectionStore().ensure_schema()


async def recover_session_reservations(session_id: str
                                       ) -> dict[str, int]:
    """Durable startup recovery — NO in-memory SelectionRuntime.

    Scans persisted ``publishing``/``uncertain`` reservations for
    ``session_id`` and resolves each from actual
    ``quiz_v2_publish_events`` journal evidence via
    ``resolve_uncertain`` (identity/fencing/visibility re-verified
    inside the store). Fencing token comes from the persisted
    reservation row — recovery acts as recorded plan owner.
    Ambiguous/in-flight outcomes stay blocked; nothing is released
    without evidence."""
    from storage.db import get_pool
    from storage.quiz_time_v2_store import QuizTimeV2Store
    out = {"published": 0, "released": 0, "skipped": 0,
           "errors": 0}
    sel = QuizTimeV2SelectionStore()
    v2 = QuizTimeV2Store()
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, seq, state, publish_ref, fencing_token
            FROM quiz_v2_question_reservations
            WHERE session_id=$1
              AND state IN ('publishing','uncertain')
            ORDER BY seq
            """, str(session_id))
    for r in rows:
        state = str(r["state"])
        ikey = str(r["publish_ref"] or "")
        if not ikey:
            out["skipped"] += 1
            continue
        try:
            ev = await v2.publish_event(ikey)
        except Exception:  # noqa: BLE001 — lookup failure keeps
            # the reservation blocked for the next sweep.
            out["errors"] += 1
            continue
        if ev is None:
            out["skipped"] += 1
            continue
        msgs = ev.get("messages") or []
        est = str(ev.get("state") or "")
        visible = est in ("published", "partial") or any(
            str(m.get("state")) == "published" for m in msgs)
        inflight = est in ("intent", "sending") or any(
            str(m.get("state")) in ("intent", "sending", "unknown")
            for m in msgs)
        try:
            if visible and not inflight:
                await sel.resolve_uncertain(
                    reservation_id=int(r["id"]),
                    fencing_token=int(r["fencing_token"]),
                    outcome="published",
                    evidence={"idempotency_key": ikey})
                out["published"] += 1
            elif not visible and est in ("cancelled", "failed"):
                await sel.resolve_uncertain(
                    reservation_id=int(r["id"]),
                    fencing_token=int(r["fencing_token"]),
                    outcome="never_published",
                    evidence={"idempotency_key": ikey})
                out["released"] += 1
            else:
                out["skipped"] += 1
        except Exception:
            # leaves the row blocked (fail-closed).
            out["errors"] += 1
            logger.exception(
                "qt2 startup recover resolve failed session=%s "
                "res=%s", session_id, r["id"])
    return out


def reservation_items(plan: SC.SelectionPlan
                      ) -> list[ReservationItem]:
    """SelectionPlan.items -> store ReservationItem DTOs."""
    return [
        ReservationItem(
            seq=int(it.seq), question_key=it.question_key,
            pack_id=int(it.pack_id), revision_id=int(it.revision_id),
            fingerprint=it.fingerprint,
            fingerprint_version=it.fingerprint_version,
            source_identity=dict(it.source_identity or {}))
        for it in plan.items]
