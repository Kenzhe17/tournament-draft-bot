"""V3 session channel permissions — apply/restore/recovery."""
import discord
import pytest

from services.quiz_time.v2 import channel_perms as cp

# ------------------------------------------------------------- fakes

class FakeRole:
    def __init__(self, rid: int):
        self.id = rid


class FakeMember:
    def __init__(self, mid: int):
        self.id = mid


class FakeGuild:
    def __init__(self, gid: int = 100):
        self.id = gid
        self.default_role = FakeRole(gid)  # @everyone id == guild.id
        self._roles = {}
        self._members = {}

    def get_role(self, rid):
        return self._roles.get(rid) or (
            self.default_role if rid == self.id else None)

    def get_member(self, mid):
        return self._members.get(mid)

    async def fetch_channel(self, cid):
        return self._channel


class FakeCategory:
    def __init__(self):
        self.overwrites = {}


class FakeChannel:
    def __init__(self, cid: int = 555, guild=None):
        self.id = cid
        self.guild = guild or FakeGuild()
        self.guild._channel = self
        self.overwrites = {}
        self.category = FakeCategory()
        self.edits = []
        self.fail_edit = False

    async def edit(self, *, reason=None, **opts):
        if self.fail_edit:
            raise RuntimeError("api down")
        if "overwrites" in opts:
            self.overwrites = dict(opts["overwrites"])
        self.edits.append(opts)


class FakeStore:
    def __init__(self, session):
        self.session = session
        self.persist_order = []

    async def get_session(self, sid):
        return self.session

    async def update_session(self, sid, **fields):
        self.persist_order.append(list(fields))
        self.session.update(fields)


def _ow(allow: dict | None = None, deny: dict | None = None
        ) -> discord.PermissionOverwrite:
    a = discord.Permissions(**(allow or {}))
    d = discord.Permissions(**(deny or {}))
    return discord.PermissionOverwrite.from_pair(a, d)


def _pair(ow):
    return ow.pair()


PERM = "create_public_threads"
PERMS3 = ("create_public_threads", "create_private_threads",
          "send_voice_messages")


def _mask_deny(ow) -> int:
    _a, d = ow.pair()
    return int(d.value) & int(discord.Permissions(
        **{p: True for p in PERMS3}).value)


# ------------------------------------------------------------- tests

@pytest.mark.asyncio
async def test_apply_denies_everyone_and_granting_overwrites():
    g = FakeGuild()
    role_allow = FakeRole(201)
    g._roles[201] = role_allow
    ch = FakeChannel(guild=g)
    ch.overwrites = {
        g.default_role: _ow(allow={PERM: True}),
        role_allow: _ow(allow={"send_voice_messages": True}),
    }
    # category-level grant for another role — channel deny must cover
    cat_role = FakeRole(202)
    g._roles[202] = cat_role
    ch.category.overwrites = {
        cat_role: _ow(allow={"create_private_threads": True}),
    }
    session = {"id": "s1", "channel_overwrites": None}
    store = FakeStore(session)

    res = await cp.apply_session_permissions(ch, session_id="s1",
                                             store=store)
    assert res["ok"] is True
    # snapshot persisted BEFORE edit
    assert session["channel_overwrites"]["applied"]
    snap_keys = {o["key"] for o in
                 session["channel_overwrites"]["overwrites"]}
    assert "everyone:100" in snap_keys and "role:201" in snap_keys
    # applied covers everyone + role:201 + role:202 (category grant)
    applied = set(session["channel_overwrites"]["applied"])
    assert {"everyone:100", "role:201", "role:202"} <= applied
    # all three targets now deny all 3 perms
    for key in applied:
        target = {"everyone": g.default_role}.get(key.split(":")[0])
        if target is None:
            target = g.get_role(int(key.split(":")[1]))
        assert _mask_deny(ch.overwrites[target]) == int(
            discord.Permissions(
                **{p: True for p in PERMS3}).value)


@pytest.mark.asyncio
async def test_apply_preserves_unrelated_bits_and_is_idempotent():
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    ch.overwrites = {
        g.default_role: _ow(allow={"send_messages": True}),
    }
    session = {"id": "s2", "channel_overwrites": None}
    store = FakeStore(session)
    res = await cp.apply_session_permissions(ch, session_id="s2",
                                             store=store)
    assert res["ok"]
    ow = ch.overwrites[g.default_role]
    a, _d = ow.pair()
    # unrelated allow bit preserved, mask moved to deny
    assert int(a.value) & int(discord.Permissions(
        send_messages=True).value)
    assert _mask_deny(ow) != 0
    # idempotent: second call returns already, snapshot unchanged
    snap = session["channel_overwrites"]
    res2 = await cp.apply_session_permissions(ch, session_id="s2",
                                              store=store)
    assert res2["ok"] and res2.get("already")
    assert session["channel_overwrites"] == snap


@pytest.mark.asyncio
async def test_restore_exact_original_and_preserves_admin_edits():
    g = FakeGuild()
    role = FakeRole(301)
    g._roles[301] = role
    ch = FakeChannel(guild=g)
    ch.overwrites = {
        g.default_role: _ow(allow={PERM: True},
                            deny={"send_messages": True}),
        role: _ow(allow={"create_private_threads": True}),
    }
    session = {"id": "s3", "channel_overwrites": None}
    store = FakeStore(session)
    await cp.apply_session_permissions(ch, session_id="s3", store=store)

    # Admin changes an UNRELATED bit during session + adds a new
    # overwrite for another role.
    other = FakeRole(302)
    g._roles[302] = other
    ow = ch.overwrites[g.default_role]
    a, d = ow.pair()
    ch.overwrites[g.default_role] = discord.PermissionOverwrite \
        .from_pair(
            discord.Permissions(int(a.value) | int(
                discord.Permissions(embed_links=True).value)),
            discord.Permissions(int(d.value)))
    ch.overwrites[other] = _ow(deny={"send_messages": True})

    res = await cp.restore_session_permissions(ch, session, store=store)
    assert res == "restored"
    assert session["channel_overwrites"] is None
    ow = ch.overwrites[g.default_role]
    a, d = ow.pair()
    # 3 права — исходные значения (allow create_public_threads,
    # deny send_messages); embed_links — admin change preserved
    assert a.create_public_threads is True
    assert d.send_messages is True
    assert a.embed_links is True
    assert not a.create_private_threads and not d.create_private_threads
    # role:301 — созданный нами? нет, был в snapshot -> restored
    assert role in ch.overwrites
    ra, rd = ch.overwrites[role].pair()
    # исходный allow create_private_threads восстановлен
    assert ra.create_private_threads is True
    assert not rd.create_private_threads
    # admin's new overwrite untouched
    assert other in ch.overwrites


@pytest.mark.asyncio
async def test_restore_removes_created_overwrite_to_inherited():
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    # no @everyone channel overwrite — category grants the perms
    cat_role = FakeRole(401)
    g._roles[401] = cat_role
    ch.category.overwrites = {
        cat_role: _ow(allow={PERM: True}),
    }
    session = {"id": "s4", "channel_overwrites": None}
    store = FakeStore(session)
    res = await cp.apply_session_permissions(ch, session_id="s4",
                                             store=store)
    assert res["ok"]
    assert cat_role in ch.overwrites  # created channel-level deny
    res = await cp.restore_session_permissions(ch, session, store=store)
    assert res == "restored"
    # created overwrite removed -> inherited category state again
    assert cat_role not in ch.overwrites


@pytest.mark.asyncio
async def test_apply_failure_keeps_obligation_and_aborts():
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    ch.fail_edit = True
    session = {"id": "s5", "channel_overwrites": None}
    store = FakeStore(session)
    res = await cp.apply_session_permissions(ch, session_id="s5",
                                             store=store)
    assert res["ok"] is False
    assert "apply_failed" in res["reason"]
    # obligation persisted -> watchdog/emergency can restore
    assert session["channel_overwrites"] is not None
    # channel untouched
    assert ch.overwrites == {}


@pytest.mark.asyncio
async def test_restore_after_crash_between_edit_and_verify():
    """Crash после edit но до verify: snapshot уже в ledger,
    повторный apply возвращает already; restore работает."""
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    session = {"id": "s6", "channel_overwrites": None}
    store = FakeStore(session)
    await cp.apply_session_permissions(ch, session_id="s6", store=store)
    # simulate crash: obligation still present
    assert session["channel_overwrites"] is not None
    res = await cp.restore_session_permissions(ch, session, store=store)
    assert res == "restored"
    assert session["channel_overwrites"] is None
    assert ch.overwrites == {}


@pytest.mark.asyncio
async def test_restore_pending_keeps_obligation_on_api_error():
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    session = {"id": "s7", "channel_overwrites": None}
    store = FakeStore(session)
    await cp.apply_session_permissions(ch, session_id="s7", store=store)
    ch.fail_edit = True
    res = await cp.restore_session_permissions(ch, session, store=store)
    assert res == "pending"
    assert session["channel_overwrites"] is not None
