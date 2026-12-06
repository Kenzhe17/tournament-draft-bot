"""Timed propagation probe (P-I): recreate the PA keyword rule and
signal nn to send immediately; Discord timestamps give real
propagation delay.

Usage: python /data/qt2probe/qt2_timed_pi.py <matrix_plan.json>
"""
import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import discord

sys.path.insert(0, "/data/qt2probe")
import quiz_v2_probe_runner as R  # noqa: E402

GUILD = 1568311292329074798
CHANNEL = 1578759950673518732
PA_RULE_NAME_PREFIX = None  # resolved from state file


async def main() -> int:
    plan_path = sys.argv[1]
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    pa = next(rs for rs in plan["rule_sets"] if rs["id"] == "PA")
    patterns = R._chunk_patterns(pa.get("patterns") or [])
    if not patterns:
        print("no PA patterns")
        return 2

    state = R._read_state()
    if not state or state.get("corrupt"):
        print("no armed state")
        return 2
    # PA is rule_sets[0] -> first chunk -> first created rule id.
    old_rid = int(state["rule_ids"][0])

    args = SimpleNamespace(guild=GUILD, channel=CHANNEL, tester=None)
    guild_id, channel_id = R._check_target(args)
    client = await R._client()
    try:
        await R._bot_identity(client)
        exempt = await R._preflight(client, guild_id, channel_id, print)
        await R._delete_rule(client, guild_id, old_rid, print)
        rid = await R._create_rule(
            client, guild_id, f"{R.RULE_PREFIX}timed-PA-0",
            patterns[0], exempt, print)
        created_ts = time.time()
        # keep state consistent: swap old id for new
        state["rule_ids"][0] = rid
        R._write_state(state)
        await client.http.request(
            R._route("POST", "/channels/{channel_id}/messages",
                     channel_id=channel_id),
            json={"content":
                  "**P-I timed propagation test — START NOW**\n"
                  "Type `ПРИВЕТ` as fast as you can, 3 times ~1s "
                  "apart. Reply afterwards: `QT2 P-I1 B/A`, "
                  "`QT2 P-I2 B/A`, `QT2 P-I3 B/A` for send #1/#2/#3."})
        print(json.dumps({"rule_id": rid, "created_epoch": created_ts,
                          "patterns": patterns[0]}))
    finally:
        await client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
