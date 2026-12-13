"""Focused migration invariants; no Discord network or production database."""
import asyncio
import json

import discord
import pytest

from services.owner_soft_install import (Journal, InstallBlocked, preserve_emoji,
                                         apply_emoji_map, verify_receipt, mutation_delay)


class FakeConnection:
    def __init__(self):
        self.rows = {}

    async def fetchrow(self, sql, *args):
        return self.rows.get(args[:3])

    async def fetchval(self, sql, *args):
        row = self.rows.get(args[:3])
        if "state='done'" in sql:
            return None if row is None else row["state"] == "done"
        if row is None:
            return None
        if "RETURNING guild_id" in sql:
            return args[0]
        return args[2]

    async def execute(self, sql, *args):
        if sql.startswith("INSERT"):
            assert args[:3] not in self.rows
            self.rows[args[:3]] = {"state": "intent", "result": None}
        elif sql.startswith("UPDATE"):
            self.rows[args[:3]] = {"state": "done" if "SET state=\'done\'" in sql else "intent",
                                  "result": None if "SET result=NULL" in sql else json.loads(args[3])}


def test_completed_step_is_verified_not_repeated():
    async def run():
        j = Journal(FakeConnection(), 1)
        calls = []
        async def action():
            calls.append("action")
            return {"id": 42}
        async def verify(value):
            assert value == {"id": 42}
            calls.append("verify")
        assert await j.once("create", action, verify) == {"id": 42}
        assert await j.once("create", action, verify) == {"id": 42}
        assert calls == ["action", "verify", "verify"]
    asyncio.run(run())


def test_uncertain_delivery_is_never_retried():
    async def run():
        j = Journal(FakeConnection(), 1)
        calls = []
        async def action():
            calls.append(1)
            raise TimeoutError
        async def verify(value):
            raise AssertionError
        with pytest.raises(TimeoutError):
            await j.once("send", action, verify)
        with pytest.raises(InstallBlocked, match="Неопределённый"):
            await j.once("send", action, verify)
        assert calls == [1]
    asyncio.run(run())


def test_preserve_actual_emoji_and_reject_unknown():
    assert preserve_emoji("👑 | Say", "say", True) == "👑 ・say."
    assert preserve_emoji("⚙️・настроить", "управление") == "⚙️⠀・управление."
    with pytest.raises(InstallBlocked):
        preserve_emoji("say", "say", True)


def test_emoji_map_does_not_add_unapproved_keys(monkeypatch):
    import config
    monkeypatch.setattr(config, "ASSET_EMOJIS", {"coin": ""})
    monkeypatch.setattr(config, "BADGE_EMOJIS", {"badge_iskra": ""})
    apply_emoji_map({"coin": "123", "badge_iskra": "456", "foreign": "789"})
    assert config.ASSET_EMOJIS == {"coin": "123"}
    assert config.BADGE_EMOJIS == {"badge_iskra": "456"}


def test_receipt_survives_failed_verification_and_restart(monkeypatch):
    async def run():
        conn = FakeConnection()
        calls = []
        async def action():
            calls.append("create")
            return {"id": 987}
        async def blocked(value):
            raise InstallBlocked("CDN unavailable")
        async def verify(value):
            assert value == {"id": 987}
        j = Journal(conn, 1)
        with pytest.raises(InstallBlocked):
            await j.once("send", action, blocked)
        assert list(conn.rows.values())[0] == {"state": "intent", "result": {"id": 987}}
        assert await Journal(conn, 1).once("send", action, verify) == {"id": 987}
        assert calls == ["create"]
        assert list(conn.rows.values())[0]["state"] == "done"
    asyncio.run(run())


def test_verification_rate_limit_respects_retry_after(monkeypatch):
    async def run():
        waits = []
        calls = []
        async def sleep(delay):
            waits.append(delay)
        monkeypatch.setattr(asyncio, "sleep", sleep)
        async def verify(value):
            calls.append(value)
            if len(calls) == 1:
                raise discord.RateLimited(23.5)
        await verify_receipt(verify, {"id": 1})
        assert waits == [24.5]
        assert len(calls) == 2
    asyncio.run(run())


def test_long_rate_limit_is_not_ignored(monkeypatch):
    async def run():
        async def sleep(delay):
            raise AssertionError("must not retry")
        monkeypatch.setattr(asyncio, "sleep", sleep)
        async def verify(value):
            raise discord.RateLimited(600)
        with pytest.raises(InstallBlocked):
            await verify_receipt(verify, {})
    asyncio.run(run())


def test_conservative_pacing():
    assert mutation_delay("emoji:coin") >= 10
    assert mutation_delay("role:iskra") >= 5
    assert mutation_delay("layout:name:1") >= 3
    assert mutation_delay("backup:metadata") == 0


def test_idempotent_role_edit_waits_full_rate_limit(monkeypatch):
    from services.owner_soft_install import retry_idempotent_edit
    async def run():
        waits = []
        calls = []
        async def sleep(delay):
            waits.append(delay)
        monkeypatch.setattr(asyncio, "sleep", sleep)
        async def edit():
            calls.append(1)
            if len(calls) == 1:
                raise discord.RateLimited(81.14)
            return 123
        assert await retry_idempotent_edit(edit, label="role:yantar") == 123
        assert waits == [83.14]
        assert len(calls) == 2
    asyncio.run(run())


def test_explicit_recovery_keeps_original_intent():
    async def run():
        conn = FakeConnection()
        j = Journal(conn, 1)
        async def fail():
            raise discord.RateLimited(81.14)
        async def verify(value):
            assert value == {"id": 1390656868254351463}
        with pytest.raises(discord.RateLimited):
            await j.once("role:yantar", fail, verify)
        async def recover():
            return {"id": 1390656868254351463}
        assert await j.once("role:yantar", fail, verify, recover=recover) == {"id": 1390656868254351463}
        assert list(conn.rows.values())[0]["state"] == "done"
    asyncio.run(run())


def test_role_recovery_uses_original_backup_name_not_guessed_label():
    from types import SimpleNamespace
    from services.owner_soft_install import verify_recovery_role
    role = SimpleNamespace(id=1390656868254351463, name="Charm ✧",
                           managed=False, permissions=SimpleNamespace(value=0))
    backup = {"guild_id": 1, "roles": [{"id": role.id, "name": "Charm ✧",
                                       "managed": False, "permissions": 0}]}
    verify_recovery_role(backup, 1, role, "amber　𓂃")
    role.name = "amber　𓂃"
    verify_recovery_role(backup, 1, role, "amber　𓂃")
    role.name = "unexpected"
    with pytest.raises(InstallBlocked):
        verify_recovery_role(backup, 1, role, "amber　𓂃")
    role.name = "Charm ✧"
    with pytest.raises(InstallBlocked):
        verify_recovery_role(backup, 2, role, "amber　𓂃")


def test_create_limit_smoke():
    from services.owner_soft_rate_limit_smoke import run_smoke
    asyncio.run(run_smoke())


def test_layout_name_normalization_preserves_acl_and_parent():
    from services.owner_soft_rate_limit_smoke import check_layout_verification
    check_layout_verification()


def test_manual_channel_ids_fail_closed():
    from services.owner_soft_install import validate_manual_channel_ids, STATIC_ROUTES
    assert validate_manual_channel_ids(None, None) == {}
    assert validate_manual_channel_ids(42, 43) == {"social_panel": 42, "bot_panel": 43}
    for pair in [(42, None), (42, 42), (next(iter(STATIC_ROUTES.values())), 43), (-1, 43)]:
        with pytest.raises(InstallBlocked):
            validate_manual_channel_ids(*pair)


def test_manual_adoption_only_supersedes_proven_no_dispatch():
    class AdoptionConnection(FakeConnection):
        async def fetchval(self, sql, *args):
            key = args[:3]
            if sql.startswith("UPDATE"):
                row = self.rows[key]
                if row["state"] != "intent" or row["result"] != json.loads(args[4]):
                    return None
            elif key in self.rows:
                return None
            self.rows[key] = {"state": "done", "result": json.loads(args[3])}
            return args[2]

    async def run():
        from services.owner_soft_install import VERSION
        conn = AdoptionConnection()
        journal = Journal(conn, 1)
        step = "channel:social_panel"
        key = (1, VERSION, step)
        new = {"id": 42, "adopted": True}

        async def verify(value):
            assert value == new

        for old in (None, {"id": 99}, {"_not_sent_until": 9999999999, "unexpected": True}):
            conn.rows[key] = {"state": "intent", "result": old}
            with pytest.raises(InstallBlocked):
                await journal.bind_existing_channel(step, new, verify)
            assert conn.rows[key] == {"state": "intent", "result": old}
        conn.rows[key] = {"state": "intent", "result": {"_not_sent_until": 9999999999}}
        assert await journal.bind_existing_channel(step, new, verify) == new
        assert conn.rows[key] == {"state": "done", "result": new}
        assert await journal.bind_existing_channel(step, new, verify) == new
        del conn.rows[key]
        assert await journal.bind_existing_channel(step, new, verify) == new
        async def invalid(value):
            raise InstallBlocked("ACL")
        del conn.rows[key]
        with pytest.raises(InstallBlocked, match="ACL"):
            await journal.bind_existing_channel(step, new, invalid)
        assert key not in conn.rows

    asyncio.run(run())


def test_manual_acl_repair_preserves_nonwrite_permissions():
    from services.owner_soft_install import acl_nonwrite_projection
    view = discord.Permissions(view_channel=True).value
    read = discord.Permissions(read_message_history=True).value
    write = discord.Permissions(send_messages=True, use_application_commands=True,
                                create_public_threads=True, create_private_threads=True,
                                send_messages_in_threads=True).value
    base = [(1, view | read, 0), (2, 0, view)]
    target = [(1, view | read, write), (2, 0, view | write), (3, view | read | write, 0)]
    assert acl_nonwrite_projection(base, 3) == acl_nonwrite_projection(target, 3)
    assert acl_nonwrite_projection([(1, view, 0), (2, 0, view)], 3) != acl_nonwrite_projection(target, 3)
    assert acl_nonwrite_projection([(1, view | read, 0)], 3) != acl_nonwrite_projection(target, 3)


def test_manual_binding_preflight_rejects_ambiguous_or_other_id():
    from services.owner_soft_install import VERSION

    async def run():
        conn = FakeConnection()
        j = Journal(conn, 1)
        step = "channel:social_panel"
        key = (1, VERSION, step)
        await j.check_manual_binding(step, 42)
        for result in (None, {"id": 99}, {"_not_sent_until": 9999999999, "extra": True}):
            conn.rows[key] = {"state": "intent", "result": result}
            with pytest.raises(InstallBlocked):
                await j.check_manual_binding(step, 42)
        conn.rows[key] = {"state": "intent", "result": {"_not_sent_until": 9999999999}}
        await j.check_manual_binding(step, 42)
        conn.rows[key] = {"state": "done", "result": {"id": 42}}
        await j.check_manual_binding(step, 42)

    asyncio.run(run())


def test_info_recovery_is_scoped_to_known_no_dispatch_incident():
    from services.owner_soft_install import VERSION
    from datetime import datetime, timezone

    class IncidentConnection:
        def __init__(self):
            self.calls = []
            self.allow = False

        async def fetchval(self, sql, *args):
            self.calls.append((sql, args))
            return "panel:info" if self.allow else None

    async def run():
        conn = IncidentConnection()
        journal = Journal(conn, 1)
        with pytest.raises(InstallBlocked):
            await journal.claim_info_preflight_incident()
        sql, args = conn.calls[0]
        assert "step='panel:info'" in sql and "result IS NULL" in sql
        assert args == (1, VERSION, datetime(2026, 12, 8, 4, 24, 8, tzinfo=timezone.utc),
                        datetime(2026, 12, 8, 4, 24, 11, tzinfo=timezone.utc))
        conn.allow = True
        await journal.claim_info_preflight_incident()

    asyncio.run(run())


def test_ticket_panel_precedes_info():
    from services.owner_soft_install import SLOTS
    assert SLOTS.index("ticket_panel") < SLOTS.index("info")


def test_voice_move_component_identity():
    from types import SimpleNamespace as NS
    from services.owner_soft_install import voice_panel_components, voice_binding_pair
    assert voice_panel_components(NS(components=[NS(children=[NS(accessory=NS(custom_id="vc_open_panel"))])]))
    assert voice_panel_components(NS(components=[NS(children=[NS(custom_id="vc_open_panel")])]))
    assert not voice_panel_components(NS(components=[NS(children=[NS(custom_id="unrelated")])]))
    assert voice_binding_pair({"channel_id": 12, "message_id": 34}) == (12, 34)
    assert voice_binding_pair(None) is None


def test_voice_move_send_ambiguity_does_not_repeat():
    async def run():
        journal = Journal(FakeConnection(), 1)
        calls = []
        async def send():
            calls.append("send")
            raise TimeoutError()
        async def verify(r):
            raise AssertionError("no receipt")
        with pytest.raises(TimeoutError):
            await journal.once("panel:voice_move:send", send, verify, retry_pre_dispatch=True)
        with pytest.raises(InstallBlocked, match="Неопределённый"):
            await journal.once("panel:voice_move:send", send, verify, retry_pre_dispatch=True)
        assert calls == ["send"]
    asyncio.run(run())


def test_soft_welcome_text_links_and_count():
    from types import SimpleNamespace as NS
    from services.welcome_card import soft_welcome_text
    member = NS(mention="<@42>", guild=NS(id=1))
    heading, greeting, links = soft_welcome_text(1250, member, 2, 3, 4)
    assert "welcome to r!z3, enjoy your stay!" in heading
    assert "<@42>" in greeting and "**1250**" in greeting
    for cid in (2, 3, 4):
        assert f"https://discord.com/channels/1/{cid}" in links


def test_soft_welcome_no_cross_guild_resolution(monkeypatch):
    from types import SimpleNamespace as NS
    from services import welcome_card
    guild = NS(id=1)
    member = NS(guild=guild)
    monkeypatch.setattr(welcome_card, "soft_welcome_config",
                        lambda gid: {"welcome_id": 2})
    async def resolve(g, cid, *, send):
        assert g is guild and cid == 2 and send
        return None
    monkeypatch.setattr(welcome_card.channel_routing, "resolve_explicit", resolve)
    assert asyncio.run(welcome_card._find_channel(NS(guilds=[NS(id=99)]), member)) == (None, None)


def test_soft_welcome_config_is_guild_scoped(monkeypatch):
    from services import welcome_card, settings_registry
    from services.settings_service import settings_service
    cfg = {"guild_id": 1, "welcome_id": 2, "info_id": 3, "roles_id": 4, "commands_id": 5}
    monkeypatch.setattr(settings_service, "peek", lambda gid, key: cfg)
    assert settings_registry.get(welcome_card.SOFT_WELCOME_SETTING).scope == "guild"
    assert welcome_card.soft_welcome_config(1) == cfg
    assert welcome_card.soft_welcome_config(99) is None


def test_polish_unknown_edit_read_only_reconciliation():
    from services.owner_soft_install import reconcile_cosmetic_name
    from types import SimpleNamespace as NS
    async def run():
        calls = []
        async def read():
            calls.append("read")
            return NS(name="old")
        with pytest.raises(InstallBlocked, match="Неопределённый"):
            await reconcile_cosmetic_name(read, lambda r: r.name == "new", {"id": 2}, "role:polish:2")
        assert calls == ["read"]
        async def confirmed():
            return NS(name="new")
        assert await reconcile_cosmetic_name(confirmed, lambda r: r.name == "new",
                                             {"id": 2}, "role:polish:2") == {"id": 2}
    asyncio.run(run())


def test_welcome_phase_is_separate_from_cosmetic_edits(monkeypatch):
    from types import SimpleNamespace as NS
    from services import owner_soft_install as install, welcome_card
    async def run():
        guild = NS(id=install.GUILD_ID, me=object())
        calls = []
        monkeypatch.setattr(install, "require_guild", lambda g: None)
        monkeypatch.setattr(install.channel_routing, "configured_id", lambda gid, route: 2 if route == "info" else 3)
        async def resolve(g, cid, *, send):
            assert g is guild
            return NS(permissions_for=lambda m: NS(attach_files=True))
        monkeypatch.setattr(install.channel_routing, "resolve_explicit", resolve)
        state = {}
        async def get(gid, key):
            return True if key == "feature.welcome_enabled" else state.get(key)
        async def set_value(gid, key, value, **kwargs):
            calls.append(key)
            state[key] = value
        monkeypatch.setattr(install.settings_service.settings_service, "get", get)
        monkeypatch.setattr(install.settings_service.settings_service, "set", set_value)
        monkeypatch.setattr(welcome_card, "soft_welcome_config", lambda gid: state.get(welcome_card.SOFT_WELCOME_SETTING))
        result = await install.configure_soft_welcome(guild, 1)
        assert result["enabled"] and result["links"] == 3
        assert calls == [welcome_card.SOFT_WELCOME_SETTING]
        await install.configure_soft_welcome(guild, 1)
        assert calls == [welcome_card.SOFT_WELCOME_SETTING]
    asyncio.run(run())


def test_ticket_order_is_same_channel_and_after_both_cards():
    from types import SimpleNamespace as NS
    from services.owner_soft_install import ticket_is_last
    p, s = NS(channel_id=1, message_id=3), NS(channel_id=1, message_id=4)
    assert ticket_is_last(NS(channel_id=1, message_id=5), p, s)
    assert not ticket_is_last(NS(channel_id=1, message_id=2), p, s)
    assert not ticket_is_last(NS(channel_id=2, message_id=5), p, s)


def _reissue_fakes(monkeypatch, *, slot="profile_hub", send_error=None,
                   send_delivered_error=None, history_error=None,
                   delete_fail_once=False):
    """In-memory Discord + bindings for reissue_panel tests."""
    from types import SimpleNamespace as NS
    import services.owner_soft_install as install
    import services.d8_panels as d8
    from storage import ui_bindings_store as bindings

    CID = 7001
    messages = {}
    counter = [100]
    fail_delete = [delete_fail_once]

    class FakeMsg:
        def __init__(self, mid):
            self.id = mid
            self.author = NS(id=1)
            self.channel = NS(id=CID)
            self.deleted = False
            if slot == "ticket_panel":
                self.components = [
                    NS(type=discord.ComponentType.thumbnail,
                       media=NS(attachment_id=mid,
                                url=f"https://cdn.discordapp.com/attachments/{CID}/{mid}/ticket.webp")),
                    NS(content="Создай тикет, если хочешь обратиться к администрации."),
                    NS(custom_id="rz3:ticket:v1:create")]
                self.attachments = [NS(filename="ticket.webp")]
            else:
                self.components = [NS(
                    type=discord.ComponentType.thumbnail,
                    media=NS(attachment_id=mid,
                             url=f"https://cdn.discordapp.com/attachments/{CID}/{mid}/profile.jpg")),
                    NS(content="твоя карточка и статистика")]
                self.attachments = [NS(filename="profile.jpg")]
            self.embeds = []

        async def delete(self):
            if fail_delete[0]:
                fail_delete[0] = False
                raise discord.HTTPException(
                    NS(status=500, reason="delete failed"), "boom")
            self.deleted = True
            messages.pop(self.id, None)

    class FakeChannel:
        id = CID
        guild = NS(id=1)

        async def fetch_message(self, mid):
            msg = messages.get(mid)
            if msg is None or msg.deleted:
                raise discord.NotFound(
                    NS(status=404, reason="Not Found"), "nf")
            return msg

        async def send(self, **kwargs):
            if send_error is not None:
                raise send_error
            counter[0] += 1
            msg = FakeMsg(counter[0])
            messages[msg.id] = msg
            if send_delivered_error is not None:
                raise send_delivered_error
            return msg

        def history(self, limit=100, before=None):
            if history_error is not None:
                raise history_error

            ids = sorted(
                (m for m in messages.values()
                 if not m.deleted and (before is None or m.id < before)),
                key=lambda m: m.id, reverse=True)[:limit]

            async def gen():
                for m in ids:
                    yield m
            return gen()

    old = FakeMsg(50)
    messages[old.id] = old
    state = {"binding": NS(guild_id=1, slot=slot, channel_id=CID,
                           message_id=50, generation=3, active=True)}

    async def bget(gid, s):
        return state["binding"] if s == slot else None

    async def bbind(gid, s, cid, mid, *, expected_generation):
        if state["binding"].generation != expected_generation:
            raise bindings.BindingConflict("stale")
        state["binding"] = NS(guild_id=gid, slot=s, channel_id=cid,
                              message_id=mid,
                              generation=expected_generation + 1,
                              active=True)
        return state["binding"]

    monkeypatch.setattr(bindings, "get", bget)
    monkeypatch.setattr(bindings, "bind", bbind)
    monkeypatch.setattr(install.ui_bindings_store, "get", bget)
    monkeypatch.setattr(install.ui_bindings_store, "bind", bbind)
    monkeypatch.setattr(install, "read_bound_ui",
                        lambda b, g, s: _ret(b, g, s, state, FakeChannel()))
    monkeypatch.setattr(install.channel_routing, "valid_id",
                        lambda v: type(v) is int and v > 0)
    monkeypatch.setattr(d8, "_art_paths", lambda s: [])
    monkeypatch.setattr(d8, "build_slot_view",
                        lambda s, g, c: _ret_view(s))
    return install, state, messages, old


async def _ret(b, g, s, state, channel):
    return state["binding"], channel, None


async def _ret_view(slot):
    return object(), None


def test_reissue_panel_new_message_id_and_cleanup():
    async def run():
        from types import SimpleNamespace
        monkeypatch = pytest.MonkeyPatch()
        install, state, messages, old = _reissue_fakes(monkeypatch)
        journal = install.Journal(FakeConnection(), 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        try:
            result = await install.reissue_panel(bot, guild, journal, "profile_hub")
            assert result["id"] != 50 and result["channel_id"] == 7001
            assert state["binding"].message_id == result["id"]
            assert state["binding"].generation == 4
            assert old.deleted and 50 not in messages
            assert result["id"] in messages
            # Idempotent re-run: journal done → no second send.
            again = await install.reissue_panel(bot, guild, journal, "profile_hub")
            assert again == result
            assert len(messages) == 1
        finally:
            monkeypatch.undo()
    asyncio.run(run())


def test_reissue_panel_uncertain_send_never_retried():
    async def run():
        from types import SimpleNamespace
        monkeypatch = pytest.MonkeyPatch()
        install, state, messages, old = _reissue_fakes(
            monkeypatch, send_error=TimeoutError("delivery unknown"))
        journal = install.Journal(FakeConnection(), 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        try:
            with pytest.raises(TimeoutError):
                await install.reissue_panel(bot, guild, journal, "profile_hub")
            # Resume: history proves no delivery → exactly one resend
            # is attempted (still fails here), never a blind retry loop
            # and never a delete/bind of an unverified message.
            with pytest.raises(TimeoutError):
                await install.reissue_panel(bot, guild, journal, "profile_hub")
            assert state["binding"].message_id == 50
            assert not old.deleted
            assert len(messages) == 1
        finally:
            monkeypatch.undo()
    asyncio.run(run())


def test_reissue_panel_adopts_proven_uncertain_delivery():
    """Send delivered but client timed out → resume adopts, no dup."""
    async def run():
        from types import SimpleNamespace
        monkeypatch = pytest.MonkeyPatch()
        install, state, messages, old = _reissue_fakes(
            monkeypatch,
            send_delivered_error=TimeoutError("response lost after delivery"))
        journal = install.Journal(FakeConnection(), 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        try:
            # First run: msg 101 is stored, then the client "times out".
            with pytest.raises(TimeoutError):
                await install.reissue_panel(bot, guild, journal, "profile_hub")
            assert 101 in messages and state["binding"].message_id == 50
            # Resume: history proves delivery → adopt 101, no resend.
            result = await install.reissue_panel(bot, guild, journal, "profile_hub")
            assert result["id"] == 101
            assert state["binding"].message_id == 101
            assert state["binding"].generation == 4
            assert old.deleted and 50 not in messages
            assert sorted(messages) == [101]
            again = await install.reissue_panel(bot, guild, journal, "profile_hub")
            assert again == result and sorted(messages) == [101]
        finally:
            monkeypatch.undo()
    asyncio.run(run())


def test_reissue_panel_ambiguous_delivery_blocks():
    """Two exact-match candidates → stop, never guess."""
    async def run():
        from types import SimpleNamespace
        monkeypatch = pytest.MonkeyPatch()
        install, state, messages, old = _reissue_fakes(
            monkeypatch, send_error=TimeoutError("lost"))
        journal = install.Journal(FakeConnection(), 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        try:
            with pytest.raises(TimeoutError):
                await install.reissue_panel(bot, guild, journal, "profile_hub")
            # Simulate a second identical bot card appearing in channel.
            binding, channel, _ = await install.read_bound_ui(bot, guild, "profile_hub")
            extra = type(old)(101)
            messages[extra.id] = extra
            also = type(old)(102)
            messages[also.id] = also
            with pytest.raises(InstallBlocked, match="Неоднозначная"):
                await install.reissue_panel(bot, guild, journal, "profile_hub")
            assert state["binding"].message_id == 50
            assert not old.deleted
        finally:
            monkeypatch.undo()
    asyncio.run(run())


def test_reissue_panel_history_failure_never_proves_absence():
    """History fetch error → InstallBlocked, no resend attempted."""
    async def run():
        from types import SimpleNamespace
        monkeypatch = pytest.MonkeyPatch()
        err = discord.HTTPException(
            SimpleNamespace(status=500, reason="oops"), "boom")
        install, state, messages, old = _reissue_fakes(
            monkeypatch, send_error=TimeoutError("lost"),
            history_error=err)
        journal = install.Journal(FakeConnection(), 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        try:
            with pytest.raises(TimeoutError):
                await install.reissue_panel(bot, guild, journal, "profile_hub")
            with pytest.raises(InstallBlocked, match="История канала"):
                await install.reissue_panel(bot, guild, journal, "profile_hub")
            assert state["binding"].message_id == 50
            assert len(messages) == 1
        finally:
            monkeypatch.undo()
    asyncio.run(run())


def test_ticket_identity_uses_button_not_visible_debug_text():
    from types import SimpleNamespace as NS
    from services.owner_soft_install import ticket_panel_identity
    assert ticket_panel_identity(NS(components=[NS(children=[NS(custom_id="rz3:ticket:v1:create")])]))
    assert not ticket_panel_identity(NS(components=[NS(children=[NS(custom_id="rz3:ticket:v1:close")])]))


def test_component_art_verifies_uploaded_media_without_top_level_attachments():
    from types import SimpleNamespace as NS
    from services.owner_soft_install import component_art_names
    media = NS(attachment_id=22, url="https://cdn.discordapp.com/attachments/11/22/profile.jpg?ex=abc")
    thumb = NS(type=discord.ComponentType.thumbnail, media=media)
    gallery = NS(type=discord.ComponentType.media_gallery, items=[
        NS(media=NS(attachment_id=23, url="https://media.discordapp.net/attachments/11/23/roles_top.webp"))])
    assert component_art_names([thumb, gallery], 11) == {"profile.jpg", "roles_top.webp"}
    assert component_art_names([thumb, gallery], 11, thumbnail_only=True) == {"profile.jpg"}
    assert component_art_names([thumb, gallery], 99) == set()
    for url in ("https://example.com/attachments/11/22/profile.jpg",
                "https://cdn.discordapp.com/attachments/11/99/profile.jpg",
                "attachment://profile.jpg"):
        media.url = url
        assert component_art_names([thumb], 11) == set()
    media.url = "https://cdn.discordapp.com/attachments/11/22/profile.jpg"
    media.attachment_id = None
    assert component_art_names([thumb], 11) == set()


def test_ticket_services_restore_when_gateway_becomes_ready(monkeypatch):
    from types import SimpleNamespace as NS
    from cogs import social_tickets
    async def run():
        bot = NS(guilds=[])
        cog = social_tickets.SocialTicketsCog(bot)
        calls = []
        async def ensure(b, guild):
            assert b is bot
            calls.append(guild.id)
            return "enabled"
        monkeypatch.setattr(social_tickets, "ensure_service", ensure)
        await cog.cog_load()
        assert calls == []
        bot.guilds = [NS(id=42)]
        await cog.on_ready()
        assert calls == [42]
    asyncio.run(run())


def test_reissue_recovers_when_cas_succeeded_but_journal_finish_failed():
    """A restart after CAS must recognize the new binding and never CAS twice."""
    async def run():
        from types import SimpleNamespace
        class FailBindJournalWrite(FakeConnection):
            failed = False
            async def execute(self, sql, *args):
                if ("SET state='done'" in sql
                        and args[2] == "panel:reissue:profile_hub:bind"
                        and not self.failed):
                    self.failed = True
                    raise RuntimeError("simulated journal write failure after CAS")
                await super().execute(sql, *args)

        monkeypatch = pytest.MonkeyPatch()
        install, state, messages, old = _reissue_fakes(monkeypatch)
        conn = FailBindJournalWrite()
        journal = install.Journal(conn, 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        try:
            with pytest.raises(RuntimeError, match="after CAS"):
                await install.reissue_panel(bot, guild, journal, "profile_hub")
            new_id = state["binding"].message_id
            assert new_id != 50 and new_id in messages
            assert not old.deleted

            result = await install.reissue_panel(bot, guild, journal, "profile_hub")
            assert result["id"] == new_id
            assert state["binding"].message_id == new_id
            assert state["binding"].generation == 4
            assert old.deleted and 50 not in messages
            assert len(messages) == 1
        finally:
            monkeypatch.undo()
    asyncio.run(run())


def _seed_partial_journal(journal, *, slot, old, sent_id):
    """snapshot+send done, bind intent/NULL — crash after CAS window."""
    gid, ver = journal.guild_id, journal.version
    journal.conn.rows[(gid, ver, f"panel:reissue:{slot}:snapshot")] = {
        "state": "done",
        "result": {"id": old, "channel_id": 7001, "generation": 3}}
    journal.conn.rows[(gid, ver, f"panel:reissue:{slot}:send")] = {
        "state": "done",
        "result": {"id": sent_id, "channel_id": 7001}}
    journal.conn.rows[(gid, ver, f"panel:reissue:{slot}:bind")] = {
        "state": "intent", "result": None}


def test_reissue_resume_after_cas_before_journal_fix():
    """CAS committed but bind step never journaled → resume adopts
    the already-bound receipt, no second CAS, no resend."""
    async def run():
        from types import SimpleNamespace
        monkeypatch = pytest.MonkeyPatch()
        install, state, messages, old = _reissue_fakes(monkeypatch)
        journal = install.Journal(FakeConnection(), 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        try:
            # New card already delivered (101) and binding already CAS'd.
            new_msg = type(old)(101)
            messages[new_msg.id] = new_msg
            state["binding"] = SimpleNamespace(
                guild_id=1, slot="profile_hub", channel_id=7001,
                message_id=101, generation=4, active=True)
            _seed_partial_journal(journal, slot="profile_hub", old=50, sent_id=101)
            result = await install.reissue_panel(
                bot, guild, journal, "profile_hub")
            assert result["id"] == 101
            assert state["binding"].message_id == 101
            assert state["binding"].generation == 4
            assert old.deleted and 50 not in messages
            assert sorted(messages) == [101]
        finally:
            monkeypatch.undo()
    asyncio.run(run())


def test_reissue_cleanup_delete_failure_resumes():
    """New panel bound, old delete failed → resume retries only the
    exact snapshotted message, then completes."""
    async def run():
        from types import SimpleNamespace
        monkeypatch = pytest.MonkeyPatch()
        install, state, messages, old = _reissue_fakes(
            monkeypatch, delete_fail_once=True)
        journal = install.Journal(FakeConnection(), 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        try:
            with pytest.raises(discord.HTTPException):
                await install.reissue_panel(bot, guild, journal, "profile_hub")
            # Bind already committed; only cleanup is pending.
            assert state["binding"].message_id != 50
            assert 50 in messages and not old.deleted
            result = await install.reissue_panel(
                bot, guild, journal, "profile_hub")
            assert result["id"] == state["binding"].message_id
            assert old.deleted and 50 not in messages
            assert len(messages) == 1
        finally:
            monkeypatch.undo()
    asyncio.run(run())


def test_reissue_old_message_already_deleted():
    """Old card gone before resume → cleanup proves absence, no error,
    no deletion of anything else."""
    async def run():
        from types import SimpleNamespace
        monkeypatch = pytest.MonkeyPatch()
        install, state, messages, old = _reissue_fakes(monkeypatch)
        journal = install.Journal(FakeConnection(), 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        try:
            new_msg = type(old)(101)
            messages[new_msg.id] = new_msg
            messages.pop(50)  # externally deleted before resume
            state["binding"] = SimpleNamespace(
                guild_id=1, slot="profile_hub", channel_id=7001,
                message_id=101, generation=4, active=True)
            _seed_partial_journal(journal, slot="profile_hub", old=50, sent_id=101)
            result = await install.reissue_panel(
                bot, guild, journal, "profile_hub")
            assert result["id"] == 101
            assert sorted(messages) == [101]
        finally:
            monkeypatch.undo()
    asyncio.run(run())


def test_reissue_transient_verify_failure_keeps_receipt():
    """Receipt saved, payload check failed transiently → resume
    finishes verification without a second send."""
    async def run():
        from types import SimpleNamespace
        monkeypatch = pytest.MonkeyPatch()
        install, state, messages, old = _reissue_fakes(monkeypatch)
        journal = install.Journal(FakeConnection(), 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        real_check = install._panel_content_ok
        failed = [False]

        async def flaky_check(b, g, s, m, **kw):
            if m.id != 50 and not failed[0]:
                failed[0] = True
                raise InstallBlocked("CDN timeout")
            return await real_check(b, g, s, m, **kw)

        monkeypatch.setattr(install, "_panel_content_ok", flaky_check)
        try:
            with pytest.raises(InstallBlocked, match="CDN timeout"):
                await install.reissue_panel(bot, guild, journal, "profile_hub")
            # Receipt persisted; resume verifies and completes, no resend.
            result = await install.reissue_panel(
                bot, guild, journal, "profile_hub")
            assert result["id"] == 101
            assert len(messages) == 1
            assert state["binding"].message_id == 101
        finally:
            monkeypatch.undo()
    asyncio.run(run())


def test_reissue_ticket_panel_updates_service():
    """ticket_panel reissue repoints TicketService.panel_message_id
    and the service survives as the same object."""
    async def run():
        from types import SimpleNamespace
        from cogs import social_tickets
        monkeypatch = pytest.MonkeyPatch()
        install, state, messages, old = _reissue_fakes(
            monkeypatch, slot="ticket_panel")
        journal = install.Journal(FakeConnection(), 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        sentinel = object()
        service = SimpleNamespace(
            panel_channel_id=7001, panel_message_id=50, config=sentinel)
        social_tickets._services[1] = service
        monkeypatch.setattr(
            social_tickets, "_resolve_config", lambda gid: sentinel)
        try:
            result = await install.reissue_panel(
                bot, guild, journal, "ticket_panel")
            assert result["id"] == 101
            assert service.panel_message_id == 101
            assert service.panel_channel_id == 7001
            assert state["binding"].message_id == 101
            assert old.deleted
        finally:
            social_tickets._services.pop(1, None)
            monkeypatch.undo()
    asyncio.run(run())


def test_journal_send_step_single_dispatch_under_race():
    """Two concurrent once() on the same step: journal PK allows a
    single intent row — the loser never reaches the action."""
    async def run():
        conn = FakeConnection()
        j = Journal(conn, 1)
        calls = []

        async def action():
            calls.append(1)
            await asyncio.sleep(0)
            return {"id": 7}

        async def verify(v):
            pass

        results = await asyncio.gather(
            j.once("send:x", action, verify),
            j.once("send:x", action, verify),
            return_exceptions=True)
        assert calls == [1]
        assert sum(1 for r in results if isinstance(r, dict)) == 1
    asyncio.run(run())


def test_reissue_cas_conflict_never_deletes_old_message():
    """A stale generation blocks cleanup; retries cannot bypass the CAS."""
    async def run():
        from types import SimpleNamespace
        from storage import ui_bindings_store as bindings
        monkeypatch = pytest.MonkeyPatch()
        install, state, messages, old = _reissue_fakes(monkeypatch)
        async def conflict(*args, **kwargs):
            raise bindings.BindingConflict("simulated concurrent update")
        monkeypatch.setattr(bindings, "bind", conflict)
        monkeypatch.setattr(install.ui_bindings_store, "bind", conflict)
        journal = install.Journal(FakeConnection(), 1, install.REISSUE_VERSION)
        bot = SimpleNamespace(id=1, user=SimpleNamespace(id=1))
        guild = SimpleNamespace(id=1)
        try:
            for _ in range(2):
                with pytest.raises(bindings.BindingConflict):
                    await install.reissue_panel(bot, guild, journal, "profile_hub")
                assert state["binding"].message_id == 50
                assert not old.deleted and 50 in messages
            # The send receipt is durable; retry does not create another card.
            assert len(messages) == 2
        finally:
            monkeypatch.undo()
    asyncio.run(run())
