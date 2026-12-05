"""Candidate pool assembly — read-only (Agent 09, hardened).

Composes EXISTING seams without modifying them:

- ``QuizTimeV2Store.latest_revision/get_revision`` — immutable
  revision pins (same as ``host.load_revision_plan``), WITH
  explicit ``revision.pack_id == requested pack_id`` validation
  (P0.1: no revision substitution across packs);
- ``preflight.admission_report`` — canonical playable gate;
- ``quiz_time_store.get_pack`` — guild scope + approved status
  (V1 ``candidate_questions`` contract: ``guild_id IS NULL`` =
  globally shared pack, explicitly supported by the existing
  application contract);
- ``AssetManifestEntry.sha256`` — revision-scoped media content
  digests for fingerprints.

Asset identities are REVISION-SCOPED: ``CandidatePool.assets`` is
``{revision_id: {asset_key: entry}}``, never a flat cross-pack map
(asset_key is only unique inside its revision).

Returns ``CandidatePool`` — identity fields only, never answers
or content. Preview-safe: performs NO writes and NO schema DDL.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from services.quiz_time.v2 import automod as AM
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import preflight as PF
from services.quiz_time.v2.selection import core as SC
from services.quiz_time.v2.selection import fingerprint as FP


class PoolError(Exception):
    """Candidate pool cannot be assembled (missing revision etc.)."""


@dataclass(frozen=True)
class PackPoolReport:
    pack_id: int
    revision_id: int | None
    revision: int | None
    questions_total: int
    eligible: int
    unsupported: int
    error: str = ""


@dataclass(frozen=True)
class CandidatePool:
    candidates: tuple[SC.Candidate, ...]
    reports: tuple[PackPoolReport, ...] = ()
    # revision_id -> {asset_key: AssetManifestEntry} — scoped.
    assets: Mapping[int, Mapping[str, C.AssetManifestEntry]] = field(
        default_factory=dict)


def _topic_match(q: C.QuestionIR, topics: list[str]) -> bool:
    """Same contract as ``host._topic_match`` (substring, ci)."""
    if not topics:
        return True
    hay = " ".join(str(x) for x in (
        q.round_name or "", q.theme_name or "")).lower()
    return any(t.lower() in hay for t in topics)


def _filter_match(q: C.QuestionIR, filters: SC.SelectionFilters
                  ) -> bool:
    if filters.theme:
        want = {t.casefold() for t in filters.theme}
        if (q.theme_name or "").casefold() not in want:
            return False
    if filters.round_name:
        want = {t.casefold() for t in filters.round_name}
        if (q.round_name or "").casefold() not in want:
            return False
    # No collections exist yet — explicit empty, not silent.
    return not filters.collection


def _required_asset_keys(q: C.QuestionIR) -> set[str]:
    keys = set(q.media_asset_keys or ())
    for phase in q.phases:
        for it in phase.items:
            if it.asset_key:
                keys.add(it.asset_key)
    return keys


async def _check_pack_scope(store: Any, guild_id: int,
                            pack_id: int) -> tuple[bool, str]:
    """Approved + guild-scoped check via quiz_time_store.get_pack.

    Contract mirrors ``candidate_questions``: pack.status must be
    'approved'; pack.guild_id NULL (shared/global pack — existing
    application contract) or == guild_id.
    """
    pack = await store.get_pack(pack_id)
    if pack is None:
        return False, "pack_not_found"
    if str(pack.get("status") or "") != "approved":
        return False, "pack_not_approved"
    pg = pack.get("guild_id")
    if pg is not None and int(pg) != int(guild_id):
        return False, "pack_other_guild"
    return True, ""


async def _resolve_revision(v2store: Any, pack_id: int,
                            revision_ids: Mapping[int, int] | None
                            ) -> tuple[dict[str, Any] | None, str]:
    """Resolve the pinned revision for ``pack_id`` and PROVE the
    association ``revision.pack_id == pack_id``.

    Returns ``(revision_row, error)``. A revision_id supplied for a
    different pack (substitution/IDOR attempt) yields
    ``revision_pack_mismatch`` — the foreign revision's metadata is
    never exposed to the caller beyond the error code."""
    rid = (revision_ids or {}).get(pack_id)
    rev = (await v2store.get_revision(int(rid)) if rid
           else await v2store.latest_revision(pack_id))
    if rev is None:
        return None, "no_v2_revision"
    if int(rev.get("pack_id") or 0) != int(pack_id):
        return None, "revision_pack_mismatch"
    return rev, ""


async def load_candidates(
    *,
    guild_id: int,
    pack_ids: Iterable[int],
    revision_ids: Mapping[int, int] | None = None,
    topic_filter: Iterable[str] | None = None,
    filters: SC.SelectionFilters | None = None,
    config: Any = None,
    v2store: Any = None,
    quiz_store: Any = None,
    prepared_dir: Path | str | None = None,
    include_unsupported: bool = True,
) -> CandidatePool:
    """Assemble the candidate pool for one guild.

    Association enforced end-to-end (P0.1):
    ``guild -> approved+scoped pack -> pinned revision (pack_id
    proven) -> question -> revision-scoped assets``.

    ``v2store`` — ``QuizTimeV2Store`` (or compatible); lazily
    imported when None. ``quiz_store`` — ``QuizTimeStore`` for
    pack scope; lazily imported when None. ``prepared_dir`` —
    admission asset probe dir (same as host usage); optional.

    Every candidate carries ``(pack_id, revision_id)`` pin — the
    revision resolved once here, never "latest at play time".
    """
    if v2store is None:
        from storage.quiz_time_v2_store import QuizTimeV2Store
        v2store = QuizTimeV2Store()
    if quiz_store is None:
        from storage.quiz_time_store import quiz_time_store
        quiz_store = quiz_time_store

    from services.quiz_time.v2 import session as S
    cfg = config or S.V2SessionConfig()
    topics = [t for t in (topic_filter or []) if t]
    flt = filters or SC.SelectionFilters()
    pdir = Path(prepared_dir) if prepared_dir else None

    candidates: list[SC.Candidate] = []
    reports: list[PackPoolReport] = []
    assets: dict[int, dict[str, C.AssetManifestEntry]] = {}

    for pid in [int(p) for p in pack_ids]:
        ok, why = await _check_pack_scope(quiz_store, guild_id, pid)
        if not ok:
            reports.append(PackPoolReport(
                pack_id=pid, revision_id=None, revision=None,
                questions_total=0, eligible=0, unsupported=0,
                error=why))
            continue
        rev, why = await _resolve_revision(v2store, pid, revision_ids)
        if rev is None:
            reports.append(PackPoolReport(
                pack_id=pid, revision_id=None, revision=None,
                questions_total=0, eligible=0, unsupported=0,
                error=why))
            continue
        ir_raw = rev.get("ir") or {}
        pkg = C.ir_package_from_dict(ir_raw)
        manifest = [C.AssetManifestEntry.from_dict(a)
                    for a in (rev.get("asset_manifest") or [])]
        rev_id = int(rev.get("id") or 0)
        amap = {e.key: e for e in manifest}
        assets[rev_id] = dict(amap)

        adm = PF.admission_report(
            pkg, manifest, revision_id=rev_id, config=cfg,
            prepared_dir=pdir)
        verdicts = {v.question_key: v for v in adm.questions}

        total = eligible_n = unsup_n = 0
        for q in pkg.iter_questions():
            total += 1
            if not _topic_match(q, topics) or not _filter_match(q, flt):
                # Filtered out BEFORE counting unsupported: scope
                # filters narrow the pool, they don't mark defects.
                continue
            verdict = verdicts.get(q.question_key)
            playable = bool(verdict is not None and verdict.playable)
            unsupported_reason = None if playable else (
                (verdict.status if verdict is not None else "pending")
                if verdict is not None else "pending")
            # Asset readiness: every required key must be a stored
            # manifest entry of THIS revision — canonical
            # asset_not_ready gate. Assets stay revision-scoped.
            if playable:
                for key in _required_asset_keys(q):
                    entry = amap.get(key)
                    if entry is None or \
                            entry.status != C.AssetStatus.STORED:
                        playable = False
                        unsupported_reason = C.R_ASSET_NOT_READY
                        break
            # AutoMod coverage gate (P0 answer-coverage integrity): a
            # playable question whose accepted answers cannot ALL be
            # hidden by Discord-safe regex within rule budgets is
            # excluded here — same fail-closed contract the runtime
            # gate enforces — and the reason surfaces via
            # Candidate.unsupported_reason -> selection rejections ->
            # Quiz Library preview.
            if playable:
                spec = getattr(q, "answer", None)
                if spec is not None and getattr(
                        spec, "kind", None) in C.PLAYABLE_ANSWER_KINDS:
                    try:
                        AM.require_coverage(
                            spec, question_key=q.question_key)
                    except C.PreflightFailed as exc:
                        playable = False
                        unsupported_reason = (
                            f"automod_uncoverable:{exc}")
                    except Exception:  # noqa: BLE001 — fail closed
                        playable = False
                        unsupported_reason = (
                            "automod_uncoverable:coverage_error")
            if not playable and not include_unsupported:
                unsup_n += 1
                continue
            fp = FP.fingerprint_question(q, amap)
            candidates.append(SC.Candidate(
                question_key=q.question_key,
                pack_id=pid, revision_id=rev_id,
                ordinal=int(q.ordinal or 0),
                theme_name=q.theme_name or "",
                round_name=q.round_name or "",
                fingerprint=fp,
                fingerprint_version=FP.FINGERPRINT_VERSION,
                source_index=int(q.ordinal or 0),
                unsupported_reason=unsupported_reason))
            if playable:
                eligible_n += 1
            else:
                unsup_n += 1
        reports.append(PackPoolReport(
            pack_id=pid, revision_id=rev_id,
            revision=int(rev.get("revision") or 0),
            questions_total=total, eligible=eligible_n,
            unsupported=unsup_n))

    # source_index: deterministic intra-revision order = ordinal
    # (already), but stable across packs via (pack_id, revision_id,
    # ordinal, question_key) at select() time.
    return CandidatePool(
        candidates=tuple(candidates), reports=tuple(reports),
        assets=assets)
