"""Arm/disarm AutoMod probe rules for Discord-guided human batches.

Usage (on Railway container):
    python /data/qt2probe/arm_rules.py arm   <plan.json>
    python /data/qt2probe/arm_rules.py disarm

Arm runs the same preflight + rule creation as `run` (state file at
/app/.qt2_probe_state.json so `cleanup`/`status`/`collect` interop).
Disarm deletes exactly the rules recorded in that state file.
"""
import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, "/data/qt2probe")
import quiz_v2_probe_runner as R  # noqa: E402

GUILD = 1568311292329074798
CHANNEL = 1578759950673518732


async def _arm(plan_path: str) -> int:
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    args = SimpleNamespace(guild=GUILD, channel=CHANNEL,
                           tester=None, plan=plan_path,
                           guild_s=None, channel_s=None)
    guild_id, channel_id = R._check_target(args)
    client = await R._client()
    try:
        ident = await R._bot_identity(client)
        print("bot:", ident)
        exempt = await R._preflight(client, guild_id, channel_id, print)
        ids = await R._setup_rules(client, guild_id, channel_id,
                                   plan, print, exempt)
        print(f"ARMED rules={ids}")
        return 0
    finally:
        await client.close()


async def _disarm() -> int:
    state = R._read_state()
    if not state or state.get("corrupt"):
        print("no probe state — nothing to disarm")
        return 0
    client = await R._client()
    try:
        guild_id = int(state.get("guild_id") or GUILD)
        await R._teardown(client, guild_id,
                          [int(r) for r in state.get("rule_ids") or []],
                          print)
        print("DISARMED")
        return 0
    finally:
        await client.close()


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ("arm", "disarm"):
        print(__doc__)
        return 2
    if sys.argv[1] == "arm":
        if len(sys.argv) < 3:
            print("arm requires plan path")
            return 2
        return asyncio.run(_arm(sys.argv[2]))
    return asyncio.run(_disarm())


if __name__ == "__main__":
    raise SystemExit(main())
