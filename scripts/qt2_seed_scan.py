import asyncio, json, os, sys
sys.path.insert(0,'/app')
import asyncpg
from services.quiz_time.v2.selection import repository as R, core as SC
from services.quiz_time.v2 import contracts as C

GUILD_ID = 1568311292329074798

async def main():
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"])
    async with pool.acquire() as conn:
        revs = await conn.fetch(
            "SELECT id, pack_id, ir FROM quiz_v2_revisions WHERE pack_id IN (1,6)")
    ans={}
    for rev in revs:
        ir = rev["ir"] if isinstance(rev["ir"],dict) else json.loads(rev["ir"])
        for rd in ir.get("rounds") or []:
            for th in rd.get("themes") or []:
                for q in th.get("questions") or []:
                    k=q.get("question_key")
                    try:
                        spec=C.AnswerSpec.from_dict(q.get("answer") or {})
                    except Exception:
                        spec=None
                    a = getattr(spec,'aliases',None) or list(getattr(spec,'composite',None) or [])
                    ans[k]=(str(a)[:70], spec.kind.value if spec else "?")
    from storage.quiz_time_v2_store import QuizTimeV2Store
    from storage.quiz_time_store import quiz_time_store
    vs = QuizTimeV2Store()
    cands = await R.load_candidates(guild_id=GUILD_ID, pack_ids=[1,6],
                                    v2store=vs, quiz_store=quiz_time_store)
    print("pool:", len(cands.candidates) if hasattr(cands,'candidates') else type(cands))
    clist = cands.candidates if hasattr(cands,'candidates') else list(cands)
    for seed in range(1,41):
        pol = SC.SelectionPolicy(mode="seeded", seed=seed, count=8)
        try:
            res = SC.select(clist, policy=pol, guild_id=GUILD_ID,
                            plan_id=f"scan-{seed}")
        except Exception as e:
            print(seed,"ERR",e); continue
        items = getattr(res,'items',None) or getattr(res,'plan',None) and res.plan.items or []
        keys=[getattr(it,'question_key',None) for it in items]
        desc=[f"{k}:{ans.get(k,('?','?'))[0][:40]}" for k in keys]
        # risk score: punct/digit/composite
        risk=sum(1 for k in keys if any(ch in ans.get(k,('',))[0] for ch in ".:/-+#&"))
        print(f"seed={seed} n={len(keys)} risk={risk} :: " + " | ".join(desc))
asyncio.run(main())
