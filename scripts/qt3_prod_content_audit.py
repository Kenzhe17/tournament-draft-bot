"""Read-only production content audit for Quiz Time V2.

Connects to the prod DB (DATABASE_URL — e.g. via
``railway connect --tunnel-only``), loads every V2 revision and
reports, per category and per voting topic:

    total | playable | history_blocked | reserved | available

Definitions mirror the selection pipeline exactly:
- playable      — ``admission_report`` verdict (prepared_dir=None:
                  composition-file integrity is NOT re-verified;
                  manifest status is trusted — same inputs the host
                  uses before the asset gate);
- history_blocked — fingerprint published to this guild inside the
                  rolling 30-day window (``quiz_v2_question_history``);
- reserved      — fingerprint held by an ACTIVE reservation
                  (``quiz_v2_question_reservations`` state in
                  reserved/publishing/uncertain);
- available     — playable AND not history_blocked AND not reserved.

Taxonomy uses the SAME functions as custom selection
(``quiz_categories.question_categories``/``pack_tags_of`` over
``flatten_ir_questions``) AND the voting-topic classifier
(``quiz_taxonomy.taxonomy_for_question_ir``) — the audit therefore
shows both lenses side by side.

Run:
    DATABASE_URL=postgresql://... python scripts/qt3_prod_content_audit.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import asyncpg  # noqa: E402

from services.quiz_time.v2 import contracts as C  # noqa: E402
from services.quiz_time.v2 import preflight as PF  # noqa: E402
from services.quiz_time.v2.selection import fingerprint as _FP  # noqa: E402
from services.quiz_time.v2.selection.core import (  # noqa: E402
    DEFAULT_HISTORY_DAYS)
from services.quiz_taxonomy import (  # noqa: E402
    TOPICS, taxonomy_for_question_ir, topic_label)

ACTIVE_RESV_STATES = ("reserved", "publishing", "uncertain")


def _bump(bucket: dict, key: str, playable: bool, hist: bool,
          resv: bool) -> None:
    b = bucket[key]
    b["total"] += 1
    b["playable"] += int(playable)
    b["history_blocked"] += int(hist)
    b["reserved"] += int(resv)
    b["available"] += int(playable and not hist and not resv)


async def main() -> int:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("DATABASE_URL not set", file=sys.stderr)
        return 2
    guild_id = int(os.environ.get("GUILD_ID", "0") or 0)
    conn = await asyncpg.connect(dsn)
    try:
        if not guild_id:
            guild_id = int(await conn.fetchval(
                "SELECT guild_id FROM quiz_packs "
                "WHERE status='approved' ORDER BY id LIMIT 1"))
        revs = await conn.fetch(
            "SELECT id, pack_id, revision, compat_status, ir,"
            " asset_manifest FROM quiz_v2_revisions"
            " ORDER BY pack_id, revision")
        # history + reservations for THIS guild
        hist_rows = await conn.fetch(
            """SELECT DISTINCT fingerprint_version, question_fingerprint
               FROM quiz_v2_question_history
               WHERE guild_id=$1
                 AND published_at > now() - ($2 || ' days')::interval""",
            guild_id, str(DEFAULT_HISTORY_DAYS))
        hist_keys = {(r["fingerprint_version"],
                      r["question_fingerprint"]) for r in hist_rows}
        resv_rows = await conn.fetch(
            """SELECT DISTINCT fingerprint_version, question_fingerprint
               FROM quiz_v2_question_reservations
               WHERE guild_id=$1 AND state = ANY($2::text[])""",
            guild_id, list(ACTIVE_RESV_STATES))
        resv_keys = {(r["fingerprint_version"],
                      r["question_fingerprint"]) for r in resv_rows}
    finally:
        await conn.close()

    from services.quiz_categories import (  # noqa: PLC0415
        pack_tags_of as _qpt,
        question_categories as _qcc,
        _norm as _qcn,
    )
    from services.quiz_library import (  # noqa: PLC0415
        flatten_ir_questions as _qflat)

    by_cat: dict[str, dict] = defaultdict(
        lambda: {"total": 0, "playable": 0, "history_blocked": 0,
                 "reserved": 0, "available": 0})
    by_topic: dict[str, dict] = defaultdict(
        lambda: {"total": 0, "playable": 0, "history_blocked": 0,
                 "reserved": 0, "available": 0})
    by_cat_topic: dict[tuple[str, str], dict] = defaultdict(
        lambda: {"total": 0, "playable": 0, "history_blocked": 0,
                 "reserved": 0, "available": 0})
    per_rev: list[dict] = []
    unclassified = 0

    for rev in revs:
        ir_raw = rev["ir"] if isinstance(rev["ir"], dict) \
            else json.loads(rev["ir"])
        am_raw = rev["asset_manifest"]
        if isinstance(am_raw, str):
            am_raw = json.loads(am_raw)
        manifest = [C.AssetManifestEntry.from_dict(a)
                    for a in (am_raw or [])]
        amap = {e.key: e for e in manifest}
        try:
            pkg = C.ir_package_from_dict(ir_raw)
        except Exception as e:  # noqa: BLE001
            per_rev.append({"revision_id": rev["id"],
                            "error": f"ir_parse:{type(e).__name__}"})
            continue
        try:
            adm = PF.admission_report(
                pkg, manifest, revision_id=int(rev["id"]),
                config=None, prepared_dir=None)
        except Exception as e:  # noqa: BLE001
            per_rev.append({"revision_id": rev["id"],
                            "error": f"admission:{type(e).__name__}"})
            continue
        playable_keys = {v.question_key for v in adm.questions
                         if v.playable}
        ptag = _qpt(ir_raw)
        qcat: dict[str, tuple] = {}
        for f in _qflat(ir_raw):
            c = _qcc(f, ptag)
            qcat[f["question_key"]] = (
                set(c["cats"]), _qcn(str(f.get("text") or "")),
                c.get("primary"))
        rev_stat = {"revision_id": rev["id"], "pack_id": rev["pack_id"],
                    "revision": rev["revision"],
                    "compat_status": str(rev["compat_status"]),
                    "total": 0, "playable": 0, "available": 0}
        for q in pkg.iter_questions():
            qk = q.question_key
            playable = qk in playable_keys
            fp = _FP.fingerprint_question(q, amap)
            fpk = (_FP.FINGERPRINT_VERSION, fp)
            hist = fpk in hist_keys
            resv = fpk in resv_keys
            avail = playable and not hist and not resv
            rev_stat["total"] += 1
            rev_stat["playable"] += int(playable)
            rev_stat["available"] += int(avail)

            ci = qcat.get(qk, (set(), "", None))
            cat_cats = set(ci[0])
            cat_primary = ci[2] or (sorted(cat_cats)[0]
                                    if cat_cats else "unclassified")
            if not cat_cats and not ci[2]:
                unclassified += 1
            tax = taxonomy_for_question_ir(
                q, assets=amap, pack_tags=ptag)
            topic = tax.get("primary_topic") or "(no_topic)"
            cat = tax.get("primary_category") or cat_primary \
                or "unclassified"
            _bump(by_cat, cat, playable, hist, resv)
            _bump(by_topic, topic, playable, hist, resv)
            _bump(by_cat_topic, (cat, topic), playable, hist, resv)
        per_rev.append(rev_stat)

    out = {
        "guild_id": guild_id,
        "history_days": DEFAULT_HISTORY_DAYS,
        "active_reservation_states": list(ACTIVE_RESV_STATES),
        "history_keys": len(hist_keys),
        "reservation_keys": len(resv_keys),
        "revisions": per_rev,
        "unclassified_questions": unclassified,
        "by_category": {k: dict(v) for k, v in
                        sorted(by_cat.items())},
        "by_topic": {k: {**v,
                         "label": topic_label(k)}
                     for k, v in sorted(by_topic.items())},
        "by_category_topic": {f"{c}/{t}": dict(v)
                              for (c, t), v in
                              sorted(by_cat_topic.items())},
        "topic_catalog": {slug: {"name": d["name"],
                                 "category": d["category"]}
                          for slug, d in TOPICS.items()},
    }
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
