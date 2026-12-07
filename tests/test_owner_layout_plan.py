from copy import deepcopy
import pytest
from tools.owner_layout_plan import plan, fingerprint


def fixture():
    snapshot = {
        "guild": {"id": 1},
        "channels": [
            {"id": 10, "name": "old", "type": "text", "category_id": 20, "position": 2,
             "permission_overwrites": [{"target_id": 1, "permissions": {"read_messages": False}}]},
            {"id": 11, "name": "hidden", "type": "text"},
            {"id": 20, "name": "old cat", "type": "category"},
        ],
        "roles": [{"id": 30, "name": "old role", "managed": False, "position": 4},
                  {"id": 31, "name": "bot", "managed": True}],
    }
    manifest = {"guild_id": "1", "categories": [{"id": "20", "name": "new cat", "type": "category"}],
                "channels": [{"id": "10", "name": "new", "type": "text"}],
                "protected_channel_ids": ["11"], "protected_role_ids": [], "manual_review": []}
    catalog = [{"id": "color", "name": "new role"}, {"id": "bot", "name": "new bot"}]
    return snapshot, manifest, catalog


def test_read_only_and_rollback_names():
    s, m, c = fixture()
    old = deepcopy(s)
    r = plan(s, m, c, {"color": 30})
    assert s == old
    assert len(r["operations"]) == 3
    assert r["unlisted_channels_keep"] == 1
    assert r["operations"][1]["before"] == "old"
    assert r["operations"][1]["parent"] == 20
    assert r["release_ready"] is False
    assert r["blocked"][0]["key"] == "bot"


def test_wrong_guild():
    s, m, c = fixture()
    m["guild_id"] = "2"
    with pytest.raises(ValueError, match="wrong guild"):
        plan(s, m, c, {})


def test_protected_and_managed_and_type():
    s, m, c = fixture()
    m["channels"] += [{"id": "11", "name": "public", "type": "text"}]
    s["channels"][0]["type"] = "forum"
    r = plan(s, m, c, {"color": 30, "bot": 31})
    assert len(r["blocked"]) == 3
    assert not any(x["id"] in ("10", "11", "31") for x in r["operations"])


def test_drift_and_idempotency():
    s, m, c = fixture()
    old = fingerprint(s)
    s["channels"][0]["permission_overwrites"][0]["permissions"]["read_messages"] = True
    assert fingerprint(s) != old
    r = plan(s, m, c, {"color": 30})
    for op in r["operations"]:
        rows = s["channels"] if op["kind"] == "channel" else s["roles"]
        next(row for row in rows if str(row["id"]) == op["id"])["name"] = op["after"]
    assert plan(s, m, c, {"color": 30})["operations"] == []


def test_duplicate_role_mapping_blocks_release():
    s, m, c = fixture()
    r = plan(s, m, c, {"color": 30, "bot": 30})
    assert any(x["reason"] == "duplicate target" for x in r["blocked"])
    assert r["release_ready"] is False
