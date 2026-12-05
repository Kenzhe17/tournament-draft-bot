"""Smart Answers — guided Discord AutoMod conformance probe runner (P1).

Drives the P-A..P-O live probes on an isolated test channel using
ORDAINARY human accounts — never bots/selfbots as evidence.

Workflow:
  1. ``plan`` — build a probe list from compiled acceptance artifacts
     (or a hand-written JSON) with expected BLOCK/ALLOW verdicts.
  2. ``run``  — interactive session:
       * creates AutoMod regex rules from the artifact's compiled
         patterns via the BOT token (rule management only — the bot
         never proves user behavior),
       * exempts every channel EXCEPT the probe channel,
       * for each probe prints exactly what the tester must type,
       * tester reports observed outcome (b=blocked / a=allowed /
         s=skip / q=quit),
       * results append to probes.jsonl; rules are deleted on exit.

Discord-side detection is intentionally human-reported: AutoMod
blocked messages produce a sender-side notice and never reach the
channel, which no bot API exposes reliably. The audit-log approach
was evaluated and rejected (block events are not consistently
logged with content).

Usage:
    python scripts/quiz_v2_probe_runner.py plan \
        --artifact artifact.json --out probes.json
    python scripts/quiz_v2_probe_runner.py run \
        --plan probes.json --guild GUILD_ID --channel CHANNEL_ID
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

_root = Path(__file__).resolve().parent.parent \
    if "__file__" in globals() else Path.cwd()
sys.path.insert(0, str(_root))


# ------------------------------------------------------------------ plan

def _cases_from_artifact(art: dict, *, limit: int = 200) -> list[dict]:
    """Probe cases from one AcceptedAnswerSet artifact dict."""
    cases: list[dict] = []
    canon = art.get("canonical") or ""
    surfaces = {a.get("text") for a in art.get("accepted", [])}
    surfaces.discard("")
    # positive: every accepted surface in original + edge-punct forms
    for s in sorted(surfaces):
        for msg in (s, f"{s}!", f"  {s}  "):
            cases.append({"probe": "P-pos", "message": msg,
                          "expect": "block",
                          "alias": s})
    # negatives: whole-message violations + negation + glued text
    if canon:
        negs = [f"не {canon}", f"{canon} или другое",
                f"другое {canon}", f"x{canon}", f"{canon}x",
                f"{canon} {canon}"]
        if len(canon) > 3:
            base = canon.rstrip("!?.,;:…»)\"' ")
            if base[:-1]:
                negs.append(base[:-1])
        for msg in negs:
            cases.append({"probe": "P-neg", "message": msg,
                          "expect": "allow", "alias": canon})
    # dedupe preserving order
    seen, out = set(), []
    for c in cases:
        k = (c["message"].casefold(), c["expect"])
        if k not in seen:
            seen.add(k)
            out.append(c)
    return out[:limit]


def cmd_plan(args) -> int:
    art = json.loads(Path(args.artifact).read_text(encoding="utf-8"))
    cases = _cases_from_artifact(art, limit=args.limit)
    plan = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                      time.gmtime()),
        "artifact_fingerprint": art.get("compiler_fingerprint"),
        "matching_mode": art.get("matching_mode"),
        "patterns": (art.get("coverage") or {}).get("patterns") or [],
        "cases": cases,
    }
    Path(args.out).write_text(json.dumps(plan, ensure_ascii=False,
                                         indent=1), encoding="utf-8")
    blocks = sum(c["expect"] == "block" for c in cases)
    print(f"{len(cases)} cases ({blocks} expect-block) -> {args.out}")
    return 0


# ------------------------------------------------------------------- run

async def _manage_rules(plan: dict, guild_id: int, channel_id: int,
                        log) -> list[int]:
    """Create AutoMod regex rules for the compiled patterns, exempting
    every channel except the probe channel. Returns rule ids."""
    import discord
    token = os.environ.get("DISCORD_BOT_TOKEN") or os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("DISCORD_BOT_TOKEN not set")
    intents = discord.Intents.none()
    client = discord.Client(intents=intents)
    await client.login(token)
    try:
        guild = client.get_guild(guild_id) or await client.fetch_guild(
            guild_id)
        probe = guild.get_channel(channel_id) or await guild.fetch_channel(
            channel_id)
        if not isinstance(probe, discord.TextChannel):
            raise SystemExit("probe target is not a text channel")
        exempt = [c for c in guild.channels
                  if isinstance(c, discord.TextChannel)
                  and c.id != channel_id]
        rule_ids = []
        for i, pat in enumerate(plan.get("patterns") or []):
            if len(pat) > 260:
                log(f"SKIP pattern {i}: {len(pat)} chars > 260")
                continue
            try:
                rule = await guild.create_automod_rule(
                    name=f"qt2-probe-{i}",
                    event_type=discord.AutoModRuleEventType.message_send,
                    trigger_type=discord.AutoModRuleTriggerType.keyword,
                    trigger_metadata=discord.TriggerMetadata(
                        regex_patterns=[pat]),
                    actions=[discord.AutoModRuleAction(
                        type=discord.AutoModRuleActionType.block_message)],
                    exempt_channels=exempt)
                rule_ids.append(rule.id)
                log(f"rule {rule.id} created ({len(pat)} chars)")
            except discord.HTTPException as exc:
                log(f"rule {i} FAILED: {exc.status} {exc.text[:120]}")
        return rule_ids
    finally:
        await client.close()


async def _delete_rules(guild_id: int, rule_ids: list[int], log) -> None:
    import discord
    token = os.environ.get("DISCORD_BOT_TOKEN") or os.environ.get("BOT_TOKEN")
    if not token or not rule_ids:
        return
    client = discord.Client(intents=discord.Intents.none())
    await client.login(token)
    try:
        guild = await client.fetch_guild(guild_id)
        for rid in rule_ids:
            try:
                rule = await guild.fetch_automod_rule(rid)
                await rule.delete()
                log(f"rule {rid} deleted")
            except discord.HTTPException as exc:
                log(f"rule {rid} delete failed: {exc}")
    finally:
        await client.close()


def cmd_run(args) -> int:
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    cases = plan.get("cases") or []
    if not cases:
        print("empty plan")
        return 1
    guild_id, channel_id = int(args.guild), int(args.channel)
    log_path = Path(args.out or "probes.jsonl")

    def log(msg: str) -> None:
        print(msg, flush=True)

    async def session() -> int:
        rule_ids = await _manage_rules(plan, guild_id, channel_id, log)
        log(f"{len(rule_ids)} rules active. Probe channel: "
            f"<#{channel_id}>. Type each message EXACTLY, then report:")
        log("  b = blocked (message rejected / sender notice)")
        log("  a = allowed (message posted)")
        log("  s = skip   q = quit")
        results = []
        try:
            for i, c in enumerate(cases):
                print(f"\n[{i+1}/{len(cases)}] expect={c['expect'].upper()}")
                print(f"  TYPE EXACTLY: {c['message']!r}")
                while True:
                    ans = input("  [b/a/s/q] ").strip().lower()
                    if ans in ("b", "a", "s", "q"):
                        break
                    print("  ?")
                if ans == "q":
                    break
                if ans == "s":
                    continue
                actual = "block" if ans == "b" else "allow"
                rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                           time.gmtime()),
                       "idx": i, "probe": c.get("probe"),
                       "message": c["message"], "expect": c["expect"],
                       "actual": actual,
                       "agree": actual == c["expect"],
                       "alias": c.get("alias"),
                       "fingerprint":
                           plan.get("artifact_fingerprint")}
                results.append(rec)
                # blocking append is intentional: the session is
                # interactive (human-in-the-loop), not a hot path.
                with log_path.open("a", encoding="utf-8") as f:  # noqa: ASYNC230
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                mark = "OK " if rec["agree"] else "MISMATCH"
                print(f"  -> {mark} (expect {c['expect']}, got {actual})")
        finally:
            await _delete_rules(guild_id, rule_ids, log)
        agree = sum(r["agree"] for r in results)
        print(f"\n{agree}/{len(results)} agreed -> {log_path}")
        return 0 if agree == len(results) else 2

    return asyncio.run(session())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--artifact", required=True)
    p.add_argument("--out", default="probes.json")
    p.add_argument("--limit", type=int, default=200)
    p.set_defaults(fn=cmd_plan)
    r = sub.add_parser("run")
    r.add_argument("--plan", required=True)
    r.add_argument("--guild", required=True)
    r.add_argument("--channel", required=True)
    r.add_argument("--out", default="probes.jsonl")
    r.set_defaults(fn=cmd_run)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
