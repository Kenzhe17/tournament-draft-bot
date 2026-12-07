"""I9.6 — Booster Role Lifecycle: безопасное снятие бустерских
цветовых ролей при потере BOOSTER_ROLE_ID.

Полностью на фейках — Discord/PG не нужны. Проверяем:
только managed booster-роли снимаются; перепроверка состояния;
неопределённость → ничего не трогаем; dry-run; флаг enabled.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import BOOSTER_ROLE_ID
from services import booster_role_lifecycle as lc
from services import role_catalog

pytestmark = pytest.mark.asyncio

GID = 4242
UID = 777

# Managed booster-цвета: 5 ключей группы booster → фейковые role ID.
BOOSTER_IDS = {
    "moonlight": 5001, "dawn": 5002, "cosmos": 5003,
    "kitsune": 5004, "ether": 5005,
}
REGULAR_ID = 6001
ADMIN_ROLE_ID = 6002


class _Role:
    def __init__(self, rid, name=None, pos=5):
        self.id = rid
        self.name = name or f"role-{rid}"
        self.position = pos
        self.icon = None
        self.color = SimpleNamespace(value=0)


class _Member:
    def __init__(self, uid=UID, role_ids=(), bot=False):
        self.id = uid
        self.bot = bot
        self.roles = [_Role(r) for r in role_ids]
        self.removed = []
        self.remove_roles = AsyncMock(
            side_effect=lambda *roles, **kw: self.removed.extend(
                r.id for r in roles))

    def has(self, rid):
        return any(r.id == rid for r in self.roles)


class _Guild:
    def __init__(self, members):
        self.id = GID
        self.me = SimpleNamespace(
            id=1, top_role=_Role(9999, pos=100),
            guild_permissions=SimpleNamespace(manage_roles=True))
        self._members = {m.id: m for m in members}
        self._roles = {r.id: r for m in members for r in m.roles}
        self._roles[BOOSTER_ROLE_ID] = _Role(BOOSTER_ROLE_ID, pos=50)
        self._roles[REGULAR_ID] = _Role(REGULAR_ID, "iskra", pos=5)
        self._roles[ADMIN_ROLE_ID] = _Role(ADMIN_ROLE_ID, "admin", pos=60)
        for rid in BOOSTER_IDS.values():
            self._roles[rid] = _Role(rid, pos=5)

    def get_member(self, uid):
        return self._members.get(uid)

    async def fetch_member(self, uid):
        m = self._members.get(uid)
        if m is None:
            raise Exception("unknown member")
        return m

    def get_role(self, rid):
        return self._roles.get(rid)

    @property
    def members(self):
        return list(self._members.values())


@pytest.fixture
def role_map(monkeypatch):
    rmap = {**BOOSTER_IDS, "iskra": REGULAR_ID, "admin": ADMIN_ROLE_ID}
    monkeypatch.setattr(role_catalog, "role_map", lambda gid: dict(rmap))
    return rmap


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    # Перечитать AUDIT_PATH после смены DATA_DIR.
    import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(lc, "AUDIT_PATH", tmp_path / "audit.jsonl")
    monkeypatch.setattr(lc, "_ops_timestamps", [])
    monkeypatch.setattr(lc, "_member_last_op", {})
    yield


# ---------------------------------------------------------------- tests


async def test_still_booster_noop(role_map):
    m = _Member(role_ids=[BOOSTER_ROLE_ID, 5001, REGULAR_ID])
    g = _Guild([m])
    rep = await lc.reconcile_member(g, m)
    assert rep["skipped"] == "still_booster"
    m.remove_roles.assert_not_awaited()


async def test_lost_booster_removes_only_managed(role_map):
    """Бустер-цвет + обычный цвет + админка → снимается ТОЛЬКО бустер."""
    m = _Member(role_ids=[5001, 5003, REGULAR_ID, ADMIN_ROLE_ID])
    g = _Guild([m])
    rep = await lc.reconcile_member(g, m, reason="test")
    assert rep["action"] == "removed"
    assert set(rep["removed"]) == {"role-5001", "role-5003"}
    removed_ids = {r for r in m.removed}
    assert removed_ids == {5001, 5003}
    assert REGULAR_ID not in removed_ids
    assert ADMIN_ROLE_ID not in removed_ids


async def test_no_booster_color_noop(role_map):
    m = _Member(role_ids=[REGULAR_ID])
    g = _Guild([m])
    rep = await lc.reconcile_member(g, m)
    assert rep["skipped"] == "no_booster_colors"
    m.remove_roles.assert_not_awaited()


async def test_dry_run_no_mutation(role_map):
    m = _Member(role_ids=[5002])
    g = _Guild([m])
    rep = await lc.reconcile_member(g, m, dry_run=True)
    assert rep["action"] == "would_remove"
    assert rep["removed"] == [5002]
    m.remove_roles.assert_not_awaited()


async def test_fetch_failure_skips(role_map):
    m = _Member(role_ids=[5001])
    g = _Guild([m])

    async def boom(uid):
        raise Exception("discord down")
    g.fetch_member = boom
    g.get_member = lambda uid: None  # и кэша нет → неопределённость
    rep = await lc.reconcile_member(g, m)
    assert rep["skipped"] == "member_unavailable"
    m.remove_roles.assert_not_awaited()


async def test_roles_unknown_skips(role_map):
    m = _Member(role_ids=[5001])
    g = _Guild([m])
    m.roles = None  # атрибут недоступен → неопределённое состояние
    rep = await lc.reconcile_member(g, m)
    assert rep["skipped"] in ("roles_unknown", "member_unavailable")
    m.remove_roles.assert_not_awaited()


async def test_state_change_before_remove(role_map):
    """Бустер вернулся между проверкой и снятием → ничего не снимаем."""
    m = _Member(role_ids=[5001])
    g = _Guild([m])
    calls = {"n": 0}

    orig_fetch = g.fetch_member

    async def fetch_then_boost(uid):
        calls["n"] += 1
        fresh = await orig_fetch(uid)
        if calls["n"] >= 2:
            # К моменту повторной проверки бустер-роль вернулась.
            fresh.roles.append(_Role(BOOSTER_ROLE_ID))
        return fresh

    g.fetch_member = fetch_then_boost
    rep = await lc.reconcile_member(g, m)
    assert rep["skipped"] == "state_changed"
    m.remove_roles.assert_not_awaited()


async def test_unmanaged_role_id_untouched(role_map, monkeypatch):
    """Роль с booster-ID вне role_map — не наша, не трогаем."""
    m = _Member(role_ids=[5999])
    g = _Guild([m])
    g._roles[5999] = _Role(5999, "third-party", pos=5)
    rep = await lc.reconcile_member(g, m)
    assert rep["skipped"] == "no_booster_colors"
    m.remove_roles.assert_not_awaited()


async def test_sweep_finds_only_violators(role_map):
    ok = _Member(UID, role_ids=[BOOSTER_ROLE_ID, 5001])
    bad = _Member(778, role_ids=[5002, REGULAR_ID])
    clean = _Member(779, role_ids=[REGULAR_ID])
    g = _Guild([ok, bad, clean])
    rep = await lc.sweep_guild(g, dry_run=True)
    assert rep["actionable"] == 1
    assert rep["reports"][0]["user_id"] == 778
    assert rep["reports"][0]["action"] == "would_remove"
    bad.remove_roles.assert_not_awaited()


async def test_enabled_flag(monkeypatch):
    monkeypatch.delenv("RIZ3_BOOSTER_STRIP_ENABLED", raising=False)
    monkeypatch.setattr(lc, "_enabled_cache", (0.0, False))
    assert lc.enabled() is False
    monkeypatch.setenv("RIZ3_BOOSTER_STRIP_ENABLED", "1")
    monkeypatch.setattr(lc, "_enabled_cache", (0.0, False))
    assert lc.enabled() is True


async def test_on_booster_role_lost_disabled_noop(role_map, monkeypatch):
    monkeypatch.delenv("RIZ3_BOOSTER_STRIP_ENABLED", raising=False)
    monkeypatch.setattr(lc, "_enabled_cache", (0.0, False))
    m = _Member(role_ids=[5001])
    g = _Guild([m])
    rep = await lc.on_booster_role_lost(g, m)
    assert rep == {"action": "disabled"}
    m.remove_roles.assert_not_awaited()
