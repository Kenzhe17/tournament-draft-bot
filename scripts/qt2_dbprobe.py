"""Ad-hoc DB probe for hopeful-purpose. Pipe via railway ssh:
    railway ssh ... -- python - MODE [args] < scripts/qt2_dbprobe.py
Modes: tables | session <uuid> | sql <query>
"""
import asyncio
import json
import sys

from storage.db import get_pool


async def main() -> None:
    pool = await get_pool()
    mode = sys.argv[1] if len(sys.argv) > 1 else "tables"
    async with pool.acquire() as c:
        if mode == "tables":
            rows = await c.fetch(
                "select table_name from information_schema.tables "
                "where table_name like 'quiz%' order by 1")
            print(json.dumps([r["table_name"] for r in rows]))
        elif mode == "session":
            sid = sys.argv[2]
            for t in ("quiz_sessions", "quiz_v2_playback",
                      "quiz_v2_publish_events",
                      "quiz_v2_publish_event_msgs", "quiz_answers",
                      "quiz_v2_answers", "quiz_v2_answer_events",
                      "quiz_rounds", "quiz_automod_state"):
                try:
                    rows = await c.fetch(
                        f"select * from {t} where session_id=$1 "
                        f"order by 1 limit 300", sid)
                    print(f"== {t}: {len(rows)} rows")
                    for r in rows[:80]:
                        d = dict(r)
                        for k, v in list(d.items()):
                            s = str(v)
                            if len(s) > 400:
                                d[k] = s[:400] + "..."
                        print(json.dumps(d, default=str,
                                         ensure_ascii=False))
                except Exception as e:
                    print(f"== {t}: ERR {type(e).__name__} {e}")
        elif mode == "sql":
            q = sys.argv[2]
            rows = await c.fetch(q)
            for r in rows:
                print(json.dumps(dict(r), default=str,
                                 ensure_ascii=False))


asyncio.run(main())
