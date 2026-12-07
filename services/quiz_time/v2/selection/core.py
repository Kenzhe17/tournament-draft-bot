"""Deterministic selection core — Agent 09 (pure, no I/O).

Modes: ``random`` (eventual default), ``sequential`` (explicit
deterministic, E2E fixtures), ``seeded`` (reproducible ONLY on an
identical frozen candidate snapshot), ``manual`` (ordered key list,
future Game Builder).

Eligibility is composed by the caller (repository assembles
admission-filtered candidates); this module applies policy:
filters, history window, active reservations, intra-plan dedup,
strict counts, frozen snapshot.

Spec: ``docs/quiz-time-v2/selection/SELECTION_POLICY.md``.
"""
from __future__ import annotations

import hashlib
import json
import random
import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

SELECTION_ALGO_VERSION = "qt2-selection/1"
DEFAULT_HISTORY_DAYS = 30

_MODES = frozenset({"random", "sequential", "seeded", "manual"})


class SelectionError(Exception):
    """Invalid policy/request — never silently degraded."""


class StalePreview(SelectionError):
    """Recomputed snapshot digest differs from the previewed one —
    the eligibility context changed between preview and start."""


# ------------------------------------------------------------------ DTOs

@dataclass(frozen=True)
class Candidate:
    """One selectable question identity. ``unsupported_reason`` —
    canonical admission/R_* code when the question is NOT playable;
    such candidates are counted but never selected."""

    question_key: str
    pack_id: int
    revision_id: int
    ordinal: int
    theme_name: str = ""
    round_name: str = ""
    fingerprint: str = ""
    fingerprint_version: str = ""
    source_index: int = 0          # stable order within its revision
    unsupported_reason: str | None = None
    group: str = ""                 # category/collection bucket (optional)


@dataclass(frozen=True)
class HistoryHit:
    """Confirmed publication of a fingerprint inside the guild's
    rolling history window."""

    fingerprint: str
    fingerprint_version: str
    last_published_at: Any = None   # datetime|str — informational
    publish_count: int = 1


@dataclass(frozen=True)
class SelectionFilters:
    """Scope filters. ``collection`` is a future seam — keys only,
    no collections CRUD in this scope."""

    theme: tuple[str, ...] = ()
    round_name: tuple[str, ...] = ()
    pack_ids: tuple[int, ...] = ()
    collection: tuple[str, ...] = ()


@dataclass(frozen=True)
class SelectionPolicy:
    mode: str = "random"           # random|sequential|seeded|manual
    count: int = 30
    seed: int | str | None = None
    filters: SelectionFilters = field(default_factory=SelectionFilters)
    history_days: int = DEFAULT_HISTORY_DAYS
    allow_history_override: bool = False
    manual_keys: tuple[str, ...] = ()

    def validate(self) -> None:
        if self.mode not in _MODES:
            raise SelectionError(f"unknown_mode:{self.mode}")
        if self.mode == "seeded" and self.seed is None:
            raise SelectionError("seeded_mode_requires_seed")
        if self.mode != "seeded" and self.seed is not None:
            raise SelectionError("seed_requires_seeded_mode")
        if self.mode == "manual" and not self.manual_keys:
            raise SelectionError("manual_mode_requires_keys")
        if int(self.count) < 1:
            raise SelectionError(f"invalid_count:{self.count}")
        if int(self.history_days) < 1:
            raise SelectionError(f"invalid_history_days:{self.history_days}")


@dataclass(frozen=True)
class SelectionItem:
    """Public-safe plan element — identity fields only, no answers,
    no content. ``seq`` matches the future QuestionPlan.seq."""

    seq: int
    question_key: str
    pack_id: int
    revision_id: int
    ordinal: int
    fingerprint: str
    fingerprint_version: str
    theme_name: str
    round_name: str
    source_identity: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RejectedItem:
    """Candidate excluded by policy, with machine reason."""

    question_key: str
    fingerprint: str
    reason: str          # unsupported|blocked_history|
                         # blocked_reservation|duplicate|filtered_out
    detail: str = ""


@dataclass(frozen=True)
class SelectionCounts:
    requested: int
    eligible: int
    blocked_history: int
    blocked_reservation: int
    duplicate: int
    unsupported: int
    filtered_out: int
    selected: int
    shortage: int


@dataclass(frozen=True)
class CandidateSnapshot:
    """Frozen eligibility context. ``digest()`` covers candidates +
    policy + blocked-set digests: any change in pool/history/
    reservations/algo versions changes the digest → stale preview
    is detectable, never silently re-based."""

    algo_version: str
    fingerprint_version: str
    history_days: int
    allow_history_override: bool
    policy: dict[str, Any]
    candidates: tuple[dict[str, Any], ...]
    history_digest: str
    reservations_digest: str

    def canonical(self) -> dict[str, Any]:
        return {
            "algo": self.algo_version,
            "fpv": self.fingerprint_version,
            "hd": self.history_days,
            "oho": self.allow_history_override,
            "policy": self.policy,
            "candidates": list(self.candidates),
            "history": self.history_digest,
            "reservations": self.reservations_digest,
        }

    def digest(self) -> str:
        blob = json.dumps(self.canonical(), ensure_ascii=False,
                          separators=(",", ":"), sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SelectionPlan:
    plan_id: str
    guild_id: int
    mode: str
    seed: int | str | None
    count: int
    snapshot: CandidateSnapshot
    snapshot_digest: str
    items: tuple[SelectionItem, ...]

    def to_public_dict(self) -> dict[str, Any]:
        """Organizer-safe view: identities + counts context only."""
        return {
            "plan_id": self.plan_id,
            "mode": self.mode,
            "count": self.count,
            "snapshot_digest": self.snapshot_digest,
            "items": [
                {k: getattr(it, k) for k in (
                    "seq", "question_key", "pack_id", "revision_id",
                    "ordinal", "theme_name", "round_name")}
                for it in self.items],
        }


@dataclass(frozen=True)
class SelectionResult:
    plan: SelectionPlan
    counts: SelectionCounts
    rejections: tuple[RejectedItem, ...] = ()


# ------------------------------------------------------------- helpers


def stable_order(candidates: Iterable[Candidate]) -> list[Candidate]:
    """Canonical candidate order: (pack_id, revision_id, ordinal,
    question_key) — deterministic across processes/runs."""
    return sorted(
        candidates,
        key=lambda c: (int(c.pack_id), int(c.revision_id),
                       int(c.ordinal), c.question_key))


def _fp_key(c: Candidate) -> str:
    return f"{c.fingerprint_version or ''}:{c.fingerprint}"


def _policy_dict(policy: SelectionPolicy) -> dict[str, Any]:
    f = policy.filters
    return {
        "mode": policy.mode,
        "count": int(policy.count),
        "seed": (str(policy.seed) if policy.seed is not None else None),
        "theme": list(f.theme), "round_name": list(f.round_name),
        "pack_ids": list(f.pack_ids), "collection": list(f.collection),
        "manual_keys": list(policy.manual_keys),
    }


def _candidate_dict(c: Candidate) -> dict[str, Any]:
    return {
        "qk": c.question_key, "p": int(c.pack_id),
        "r": int(c.revision_id), "o": int(c.ordinal),
        "t": c.theme_name, "rn": c.round_name,
        "fp": c.fingerprint, "fpv": c.fingerprint_version,
        "si": int(c.source_index),
        "u": c.unsupported_reason or "",
    }


def _history_digest(history: Mapping[str, HistoryHit],
                    candidates: Sequence[Candidate]) -> str:
    """Digest of the eligibility-relevant part of history: hits that
    actually intersect this candidate pool (per fingerprint_version
    + fingerprint)."""
    pool_fps = {_fp_key(c) for c in candidates}
    relevant = sorted(
        f"{h.fingerprint_version}:{h.fingerprint}"
        for h in history.values() if f"{h.fingerprint_version}:"
        f"{h.fingerprint}" in pool_fps)
    return hashlib.sha256(
        "\n".join(relevant).encode("utf-8")).hexdigest()


def _reservations_digest(reservations: Iterable[str]) -> str:
    return hashlib.sha256(
        "\n".join(sorted(reservations)).encode("utf-8")).hexdigest()


def _matches_filters(c: Candidate, f: SelectionFilters) -> bool:
    if f.pack_ids and int(c.pack_id) not in {int(p) for p in f.pack_ids}:
        return False
    if f.theme:
        want = {t.casefold() for t in f.theme}
        if (c.theme_name or "").casefold() not in want:
            return False
    if f.round_name:
        want = {t.casefold() for t in f.round_name}
        if (c.round_name or "").casefold() not in want:
            return False
    # collection: no collections exist yet — non-empty filter matches
    # nothing (explicit empty result, not silent ignore).
    return not f.collection


def _to_item(seq: int, c: Candidate) -> SelectionItem:
    return SelectionItem(
        seq=seq, question_key=c.question_key, pack_id=int(c.pack_id),
        revision_id=int(c.revision_id), ordinal=int(c.ordinal),
        fingerprint=c.fingerprint,
        fingerprint_version=c.fingerprint_version,
        theme_name=c.theme_name, round_name=c.round_name,
        source_identity={
            "question_key": c.question_key,
            "pack_id": int(c.pack_id),
            "revision_id": int(c.revision_id),
            "ordinal": int(c.ordinal),
            "theme_name": c.theme_name,
            "round_name": c.round_name,
        })


# --------------------------------------------------------------- select


def select(
    candidates: Sequence[Candidate],
    *,
    policy: SelectionPolicy,
    guild_id: int,
    plan_id: str,
    history: Mapping[str, HistoryHit] | None = None,
    reservations: Iterable[str] | None = None,
    now_digest_salt: str | None = None,
    balance_groups: bool = False,
) -> SelectionResult:
    """Apply selection policy. ``history`` maps fp_key -> HistoryHit
    for hits inside the guild window; ``reservations`` — active
    reserved/uncertain fp_keys. Both are eligibility context and are
    folded into the snapshot digest.

    ``now_digest_salt`` — optional extra entropy folded ONLY into
    the plan_id/digest salt for non-seeded random (default: fresh
    secrets token → non-reproducible by design). Seeded mode ignores
    it (deterministic).
    """
    policy.validate()
    history = dict(history or {})
    # ``reservations`` items are composite fp_keys "version:fingerprint"
    # (same form produced by ``_fp_key`` for candidates).
    reserved = {str(r) for r in (reservations or ())}
    ordered = stable_order(candidates)

    # ---- eligibility pass -------------------------------------
    counts = {"requested": int(policy.count), "eligible": 0,
              "blocked_history": 0, "blocked_reservation": 0,
              "duplicate": 0, "unsupported": 0, "filtered_out": 0,
              "selected": 0, "shortage": 0}
    rejections: list[RejectedItem] = []
    eligible: list[Candidate] = []
    seen_in_pool: set[str] = set()

    for c in ordered:
        fk = _fp_key(c)
        if c.unsupported_reason:
            counts["unsupported"] += 1
            rejections.append(RejectedItem(
                c.question_key, c.fingerprint, "unsupported",
                c.unsupported_reason))
            continue
        if not _matches_filters(c, policy.filters):
            counts["filtered_out"] += 1
            rejections.append(RejectedItem(
                c.question_key, c.fingerprint, "filtered_out"))
            continue
        if fk in reserved:
            counts["blocked_reservation"] += 1
            rejections.append(RejectedItem(
                c.question_key, c.fingerprint, "blocked_reservation"))
            continue
        if (not policy.allow_history_override
                and fk in history):
            counts["blocked_history"] += 1
            rejections.append(RejectedItem(
                c.question_key, c.fingerprint, "blocked_history"))
            continue
        if fk in seen_in_pool:
            # Same content fingerprint reachable via another
            # pack/revision/question_key — count once per extra.
            counts["duplicate"] += 1
            rejections.append(RejectedItem(
                c.question_key, c.fingerprint, "duplicate"))
            continue
        seen_in_pool.add(fk)
        eligible.append(c)

    counts["eligible"] = len(eligible)

    # ---- mode selection ---------------------------------------
    if policy.mode == "manual":
        by_key = {c.question_key: c for c in eligible}
        chosen: list[Candidate] = []
        seen_keys: set[str] = set()
        seen_fps: set[str] = set()
        for key in policy.manual_keys:
            c = by_key.get(key)
            if c is None or key in seen_keys:
                counts["duplicate"] += 1 if key in seen_keys else 0
                rejections.append(RejectedItem(
                    key, "", "duplicate" if key in seen_keys
                    else "filtered_out",
                    "manual_key_not_eligible"))
                continue
            fk = _fp_key(c)
            if fk in seen_fps:
                counts["duplicate"] += 1
                rejections.append(RejectedItem(
                    key, c.fingerprint, "duplicate"))
                continue
            seen_keys.add(key)
            seen_fps.add(fk)
            chosen.append(c)
            if len(chosen) >= int(policy.count):
                break
    elif policy.mode == "sequential":
        chosen = eligible[: int(policy.count)]
    else:
        pool = list(eligible)
        if policy.mode == "seeded":
            rng = random.Random(
                f"{SELECTION_ALGO_VERSION}:{policy.seed}")
        else:
            rng = random.Random(
                secrets.token_bytes(32) if now_digest_salt is None
                else f"{SELECTION_ALGO_VERSION}:{now_digest_salt}")
        rng.shuffle(pool)
        if balance_groups:
            # Сбалансированное распределение по group (категориям):
            # round-robin по перемешанным внутри групп очередям —
            # большие категории не доминируют.
            groups: dict[str, list[Candidate]] = {}
            for c in pool:
                groups.setdefault(c.group or "_", []).append(c)
            queues = [groups[k] for k in sorted(groups)]
            chosen = []
            while queues and len(chosen) < int(policy.count):
                nxt = []
                for q in queues:
                    if q:
                        chosen.append(q.pop(0))
                        if len(chosen) >= int(policy.count):
                            break
                    if q:
                        nxt.append(q)
                queues = nxt
        else:
            chosen = pool[: int(policy.count)]

    # seq is 1-based plan position (matches QuestionPlan.seq).
    items = tuple(
        _to_item(i, c) for i, c in enumerate(chosen, start=1))
    counts["selected"] = len(items)
    counts["shortage"] = max(0, int(policy.count) - len(items))

    # ---- frozen snapshot --------------------------------------
    fp_versions = sorted({c.fingerprint_version for c in candidates})
    snapshot = CandidateSnapshot(
        algo_version=SELECTION_ALGO_VERSION,
        fingerprint_version=(fp_versions[0] if len(fp_versions) == 1
                             else "mixed:" + ",".join(fp_versions)),
        history_days=int(policy.history_days),
        allow_history_override=bool(policy.allow_history_override),
        policy=_policy_dict(policy),
        candidates=tuple(_candidate_dict(c) for c in ordered),
        history_digest=_history_digest(history, ordered),
        reservations_digest=_reservations_digest(reserved),
    )
    digest = snapshot.digest()
    plan = SelectionPlan(
        plan_id=plan_id, guild_id=int(guild_id), mode=policy.mode,
        seed=policy.seed, count=int(policy.count),
        snapshot=snapshot, snapshot_digest=digest, items=items)
    return SelectionResult(plan=plan, counts=SelectionCounts(**counts),
                           rejections=tuple(rejections))


def revalidate(
    result: SelectionResult,
    *,
    candidates: Sequence[Candidate],
    policy: SelectionPolicy,
    guild_id: int,
    history: Mapping[str, HistoryHit] | None = None,
    reservations: Iterable[str] | None = None,
) -> SelectionResult:
    """Re-run selection on start and compare snapshot digests.

    Raises ``StalePreview`` when the eligibility context changed
    (pool/history/reservations/policy) — caller must surface a
    stale-preview error, never silently substitute a different set.
    Identical digest → the returned plan is the SAME frozen set.
    """
    fresh = select(candidates, policy=policy, guild_id=guild_id,
                   plan_id=result.plan.plan_id, history=history,
                   reservations=reservations)
    if fresh.plan.snapshot_digest != result.plan.snapshot_digest:
        raise StalePreview(
            f"snapshot_digest:{result.plan.snapshot_digest}!="
            f"{fresh.plan.snapshot_digest}")
    return fresh
