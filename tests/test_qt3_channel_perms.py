"""V3 session channel permissions — apply/restore/recovery."""
from types import SimpleNamespace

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
        self._fetch_queue = None
        self.fetch_member_calls = []

    def get_role(self, rid):
        return self._roles.get(rid) or (
            self.default_role if rid == self.id else None)

    def get_member(self, mid):
        return self._members.get(mid)

    async def fetch_member(self, mid):
        self.fetch_member_calls.append(int(mid))
        m = self._members.get(int(mid))
        if m is None:
            raise discord.NotFound(
                SimpleNamespace(status=404, reason="nf", message="nf"),
                "nf")
        return m

    async def fetch_channel(self, cid):
        if self._fetch_queue:
            return self._fetch_queue.pop(0)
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


@pytest.mark.asyncio
async def test_apply_fetches_uncached_member_target():
    """Member overwrite granting perms, member NOT in cache:
    get_member -> None, fetch_member resolves -> deny applied."""
    g = FakeGuild()
    member = FakeMember(777)
    # uncached: only fetch_member knows him
    async def _fm(mid):
        return member if int(mid) == 777 else (_ for _ in ()).throw(
            discord.NotFound(SimpleNamespace(status=404, reason="nf", message="nf"), "nf"))
    g.fetch_member = _fm
    ghost = discord.Object(id=777, type=discord.User)
    ch = FakeChannel(guild=g)
    # category-level member overwrite: target НЕ в channel overwrites
    # -> единственный путь резолва через guild.fetch_member
    ch.category.overwrites = {
        ghost: _ow(allow={"send_voice_messages": True})}
    session = {"id": "s8", "channel_overwrites": None}
    store = FakeStore(session)
    res = await cp.apply_session_permissions(ch, session_id="s8",
                                             store=store)
    assert res["ok"] is True, res
    applied = set(session["channel_overwrites"]["applied"])
    assert "role:777" in applied  # Object классифицируется как role
    assert _mask_deny(ch.overwrites[member]) == int(
        discord.Permissions(
            **{p: True for p in PERMS3}).value)


@pytest.mark.asyncio
async def test_apply_inert_member_target_skipped_safely():
    """fetch_member -> NotFound: member вышел, overwrite инертен —
    skip с записью, apply успешен."""
    g = FakeGuild()
    ghost = discord.Object(id=778, type=discord.User)
    ch = FakeChannel(guild=g)
    ch.category.overwrites = {ghost: _ow(allow={PERM: True})}
    session = {"id": "s9", "channel_overwrites": None}
    store = FakeStore(session)
    res = await cp.apply_session_permissions(ch, session_id="s9",
                                             store=store)
    assert res["ok"] is True, res
    assert "role:778" not in set(
        session["channel_overwrites"]["applied"])
    assert _mask_deny(ch.overwrites[g.default_role]) > 0


@pytest.mark.asyncio
async def test_apply_target_resolve_error_fails_closed():
    """fetch_member временно падает (не NotFound) -> abort, БЕЗ
    записи obligation и БЕЗ edit."""
    g = FakeGuild()
    async def _fm(mid):
        raise RuntimeError("api down")
    g.fetch_member = _fm
    ghost = discord.Object(id=779, type=discord.User)
    ch = FakeChannel(guild=g)
    ch.category.overwrites = {ghost: _ow(allow={PERM: True})}
    session = {"id": "s10", "channel_overwrites": None}
    store = FakeStore(session)
    res = await cp.apply_session_permissions(ch, session_id="s10",
                                             store=store)
    assert res["ok"] is False
    assert "target_unresolved" in res["reason"]
    assert session["channel_overwrites"] is None
    assert ch.edits == []


@pytest.mark.asyncio
async def test_restore_unverified_keeps_obligation():
    """Restore edit прошёл, но verify-fetch показывает старое
    состояние -> pending, obligation НЕ снят (багфикс: verify=None
    или mismatch больше не очищает ledger)."""
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    session = {"id": "s11", "channel_overwrites": None}
    store = FakeStore(session)
    await cp.apply_session_permissions(ch, session_id="s11",
                                       store=store)
    # verify-fetch возвращает ДРУГОЙ объект, где denies ещё висят
    # (edit "не дошёл" с точки зрения verify)
    stale = FakeChannel(cid=ch.id, guild=g)
    stale.overwrites = dict(ch.overwrites)
    ch2 = FakeChannel(cid=ch.id, guild=g)
    ch2.overwrites = dict(ch.overwrites)
    g._fetch_queue = [ch2, stale]
    res = await cp.restore_session_permissions(ch, session, store=store)
    assert res == "pending"
    assert session["channel_overwrites"] is not None


@pytest.mark.asyncio
async def test_restore_verify_fetch_failure_keeps_pending():
    """STRICT fresh fetch: verify-fetch упал -> состояние НЕ
    подтверждено -> pending, obligation сохраняется (fail closed,
    кэшированный объект не «подтверждает» restore)."""
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    session = {"id": "s12", "channel_overwrites": None}
    store = FakeStore(session)
    await cp.apply_session_permissions(ch, session_id="s12",
                                       store=store)
    real_fetch = g.fetch_channel
    calls = {"n": 0}

    async def flaky(cid):
        calls["n"] += 1
        # 1-й fetch = restore read (ok), 2-й = verify (fail ->
        # strict fetch -> pending, НЕ restored)
        if calls["n"] >= 2:
            raise RuntimeError("verify fetch down")
        return await real_fetch(cid)
    g.fetch_channel = flaky
    res = await cp.restore_session_permissions(ch, session, store=store)
    assert res == "pending"
    assert session["channel_overwrites"] is not None


@pytest.mark.asyncio
async def test_category_grant_gets_channel_deny_category_untouched():
    """Category-level allow -> channel-level deny для того же
    таргета; category overwrites НЕ модифицируются."""
    g = FakeGuild()
    cat_role = FakeRole(301)
    g._roles[301] = cat_role
    ch = FakeChannel(guild=g)
    ch.category.overwrites = {
        cat_role: _ow(allow={"create_private_threads": True,
                             "manage_messages": True}),
    }
    cat_before = dict(ch.category.overwrites)
    session = {"id": "s13", "channel_overwrites": None}
    store = FakeStore(session)
    res = await cp.apply_session_permissions(ch, session_id="s13",
                                             store=store)
    assert res["ok"] is True, res
    assert "role:301" in set(
        session["channel_overwrites"]["applied"])
    deny_ow = ch.overwrites[cat_role]
    assert _mask_deny(deny_ow) == int(discord.Permissions(
        **{p: True for p in PERMS3}).value)
    # созданный channel overwrite: deny только на 3 права,
    # allow пуст (category allow не копируем — channel deny её
    # перекрывает, unrelated биты не трогаем)
    a, _d = deny_ow.pair()
    assert not a.manage_messages
    # category не тронута
    assert ch.category.overwrites == cat_before
    # restore возвращает точное исходное (нет channel overwrite ->
    # созданный снимается)
    res = await cp.restore_session_permissions(ch, session, store=store)
    assert res == "restored"
    assert cat_role not in ch.overwrites


@pytest.mark.asyncio
async def test_dynamic_admin_grant_preserved_through_restore():
    """Admin выдаёт НОВЫЙ granting overwrite mid-session -> restore
    сохраняет его (reconciliation по applied-keys, не по снимку)."""
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    session = {"id": "s14", "channel_overwrites": None}
    store = FakeStore(session)
    await cp.apply_session_permissions(ch, session_id="s14",
                                       store=store)
    # admin mid-session: новый role overwrite с allow + unrelated deny
    admin_role = FakeRole(401)
    g._roles[401] = admin_role
    cur = dict(ch.overwrites)
    cur[admin_role] = discord.PermissionOverwrite.from_pair(
        discord.Permissions(create_public_threads=True,
                            manage_messages=True),
        discord.Permissions(send_messages=True))
    ch.overwrites = cur
    res = await cp.restore_session_permissions(ch, session, store=store)
    assert res == "restored"
    # admin overwrite сохранён bit-precise
    a, d = ch.overwrites[admin_role].pair()
    assert a.create_public_threads is True
    assert a.manage_messages is True
    assert d.send_messages is True
    # наши denies сняты
    assert g.default_role not in ch.overwrites


# ------------------------------------------- strict fetch / reconcile

@pytest.mark.asyncio
async def test_apply_strict_fetch_failure_aborts():
    """Strict fresh fetch: fetch_channel упал на входе apply ->
    ok=False ДО любых изменений (ни snapshot, ни edit)."""
    g = FakeGuild()
    ch = FakeChannel(guild=g)

    async def down(cid):
        raise RuntimeError("api down")
    g.fetch_channel = down
    session = {"id": "s20", "channel_overwrites": None}
    store = FakeStore(session)
    res = await cp.apply_session_permissions(ch, session_id="s20",
                                             store=store)
    assert res["ok"] is False
    assert "fetch_failed" in res["reason"]
    assert session["channel_overwrites"] is None
    assert ch.edits == []


@pytest.mark.asyncio
async def test_apply_verify_strict_fetch_failure_pending():
    """Edit применён, но verify strict-fetch упал -> ok=False,
    obligation сохранён для watchdog."""
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    session = {"id": "s21", "channel_overwrites": None}
    store = FakeStore(session)
    real_fetch = g.fetch_channel
    calls = {"n": 0}

    async def flaky(cid):
        calls["n"] += 1
        if calls["n"] >= 2:  # 1=apply read, 2=verify
            raise RuntimeError("verify down")
        return await real_fetch(cid)
    g.fetch_channel = flaky
    res = await cp.apply_session_permissions(ch, session_id="s21",
                                             store=store)
    assert res["ok"] is False
    assert res["reason"] == "verify_failed"
    assert session["channel_overwrites"] is not None


@pytest.mark.asyncio
async def test_snapshot_preserves_category_state():
    """Snapshot durable содержит category overwrites — состояние
    синхронизации category сохранено для аудита/reconciliation."""
    g = FakeGuild()
    cat_role = FakeRole(501)
    g._roles[501] = cat_role
    ch = FakeChannel(guild=g)
    ch.category.overwrites = {
        cat_role: _ow(allow={"send_messages": True}),
    }
    session = {"id": "s22", "channel_overwrites": None}
    store = FakeStore(session)
    res = await cp.apply_session_permissions(ch, session_id="s22",
                                             store=store)
    assert res["ok"] is True
    snap = session["channel_overwrites"]
    assert snap["category"] is not None
    assert snap["category"]["overwrites"] == [
        {"key": "role:501", "id": 501, "kind": "role",
         "allow": int(discord.Permissions(send_messages=True).value),
         "deny": 0}]
    assert snap["inert"] == []


@pytest.mark.asyncio
async def test_reconcile_clean_state_no_edit():
    """Drift нет -> status clean, ни одного edit."""
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    session = {"id": "s23", "channel_overwrites": None}
    store = FakeStore(session)
    await cp.apply_session_permissions(ch, session_id="s23",
                                       store=store)
    edits_before = len(ch.edits)
    res = await cp.reconcile_session_permissions(
        ch, session_id="s23", store=store)
    assert res["ok"] is True and res["status"] == "clean"
    assert len(ch.edits) == edits_before


@pytest.mark.asyncio
async def test_reconcile_reapplies_removed_deny():
    """Admin снял наш deny mid-session -> reconcile возвращает
    denies; snapshot applied не меняется (таргет уже записан)."""
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    session = {"id": "s24", "channel_overwrites": None}
    store = FakeStore(session)
    await cp.apply_session_permissions(ch, session_id="s24",
                                       store=store)
    snap_before = dict(session["channel_overwrites"])
    # admin "откатил" @everyone overwrite — deny пропал
    ch.overwrites = {}
    res = await cp.reconcile_session_permissions(
        ch, session_id="s24", store=store)
    assert res["ok"] is True and res["status"] == "reapplied"
    assert _mask_deny(ch.overwrites[g.default_role]) == int(
        discord.Permissions(**{p: True for p in PERMS3}).value)
    assert session["channel_overwrites"]["applied"] == \
        snap_before["applied"]


@pytest.mark.asyncio
async def test_reconcile_new_admin_grant_denied_and_restored():
    """Admin добавил granting overwrite + category grant mid-session
    -> reconcile ставит channel deny, snapshot дополняется
    pre-reconcile baseline; restore возвращает admin-значения."""
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    session = {"id": "s25", "channel_overwrites": None}
    store = FakeStore(session)
    await cp.apply_session_permissions(ch, session_id="s25",
                                       store=store)
    # admin mid-session: новый channel overwrite с grant
    admin_role = FakeRole(601)
    g._roles[601] = admin_role
    cur = dict(ch.overwrites)
    cur[admin_role] = discord.PermissionOverwrite.from_pair(
        discord.Permissions(create_public_threads=True,
                            manage_messages=True),
        discord.Permissions())
    ch.overwrites = cur
    # и новый category grant для другой роли
    cat_role = FakeRole(602)
    g._roles[602] = cat_role
    ch.category.overwrites = {
        cat_role: _ow(allow={"send_voice_messages": True})}
    res = await cp.reconcile_session_permissions(
        ch, session_id="s25", store=store)
    assert res["ok"] is True and res["status"] == "reapplied"
    assert "role:601" in res["added"] and "role:602" in res["added"]
    # denies стоят на обоих
    assert _mask_deny(ch.overwrites[admin_role]) == int(
        discord.Permissions(**{p: True for p in PERMS3}).value)
    assert _mask_deny(ch.overwrites[cat_role]) == int(
        discord.Permissions(**{p: True for p in PERMS3}).value)
    snap = session["channel_overwrites"]
    assert "role:601" in snap["applied"] and "role:602" in snap["applied"]
    # pre-reconcile baseline admin_role записан (allow сохранён)
    base = {o["key"]: o for o in snap["overwrites"]}["role:601"]
    assert base["allow"] == int(discord.Permissions(
        create_public_threads=True, manage_messages=True).value)
    # category grant role:602 НЕ имеет channel overwrite baseline
    # (её grant жил в category) -> restore снял наш deny ->
    # category allow снова effective.
    res = await cp.restore_session_permissions(ch, session,
                                               store=store)
    assert res == "restored"
    # admin channel overwrite возвращён к pre-reconcile битам
    a, _d = ch.overwrites[admin_role].pair()
    assert a.create_public_threads is True
    assert a.manage_messages is True
    assert not _mask_deny(ch.overwrites[admin_role])
    # category-only таргет: наш созданный overwrite снят полностью
    assert cat_role not in ch.overwrites
    # category не тронута — grant остался
    ca, _cd = ch.category.overwrites[cat_role].pair()
    assert ca.send_voice_messages is True


@pytest.mark.asyncio
async def test_reconcile_no_session_is_noop():
    g = FakeGuild()
    ch = FakeChannel(guild=g)
    session = {"id": "s26", "channel_overwrites": None}
    store = FakeStore(session)
    res = await cp.reconcile_session_permissions(
        ch, session_id="s26", store=store)
    assert res == {"ok": True, "status": "none"}
    assert ch.edits == []
