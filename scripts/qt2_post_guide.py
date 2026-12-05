"""Post a probe-guide batch to the quiz_probe channel.

Usage: python /data/qt2probe/post_guide.py <guide.json> <batch_n>
Reads batches[n-1] and posts Discord-formatted instructions.
"""
import asyncio
import json
import os
import sys

import discord

CHANNEL_ID = 1578759950673518732


async def main() -> int:
    guide_path, batch_n = sys.argv[1], int(sys.argv[2])
    exclude = sys.argv[3] if len(sys.argv) > 3 else ""
    guide = json.load(open(guide_path, encoding="utf-8"))
    batch = next(b for b in guide["batches"] if b["batch"] == batch_n)
    if exclude:
        batch = dict(batch)
        batch["cases"] = [c for c in batch["cases"]
                          if not c["id"].startswith(exclude)]
    total = guide.get("total_human", "?")
    lines = [
        f"**QT2 probe — batch {batch_n}** "
        f"({guide.get('remaining', total)} human cases total)",
        "For EACH case: type the message EXACTLY as shown, note "
        "whether it was blocked, then reply with the verdict line.",
        "Reply format: `QT2 <id> B` = blocked, `QT2 <id> A` = allowed.",
        "",
    ]
    for c in batch["cases"]:
        note = f"  _{c['note']}_" if c.get("note") else ""
        lines.append(
            f"**{c['id']}** — type exactly: `{c['type_exactly']}`{note}")
        lines.append(f"   verdict reply: `{c['reply']}` "
                     f"(or `QT2 {c['id']} A` if allowed)")
    lines += ["", "Done with this batch? Reply `QT2 DONE`."]
    msg = "\n".join(lines)
    if len(msg) > 2000:
        msg = msg[:1990] + "\n…(truncated)"
    intents = discord.Intents.none()
    client = discord.Client(intents=intents)
    await client.login(os.environ["DISCORD_BOT_TOKEN"])
    try:
        ch = await client.fetch_channel(CHANNEL_ID)
        await ch.send(msg)
        print(f"posted batch {batch_n}: {len(batch['cases'])} cases")
    finally:
        await client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
