"""I9.6 — discord_provision: dry-run аудит по snapshot."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools import discord_provision as dp


def _snap(**kw):
    base = {
        "guild_id": 1, "premium_tier": 2, "boost_count": 10,
        "bot_top_position": 100, "bot_can_manage_roles": True,
        "roles": [], "emojis": [],
    }
    base.update(kw)
    return base


def test_desired_counts():
    roles = dp.desired_roles()
    emojis = dp.desired_emojis()
    assert len(roles) == 29           # 20 цветовых + 9 доп.
    assert sum(1 for r in roles if r["is_color"]) == 20
    assert len(emojis) == 35           # 15 core + 20 badge_* (I9.7)
    badge_names = {e["name"] for e in emojis if e["name"].startswith("badge_")}
    assert len(badge_names) == 20
    groups = {}
    for r in roles:
        groups[r["group"]] = groups.get(r["group"], 0) + 1
    assert groups == {"regular": 15, "booster": 5,
                      "notification": 3, "functional": 6}


def test_audit_empty_guild_creates_all(tmp_path, monkeypatch):
    monkeypatch.setattr(dp, "JOURNAL_PATH", tmp_path / "j.jsonl")
    rep = dp.audit_snapshot(_snap())
    assert rep["roles_create"] == 29
    assert rep["emoji_create"] == 35
    assert rep["role_map_suggestion"] == {}


def test_audit_existing_no_duplicates(tmp_path, monkeypatch):
    """Идемпотентность: существующая роль по имени → use_existing,
    дубликат не создаётся; role_map_suggestion содержит её ID."""
    monkeypatch.setattr(dp, "JOURNAL_PATH", tmp_path / "j.jsonl")
    roles = [{"id": 5000 + i, "name": r["name"], "position": 5,
              "color": 0, "has_icon": False, "managed_by_bot": False}
             for i, r in enumerate(dp.desired_roles())]
    emojis = [{"id": f"e{i}", "name": e["name"]}
              for i, e in enumerate(dp.desired_emojis())]
    rep = dp.audit_snapshot(_snap(roles=roles, emojis=emojis))
    assert rep["roles_create"] == 0 and rep["roles_use_existing"] == 29
    assert rep["emoji_create"] == 0 and rep["emoji_use_existing"] == 35
    assert rep["role_map_suggestion"]["iskra"] == 5000


def test_audit_duplicate_names_conflict(tmp_path, monkeypatch):
    monkeypatch.setattr(dp, "JOURNAL_PATH", tmp_path / "j.jsonl")
    dup = [{"id": 1, "name": "crimson　𓂃", "position": 5,
            "color": 0, "has_icon": False, "managed_by_bot": False},
           {"id": 2, "name": "crimson　𓂃", "position": 5,
            "color": 0, "has_icon": False, "managed_by_bot": False}]
    rep = dp.audit_snapshot(_snap(roles=dup))
    iskra = next(e for e in rep["role_entries"] if e["key"] == "iskra")
    assert iskra["action"] == "conflict"
    assert iskra["role_id"] == [1, 2]


def test_audit_low_tier_warns_gradient(tmp_path, monkeypatch):
    monkeypatch.setattr(dp, "JOURNAL_PATH", tmp_path / "j.jsonl")
    rep = dp.audit_snapshot(_snap(premium_tier=1))
    assert any("premium_tier" in w for w in rep["warnings"])


def test_audit_no_manage_roles_warns(tmp_path, monkeypatch):
    monkeypatch.setattr(dp, "JOURNAL_PATH", tmp_path / "j.jsonl")
    rep = dp.audit_snapshot(_snap(bot_can_manage_roles=False))
    assert any("manage_roles" in w for w in rep["warnings"])


def test_audit_emoji_slots_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(dp, "JOURNAL_PATH", tmp_path / "j.jsonl")
    emojis = [{"id": f"e{i}", "name": f"old{i}"}
              for i in range(50)]
    rep = dp.audit_snapshot(_snap(emojis=emojis, premium_tier=1))
    creates = [e for e in rep["emoji_entries"] if e["action"] == "create"]
    assert rep["emoji_slots"] <= 100
    # Все 35 должны поместиться: 50 занято + 35 ≤ 100 слотов.
    assert len(creates) == 35


def test_journal_written(tmp_path, monkeypatch):
    jp = tmp_path / "j.jsonl"
    monkeypatch.setattr(dp, "JOURNAL_PATH", jp)
    dp.audit_snapshot(_snap())
    assert jp.exists()
    line = json.loads(jp.read_text(encoding="utf-8").splitlines()[0])
    assert line["event"] == "audit_snapshot"


def test_additional_role_menu_icons_are_not_collectible_badges():
    from pathlib import Path
    extra = dp.desired_role_menu_emojis()
    assert {e["name"] for e in extra} == {
        "role_menu_events", "role_menu_news", "role_menu_free_fire",
        "role_menu_boy", "role_menu_girl",
    }
    assert all(e["exists"] and Path(e["file"]).is_file() for e in extra)
    assert not ({e["name"] for e in extra} & {e["name"] for e in dp.desired_emojis()})
