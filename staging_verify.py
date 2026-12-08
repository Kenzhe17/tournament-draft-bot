# Staging verification: category/collection selection + exclusion.
# Read-only w.r.t. sessions (load_revision_plan only, no start()).
import asyncio, json, os, uuid
from collections import Counter

GID = 1568311292329074798


async def main():
    from services.quiz_time.v2.host import QuizTimeV2Host
    from services.quiz_time.v2 import session as S
    from services.quiz_time.v2 import selection_flow as SF
    from storage.quiz_time_v2_store import QuizTimeV2Store
    from storage.quiz_time_store import quiz_time_store
    from storage import activity_exclusion as ax
    from services.quiz_categories import (
        pack_tags_of, question_categories, collection_texts, _norm)
    from services.quiz_library import flatten_ir_questions
    import asyncpg

    out = {}
    host = QuizTimeV2Host(resolve_channel=lambda g, c: None)
    v2s = QuizTimeV2Store()
    packs = await quiz_time_store.list_packs(GID)
    approved = [p for p in packs if p["status"] == "approved"]
    pids = [int(p["id"]) for p in approved]
    out["approved_packs"] = [[p["id"], p["name"][:40]] for p in approved]

    truth = {}
    texts = {}
    for pid in pids:
        rev = await v2s.latest_revision(pid)
        if not rev:
            continue
        ir = rev.get("ir") or {}
        tags = pack_tags_of(ir)
        for f in flatten_ir_questions(ir):
            c = question_categories(f, tags)
            truth[f["question_key"]] = c["cats"]
            texts[f["question_key"]] = str(f.get("text") or "")
    out["classified_questions"] = len(truth)
    out["pool_sizes"] = {s: sum(1 for v in truth.values() if s in v)
                         for s in ("anime", "memes", "games", "mobile",
                                   "music", "kz", "movies")}

    cfg = S.V2SessionConfig()

    async def plan_for(**kw):
        return await host.load_revision_plan(
            pack_ids=pids, count=kw.pop("count", 30),
            topic_filter=[], config=cfg, **kw)

    # 1. all categories (default random pool)
    plan, _, _, _ = await plan_for()
    out["all_count"] = len(plan.questions)
    out["all_usable"] = sum(1 for q in plan.questions if getattr(q,'usable',True))

    # 2. single-category runs
    catres = {}
    for slug in ("anime", "memes", "games", "mobile", "music",
                 "kz", "movies"):
        plan, _, _, _ = await plan_for(categories=[slug])
        ks = [q.question.question_key for q in plan.questions]
        bad = [k for k in ks if slug not in truth.get(k, set())]
        catres[slug] = {"selected": len(ks), "violations": len(bad)}
    out["categories"] = catres

    # 3. mixed categories via selection ctx (staging seeded mode)
    sel_cfg = SF.SelectionConfig.from_env()
    out["selection_cfg"] = (sel_cfg.mode if sel_cfg else None)
    if sel_cfg is not None:
        sel_ctx = {"config": sel_cfg, "guild_id": GID,
                   "session_id": str(uuid.uuid4()), "out": {}}
        plan, _, _, _ = await plan_for(
            categories=["anime", "memes", "games"], selection=sel_ctx)
        rep = ((sel_ctx.get("out") or {}).get("selection_report") or {})
        qk2cats = {q.question.question_key: truth.get(q.question.question_key, set())
                   for q in plan.questions}
        # proxy group: strongest selected category by name order
        order = ["anime", "memes", "games", "mobile", "music",
                 "kz", "movies"]
        dist = Counter()
        for cats in qk2cats.values():
            hit = [s for s in order if s in cats]
            dist[hit[0] if hit else "?"] += 1
        out["mixed"] = {"n": len(plan.questions),
                        "counts": rep.get("counts"),
                        "dist": dict(dist)}

    # 4. collections fixture: review rows matching real question texts
    conn = await asyncpg.connect(os.environ["DATABASE_URL"])
    try:
        from storage.quiz_review_store import quiz_review_store
        await quiz_review_store._ensure_ddl(conn)
        # take up to 6 distinct texts from anime pool
        picks = []
        seen_t = set()
        for k, cats in truth.items():
            if "anime" in cats:
                t = _norm(texts.get(k, ""))
                if len(t) >= 8 and t not in seen_t:
                    seen_t.add(t)
                    picks.append((k, texts[k]))
                if len(picks) >= 6:
                    break
        prid = await conn.fetchval(
            "INSERT INTO quiz_review_packs (guild_id, content_ref,"
            " pack_key, name, source_kind) VALUES ($1,'stg:e2e',"
            " 'stg-e2e','E2E staging fixture','ext')"
            " ON CONFLICT (guild_id, content_ref) DO UPDATE SET"
            " name=EXCLUDED.name RETURNING id", GID)
        qids = []
        for i, (k, t) in enumerate(picks):
            r = await conn.fetchrow(
                "INSERT INTO quiz_review_questions (guild_id,"
                " pack_row_id, content_ref, question_key, text,"
                " payload, playable, has_media) VALUES"
                " ($1,$2,'stg:e2e',$3,$4,$5::jsonb,true,true)"
                " ON CONFLICT (guild_id, content_ref, question_key)"
                " DO UPDATE SET text=EXCLUDED.text,"
                " payload=EXCLUDED.payload RETURNING id",
                GID, prid, f"e2e#{i}", t,
                json.dumps({"text": t}))
            qids.append(r["id"])
        col = await conn.fetchrow(
            "INSERT INTO quiz_review_collections (guild_id, name,"
            " slug) VALUES ($1,'E2E-Anime','e2e-anime')"
            " ON CONFLICT (guild_id, slug) DO UPDATE SET name=EXCLUDED.name"
            " RETURNING id", GID)
        cid = col["id"]
        for qid in qids:
            await conn.execute(
                "INSERT INTO quiz_review_collection_items"
                " (collection_id, question_id) VALUES ($1,$2)"
                " ON CONFLICT DO NOTHING", cid, qid)
        await conn.execute(
            "DELETE FROM quiz_review_collection_items WHERE"
            " collection_id=$1 AND question_id <> ALL($2)", cid, qids)
        texts_set = await collection_texts(
            guild_id=GID, collection_names=["e2e-anime"])
        out["collection"] = {"fixture_questions": len(qids),
                             "texts": len(texts_set)}
        plan, _, _, _ = await plan_for(collection_texts=texts_set)
        ks = [q.question.question_key for q in plan.questions]
        out["collection"]["selected"] = len(ks)
        out["collection"]["all_matched"] = all(
            _norm(texts.get(k, "")) in texts_set for k in ks)
        # negative: unknown collection name -> empty texts -> caller
        # must fail closed (start() raises collection_pool_empty)
        empty = await collection_texts(
            guild_id=GID, collection_names=["no-such-collection"])
        out["collection"]["unknown_empty"] = len(empty) == 0
    finally:
        await conn.close()

    # 5. mutual exclusion probes (read-only + one cancelled event)
    conn2 = await asyncpg.connect(os.environ["DATABASE_URL"])
    try:
        out["exclusion"] = {
            "active_quiz": await ax.active_quiz(conn2, GID),
            "active_event": await ax.active_event(conn2, GID),
            "busy_reason": await ax.guild_busy_reason(GID),
        }
        # transient event row -> detection -> immediate cancel
        from storage.event_store import event_store
        row = await event_store.create(
            "stge2e01", GID, 1, "speed", {"kind": "coins"}, {},
            __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc)
            + __import__("datetime").timedelta(minutes=5))
        out["exclusion"]["event_created"] = row is not None
        out["exclusion"]["active_event_after"] = await ax.active_event(
            conn2, GID)
        await event_store.finish("stge2e01", "cancelled",
                                 {"reason": "e2e"})
        out["exclusion"]["active_event_final"] = await ax.active_event(
            conn2, GID)
    finally:
        await conn2.close()

    print("RESULT_JSON=" + json.dumps(out, ensure_ascii=False,
                                      default=str))


asyncio.run(main())
