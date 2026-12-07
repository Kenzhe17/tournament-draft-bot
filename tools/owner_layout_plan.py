"""Read-only owner layout plan. No Discord API writes or automatic migration."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def fingerprint(snapshot):
    # Preserve ACL and role hierarchy in the drift check; no raw ACL in output.
    data = {
        "guild": snapshot.get("guild"),
        "channels": sorted(snapshot["channels"], key=lambda r: int(r["id"])),
        "roles": sorted(snapshot["roles"], key=lambda r: int(r["id"])),
        "configured_channel_bindings": snapshot.get("configured_channel_bindings"),
        "configured_role_bindings": snapshot.get("configured_role_bindings"),
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def plan(snapshot, manifest, catalog, role_map):
    gid = str(snapshot["guild"]["id"])
    if gid != str(manifest["guild_id"]):
        raise ValueError("wrong guild")
    channels = {str(c["id"]): c for c in snapshot["channels"]}
    roles = {str(r["id"]): r for r in snapshot["roles"]}
    if len(channels) != len(snapshot["channels"]) or len(roles) != len(snapshot["roles"]):
        raise ValueError("duplicate snapshot IDs")
    operations, blocked = [], []
    protected_channels = set(manifest["protected_channel_ids"])
    protected_roles = set(manifest["protected_role_ids"])
    used = set()

    def add(kind, rid, wanted, current, expected_type=None):
        reason = None
        if (kind, rid) in used:
            reason = "duplicate target"
        elif current is None:
            reason = "missing ID"
        elif kind == "channel" and (rid in protected_channels or current.get("type") != expected_type):
            reason = "protected channel or type mismatch"
        elif kind == "role" and (rid in protected_roles or current.get("managed")):
            reason = "protected or managed role"
        used.add((kind, rid))
        if reason:
            blocked.append({"kind": kind, "id": rid, "reason": reason})
            return
        if current["name"] != wanted:
            operations.append({"kind": kind, "id": rid, "before": current["name"],
                               "after": wanted, "type": expected_type,
                               "parent": current.get("category_id"),
                               "position": current.get("position")})

    for row in manifest["categories"] + manifest["channels"]:
        rid = str(row["id"])
        add("channel", rid, row["name"], channels.get(rid), row["type"])
    for asset in catalog:
        key = asset["id"]
        if key not in role_map:
            blocked.append({"kind": "role", "key": key, "reason": "unbound role; review reuse or provision"})
            continue
        rid = str(role_map[key])
        add("role", rid, manifest.get("role_name_overrides", {}).get(key, asset["name"]), roles.get(rid))

    return {
        "mode": "read_only_candidate",
        "pending_create_categories": manifest.get("create_categories", []),
        "pending_create_channels": manifest.get("create_channels", []),
        "pending_moves": manifest.get("move_channels", []),
        "pending_retire_channels": manifest.get("retire_channels", []),
        "pending_retire_roles": manifest.get("retire_roles", []),
        "pending_extra_role_renames": manifest.get("extra_role_renames", []),
        "pending_hidden_renames": manifest.get("historical_hidden_renames", []),
        "conditional_booster_reuse_keys": manifest.get("conditional_booster_reuse_keys", []),
        "role_visual_spec": [dict(key=a["id"], name=manifest.get("role_name_overrides", {}).get(a["id"], a["name"]), colors=a.get("colors"), icon_file=a.get("file"), group=a.get("group"), candidate_role_id=role_map.get(a["id"])) for a in catalog],
        "guild_id": gid, "snapshot_generated_at": snapshot.get("generated_at_utc"),
        "fingerprint": fingerprint(snapshot), "operations": operations,
        "blocked": blocked, "manual_review": manifest["manual_review"],
        "unlisted_channels_keep": len(set(channels) - {rid for kind, rid in used if kind == "channel"}),
        "unlisted_roles_keep": len(set(roles) - {rid for kind, rid in used if kind == "role"}),
        "release_ready": False,  # fresh live inventory, ACL and owner approval outside this tool
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--snapshot", type=Path, required=True)
    p.add_argument("--manifest", type=Path, default=ROOT / "docs/owner_server_layout_manifest.json")
    p.add_argument("--role-map", type=Path, help="Explicit, owner-confirmed mapping; omit to report unknown roles")
    args = p.parse_args()
    read = lambda path: json.loads(path.read_text(encoding="utf-8"))
    manifest = read(args.manifest)
    # Owner-supplied mapping is a candidate only; explicitly gated booster
    # reuse is never included in the default rename candidate set.
    mapping = read(args.role_map) if args.role_map else {
        k: v for k, v in manifest.get("role_bindings", {}).items()
        if k not in manifest.get("conditional_booster_reuse_keys", [])
    }
    report = plan(read(args.snapshot), manifest,
                  read(ROOT / "assets/roles/catalog.json"), mapping)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
