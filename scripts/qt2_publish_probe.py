"""QT2 T1–T4 publish-only media probes (TargetedE2E revision).

Publishes the REAL QUESTION-phase RenderPlans of the freshly prepared
TargetedE2E revision (quiz_v2_revisions id=6, pack qt2targetede2e)
to the dedicated probe channel through the production renderer —
``QuizTimeRenderer.publish_phase`` + ``_PlanMediaResolver`` +
``AssetResolver`` over the durable composition manifest. No game
session, no scoring, publish-only.

Verifies per sent message:
  - attachment filenames / MIME types / sizes / duration / proxy
  - CV2 vs classic payload (publication.plan payload identity)
  - expected composition count (4 MP4 compositions)

Run on Railway:
    cat scripts/qt2_publish_probe.py | railway ssh -- \
        sh -c 'cat > /tmp/qt2_publish_probe.py'
    railway ssh -- sh -c 'cd /app && PYTHONPATH=/app \
        DISCORD_TOKEN=$DISCORD_TOKEN \
        python /tmp/qt2_publish_probe.py'
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, "/app")

import discord  # noqa: E402

GUILD_ID = 1568311292329074798
CHANNEL_ID = int(os.environ.get(
    "PROBE_CHANNEL_ID", "1578759950673518732"))
REVISION_ID = int(os.environ.get("PROBE_REVISION_ID", "6"))
TOKEN = os.environ["DISCORD_TOKEN"]


async def main() -> int:
    from config import DATA_DIR
    from services.quiz_time.v2 import assets as A
    from services.quiz_time.v2 import contracts as C
    from services.quiz_time.v2 import render as R
    from services.quiz_time.v2 import session as S
    from services.quiz_time.v2.host import _PlanMediaResolver
    from storage.quiz_time_v2_store import QuizTimeV2Store

    store = QuizTimeV2Store()
    rev = await store.get_revision(REVISION_ID)
    if rev is None:
        print(f"FATAL: revision {REVISION_ID} not found")
        return 2
    print(f"revision {REVISION_ID} pack_id={rev.get('pack_id')} "
          f"rev={rev.get('revision')}")

    ir_raw = rev.get("ir") or {}
    pkg = C.ir_package_from_dict(ir_raw)
    manifest = [C.AssetManifestEntry.from_dict(a)
                for a in (rev.get("asset_manifest") or [])]
    comp_entries = [e for e in manifest
                    if (e.extra or {}).get("qt2_comp")]
    print(f"manifest={len(manifest)} compositions={len(comp_entries)}")

    asset_root = Path(DATA_DIR) / "quiz_time_v2"
    asset_store = A.AssetStore(asset_root)
    comp_groups, comps = A.compositions_from_entries(
        asset_store, manifest)
    print(f"composition_groups={len(comp_groups)} "
          f"compositions={len(comps)}")
    for ck, comp in comps.items():
        print(f"  comp {ck}: kind={getattr(comp,'kind','?')} "
              f"members={len(getattr(comp,'member_keys',()) or ())}")

    resolver = A.AssetResolver(
        asset_store, manifest,
        compositions=comps, composition_groups=comp_groups)
    media = _PlanMediaResolver(resolver, comp_groups, comps)
    renderer = R.QuizTimeRenderer()

    client = discord.Client(intents=discord.Intents.none())
    await client.login(TOKEN)
    channel = await client.fetch_channel(CHANNEL_ID)
    print(f"probe channel: #{channel.name} ({channel.id})")

    questions = [q for q in pkg.iter_questions()]
    print(f"questions: {len(questions)}")
    report = {"revision_id": REVISION_ID, "questions": [],
              "errors": []}
    sent_ids: list[int] = []
    try:
        for qi, q in enumerate(questions, 1):
            qkey = q.question_key
            has_comp = any(k[0] == qkey for k in comp_groups)
            # hint items (publish_after_ms) excluded like production
            ph = q.phase(C.PhaseKind.QUESTION)
            hint_idx = {i for i, it in enumerate(
                ph.items if ph else ())
                if getattr(it, "publish_after_ms", None) is not None}
            pub_q = S.public_question(q, hint_idx)
            entry = {"question_key": qkey, "has_comp": has_comp,
                     "steps": []}
            try:
                probe_plan = C.build_render_plan(
                    pub_q, C.PhaseKind.QUESTION, step_index=0,
                    merged=True,
                    idempotency_key=f"qt2probe-t-{REVISION_ID}-{qi}")
                nsteps = probe_plan.steps_total
            except Exception as e:
                entry["error"] = f"plan: {type(e).__name__} {e}"
                report["questions"].append(entry)
                continue
            for step in range(nsteps):
                try:
                    plan = C.build_render_plan(
                        pub_q, C.PhaseKind.QUESTION,
                        step_index=step, merged=True,
                        idempotency_key=(
                            f"qt2probe-t-{REVISION_ID}-{qi}-s{step}"))
                    media_map = await media.resolve_for_items(plan)
                    ctx = R.RenderContext(
                        question_number=qi, total_questions=len(questions),
                        theme_name=str(getattr(q, "theme_name", "") or ""),
                        generation=1,
                        idempotency_key=plan.idempotency_key)
                    pub = await renderer.publish_phase(
                        channel, plan, context=ctx,
                        media=media_map if media_map else None)
                    msgs = list(getattr(pub, "messages", ()) or ())
                    payload = getattr(
                        getattr(pub, "plan", None), "payload_kind",
                        None) or "?"
                    step_rec = {"step": step, "payload": payload,
                                "messages": []}
                    for m in msgs:
                        mid = int(getattr(m, "id", 0) or 0)
                        if mid:
                            sent_ids.append(mid)
                        atts = [{
                            "filename": a.filename,
                            "content_type": a.content_type,
                            "size": a.size,
                            "width": getattr(a, "width", None),
                            "height": getattr(a, "height", None),
                            "duration": getattr(a, "duration", None),
                            "proxy": bool(getattr(a, "proxy_url", None)),
                        } for a in getattr(m, "attachments", ())]
                        step_rec["messages"].append({
                            "id": mid,
                            "flags": getattr(getattr(m, "flags", 0), "value", 0) or 0,
                            "components": len(getattr(
                                m, "components", ()) or ()),
                            "attachments": atts})
                    entry["steps"].append(step_rec)
                    print(f"q{qi} {qkey} step{step}: payload={payload} "
                          f"msgs={len(msgs)}")
                except Exception as e:
                    entry["steps"].append(
                        {"step": step,
                         "error": f"{type(e).__name__}: {e}"})
                    print(f"q{qi} {qkey} step{step}: FAIL "
                          f"{type(e).__name__}: {e}")
            report["questions"].append(entry)
            await asyncio.sleep(0.6)   # gentle rate-limit margin
    finally:
        # fresh fetch: verify persisted attachment metadata
        verified = []
        for mid in sent_ids:
            try:
                m = await channel.fetch_message(mid)
                verified.append({
                    "id": mid,
                    "attachments": [{
                        "filename": a.filename,
                        "content_type": a.content_type,
                        "size": a.size,
                        "duration": getattr(a, "duration", None),
                        "proxy": bool(getattr(a, "proxy_url", None)),
                    } for a in m.attachments],
                    "components": len(getattr(m, "components", ()) or ()),
                })
            except Exception as e:
                verified.append({"id": mid,
                                 "error": f"{type(e).__name__}: {e}"})
        report["verified_messages"] = verified
        report["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                     time.gmtime())
        print("=== REPORT ===")
        print(json.dumps(report, ensure_ascii=False, indent=1))
        await client.close()
        await client.http.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
