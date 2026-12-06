"""QT2 staging acceptance — real host.start() games on hopeful-purpose.

Drives the ACTUAL V2Host.start -> V2SessionEngine.run path (same code
as the cog) against pack 6 (TargetedE2E) in the isolated quiz_probe
channel. Verifies selection reservations, publication history and
no-repeat fingerprints across consecutive + parallel games.

Usage (on Railway container):
    python scripts/qt2_acceptance_games.py --mode sequential
    python scripts/qt2_acceptance_games.py --mode parallel
    python scripts/qt2_acceptance_games.py --mode report   # DB only
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import discord

GUILD_ID = 1568311292329074798
CHANNEL_ID = 1578759950673518732          # quiz_probe (isolated)
PACK_IDS = [6]                            # qt2targetede2e
DATA = Path("/data")
ASSET_ROOT = DATA / "quiz_time_v2"  # matches QuizTimeV2Host default root


def _env(name: str, default: str = "") -> str:
    v = os.environ.get(name) or os.environ.get("DISCORD_TOKEN", "")
    if not v:
        raise SystemExit(f"missing env {name}")
    return v


async def _resolve_factory(client: discord.Client):
    guild = client.get_guild(GUILD_ID) or \
        await client.fetch_guild(GUILD_ID)

    async def resolve(gid: int, cid: int):
        ch = guild.get_channel(cid)
        if ch is None:
            ch = await guild.fetch_channel(cid)
        return ch
    return resolve


async def _db_report(session_ids: list[str]) -> dict:
    from storage.db import get_pool
    pool = await get_pool()
    out = {"sessions": {}}
    async with pool.acquire() as conn:
        for sid in session_ids:
            res = await conn.fetch(
                """SELECT seq, question_key, pack_id, revision_id,
                          state, publish_ref
                   FROM quiz_v2_question_reservations
                   WHERE session_id=$1 ORDER BY seq""", sid)
            hist = await conn.fetch(
                """SELECT question_key, fingerprint_version,
                          question_fingerprint, publication_seq
                   FROM quiz_v2_question_history
                   WHERE session_id=$1 ORDER BY publication_seq""",
                sid)
            sess = await conn.fetchrow(
                "SELECT state, question_count FROM quiz_sessions"
                " WHERE id=$1::uuid", sid)
            out["sessions"][sid] = {
                "session_state": (sess or {}).get("state"),
                "question_count": (sess or {}).get("question_count"),
                "reservations": [
                    {"seq": r["seq"], "qkey": r["question_key"],
                     "state": r["state"],
                     "publish_ref": r["publish_ref"]}
                    for r in res],
                "history": [
                    {"qkey": h["question_key"],
                     "fp": h["question_fingerprint"][:16],
                     "seq": h["publication_seq"]}
                    for h in hist],
            }
    return out


async def _run_one(host, client, *, count: int, duration: int,
                   pause: int, tag: str,
                   channel_id: int = CHANNEL_ID) -> dict:
    """Start one real game; wait for engine completion (bounded)."""
    owner_id = client.user.id
    rt, report = await host.start(
        guild_id=GUILD_ID, channel_id=channel_id,
        owner_id=owner_id,
        pack_ids=[int(x) for x in args.pack_ids.split(",")],
        count=count,
        duration=duration, pause=pause, prize=0)
    sid = rt.session_id
    print(f"[{tag}] started session={sid} "
          f"questions={report.get('questions')}", flush=True)
    try:
        await asyncio.wait_for(asyncio.shield(rt.task), timeout=900)
        outcome = "completed"
    except TimeoutError:
        outcome = "timeout"
        rt.task.cancel()
    except Exception as e:  # noqa: BLE001 — report engine failure
        outcome = f"error:{type(e).__name__}:{e}"
    return {"tag": tag, "session_id": sid, "outcome": outcome,
            "report": report}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["sequential", "parallel",
                                       "single", "report"],
                    default="sequential")
    ap.add_argument("--channel-id", type=int, default=CHANNEL_ID)
    ap.add_argument("--count", type=int, default=5)
    ap.add_argument("--duration", type=int, default=15)
    ap.add_argument("--pause", type=int, default=5)
    ap.add_argument("--pack-ids", type=str, default="6",
                    help="comma-separated pack ids")
    args = ap.parse_args()

    if args.mode == "report":
        # DB-only report over recent v2 sessions.
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT id, state, question_count, config
                   FROM quiz_sessions
                   WHERE config->>'engine'='quiz_time_v2'
                   ORDER BY created_at DESC LIMIT 10""")
        sids = [str(r["id"]) for r in rows]
        rep = await _db_report(sids)
        rep["sessions_meta"] = [
            {"id": str(r["id"]), "state": r["state"],
             "questions": r["question_count"]} for r in rows]
        print(json.dumps(rep, ensure_ascii=False, indent=1,
                         default=str))
        return 0

    intents = discord.Intents(guilds=True, messages=True,
                              message_content=True)
    client = discord.Client(intents=intents)
    start_task = asyncio.create_task(
        client.start(_env("DISCORD_BOT_TOKEN")))
    try:
        for _ in range(120):
            if client.is_ready():
                break
            await asyncio.sleep(0.5)
        if not client.is_ready():
            raise RuntimeError("discord client not ready")
        resolve = await _resolve_factory(client)
        from services.quiz_time.v2.host import QuizTimeV2Host
        host = QuizTimeV2Host(
            resolve_channel=resolve,
            asset_store_root=ASSET_ROOT)
        results = []
        if args.mode == "sequential":
            for i in (1, 2):
                results.append(await _run_one(
                    host, client, count=args.count,
                    duration=args.duration, pause=args.pause,
                    tag=f"seq{i}"))
        elif args.mode == "single":
            results = [await _run_one(
                host, client, count=args.count,
                duration=args.duration, pause=args.pause,
                tag="single", channel_id=args.channel_id)]
        else:  # parallel — two simultaneous games, staggered start
            # so the second plan snapshot sees the first game's
            # reservations (all-or-nothing reserve rejects overlap).
            async def _par2():
                await asyncio.sleep(4)
                return await _run_one(
                    host, client, count=args.count,
                    duration=args.duration, pause=args.pause,
                    tag="par2",
                    channel_id=1578809724760236233)
            results = await asyncio.gather(
                _run_one(host, client, count=args.count,
                         duration=args.duration, pause=args.pause,
                         tag="par1"),
                _par2(),
                return_exceptions=False)
        results = [r for r in results
                   if isinstance(r, dict)]
        sids = [r["session_id"] for r in results]
        db = await _db_report(sids)
        # Cross-game fingerprint dedup check.
        seen: dict[str, str] = {}
        dupes = []
        for sid, sdata in db["sessions"].items():
            for h in sdata["history"]:
                if h["fp"] in seen and seen[h["fp"]] != sid:
                    dupes.append(h["fp"])
                seen[h["fp"]] = sid
        print(json.dumps({
            "games": [{k: r[k] for k in
                       ("tag", "session_id", "outcome")}
                      for r in results],
            "db": db, "cross_game_dupes": dupes,
        }, ensure_ascii=False, indent=1, default=str))
        return 0
    finally:
        await client.close()
        start_task.cancel()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
