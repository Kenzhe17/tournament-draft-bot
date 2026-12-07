"""Owner Soft migration, phase 1: live GET preflight and reviewed cosmetic PATCH.

Never creates/deletes objects, changes ACLs, role assignments or positions.
Booster-only roles, admin ambiguity, moves and retirement remain gated.
Run using the bot token already present in the trusted runtime; never print it.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
GUILD_ID = "1196165488565289012"
API = "https://discord.com/api/v10"
TYPES = {"text": 0, "voice": 2, "category": 4, "news": 5, "forum": 15}
ADMINISTRATOR = 1 << 3


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class DiscordAPI:
    def __init__(self, token):
        if not token:
            raise RuntimeError("Bot token environment variable missing")
        self.token = token

    def call(self, method, path, body=None):
        if method not in ("GET", "PATCH") or not path.startswith("/"):
            raise ValueError("phase 1 supports only GET and PATCH")
        headers = {"Authorization": "Bot " + self.token,
                   "User-Agent": "DiscordBot (https://github.com/Kenzhe17/tournament-draft-bot, 1.0)",
                   "Content-Type": "application/json",
                   "X-Audit-Log-Reason": "Owner approved Soft phase 1"}
        for _ in range(5):
            req = Request(API + path, headers=headers, method=method,
                          data=None if body is None else json.dumps(body).encode())
            try:
                with urlopen(req, timeout=30) as response:
                    return json.load(response)
            except HTTPError as exc:
                if exc.code != 429:
                    raise RuntimeError(f"Discord HTTP {exc.code}: {method} {path}") from None
                retry = float(json.load(exc).get("retry_after", 1))
                if retry > 60:
                    raise RuntimeError("Discord rate limit exceeds safe retry") from None
                time.sleep(max(retry, 0.1))
        raise RuntimeError("Discord rate limit retry exhausted")

    def snapshot(self):
        user = self.call("GET", "/users/@me")
        guild = self.call("GET", f"/guilds/{GUILD_ID}")
        member = self.call("GET", f"/guilds/{GUILD_ID}/members/{user['id']}")
        return {"guild": guild, "bot_roles": member["roles"],
                "channels": self.call("GET", f"/guilds/{GUILD_ID}/channels"),
                "roles": self.call("GET", f"/guilds/{GUILD_ID}/roles")}


def plan(snapshot, manifest, catalog, asset_root):
    if str(snapshot["guild"]["id"]) != GUILD_ID or str(manifest["guild_id"]) != GUILD_ID:
        raise ValueError("wrong guild")
    roles = {str(r["id"]): r for r in snapshot["roles"]}
    channels = {str(c["id"]): c for c in snapshot["channels"]}
    if len(roles) != len(snapshot["roles"]) or len(channels) != len(snapshot["channels"]):
        raise ValueError("duplicate live IDs")
    bot_role_ids = set(map(str, snapshot["bot_roles"])) | {GUILD_ID}
    if not bot_role_ids <= roles.keys():
        raise ValueError("bot role missing in live inventory")
    bot_roles = [roles[r] for r in bot_role_ids]
    # Conservative: require Administrator for this phase; never grant permissions.
    if not any(int(r["permissions"]) & ADMINISTRATOR for r in bot_roles):
        raise ValueError("phase 1 requires existing bot Administrator permission")
    top = max(r["position"] for r in bot_roles)
    features = set(snapshot["guild"].get("features", []))
    operations, blocked = [], []
    used = set()

    def block(kind, rid, reason):
        blocked.append({"kind": kind, "id": rid, "reason": reason})

    def add(kind, rid, current, payload):
        if (kind, rid) in used:
            raise ValueError("duplicate target " + rid)
        used.add((kind, rid))
        operations.append({"kind": kind, "id": rid, "before": current, "payload": payload})

    # Generic phase deliberately excludes external voice controls and hidden MM.
    for row in manifest["categories"] + manifest["channels"]:
        rid = str(row["id"])
        current = channels.get(rid)
        if rid in manifest["protected_channel_ids"]:
            block("channel", rid, "integration-protected; separate verified name-only step")
        elif current is None or current["type"] != TYPES[row["type"]]:
            block("channel", rid, "missing or wrong channel type")
        elif current["name"] != row["name"]:
            before = {k: current.get(k) for k in
                      ("name", "type", "parent_id", "position", "permission_overwrites")}
            add("channel", rid, before, {"name": row["name"]})

    mapping = manifest["role_bindings"]
    conditional = set(manifest["conditional_booster_reuse_keys"])
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("duplicate role map")
    for asset in catalog:
        key = asset["id"]
        rid = str(mapping.get(key, ""))
        if key in conditional or not rid:
            block("role", key, "booster membership or admin/organizer mapping requires review")
            continue
        r = roles.get(rid)
        if (not r or rid in manifest["protected_role_ids"] or r.get("managed")
                or r["position"] >= top or int(r["permissions"]) != 0):
            block("role", rid, "missing, protected, managed, high or privileged")
            continue
        if asset["group"] in ("regular", "booster") and any(
            str(o["id"]) == rid and int(o["type"]) == 0
            for c in channels.values() for o in c.get("permission_overwrites", [])
        ):
            block("role", rid, "color role has a channel ACL dependency")
            continue
        if "ROLE_ICONS" not in features:
            block("role", rid, "ROLE_ICONS unavailable; do not silently omit icon")
            continue
        gradient = asset["group"] in ("regular", "booster")
        if gradient and "ENHANCED_ROLE_COLORS" not in features:
            block("role", rid, "enhanced role colors unavailable; do not silently flatten")
            continue
        icon = (asset_root / Path(asset["file"]).name).read_bytes()
        if not icon.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("invalid icon asset: " + key)
        colors = {"primary_color": int(asset["colors"][0][1:], 16),
                  "secondary_color": int(asset["colors"][1][1:], 16) if gradient else None,
                  "tertiary_color": None}
        payload = {"name": manifest.get("role_name_overrides", {}).get(key, asset["name"]),
                   "colors": colors, "icon": "data:image/png;base64," + base64.b64encode(icon).decode(),
                   "unicode_emoji": None}
        before = {k: r.get(k) for k in ("name", "permissions", "managed", "position",
                                         "hoist", "mentionable", "colors", "color", "icon", "unicode_emoji")}
        add("role", rid, before, payload)

    # Extra semantic access roles: preserve all properties except display name.
    for row in manifest.get("extra_role_renames", []):
        rid = row["id"]
        r = roles.get(rid)
        if (not r or r.get("managed") or r["position"] >= top
                or int(r["permissions"]) != 0 or rid == GUILD_ID):
            block("role", rid, "extra role missing, managed, high or privileged")
            continue
        if r["name"] != row["name"]:
            add("role", rid, {k: r.get(k) for k in ("name", "permissions", "position",
                "managed", "hoist", "mentionable", "colors", "icon")}, {"name": row["name"]})

    return {"guild_id": GUILD_ID, "bot_top": top, "features": sorted(features),
            "operations": operations, "blocked": blocked,
            "pending": ["new card channels", "staff category/moves", "booster audit",
                        "route/settings migration", "panel publishing", "retirement", "hierarchy"]}


def public_report(report):
    # Do not dump image data or channel ACLs in stdout.
    return {**{k: v for k, v in report.items() if k != "operations"},
            "fingerprint": digest(report), "operations": [
                {"kind": o["kind"], "id": o["id"], "before": o["before"]["name"],
                 "after": o["payload"]["name"], "visual_update": "icon" in o["payload"]}
                for o in report["operations"]]}


def apply(api, report, approved_digest, journal):
    if digest(report) != approved_digest:
        raise ValueError("review fingerprint mismatch; run fresh preflight")
    # No automatic rollback/delete: stop on first error; journal before and after.
    with journal.open("x", encoding="utf-8") as out:
        for op in report["operations"]:
            kind, rid = op["kind"], op["id"]
            path = f"/channels/{rid}" if kind == "channel" else f"/guilds/{GUILD_ID}/roles/{rid}"
            entry = {"id": rid, "kind": kind, "before": op["before"], "after": op["payload"]["name"]}
            out.write(json.dumps({"event": "intent", **entry}, ensure_ascii=False) + "\n")
            out.flush()
            result = api.call("PATCH", path, op["payload"])
            if result.get("name") != op["payload"]["name"]:
                raise RuntimeError("Discord name echo mismatch: " + rid)
            if "colors" in op["payload"]:
                if result.get("colors") != op["payload"]["colors"] or not result.get("icon"):
                    raise RuntimeError("Discord role visual echo mismatch: " + rid)
            for field in ("permissions", "position", "managed", "hoist", "mentionable",
                          "parent_id", "permission_overwrites", "type"):
                if field in op["before"] and op["before"][field] != result.get(field):
                    raise RuntimeError("unexpected nonvisual change: " + rid + " " + field)
            out.write(json.dumps({"event": "verified", "id": rid, "kind": kind}) + "\n")
            out.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token-env", default="DISCORD_TOKEN")
    parser.add_argument("--apply-fingerprint", help="explicit reviewed SHA256 from fresh preflight")
    parser.add_argument("--journal", type=Path)
    args = parser.parse_args()
    api = DiscordAPI(os.environ.get(args.token_env, ""))
    report = plan(api.snapshot(), read(ROOT / "docs/owner_server_layout_manifest.json"),
                  read(ROOT / "assets/roles/catalog.json"), ROOT / "assets/roles")
    print(json.dumps(public_report(report), ensure_ascii=False, indent=2))
    if args.apply_fingerprint:
        if args.journal is None:
            parser.error("--journal required with --apply-fingerprint")
        apply(api, report, args.apply_fingerprint, args.journal)
        print("Phase 1 cosmetic edits verified; pending operations are NOT applied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
