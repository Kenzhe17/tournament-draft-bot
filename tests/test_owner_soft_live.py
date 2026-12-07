from copy import deepcopy

import pytest

from tools.owner_soft_live import GUILD_ID, plan, digest, apply, public_report


def fixture(tmp_path):
    snap = {
        "guild": {"id": GUILD_ID, "features": ["ROLE_ICONS", "ENHANCED_ROLE_COLORS"]},
        "bot_roles": ["90"],
        "roles": [
            {"id": GUILD_ID, "permissions": "0", "position": 0},
            {"id": "90", "permissions": "8", "position": 10},
            {"id": "30", "name": "old role", "permissions": "0", "position": 3, "managed": False},
            {"id": "31", "name": "old booster", "permissions": "0", "position": 2, "managed": False},
        ],
        "channels": [
            {"id": "10", "name": "old", "type": 0, "position": 1,
             "parent_id": "20", "permission_overwrites": []},
            {"id": "11", "name": "external", "type": 2, "position": 2,
             "permission_overwrites": []},
        ],
    }
    manifest = {
        "guild_id": GUILD_ID, "categories": [],
        "channels": [{"id": "10", "name": "new", "type": "text"},
                     {"id": "11", "name": "new external", "type": "voice"}],
        "protected_channel_ids": ["11"], "protected_role_ids": [],
        "role_bindings": {"regular": "30", "boost": "31"},
        "conditional_booster_reuse_keys": ["boost"], "extra_role_renames": [],
        "role_name_overrides": {"regular": "crimson"},
    }
    catalog = [
        {"id": "regular", "name": "new role", "group": "regular",
         "colors": ["#E53945", "#FF8075"], "file": "roles/icon.png"},
        {"id": "boost", "name": "exclusive", "group": "booster",
         "colors": ["#9160EB", "#F18CD9"], "file": "roles/icon.png"},
    ]
    (tmp_path / "icon.png").write_bytes(bytes.fromhex("89504e470d0a1a0a"))
    return snap, manifest, catalog


def test_plan_read_only_and_visual_assets(tmp_path):
    s, m, c = fixture(tmp_path)
    before = deepcopy(s)
    r = plan(s, m, c, tmp_path)
    assert s == before
    assert [o["id"] for o in r["operations"]] == ["10", "30"]
    assert r["operations"][1]["payload"]["colors"]["secondary_color"] == 0xFF8075
    assert r["operations"][1]["payload"]["name"] == "crimson"
    assert "data:image" not in str(public_report(r))
    assert {o["id"] for o in r["blocked"]} == {"11", "boost"}


def test_privileged_color_and_missing_features_fail_closed(tmp_path):
    s, m, c = fixture(tmp_path)
    s["roles"][2]["permissions"] = "8"
    assert [o["id"] for o in plan(s, m, c, tmp_path)["operations"]] == ["10"]
    s["roles"][2]["permissions"] = "0"
    s["guild"]["features"] = []
    assert [o["id"] for o in plan(s, m, c, tmp_path)["operations"]] == ["10"]
    s["guild"]["features"] = ["ROLE_ICONS", "ENHANCED_ROLE_COLORS"]
    s["channels"][0]["permission_overwrites"] = [{"id": "30", "type": 0}]
    assert [o["id"] for o in plan(s, m, c, tmp_path)["operations"]] == ["10"]


def test_apply_rejects_stale_digest_without_network(tmp_path):
    s, m, c = fixture(tmp_path)
    r = plan(s, m, c, tmp_path)
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        apply(None, r, "wrong", tmp_path / "journal.jsonl")
    assert not (tmp_path / "journal.jsonl").exists()


def test_apply_only_cosmetic_patch_and_verify(tmp_path):
    s, m, c = fixture(tmp_path)
    r = plan(s, m, c, tmp_path)

    class Fake:
        def __init__(self):
            self.calls = []

        def call(self, method, path, payload):
            self.calls.append((method, path, payload))
            op = next(o for o in r["operations"] if path.endswith("/" + o["id"]))
            return {**op["before"], **payload, "icon": "discord_hash"}

    api = Fake()
    apply(api, r, digest(r), tmp_path / "journal.jsonl")
    assert len(api.calls) == 2
    assert all(method == "PATCH" for method, _, _ in api.calls)
    assert set(api.calls[0][2]) == {"name"}
    assert set(api.calls[1][2]) == {"name", "colors", "icon", "unicode_emoji"}
    assert len((tmp_path / "journal.jsonl").read_text().splitlines()) == 4
