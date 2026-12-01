"""Unit-тесты services.binding_diagnostics: статусы probe,
fail-closed к unknown (никогда не missing при сетевой ошибке),
кэширование, отсутствие записей.

Fake-guild эмулирует fetch_channel/fetch_role; исключения —
настоящие discord.NotFound/Forbidden/HTTPException, чтобы
проверить реальную классификацию.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config
from services import binding_diagnostics as bd

GUILD_ID = 1196165488565289012


class _FakeResponse:
    status = 404
    reason = "Not Found"

    async def read(self):
        return b"{}"

    async def release(self):
        pass


def _not_found():
    return discord.NotFound(_FakeResponse(), "not found")


def _forbidden():
    return discord.Forbidden(_FakeResponse(), "forbidden")


class _FakeGuild:
    def __init__(self, channels=None, roles=None, errors=None):
        self.id = GUILD_ID
        self._channels = dict(channels or {})
        self._roles = dict(roles or {})
        self._errors = dict(errors or {})
        self.fetches = []

    async def fetch_channel(self, cid):
        self.fetches.append(("channel", cid))
        if cid in self._errors:
            raise self._errors[cid]
        if cid not in self._channels:
            raise _not_found()
        return self._channels[cid]

    async def fetch_role(self, rid):
        self.fetches.append(("role", rid))
        if rid in self._errors:
            raise self._errors[rid]
        if rid not in self._roles:
            raise _not_found()
        return self._roles[rid]


def _chan(cid, ctype="text"):
    return SimpleNamespace(
        id=cid, name=f"c{cid}",
        type=SimpleNamespace(name=ctype),
        overwrites={}, position=0, category_id=None)


def _role(rid):
    return SimpleNamespace(
        id=rid, name=f"r{rid}", position=0, color=None, hoist=False,
        mentionable=False, managed=False,
        permissions=SimpleNamespace(value=0, __iter__=lambda s: iter(())))


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    bd.clear_binding_cache()
    monkeypatch.setattr(config, "ALLOWED_GUILD_IDS", {GUILD_ID})
    # settings_service недоступен → discord_cfg вернёт config-default
    import services.settings_service as ss
    svc = SimpleNamespace(available=False, peek=lambda *a, **k: None)
    monkeypatch.setattr(ss, "settings_service", svc)
    yield
    bd.clear_binding_cache()


def _spec(key, kind="channel", cls="optional", expected="any"):
    return bd.BindingSpec(key, kind, "config", key, None,
                          expected, cls, ())


@pytest.mark.asyncio
async def test_missing_channel_is_missing_not_unknown():
    guild = _FakeGuild()
    spec = _spec("X_CHANNEL", cls="required")
    monkeypatch_val = 12345
    # Подменяем config-значение
    import config as cfg
    orig = getattr(cfg, "X_CHANNEL", None)
    setattr(cfg, "X_CHANNEL", monkeypatch_val)
    try:
        out = await bd.diagnose_bindings(guild, specs=(spec,))
    finally:
        setattr(cfg, "X_CHANNEL", orig)
    res = out["bindings"][0]["resources"][0]
    assert res["status"] == "missing"
    assert out["bindings"][0]["severity"] == "critical"


@pytest.mark.asyncio
async def test_ok_channel():
    guild = _FakeGuild(channels={777: _chan(777, "text")})
    spec = _spec("Y_CHANNEL")
    import config as cfg
    orig = getattr(cfg, "Y_CHANNEL", None)
    setattr(cfg, "Y_CHANNEL", 777)
    try:
        out = await bd.diagnose_bindings(guild, specs=(spec,))
    finally:
        setattr(cfg, "Y_CHANNEL", orig)
    assert out["bindings"][0]["resources"][0]["status"] == "ok"
    assert out["bindings"][0]["severity"] == "ok"


@pytest.mark.asyncio
async def test_wrong_type_detected():
    """Ожидался voice-канал, пришёл text → wrong_type."""
    guild = _FakeGuild(channels={888: _chan(888, "text")})
    spec = _spec("Z_CHANNEL", expected="voice")
    import config as cfg
    orig = getattr(cfg, "Z_CHANNEL", None)
    setattr(cfg, "Z_CHANNEL", 888)
    try:
        out = await bd.diagnose_bindings(guild, specs=(spec,))
    finally:
        setattr(cfg, "Z_CHANNEL", orig)
    assert out["bindings"][0]["resources"][0]["status"] == "wrong_type"


@pytest.mark.asyncio
async def test_forbidden_is_forbidden():
    guild = _FakeGuild(errors={555: _forbidden()})
    spec = _spec("W_CHANNEL")
    import config as cfg
    orig = getattr(cfg, "W_CHANNEL", None)
    setattr(cfg, "W_CHANNEL", 555)
    try:
        out = await bd.diagnose_bindings(guild, specs=(spec,))
    finally:
        setattr(cfg, "W_CHANNEL", orig)
    assert out["bindings"][0]["resources"][0]["status"] == "forbidden"


@pytest.mark.asyncio
async def test_timeout_is_unknown_never_missing():
    """Таймаут → unknown; missing выставляется только по 404."""
    async def _hang(cid):
        await asyncio.sleep(60)

    class HangGuild(_FakeGuild):
        async def fetch_channel(self, cid):
            await _hang(cid)

    guild = HangGuild()
    spec = _spec("T_CHANNEL")
    import config as cfg
    orig = getattr(cfg, "T_CHANNEL", None)
    setattr(cfg, "T_CHANNEL", 999)
    # Уменьшаем таймаут для теста
    old_timeout = bd._PROBE_TIMEOUT
    bd._PROBE_TIMEOUT = 0.05
    try:
        out = await bd.diagnose_bindings(guild, specs=(spec,))
    finally:
        setattr(cfg, "T_CHANNEL", orig)
        bd._PROBE_TIMEOUT = old_timeout
    assert out["bindings"][0]["resources"][0]["status"] == "unknown"
    assert out["bindings"][0]["severity"] == "unknown"


@pytest.mark.asyncio
async def test_unset_binding_not_probed():
    """ID=0 → configured=False, сеть не дёргается."""
    guild = _FakeGuild()
    spec = _spec("EMPTY_CHANNEL")
    import config as cfg
    orig = getattr(cfg, "EMPTY_CHANNEL", None)
    setattr(cfg, "EMPTY_CHANNEL", 0)
    try:
        out = await bd.diagnose_bindings(guild, specs=(spec,))
    finally:
        setattr(cfg, "EMPTY_CHANNEL", orig)
    b = out["bindings"][0]
    assert b["configured"] is False
    assert b["resources"] == []
    assert guild.fetches == []


@pytest.mark.asyncio
async def test_role_probe():
    guild = _FakeGuild(roles={42: _role(42)})
    spec = _spec("SOME_ROLE", kind="role")
    import config as cfg
    orig = getattr(cfg, "SOME_ROLE", None)
    setattr(cfg, "SOME_ROLE", 42)
    try:
        out = await bd.diagnose_bindings(guild, specs=(spec,))
    finally:
        setattr(cfg, "SOME_ROLE", orig)
    assert out["bindings"][0]["resources"][0]["status"] == "ok"


@pytest.mark.asyncio
async def test_dead_classification_missing_is_info_not_critical():
    guild = _FakeGuild()
    spec = _spec("DEAD_CHANNEL", cls="dead")
    import config as cfg
    orig = getattr(cfg, "DEAD_CHANNEL", None)
    setattr(cfg, "DEAD_CHANNEL", 31337)
    try:
        out = await bd.diagnose_bindings(guild, specs=(spec,))
    finally:
        setattr(cfg, "DEAD_CHANNEL", orig)
    assert out["bindings"][0]["severity"] == "info"


@pytest.mark.asyncio
async def test_cache_avoids_second_fetch():
    guild = _FakeGuild(channels={777: _chan(777)})
    spec = _spec("C_CHANNEL")
    import config as cfg
    orig = getattr(cfg, "C_CHANNEL", None)
    setattr(cfg, "C_CHANNEL", 777)
    try:
        await bd.diagnose_bindings(guild, specs=(spec,))
        n1 = len(guild.fetches)
        await bd.diagnose_bindings(guild, specs=(spec,))
        n2 = len(guild.fetches)
    finally:
        setattr(cfg, "C_CHANNEL", orig)
    assert n1 == 1 and n2 == 1  # второй вызов — из кэша


@pytest.mark.asyncio
async def test_fetch_false_skips_network():
    guild = _FakeGuild()
    spec = _spec("NF_CHANNEL")
    import config as cfg
    orig = getattr(cfg, "NF_CHANNEL", None)
    setattr(cfg, "NF_CHANNEL", 777)
    try:
        out = await bd.diagnose_bindings(guild, specs=(spec,),
                                       fetch=False)
    finally:
        setattr(cfg, "NF_CHANNEL", orig)
    b = out["bindings"][0]
    assert b["configured"] is True
    assert b["resources"] == []
    assert guild.fetches == []


@pytest.mark.asyncio
async def test_channel_role_map_probes_both_sides():
    """ORG_ROLE_MAP: канал и роль проверяются независимо;
    missing роли при ok канале → warning (optional)."""
    guild = _FakeGuild(channels={111: _chan(111)}, roles={})
    spec = bd.BindingSpec(
        "ORG_ROLE_MAP", "channel_role_map", "config", "ORG_ROLE_MAP",
        None, None, "required", ())
    import config as cfg
    orig = getattr(cfg, "ORG_ROLE_MAP", None)
    cfg.ORG_ROLE_MAP = {111: 222}
    try:
        out = await bd.diagnose_bindings(guild, specs=(spec,))
    finally:
        cfg.ORG_ROLE_MAP = orig
    b = out["bindings"][0]
    res = b["resources"][0]
    assert res["channel"]["status"] == "ok"
    assert res["role"]["status"] == "missing"
    # required + missing → critical
    assert b["severity"] == "critical"


def test_no_write_methods():
    """Модуль не должен экспонировать записи в Discord."""
    for name in dir(bd):
        assert not name.startswith(("send_", "edit_", "delete_",
                                    "create_", "set_"))
