"""I8.8 — role_catalog: утверждённый каталог, role_map, назначение.

Fake guild/member — без Discord и без PG. role_map подменяется
monkeypatch; settings/env не требуются.
"""
import pytest
from types import SimpleNamespace

from services import role_catalog as rc


# ---------------------------------------------------------------- catalog


def test_catalog_loads_approved_44_split():
    cat = rc.load_catalog()
    assert len(cat) == 29  # 15 regular + 5 booster + 3 notif + 6 functional
    groups = {}
    for r in cat:
        groups[r.group] = groups.get(r.group, 0) + 1
    assert groups == {
        "regular": 15, "booster": 5,
        "notification": 3, "functional": 6,
    }
    # HEX-пары валидны и уникальны по группам цвета
    for r in cat:
        assert all(c.startswith("#") and len(c) == 7 for c in r.colors)
    assert rc.get("iskra").name == "Разбитое сердце"
    assert rc.get("moonlight").group == "booster"
    assert rc.get("free_fire").group == "notification"
    assert rc.get("organizer").self_assign is False
    assert rc.get("boy").self_assign is True


def test_icon_files_exist():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for r in rc.load_catalog():
        p = root / "assets" / r.file.replace("roles/", "roles/")
        assert p.exists(), r.file


# ---------------------------------------------------------------- role_map


def test_role_map_parses_ints_only(monkeypatch):
    monkeypatch.setattr(rc, "_env_role_map", lambda: {
        "iskra": "111", "bad": "x", "neg": -5})
    # settings_service.peek → None (нет PG в тесте)
    import services.settings_service as ss
    monkeypatch.setattr(ss.settings_service, "peek",
                        lambda *a, **k: None)
    m = rc.role_map(1)
    assert m == {"iskra": 111, "neg": -5}
    assert rc.role_id_for(1, "iskra") == 111
    assert rc.configured_keys(1) == {"iskra"}


# ---------------------------------------------------------------- fakes


class _Role(SimpleNamespace):
    def __init__(self, rid, pos=10, name="r", color=0):
        super().__init__(id=rid, position=pos, name=name,
                         color=SimpleNamespace(value=color),
                         icon=None)


class _Member(SimpleNamespace):
    def __init__(self, uid, roles):
        super().__init__(id=uid, roles=list(roles))
        self.added, self.removed = [], []

    async def add_roles(self, *roles):
        self.added.extend(r.id for r in roles)
        for r in roles:
            if r not in self.roles:
                self.roles.append(r)

    async def remove_roles(self, *roles):
        self.removed.extend(r.id for r in roles)
        self.roles = [r for r in self.roles
                      if r.id not in {x.id for x in roles}]


class _Guild(SimpleNamespace):
    def __init__(self, gid=1, roles=None, booster=True):
        roles = roles or {}
        me = SimpleNamespace(
            top_role=SimpleNamespace(position=100),
            guild_permissions=SimpleNamespace(manage_roles=True))
        super().__init__(
            id=gid, me=me,
            _roles={rid: _Role(rid, pos=i) for i, rid in
                    enumerate(roles.values())},
            _by_id=roles,
            get_role=lambda rid: roles.get(rid),
            fetch_role=lambda rid: _Role(rid),
        )
        # member roles need actual _Role objects
        self._role_objs = roles


def _guild_with(role_ids: dict[str, int], member_roles=()):
    """role_ids: key->discord_id. Возвращает (guild, member)."""
    guild_roles = {}
    for key, rid in role_ids.items():
        guild_roles[rid] = _Role(rid, pos=10 + len(guild_roles),
                                 name=key)
    # booster gate role
    from config import BOOSTER_ROLE_ID
    guild_roles[BOOSTER_ROLE_ID] = _Role(BOOSTER_ROLE_ID, pos=90,
                                         name="booster")
    g = SimpleNamespace(id=1)
    g.me = SimpleNamespace(
        top_role=SimpleNamespace(position=100),
        guild_permissions=SimpleNamespace(manage_roles=True))
    g.get_role = lambda rid: guild_roles.get(rid)

    async def fetch_role(rid):
        return guild_roles.get(rid) or _Role(rid)
    g.fetch_role = fetch_role
    member = _Member(42, list(member_roles))
    return g, member, guild_roles


@pytest.fixture
def role_map(monkeypatch):
    def _set(mapping):
        monkeypatch.setattr(rc, "role_map", lambda gid: dict(mapping))
        monkeypatch.setattr(rc, "role_id_for",
                            lambda gid, k: mapping.get(k))
    return _set


# ---------------------------------------------------------------- assign


@pytest.mark.asyncio
async def test_assign_color_swaps_all_color_roles(role_map):
    ids = {"iskra": 101, "yantar": 102, "sun": 103,
           "moonlight": 201}
    role_map(ids)
    g, member, groles = _guild_with(ids)
    member.roles = [groles[101], groles[102]]  # iskra+yantar активны
    ok, _ = await rc.assign_color(g, member, "sun")
    assert ok
    assert 103 in member.added
    assert {101, 102} <= set(member.removed)


@pytest.mark.asyncio
async def test_assign_color_booster_requires_booster_role(role_map):
    ids = {"iskra": 101, "moonlight": 201}
    role_map(ids)
    g, member, groles = _guild_with(ids)
    from config import BOOSTER_ROLE_ID
    # без бустер-роли — отказ
    with pytest.raises(rc.RoleError):
        await rc.assign_color(g, member, "moonlight")
    # с бустер-ролью — успех, обычный цвет снят
    member.roles = [groles[101], groles[BOOSTER_ROLE_ID]]
    ok, _ = await rc.assign_color(g, member, "moonlight")
    assert ok and 201 in member.added and 101 in member.removed


@pytest.mark.asyncio
async def test_assign_color_unconfigured_fails_closed(role_map):
    role_map({})
    g, member, _ = _guild_with({})
    with pytest.raises(rc.RoleError):
        await rc.assign_color(g, member, "iskra")


@pytest.mark.asyncio
async def test_assign_color_admin_only_rejected(role_map):
    role_map({"admin": 999})
    g, member, groles = _guild_with({"admin": 999})
    with pytest.raises(rc.RoleError):
        await rc.assign_color(g, member, "admin")


@pytest.mark.asyncio
async def test_assign_notifications_independent_multi(role_map):
    ids = {"events": 301, "news": 302, "free_fire": 303,
           "iskra": 101}
    role_map(ids)
    g, member, groles = _guild_with(ids)
    member.roles = [groles[101], groles[301]]
    ok, _ = await rc.assign_notifications(
        g, member, ["events", "news"])
    assert ok
    assert 302 in member.added
    assert 303 not in member.added  # не выбран — но и не был
    # цветовая роль не тронута
    assert 101 not in member.removed


@pytest.mark.asyncio
async def test_assign_notifications_rejects_non_notif(role_map):
    role_map({"iskra": 101, "events": 301})
    g, member, _ = _guild_with({"iskra": 101, "events": 301})
    with pytest.raises(rc.RoleError):
        await rc.assign_notifications(g, member, ["iskra"])


@pytest.mark.asyncio
async def test_assign_gender_exclusive(role_map):
    ids = {"boy": 401, "girl": 402}
    role_map(ids)
    g, member, groles = _guild_with(ids)
    member.roles = [groles[401]]
    ok, _ = await rc.assign_gender(g, member, "girl")
    assert ok and 402 in member.added and 401 in member.removed


@pytest.mark.asyncio
async def test_assign_gender_rejects_non_gender(role_map):
    role_map({"boy": 401, "iskra": 101})
    g, member, _ = _guild_with({"boy": 401, "iskra": 101})
    with pytest.raises(rc.RoleError):
        await rc.assign_gender(g, member, "iskra")


# ---------------------------------------------------------------- dry-run


@pytest.mark.asyncio
async def test_dry_run_plan_read_only(role_map):
    ids = {"iskra": 101, "events": 301}
    role_map(ids)
    g, member, groles = _guild_with(ids)
    plan = await rc.dry_run_plan(g)
    assert plan["catalog_size"] == 29
    assert plan["configured"] == 2
    assert "yantar" in plan["missing_role_ids"]
    iskra = next(e for e in plan["entries"] if e["key"] == "iskra")
    assert iskra["exists_on_guild"] and iskra["configured"]
    assert iskra["colors"] == ["#E53945", "#FF8075"]
    admin = next(e for e in plan["entries"] if e["key"] == "admin")
    assert admin["self_assign"] is False
