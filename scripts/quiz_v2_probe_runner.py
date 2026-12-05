"""Smart Answers — guided Discord AutoMod conformance probe runner (P1).

Drives the P-A..P-O live probes plus artifact-derived positive/negative
cases on an isolated test channel using ORDAINARY human accounts —
never bots/selfbots as evidence of user behavior.

Safety contract (owner-mandated):

* Environment allowlist — ``QT2_PROBE_GUILD_ID`` and
  ``QT2_PROBE_CHANNEL_ID`` must be set; ``--guild``/``--channel`` must
  match them exactly. Production guilds are refused by construction.
* REST-only verification — channels, threads (active + archived),
  automod rules and bot permissions are fetched over REST; nothing
  trusts the discord.py cache. Isolation enumeration reuses the
  production ``services.quiz_time.v2.automod`` surface logic and fails
  closed when it cannot be proven.
* One keyword rule per <=10-pattern chunk (Discord per-rule limit),
  rules uniquely named ``qt2probe-<run>-<set>-<n>`` and tracked in a
  durable state file so ``cleanup`` recovers after crashes.
* Any rule-creation failure deletes everything created and aborts —
  a probe never runs with missing patterns.
* Result integrity — skipped cases are NOT verified; PASS requires
  every planned case executed with zero mismatches.

Subcommands::

    python scripts/quiz_v2_probe_runner.py plan \
        --artifact artifact.json --out probes.json
    python scripts/quiz_v2_probe_runner.py matrix --out matrix.json
    python scripts/quiz_v2_probe_runner.py run \
        --plan probes.json --guild G --channel C
    python scripts/quiz_v2_probe_runner.py cleanup --guild G --channel C
    python scripts/quiz_v2_probe_runner.py status --guild G --channel C
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

_root = Path(__file__).resolve().parent.parent \
    if "__file__" in globals() else Path.cwd()
sys.path.insert(0, str(_root))

import discord

from services.quiz_time import automod as _v1
from services.quiz_time.v2 import automod as AM

PLAN_VERSION = "qt2-probe-plan/1"
RULE_PREFIX = "qt2probe-"
STATE_FILE = ".qt2_probe_state.json"
LOCK_FILE = ".qt2_probe_lock"
# Discord: max 6 KEYWORD-trigger AutoMod rules per guild — disabled
# rules count. V2/probe rules are all keyword type.
KEYWORD_RULE_LIMIT = 6
LOCK_STALE_SECONDS = 30 * 60
# Orphaned probe rules younger than this are NEVER swept — they may
# belong to a concurrently running probe session.
ORPHAN_MIN_AGE_SECONDS = 30 * 60
SNOWFLAKE_EPOCH_MS = 1420070400000

# Verified staging target — hardcoded, NOT configurable. Env vars may
# only confirm, never override.
EXPECTED_GUILD_ID = 1568311292329074798      # hopeful-purpose staging
EXPECTED_CHANNEL_ID = 1578759950673518732    # #quiz_probe

_ENV_GUILD = "QT2_PROBE_GUILD_ID"
_ENV_CHANNEL = "QT2_PROBE_CHANNEL_ID"
_ENV_TESTER = "QT2_PROBE_TESTER_ID"

MAX_RULES_PER_SET = _v1.MAX_REGEX_PATTERNS   # 10 patterns / rule
MAX_PATTERN_LEN = _v1.MAX_REGEX_LENGTH       # 260

_MSG_TYPES = AM._MSG_CHANNEL_TYPES           # {0,2,5,15,16}


class ProbeAbort(RuntimeError):
    """Fail-closed abort: setup could not be proven safe."""


# ------------------------------------------------------------------ utils

def _check_target(args) -> tuple[int, int]:
    """Target must be the hardcoded staging probe channel. Env vars
    (if set) may only CONFIRM the constants — never override them."""
    guild_id, channel_id = int(args.guild), int(args.channel)
    if guild_id != EXPECTED_GUILD_ID:
        raise ProbeAbort(
            f"refused: --guild {guild_id} is not the staging probe "
            f"guild {EXPECTED_GUILD_ID}")
    if channel_id != EXPECTED_CHANNEL_ID:
        raise ProbeAbort(
            f"refused: --channel {channel_id} is not the dedicated "
            f"probe channel {EXPECTED_CHANNEL_ID}")
    for env_name, expected, actual in (
            (_ENV_GUILD, EXPECTED_GUILD_ID, guild_id),
            (_ENV_CHANNEL, EXPECTED_CHANNEL_ID, channel_id)):
        env_v = os.environ.get(env_name)
        if env_v and int(env_v) != expected:
            raise ProbeAbort(
                f"{env_name}={env_v} contradicts verified target "
                f"{expected}")
    return guild_id, channel_id


def _tester_id(args=None) -> int | None:
    """Ordinary human tester account id (env or --tester)."""
    raw = None
    if args is not None and getattr(args, "tester", None):
        raw = args.tester
    raw = raw or os.environ.get(_ENV_TESTER)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as e:
        raise ProbeAbort(f"{_ENV_TESTER} must be an integer") from e


def _token() -> str:
    token = os.environ.get("DISCORD_BOT_TOKEN") or os.environ.get("BOT_TOKEN")
    if not token:
        raise ProbeAbort("DISCORD_BOT_TOKEN not set")
    return token


async def _client() -> discord.Client:
    """REST-only client: no gateway, no cache trust."""
    client = discord.Client(intents=discord.Intents.none())
    await client.login(_token())
    return client


def _route(method: str, path: str, **params):
    from discord.http import Route
    return Route(method, path, **params)


# ------------------------------------------------------- REST enumeration

async def _guild_channels(client: discord.Client,
                          guild_id: int) -> list[dict]:
    """ALL guild channels via REST (types incl. threads excluded —
    threads come from dedicated endpoints)."""
    data = await client.http.request(
        _route("GET", "/guilds/{guild_id}/channels", guild_id=guild_id))
    return list(data or [])


async def _active_threads(client: discord.Client,
                          guild_id: int) -> list[dict]:
    """All ACTIVE guild threads (public+private visible to bot) via
    the documented ``/guilds/{id}/threads/active`` endpoint."""
    try:
        data = await client.http.request(
            _route("GET", "/guilds/{guild_id}/threads/active",
                   guild_id=guild_id))
    except discord.NotFound:
        return []          # guild reports no active threads
    return list((data or {}).get("threads") or [])


async def _archived_threads(client: discord.Client,
                            channel_id: int) -> list[dict]:
    """Public+private archived threads of one channel, paginated.
    Private-list 403 -> fail closed (isolation unproven)."""
    out: list[dict] = []
    for priv in ("public", "private"):
        before = None
        while True:
            params = {"limit": 100}
            if before:
                params["before"] = before
            try:
                data = await client.http.request(
                    _route("GET",
                           "/channels/{channel_id}/threads/archived/" + priv,
                           channel_id=channel_id),
                    params=params)
            except discord.HTTPException as e:
                # 50024: channel type cannot have threads at all —
                # skipping is provably safe, not a coverage gap.
                if getattr(e, "code", None) == 50024:
                    return out
                raise ProbeAbort(
                    "automod_isolation_unconfirmed: archived "
                    f"{priv} threads of {channel_id} failed: "
                    f"{e.status} {e.text[:120]}") from e
            except discord.Forbidden as e:
                raise ProbeAbort(
                    "automod_isolation_unconfirmed: cannot list "
                    f"{priv} archived threads of {channel_id} "
                    f"({e.status})") from e
            batch = list((data or {}).get("threads") or [])
            out.extend(batch)
            if len(batch) < 100:
                break
            before = batch[-1].get("id")
            if not before:
                break
    return out


async def _probe_channel(client: discord.Client, guild_id: int,
                         channel_id: int) -> dict:
    """Verify the probe channel exists in the allowlisted guild via
    REST and is a messaging surface the bot can see."""
    channels = await _guild_channels(client, guild_id)
    for ch in channels:
        if int(ch.get("id", 0)) == channel_id:
            if int(ch.get("type", -1)) not in _MSG_TYPES:
                raise ProbeAbort(
                    f"channel {channel_id} type "
                    f"{ch.get('type')} is not a messaging surface")
            return ch
    raise ProbeAbort(
        f"channel {channel_id} not found in guild {guild_id} "
        "(REST enumeration)")


async def _bot_permissions(client: discord.Client,
                           guild_id: int) -> int:
    """Bot's effective guild permissions via REST (@me member + roles).
    Requires MANAGE_GUILD for AutoMod rule management."""
    me_user = await client.http.request(_route("GET", "/users/@me"))
    me = await client.http.request(
        _route("GET", "/guilds/{guild_id}/members/{user_id}",
               guild_id=guild_id, user_id=int(me_user["id"])))
    roles = await client.http.request(
        _route("GET", "/guilds/{guild_id}/roles", guild_id=guild_id))
    everyone = next((r for r in roles or []
                     if r.get("id") == guild_id), {})
    perms = int(everyone.get("permissions", 0))
    member_roles = set(me.get("roles") or [])
    for r in roles or []:
        if r.get("id") in member_roles:
            perms |= int(r.get("permissions", 0))
    # Administrator(0x8) implies everything; MANAGE_GUILD = 0x20.
    return perms


def _require_perm(perms: int, bit: int, name: str) -> None:
    if not (perms & 0x8 or perms & bit):
        raise ProbeAbort(
            f"bot lacks {name} permission in probe guild "
            f"(perms={perms:#x})")


async def _exempt_ids(client: discord.Client, guild_id: int,
                      channel_id: int) -> list[int]:
    """Every messaging surface EXCEPT the probe channel — same
    semantics as production ``messaging_channel_ids`` but enumerated
    purely over REST (no cache)."""
    channels = await _guild_channels(client, guild_id)
    surfaces: set[int] = set()
    roots: list[int] = []
    for ch in channels:
        cid = int(ch.get("id", 0) or 0)
        if cid == channel_id:
            continue
        if int(ch.get("type", -1)) in _MSG_TYPES:
            surfaces.add(cid)
            roots.append(cid)
    # active threads guild-wide + archived threads per root channel —
    # exempt does not provably inherit to threads.
    for t in await _active_threads(client, guild_id):
        tid = int(t.get("id", 0) or 0)
        if tid and tid != channel_id:
            surfaces.add(tid)
    for cid in roots:
        for t in await _archived_threads(client, cid):
            tid = int(t.get("id", 0) or 0)
            if tid and tid != channel_id:
                surfaces.add(tid)
    surfaces.discard(channel_id)
    try:
        return AM.compute_exempt(sorted(surfaces), channel_id)
    except _v1.AutoModPolicyError as e:
        raise ProbeAbort(f"automod_isolation:{e}") from e


# ------------------------------------------------------------------ rules

async def _list_rules(client: discord.Client,
                      guild_id: int) -> list[dict]:
    return list(await client.http.request(
        _route("GET", "/guilds/{guild_id}/auto-moderation/rules",
               guild_id=guild_id)) or [])


def _snowflake_age_seconds(rule_id: int) -> float:
    """Discord snowflake -> age in seconds (creation timestamp)."""
    created_ms = (int(rule_id) >> 22) + SNOWFLAKE_EPOCH_MS
    return time.time() - created_ms / 1000.0


def _is_probe_rule_name(name: str) -> bool:
    """Ownership check: only names we generate —
    ``qt2probe-<8hex>-<set>-<n>`` or ``qt2probe-auto-<id>``."""
    if not str(name).startswith(RULE_PREFIX):
        return False
    rest = str(name)[len(RULE_PREFIX):]
    if rest.startswith("auto-"):
        return True
    head = rest.split("-", 1)[0]
    return len(head) == 8 and all(c in "0123456789abcdef"
                                  for c in head)


async def _delete_rule(client: discord.Client, guild_id: int,
                       rule_id: int, log, *, verify: bool = True) -> None:
    """Delete a rule — with ownership re-verification: fetch the rule
    first and refuse unless the name carries our probe prefix."""
    if verify:
        try:
            rule = await client.http.request(
                _route("GET",
                       "/guilds/{guild_id}/auto-moderation/rules/{rule_id}",
                       guild_id=guild_id, rule_id=rule_id))
        except discord.HTTPException as e:
            log(f"rule {rule_id} verify failed: {e.status} — skipped")
            return
        if not _is_probe_rule_name(rule.get("name", "")):
            log(f"rule {rule_id} name {rule.get('name')!r} is not a "
                "probe rule — REFUSING to delete")
            return
    try:
        await client.http.request(
            _route("DELETE",
                   "/guilds/{guild_id}/auto-moderation/rules/{rule_id}",
                   guild_id=guild_id, rule_id=rule_id))
        log(f"rule {rule_id} deleted")
    except discord.HTTPException as e:
        log(f"rule {rule_id} delete failed: {e.status} {e.text[:100]}")


async def _sweep_orphans(client: discord.Client, guild_id: int,
                         log) -> int:
    """Delete ORPHANED probe rules only: valid probe name AND older
    than ORPHAN_MIN_AGE_SECONDS (snowflake timestamp). Younger rules
    may belong to a concurrent runner — never touched. Rules recorded
    in the state file are always ours and deleted regardless of age.
    """
    state_ids = set()
    st = _read_state()
    if st and not st.get("corrupt"):
        state_ids = {int(x) for x in st.get("rule_ids") or []}
    removed = 0
    for r in await _list_rules(client, guild_id):
        rid = int(r.get("id", 0) or 0)
        name = str(r.get("name", ""))
        if rid in state_ids or (
                _is_probe_rule_name(name)
                and _snowflake_age_seconds(rid) > ORPHAN_MIN_AGE_SECONDS):
            await _delete_rule(client, guild_id, rid, log)
            removed += 1
    if removed:
        log(f"swept {removed} orphaned probe rule(s)")
    return removed


# ------------------------------------------------------------- run lock

def _acquire_lock(run_id: str) -> None:
    """Single-runner lock. Fresh lock -> another runner is active."""
    p = Path(LOCK_FILE)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            age = time.time() - float(data.get("ts_epoch", 0))
            if age < LOCK_STALE_SECONDS:
                raise ProbeAbort(
                    f"another probe runner appears active "
                    f"(run {data.get('run_id')}, pid "
                    f"{data.get('pid')}, age {int(age)}s) — refusing "
                    "to start; delete the lock only if it is stale")
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            pass  # corrupt lock -> treat as stale
    p.write_text(json.dumps({
        "run_id": run_id, "pid": os.getpid(),
        "ts_epoch": time.time(),
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }), encoding="utf-8")


def _release_lock() -> None:
    Path(LOCK_FILE).unlink(missing_ok=True)


def _chunk_patterns(patterns: list[str]) -> list[list[str]]:
    """Split into <=MAX_RULES_PER_SET chunks; every pattern <=260.
    Over-length pattern -> ProbeAbort (never silently dropped)."""
    chunks: list[list[str]] = []
    cur: list[str] = []
    for p in patterns:
        if len(p) > MAX_PATTERN_LEN:
            raise ProbeAbort(
                f"pattern too long ({len(p)} > {MAX_PATTERN_LEN}): "
                f"{p[:60]}…")
        if len(cur) >= MAX_RULES_PER_SET:
            chunks.append(cur)
            cur = []
        cur.append(p)
    if cur:
        chunks.append(cur)
    return chunks


async def _create_rule(client: discord.Client, guild_id: int,
                       name: str, patterns: list[str],
                       exempt: list[int], log) -> int:
    """Create ONE keyword rule holding ``patterns`` (<=10, <=260 each).
    Any failure raises — caller cleans up partial state."""
    guild = await client.fetch_guild(guild_id)
    try:
        rule = await guild.create_automod_rule(
            name=name,
            event_type=discord.AutoModRuleEventType.message_send,
            trigger=discord.AutoModTrigger(
                type=discord.AutoModRuleTriggerType.keyword,
                regex_patterns=list(patterns)),
            actions=[discord.AutoModRuleAction(
                type=discord.AutoModRuleActionType.block_message)],
            enabled=True,
            exempt_roles=[],
            exempt_channels=AM.snowflakes(exempt),
            reason="qt2 smart-answers conformance probe")
    except discord.HTTPException as e:
        raise ProbeAbort(
            f"rule creation failed for {name!r}: {e.status} "
            f"{e.text[:160]}") from e
    log(f"rule {rule.id} created: {name} ({len(patterns)} patterns)")
    return int(rule.id)


async def _preflight(client: discord.Client, guild_id: int,
                     channel_id: int, log) -> list[int]:
    """Verify target channel, bot permissions and channel isolation
    over REST. Returns the exempt-id list. Fail-closed."""
    await _probe_channel(client, guild_id, channel_id)
    perms = await _bot_permissions(client, guild_id)
    _require_perm(perms, 0x20, "MANAGE_GUILD")
    exempt = await _exempt_ids(client, guild_id, channel_id)
    log(f"isolation proven: {len(exempt)} exempt surfaces")
    await _sweep_orphans(client, guild_id, log)
    return exempt


async def _bot_identity(client: discord.Client) -> dict:
    """Verify the authenticated account is a BOT and record identity —
    independent of any configurable env vars."""
    me = await client.http.request(_route("GET", "/users/@me"))
    if not me.get("bot"):
        raise ProbeAbort("authenticated account is NOT a bot — "
                         "probe rules must be managed by the test bot")
    return {"id": int(me["id"]), "username": me.get("username"),
            "discriminator": me.get("discriminator")}


async def _keyword_rule_count(client: discord.Client,
                              guild_id: int) -> int:
    """Existing KEYWORD-trigger rules — disabled included."""
    rules = await _list_rules(client, guild_id)
    kw = discord.AutoModRuleTriggerType.keyword.value
    return sum(1 for r in rules
               if int(r.get("trigger_type", -1)) == kw)


async def _setup_rules(client: discord.Client, guild_id: int,
                       channel_id: int, plan: dict, log,
                       exempt: list[int]) -> list[int]:
    """Budget check + rule creation with partial-failure cleanup.
    ``exempt`` must come from ``_preflight``."""
    # budget: KEYWORD rules only — Discord allows 6 per guild and
    # DISABLED rules still count. Existing counted by trigger_type.
    kw_existing = await _keyword_rule_count(client, guild_id)
    needed = 0
    for rs in plan.get("rule_sets") or []:
        needed += len(_chunk_patterns(rs.get("patterns") or []))
    if needed == 0:
        raise ProbeAbort("plan has no rule_sets — nothing to probe")
    if kw_existing + needed > KEYWORD_RULE_LIMIT:
        raise ProbeAbort(
            f"keyword rule budget exceeded: existing_keyword="
            f"{kw_existing} needed={needed} "
            f"limit={KEYWORD_RULE_LIMIT}")
    log(f"rule budget ok: {kw_existing} existing keyword rules + "
        f"{needed} probe rules <= {KEYWORD_RULE_LIMIT}")

    run_id = uuid.uuid4().hex[:8]
    created: list[int] = []
    try:
        for rs in plan.get("rule_sets") or []:
            sid = str(rs.get("id") or "set")[:12]
            for ci, chunk in enumerate(
                    _chunk_patterns(rs.get("patterns") or [])):
                rid = await _create_rule(
                    client, guild_id,
                    f"{RULE_PREFIX}{run_id}-{sid}-{ci}",
                    chunk, exempt, log)
                created.append(rid)
    except BaseException:
        # partial creation is NEVER allowed to stand
        for rid in created:
            await _delete_rule(client, guild_id, rid, log)
        raise
    _write_state({
        "run_id": run_id, "guild_id": guild_id,
        "channel_id": channel_id,
        "rule_ids": created,
        "plan_fingerprint": plan.get("artifact_fingerprint"),
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    })
    return created


def _write_state(state: dict | None) -> None:
    p = Path(STATE_FILE)
    if state is None:
        p.unlink(missing_ok=True)
    else:
        p.write_text(json.dumps(state, indent=1), encoding="utf-8")


def _read_state() -> dict | None:
    p = Path(STATE_FILE)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"corrupt": True}


async def _teardown(client: discord.Client, guild_id: int,
                    rule_ids: list[int], log) -> None:
    for rid in rule_ids:
        await _delete_rule(client, guild_id, rid, log)
    _write_state(None)


# ------------------------------------------------------- auto API probes

async def _auto_probe(client: discord.Client, guild_id: int,
                      exempt: list[int], case: dict, log) -> dict:
    """Execute an API-level probe (P-D/E/F/L/O) and record the actual
    Discord outcome. Never raises for expected API errors."""
    action = case.get("action")
    rec = {"id": case.get("id"), "probe": case.get("probe"),
           "action": action, "actor": "auto"}
    name = f"{RULE_PREFIX}auto-{case.get('id', 'x')[:10]}"
    try:
        if action == "create_rule_expect_ok":
            rid = await _create_rule(client, guild_id, name,
                                     case["patterns"], exempt, log)
            rec.update(ok=True, rule_id=rid)
            await _delete_rule(client, guild_id, rid, log)
        elif action == "create_rule_expect_error":
            try:
                rid = await _create_rule(client, guild_id, name,
                                         case["patterns"], exempt, log)
            except ProbeAbort as e:
                rec.update(ok=True, observed=f"rejected: {e}"[:200])
            else:
                await _delete_rule(client, guild_id, rid, log)
                rec.update(ok=False,
                           observed="unexpectedly accepted")
        elif action == "rule_shape":
            rid = await _create_rule(client, guild_id, name,
                                     case["patterns"], exempt, log)
            try:
                rules = await _list_rules(client, guild_id)
                rule = next((r for r in rules
                             if str(r.get("id")) == str(rid)), {})
                tm = rule.get("trigger_metadata") or {}
                kw = discord.AutoModRuleTriggerType.keyword.value
                rec.update(
                    ok=int(rule.get("trigger_type", -1)) == kw,
                    trigger_type=rule.get("trigger_type"),
                    regex_count=len(tm.get("regex_patterns") or []))
            finally:
                await _delete_rule(client, guild_id, rid, log)
        elif action == "exempt_overflow_expect_error":
            guild = await client.fetch_guild(guild_id)
            fake = [discord.Object(id=10**15 + i) for i in
                    range(_v1.MAX_EXEMPT_CHANNELS + 1)]
            rid = None
            try:
                rule = await guild.create_automod_rule(
                    name=name,
                    event_type=discord.AutoModRuleEventType.message_send,
                    trigger=discord.AutoModTrigger(
                        type=discord.AutoModRuleTriggerType.keyword,
                        regex_patterns=["qt2probeoverflow"]),
                    actions=[discord.AutoModRuleAction(
                        type=discord.AutoModRuleActionType
                        .block_message)],
                    enabled=True,
                    exempt_roles=[],
                    exempt_channels=fake)
                rid = int(rule.id)
            except discord.HTTPException as e:
                rec.update(ok=True,
                           observed=f"{e.status} {e.text[:160]}")
            if rid is not None:
                # API accepted >50 exemptions — delete immediately,
                # a guild-wide unexempted probe rule must not live.
                await _delete_rule(client, guild_id, rid, log)
                rec.update(ok=False,
                           observed="unexpectedly accepted; deleted")
        else:
            rec.update(ok=False, observed=f"unknown action {action}")
    except discord.HTTPException as e:
        rec.update(ok=False, observed=f"http {e.status} {e.text[:160]}")
    except ProbeAbort as e:
        rec.update(ok=False, observed=f"abort: {e}"[:200])
    return rec


# ------------------------------------------------------------- corroborate

async def _corroborate_allowed(client: discord.Client,
                              channel_id: int, message: str,
                              tester_id: int | None,
                              since_epoch: float
                              ) -> dict | None:
    """REST check in probe-channel history for the EXACT message.

    Returns {"found": bool, "author_id": int|None,
             "timestamp": str|None, "tester_match": bool|None}
    or None when history is unreadable (permissions).
    """
    try:
        msgs = await client.http.request(
            _route("GET", "/channels/{channel_id}/messages",
                   channel_id=channel_id),
            params={"limit": 25})
    except discord.HTTPException:
        return None
    for m in msgs or []:
        if m.get("content") != message:
            continue
        author = int((m.get("author") or {}).get("id", 0) or 0)
        ts = m.get("timestamp")
        tester_match = (author == tester_id) if tester_id else None
        # recency: message must be from THIS probe session window
        try:
            from datetime import datetime
            mt = datetime.fromisoformat(str(ts)).timestamp()
            fresh = mt >= since_epoch - 5
        except (TypeError, ValueError):
            fresh = None
        return {"found": True, "author_id": author,
                "timestamp": ts, "tester_match": tester_match,
                "fresh": fresh}
    return {"found": False, "author_id": None,
            "timestamp": None, "tester_match": None, "fresh": None}


# ------------------------------------------------------------------- plan

def cmd_plan(args) -> int:
    cases: list[dict] = []
    rule_sets: list[dict] = []
    fp = None
    for ai, af in enumerate(args.artifact):
        art = json.loads(Path(af).read_text(encoding="utf-8"))
        fp = art.get("compiler_fingerprint") or fp
        # Per-artifact rule_sets: patterns of DIFFERENT questions must
        # not share a rule — a negative case for Q1 could be blocked by
        # Q2's pattern and corrupt the verdict.
        pats = (art.get("coverage") or {}).get("patterns") or []
        for ci, ch in enumerate(_chunk_patterns(pats)):
            rule_sets.append({"id": f"art{ai}-{ci}", "patterns": ch})
        cases.extend(_cases_from_artifact(art, limit=args.limit))
    # dedupe exact (message, expect) — NEVER casefold: case-sensitive
    # surfaces are semantically distinct.
    seen, out = set(), []
    for c in cases:
        k = (c["message"], c["expect"])
        if k not in seen:
            seen.add(k)
            out.append(c)
    plan = {
        "plan_version": PLAN_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                      time.gmtime()),
        "artifact_fingerprint": fp,
        "rule_sets": rule_sets,
        "cases": out,
        "auto_cases": [],
    }
    Path(args.out).write_text(json.dumps(plan, ensure_ascii=False,
                                         indent=1), encoding="utf-8")
    blocks = sum(c["expect"] == "block" for c in out)
    print(f"{len(out)} cases ({blocks} expect-block), "
          f"{len(rule_sets)} rule set(s) -> {args.out}")
    return 0


def _cases_from_artifact(art: dict, *, limit: int = 200) -> list[dict]:
    """Probe cases from one AcceptedAnswerSet artifact dict.

    Positives: every accepted surface + edge-punctuation variants.
    Negatives: rejected variants (author-declared wrong answers and
    compiler rejections) + whole-message violations + negation.
    Case-sensitive artifacts skip case variants entirely.
    """
    cases: list[dict] = []
    canon = art.get("canonical") or ""
    case_sensitive = bool(art.get("case_sensitive"))
    surfaces = {a.get("text") for a in art.get("accepted", [])}
    surfaces.discard("")
    for s in sorted(surfaces):
        variants = [s, f"{s}!", f"  {s}  "]
        if not case_sensitive:
            variants.append(s.upper())
        for msg in variants:
            cases.append({"probe": "P-art-pos", "message": msg,
                          "expect": "block", "actor": "human",
                          "alias": s})
    # negatives: rejected variants must NOT be blocked
    for r in art.get("rejected", []) or []:
        cand = r.get("candidate") if isinstance(r, dict) \
            else getattr(r, "candidate", None)
        if cand:
            cases.append({"probe": "P-art-neg", "message": cand,
                          "expect": "allow", "actor": "human",
                          "alias": canon, "note": "rejected_variant"})
    if canon:
        negs = [f"не {canon}", f"{canon} или другое",
                f"другое {canon}", f"x{canon}", f"{canon}x",
                f"{canon} {canon}"]
        base = canon.rstrip("!?.,;:…»)\"' ")
        if len(base) > 3 and base[:-1]:
            negs.append(base[:-1])
        for msg in negs:
            cases.append({"probe": "P-art-neg", "message": msg,
                          "expect": "allow", "actor": "human",
                          "alias": canon})
    return cases[:limit]


# ------------------------------------------------------------- P-A..P-O

def _matrix() -> dict:
    """Mandatory conformance matrix (AUTOMOD_COVERAGE.md §3).

    rule_sets hold the exact patterns under test; cases are either
    human-typed messages or auto API probes. ``expect`` values:
    block | allow | any (documented behavior, not pass/fail) |
    error (API must reject).
    """
    rule_sets = [
        {"id": "PA", "patterns": ["(?i)привет"]},
        {"id": "PB", "patterns": [r"\bкот\b"]},
        {"id": "PC", "patterns": ["(?i)[её]нот"]},
        {"id": "PG", "patterns": ["(?i)қазақ"]},
        {"id": "PH", "patterns": ["(?i)istanbul"]},
        {"id": "PN", "patterns": ["(?i)ответ"]},
    ]
    cases = [
        # P-A: (?i) + Cyrillic case folding
        {"id": "P-A1", "probe": "P-A", "rule_set": "PA",
         "message": "ПРИВЕТ", "expect": "block", "actor": "human"},
        {"id": "P-A2", "probe": "P-A", "rule_set": "PA",
         "message": "привет", "expect": "block", "actor": "human"},
        {"id": "P-A3", "probe": "P-A", "rule_set": "PA",
         "message": "пРиВеТ!", "expect": "block", "actor": "human",
         "note": "edge punct"},
        # P-B: \b + Cyrillic word boundary
        {"id": "P-B1", "probe": "P-B", "rule_set": "PB",
         "message": "кот", "expect": "block", "actor": "human"},
        {"id": "P-B2", "probe": "P-B", "rule_set": "PB",
         "message": "коты", "expect": "allow", "actor": "human"},
        {"id": "P-B3", "probe": "P-B", "rule_set": "PB",
         "message": "скот", "expect": "allow", "actor": "human",
         "note": "\b must not fire inside word"},
        # P-C: ё/е equivalence class
        {"id": "P-C1", "probe": "P-C", "rule_set": "PC",
         "message": "енот", "expect": "block", "actor": "human"},
        {"id": "P-C2", "probe": "P-C", "rule_set": "PC",
         "message": "ёнот", "expect": "block", "actor": "human"},
        {"id": "P-C3", "probe": "P-C", "rule_set": "PC",
         "message": "ЕНОТ", "expect": "block", "actor": "human"},
        # P-G: Kazakh letters preserved (distinct codepoints)
        {"id": "P-G1", "probe": "P-G", "rule_set": "PG",
         "message": "қазақ", "expect": "block", "actor": "human"},
        {"id": "P-G2", "probe": "P-G", "rule_set": "PG",
         "message": "ҚАЗАҚ", "expect": "block", "actor": "human",
         "note": "casefold of қ/ғ/ү/ң must hold"},
        {"id": "P-G3", "probe": "P-G", "rule_set": "PG",
         "message": "qazaq", "expect": "allow", "actor": "human",
         "note": "translit is NOT covered by this pattern"},
        # P-H: Turkish-i edge — document actual behavior
        {"id": "P-H1", "probe": "P-H", "rule_set": "PH",
         "message": "İSTANBUL", "expect": "any", "actor": "human",
         "note": "document (?i) behavior on U+0130"},
        {"id": "P-H2", "probe": "P-H", "rule_set": "PH",
         "message": "istanbul", "expect": "block", "actor": "human"},
        # P-I: rule propagation delay (timed human sends)
        {"id": "P-I1", "probe": "P-I", "rule_set": "PA",
         "message": "ПРИВЕТ", "expect": "block", "actor": "human",
         "wait_seconds": 0.2,
         "note": ("send ~0.2s after rule creation")},
        {"id": "P-I2", "probe": "P-I", "rule_set": "PA",
         "message": "ПРИВЕТ", "expect": "block", "actor": "human",
         "wait_seconds": 1.0,
         "note": "send ~1s after rule creation"},
        {"id": "P-I3", "probe": "P-I", "rule_set": "PA",
         "message": "ПРИВЕТ", "expect": "block", "actor": "human",
         "wait_seconds": 3.0,
         "note": "send ~3s after rule creation"},
        # P-M: punctuation boundary with \b
        {"id": "P-M1", "probe": "P-M", "rule_set": "PB",
         "message": "кот!!!", "expect": "block", "actor": "human",
         "note": "\b boundary before !"},
        {"id": "P-M2", "probe": "P-M", "rule_set": "PB",
         "message": "(кот)", "expect": "block", "actor": "human"},
        # P-N: emoji/ZWJ around answer (substring pattern)
        {"id": "P-N1", "probe": "P-N", "rule_set": "PN",
         "message": "😀ответ😀", "expect": "block", "actor": "human"},
        {"id": "P-N2", "probe": "P-N", "rule_set": "PN",
         "message": "ответ️", "expect": "block", "actor": "human",
         "note": "VS16 after answer"},
        # P-K: two independent rules, same channel
        {"id": "P-K1", "probe": "P-K", "rule_set": "PA",
         "message": "ПРИВЕТ", "expect": "block", "actor": "human"},
        {"id": "P-K2", "probe": "P-K", "rule_set": "PB",
         "message": "кот", "expect": "block", "actor": "human"},
        {"id": "P-K3", "probe": "P-K", "rule_set": "PA",
         "message": "кот", "expect": "allow", "actor": "human",
         "note": "PA rule must not fire on кот"},
    ]
    auto_cases = [
        # P-D: pattern exactly 260 chars accepted
        {"id": "P-D", "probe": "P-D", "actor": "auto",
         "action": "create_rule_expect_ok",
         "patterns": ["a" * 260]},
        # P-E: 261 chars rejected
        {"id": "P-E", "probe": "P-E", "actor": "auto",
         "action": "create_rule_expect_error",
         "patterns": ["a" * 261]},
        # P-F: 11th pattern in one rule rejected
        {"id": "P-F", "probe": "P-F", "actor": "auto",
         "action": "create_rule_expect_error",
         "patterns": [f"qt2f{i}" for i in range(11)]},
        # P-L: exempt_channels > 50 -> API error shape (documented)
        {"id": "P-L", "probe": "P-L", "actor": "auto",
         "action": "exempt_overflow_expect_error"},
        # P-O: rule stays KEYWORD trigger with regex_patterns
        {"id": "P-O", "probe": "P-O", "actor": "auto",
         "action": "rule_shape", "patterns": ["(?i)qt2shape"]},
    ]
    return {
        "plan_version": PLAN_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                      time.gmtime()),
        "artifact_fingerprint": "conformance-matrix/1",
        "matching_mode": "whole_message",
        "rule_sets": rule_sets,
        "cases": cases,
        "auto_cases": auto_cases,
        "notes": [
            "P-J allow_list: not used by V2 — N/A by design.",
            ("P-I propagation: timed human sends; earliest safe "
             "window is derived from observed outcomes."),
        ],
    }


def cmd_matrix(args) -> int:
    plan = _matrix()
    Path(args.out).write_text(json.dumps(plan, ensure_ascii=False,
                                         indent=1), encoding="utf-8")
    print(f"matrix: {len(plan['cases'])} human cases, "
          f"{len(plan['auto_cases'])} auto cases -> {args.out}")
    return 0


# -------------------------------------------------------------------- run

def _log_path(args) -> Path:
    return Path(args.out or "probes.jsonl")


async def _run_auto_cases(client, guild_id, exempt, plan, log,
                          results_path) -> tuple[int, int]:
    """Returns (executed, failed). Each auto case creates at most one
    transient rule; the keyword budget is re-checked per case."""
    executed = failed = 0
    for case in plan.get("auto_cases") or []:
        kw = await _keyword_rule_count(client, guild_id)
        if kw + 1 > KEYWORD_RULE_LIMIT:
            rec = {"id": case.get("id"), "probe": case.get("probe"),
                   "action": case.get("action"), "actor": "auto",
                   "ok": False,
                   "observed": f"keyword budget full ({kw}) — skipped"}
            executed += 1
            failed += 1
            with results_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(
                    {**rec, "ts": time.strftime(
                        "%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
                    ensure_ascii=False) + "\n")
            continue
        rec = await _auto_probe(client, guild_id, exempt, case, log)
        executed += 1
        if not rec.get("ok"):
            failed += 1
        rec.update(ts=time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                    time.gmtime()),
                   expect="api_ok", agree=bool(rec.get("ok")))
        with results_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"  auto {rec['id']}: {'OK' if rec.get('ok') else 'FAIL'}"
              f" — {rec.get('observed', '')}")
    return executed, failed


async def _human_cases(client, guild_id, channel_id, plan, log,
                       results_path, tester_id, session_start):
    """Interactive guided probes. Returns count summary."""
    counts = {"planned": 0, "executed": 0, "skipped": 0,
              "failed": 0, "passed": 0, "unverified": 0}
    cases = plan.get("cases") or []
    counts["planned"] = len(cases)
    if tester_id is None:
        log("WARNING: no tester id (--tester / QT2_PROBE_TESTER_ID) "
            "— 'allowed' outcomes CANNOT be corroborated and will "
            "be marked human-reported (run cannot PASS)")
    log(f"\n{len(cases)} human probes. For EACH case type the message "
        "EXACTLY as shown, then report:")
    log("  b = blocked   a = allowed   s = skip   q = quit")
    for i, c in enumerate(cases):
        print(f"\n[{i+1}/{len(cases)}] {c.get('id') or c.get('probe')} "
              f"expect={str(c['expect']).upper()}"
              + (f" set={c.get('rule_set')}" if c.get("rule_set") else ""))
        if c.get("note"):
            print(f"  note: {c['note']}")
        wait = float(c.get("wait_seconds") or 0)
        if wait:
            print(f"  WAIT {wait}s THEN TYPE EXACTLY:")
            for left in range(int(wait * 10), 0, -1):
                print(f"\r    {left / 10:.1f}s ", end="", flush=True)
            print()
        else:
            print(f"  TYPE EXACTLY: {c['message']!r}")
        while True:
            ans = input("  [b/a/s/q] ").strip().lower()
            if ans in ("b", "a", "s", "q"):
                break
            print("  ?")
        if ans == "q":
            print("  quit requested — remaining cases unexecuted")
            break
        if ans == "s":
            counts["skipped"] += 1
            rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                       time.gmtime()),
                   "id": c.get("id"), "probe": c.get("probe"),
                   "message": c["message"], "expect": c["expect"],
                   "actual": "skipped", "agree": None,
                   "verified": False}
            with results_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            continue
        actual = "block" if ans == "b" else "allow"
        agree = (actual == c["expect"]) if c["expect"] != "any" else None
        # Verification levels:
        #  - allowed outcomes REQUIRE channel-history corroboration
        #    (exact content + tester author + fresh timestamp);
        #  - blocked outcomes are inherently human-reported (a blocked
        #    message leaves no channel trace) — marked as such.
        corr = None
        verified = None
        if actual == "allow":
            corr = await _corroborate_allowed(
                client, channel_id, c["message"], tester_id,
                session_start)
            verified = bool(
                corr and corr.get("found")
                and corr.get("tester_match") is True
                and corr.get("fresh") is True)
        elif actual == "block":
            verified = "human_reported"
        counts["executed"] += 1
        if agree is False:
            counts["failed"] += 1
        elif agree is True:
            if verified is True:
                counts["passed"] += 1
            elif verified == "human_reported":
                counts["passed"] += 1   # blocked: human report only
            else:
                counts["unverified"] += 1
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                   time.gmtime()),
               "id": c.get("id"), "probe": c.get("probe"),
               "rule_set": c.get("rule_set"),
               "message": c["message"], "expect": c["expect"],
               "actual": actual, "agree": agree,
               "verification": ("corroborated" if verified is True
                                else verified or "none"),
               "corroboration": corr,
               "alias": c.get("alias"),
               "fingerprint": plan.get("artifact_fingerprint")}
        with results_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        verdict = ("OK " if agree else ("ANY" if agree is None
                                        else "MISMATCH"))
        vtag = {"corroborated": "verified", True: "verified",
                "human_reported": "human-only"}.get(
                    verified, "UNVERIFIED")
        print(f"  -> {verdict} [{vtag}] (expect {c['expect']}, "
              f"got {actual})")
    return counts


async def _session(args) -> int:
    if not args.plan:
        raise ProbeAbort("run requires --plan")
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    guild_id, channel_id = _check_target(args)
    tester_id = _tester_id(args)
    results_path = _log_path(args)
    session_start = time.time()
    state = _read_state()
    if state and not state.get("corrupt"):
        print(f"WARNING: prior probe state found "
              f"(run {state.get('run_id')}, rules "
              f"{state.get('rule_ids')}) — will attempt cleanup first")

    def log(msg: str) -> None:
        print(msg, flush=True)

    run_id = uuid.uuid4().hex[:8]
    _acquire_lock(run_id)          # single-runner guarantee
    client = await _client()
    rule_ids: list[int] = []
    try:
        identity = await _bot_identity(client)
        log(f"bot identity verified: @{identity['username']} "
            f"({identity['id']})")
        # crash recovery: state rules + stale orphans only
        if state and not state.get("corrupt"):
            for rid in state.get("rule_ids") or []:
                await _delete_rule(client, guild_id, int(rid), log)
            _write_state(None)
        exempt = await _preflight(client, guild_id, channel_id, log)

        # AUTO cases run BEFORE persistent rule_sets: each creates at
        # most one transient rule, and the matrix's 6 persistent sets
        # would otherwise exhaust the 6-keyword-rule budget.
        auto_exec = auto_fail = 0
        if plan.get("auto_cases"):
            auto_exec, auto_fail = await _run_auto_cases(
                client, guild_id, exempt, plan, log, results_path)

        if getattr(args, "auto_only", False):
            counts = {"planned": 0, "executed": 0, "skipped": 0,
                      "failed": 0, "passed": 0, "unverified": 0}
        else:
            rule_ids = await _setup_rules(client, guild_id,
                                          channel_id, plan, log,
                                          exempt)
            counts = await _human_cases(
                client, guild_id, channel_id, plan, log,
                results_path, tester_id, session_start)

        total_planned = counts["planned"] + auto_exec
        executed = counts["executed"] + auto_exec
        failed = counts["failed"] + auto_fail
        skipped = counts["skipped"]
        unverified = counts.get("unverified", 0)
        passed = counts["passed"] + (auto_exec - auto_fail)
        print("\n=== RESULT ===")
        print(f"planned={total_planned} executed={executed} "
              f"passed={passed} failed={failed} skipped={skipped} "
              f"unverified={unverified}")
        # PASS only when EVERYTHING planned was executed AND verified:
        # skipped/unexecuted/uncorroborated cases are NOT verified.
        ok = (executed == total_planned and failed == 0
              and skipped == 0 and unverified == 0 and executed > 0)
        print("VERDICT:", "PASS" if ok else "INCOMPLETE/FAIL")
        return 0 if ok else 2
    finally:
        if rule_ids:
            await _teardown(client, guild_id, rule_ids, log)
        await client.close()
        _release_lock()


def cmd_run(args) -> int:
    return asyncio.run(_session(args))


async def _cleanup(args) -> int:
    guild_id, _channel_id = _check_target(args)

    def log(msg: str) -> None:
        print(msg, flush=True)

    client = await _client()
    try:
        removed = await _sweep_orphans(client, guild_id, log)
        state = _read_state()
        if state and not state.get("corrupt"):
            for rid in state.get("rule_ids") or []:
                await _delete_rule(client, guild_id, int(rid), log)
            _write_state(None)
        remaining = [r for r in await _list_rules(client, guild_id)
                     if str(r.get("name", "")).startswith(RULE_PREFIX)]
        print(f"cleanup done: swept={removed} "
              f"state_rules_cleared={bool(state)} "
              f"remaining_probe_rules={len(remaining)}")
        return 0 if not remaining else 2
    finally:
        await client.close()


def cmd_cleanup(args) -> int:
    return asyncio.run(_cleanup(args))


async def _status(args) -> int:
    guild_id, channel_id = _check_target(args)
    client = await _client()
    try:
        rules = await _list_rules(client, guild_id)
        probe = [r for r in rules
                 if str(r.get("name", "")).startswith(RULE_PREFIX)]
        state = _read_state()
        print(json.dumps({
            "guild_id": guild_id, "channel_id": channel_id,
            "total_rules": len(rules),
            "probe_rules": [{"id": r.get("id"),
                             "name": r.get("name")} for r in probe],
            "state_file": state,
        }, ensure_ascii=False, indent=1))
        return 0
    finally:
        await client.close()


def cmd_status(args) -> int:
    return asyncio.run(_status(args))


# ------------------------------------------------------------- guide UX

_GUIDE_STATE = ".qt2_probe_guide.json"


def _guide_state() -> dict:
    p = Path(_GUIDE_STATE)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — corrupt state ->
            # fresh guide, never trusted.
            return {"corrupt": True, "done": []}
    return {"done": []}


def _guide_save(st: dict) -> None:
    Path(_GUIDE_STATE).write_text(
        json.dumps(st, ensure_ascii=False, indent=1),
        encoding="utf-8")


def cmd_guide(args) -> int:
    """Emit Discord-ready instruction batches for the human tester.

    No terminal/env needed by the owner: each batch lists the exact
    message to type and the expected verdict; tester replies in the
    probe channel with ``QT2 <case-id> B`` (blocked) or
    ``QT2 <case-id> A`` (allowed) — collectable via channel history.
    State file tracks completed case ids for pause/resume.
    """
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    cases = [c for c in plan.get("cases", [])
             if c.get("actor") == "human"]
    auto = [c for c in plan.get("auto_cases", [])]
    st = _guide_state()
    done = set(st.get("done") or [])
    todo = [c for c in cases if c.get("id") not in done]
    batch_n = int(getattr(args, "batch", 10) or 10)
    out = {
        "channel": "quiz_probe",
        "tester_reply_format": "QT2 <case-id> B|A",
        "auto_cases": len(auto),
        "total_human": len(cases), "remaining": len(todo),
        "completed": len(done),
        "batches": [],
    }
    for bi in range(0, len(todo), batch_n):
        chunk = todo[bi:bi + batch_n]
        out["batches"].append({
            "batch": bi // batch_n + 1,
            "cases": [{
                "id": c.get("id"), "probe": c.get("probe"),
                "type_exactly": c.get("message"),
                "expect": c.get("expect"),
                "note": c.get("note"),
                "wait_seconds": c.get("wait_seconds"),
                "reply": f"QT2 {c.get('id')} "
                         f"{'B' if c.get('expect') == 'block' else 'A'}",
            } for c in chunk],
        })
    Path(args.out).write_text(
        json.dumps(out, ensure_ascii=False, indent=1),
        encoding="utf-8")
    print(f"guide -> {args.out}: {len(todo)} remaining human cases "
          f"in {len(out['batches'])} batch(es), "
          f"{len(auto)} auto cases (run separately)")
    return 0


def cmd_guide_done(args) -> int:
    """Mark case ids complete (pause/resume bookkeeping)."""
    st = _guide_state()
    done = set(st.get("done") or [])
    for cid in args.ids:
        done.add(cid)
    st["done"] = sorted(done)
    _guide_save(st)
    print(f"marked {len(args.ids)} case(s) done; "
          f"total completed={len(done)}")
    return 0


_REPLY_RE = re.compile(r"^\s*QT2\s+(\S+)\s+([BA])\b",
                       re.IGNORECASE)


async def _collect(args) -> int:
    """Auto-collect tester verdicts from channel history.

    Tester replies ``QT2 <case-id> B`` (blocked) or ``QT2 <case-id>
    A`` (allowed). 'A' verdicts are corroborated by locating the
    exact typed message in the same history window (tester author);
    'B' verdicts are human-reported (blocked leaves no trace).
    Writes probes-collect.jsonl + prints PASS/FAIL/NOT VERIFIED.
    """
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    _guild_id, channel_id = _check_target(args)
    tester_id = _tester_id(args)
    by_id = {c.get("id"): c for c in plan.get("cases", [])}
    client = await _client()
    try:
        msgs = await client.http.request(
            _route("GET", "/channels/{channel_id}/messages",
                   channel_id=channel_id),
            params={"limit": 100})
    finally:
        await client.close()
    replies = {}
    contents = {}   # exact content -> author_id (for 'A' corroboration)
    for m in msgs or []:
        content = str(m.get("content") or "")
        author = int((m.get("author") or {}).get("id", 0) or 0)
        mm = _REPLY_RE.match(content)
        if mm:
            replies[mm.group(1).upper()] = mm.group(2).upper()
        if author == (tester_id or -1):
            contents.setdefault(content, author)
    out_path = Path(args.out)
    counts = {"pass": 0, "fail": 0, "unverified": 0, "pending": 0}
    lines = []
    for cid, c in sorted(by_id.items()):
        verdict = replies.get(str(cid).upper())
        if verdict is None:
            counts["pending"] += 1
            continue
        actual = "block" if verdict == "B" else "allow"
        # 'A' claims need the typed message visible in history.
        verified = "human_reported" if verdict == "B" else None
        if verdict == "A":
            want = str(c.get("message") or "")
            verified = ("corroborated"
                        if contents.get(want) == tester_id
                        else "UNVERIFIED")
        agree = (actual == c.get("expect")) \
            if c.get("expect") != "any" else None
        if agree is False:
            counts["fail"] += 1
        elif agree is True and verified in ("corroborated",
                                            "human_reported"):
            counts["pass"] += 1
        else:
            counts["unverified"] += 1
        lines.append({"id": cid, "expect": c.get("expect"),
                      "reported": actual, "agree": agree,
                      "verification": verified})
    out_path.write_text(
        "".join(json.dumps(ln, ensure_ascii=False) + "\n"
                for ln in lines), encoding="utf-8")
    print(json.dumps({"collected": len(lines), **counts,
                      "out": str(out_path)}, ensure_ascii=False))
    return 0 if counts["fail"] == 0 and counts["pending"] == 0 \
        and counts["unverified"] == 0 and counts["pass"] > 0 else 2


# ------------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="artifact -> probe plan")
    p.add_argument("--artifact", action="append", required=True)
    p.add_argument("--out", default="probes.json")
    p.add_argument("--limit", type=int, default=200)
    p.set_defaults(fn=cmd_plan)

    m = sub.add_parser("matrix", help="P-A..P-O conformance matrix")
    m.add_argument("--out", default="matrix.json")
    m.set_defaults(fn=cmd_matrix)

    g = sub.add_parser("guide", help="Discord-ready tester batches")
    g.add_argument("--plan", required=True)
    g.add_argument("--out", default="guide.json")
    g.add_argument("--batch", type=int, default=10)
    g.set_defaults(fn=cmd_guide)

    gd = sub.add_parser("guide-done", help="mark cases completed")
    gd.add_argument("ids", nargs="+")
    gd.set_defaults(fn=cmd_guide_done)

    cl = sub.add_parser("collect", help="auto-collect tester verdicts")
    cl.add_argument("--plan", required=True)
    cl.add_argument("--guild", required=True)
    cl.add_argument("--channel", required=True)
    cl.add_argument("--out", default="probes-collect.jsonl")
    cl.add_argument("--tester", default=None)
    cl.set_defaults(fn=lambda a: asyncio.run(_collect(a)))

    for name, fn in (("run", cmd_run), ("cleanup", cmd_cleanup),
                     ("status", cmd_status)):
        r = sub.add_parser(name)
        r.add_argument("--plan", default=None)
        r.add_argument("--guild", required=True)
        r.add_argument("--channel", required=True)
        r.add_argument("--out", default="probes.jsonl")
        if name == "run":
            r.add_argument("--auto-only", action="store_true",
                           help="run only automated API cases")
            r.add_argument("--tester", default=None,
                           help="ordinary tester account id "
                                "(or QT2_PROBE_TESTER_ID)")
        r.set_defaults(fn=fn)
    args = ap.parse_args()
    try:
        return args.fn(args)
    except ProbeAbort as e:
        print(f"ABORT: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
