"""Unit-тесты services.capabilities: fail-closed resolve +
типизированная диагностика (OFF vs degraded vs guild_blocked).

Без БД и Discord: settings_service подменяется фейком, config —
monkeypatch. Проверяем, что:
- выключенный флаг → capability отсутствует;
- недоступный settings_service → НИ ОДНА setting-фича не выдаётся
  (fail closed), но env-capabilities продолжают работать;
- guild вне ALLOWED_GUILD_IDS → пустой набор;
- env-гейт (MM_ENABLED) отключает matchmaking даже при флаге=on;
- диагностика различает degraded/unregistered/error/guild_blocked.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config
import services.settings_service as ss
from services import capabilities

GUILD = 1196165488565289012
OTHER_GUILD = 999999999999999999


class _FakeSettingsService:
    """Минимальный дубль SettingsService.get для unit-тестов."""

    def __init__(self, values=None, available=True, errors=None):
        self._values = dict(values or {})
        self.available = available
        self._errors = dict(errors or {})
        self.get = AsyncMock(side_effect=self._get)

    async def _get(self, guild_id, key):
        if key in self._errors:
            raise self._errors[key]
        if key not in self._values:
            raise KeyError(key)
        return self._values[key]


def _use_service(monkeypatch, svc):
    monkeypatch.setattr(ss, "settings_service", svc)


def _allow_guild(monkeypatch, gid=GUILD):
    monkeypatch.setattr(config, "ALLOWED_GUILD_IDS", {gid})


@pytest.mark.asyncio
async def test_all_flags_off(monkeypatch):
    _allow_guild(monkeypatch)
    _use_service(monkeypatch, _FakeSettingsService({
        "feature.tournaments_enabled": False,
        "feature.matchmaking_enabled": False,
    }))
    caps = await capabilities.resolve_capabilities(GUILD)
    assert "tournaments" not in caps
    assert "matchmaking" not in caps


@pytest.mark.asyncio
async def test_flag_on_grants_capability(monkeypatch):
    _allow_guild(monkeypatch)
    _use_service(monkeypatch, _FakeSettingsService(
        {"feature.tournaments_enabled": True}))
    caps = await capabilities.resolve_capabilities(GUILD)
    assert "tournaments" in caps


@pytest.mark.asyncio
async def test_settings_unavailable_fails_closed(monkeypatch):
    """available=False → ни одна feature-фича не выдаётся."""
    _allow_guild(monkeypatch)
    _use_service(monkeypatch, _FakeSettingsService(
        {"feature.tournaments_enabled": True}, available=False))
    diag = await capabilities.diagnose_capabilities(GUILD)
    assert diag.settings_available is False
    assert diag.degraded is True
    assert "tournaments" not in diag.capabilities
    statuses = capabilities.capability_status_map(diag)
    assert statuses["tournaments"].source == "degraded"


@pytest.mark.asyncio
async def test_unregistered_key_not_granted(monkeypatch):
    _allow_guild(monkeypatch)
    _use_service(monkeypatch, _FakeSettingsService())
    diag = await capabilities.diagnose_capabilities(GUILD)
    statuses = capabilities.capability_status_map(diag)
    assert statuses["tournaments"].source == "unregistered"
    assert "tournaments" not in diag.capabilities


@pytest.mark.asyncio
async def test_read_error_fails_closed(monkeypatch):
    _allow_guild(monkeypatch)
    _use_service(monkeypatch, _FakeSettingsService(
        errors={"feature.tournaments_enabled": RuntimeError("db down")}))
    diag = await capabilities.diagnose_capabilities(GUILD)
    statuses = capabilities.capability_status_map(diag)
    assert statuses["tournaments"].source == "error"
    assert "tournaments" not in diag.capabilities


@pytest.mark.asyncio
async def test_guild_blocked(monkeypatch):
    _allow_guild(monkeypatch, gid=GUILD)
    _use_service(monkeypatch, _FakeSettingsService(
        {"feature.tournaments_enabled": True}))
    caps = await capabilities.resolve_capabilities(OTHER_GUILD)
    assert caps == frozenset()
    diag = await capabilities.diagnose_capabilities(OTHER_GUILD)
    assert diag.guild_permitted is False
    assert diag.capabilities == frozenset()


@pytest.mark.asyncio
async def test_matchmaking_env_gate(monkeypatch):
    """feature.matchmaking_enabled=on, но MM_ENABLED=off → нет cap."""
    _allow_guild(monkeypatch)
    monkeypatch.setattr(config, "MM_ENABLED", False)
    _use_service(monkeypatch, _FakeSettingsService(
        {"feature.matchmaking_enabled": True}))
    caps = await capabilities.resolve_capabilities(GUILD)
    assert "matchmaking" not in caps
    diag = await capabilities.diagnose_capabilities(GUILD)
    st = capabilities.capability_status_map(diag)["matchmaking"]
    assert st.source == "setting+env"
    assert "MM_ENABLED" in st.detail


@pytest.mark.asyncio
async def test_env_capability(monkeypatch):
    _allow_guild(monkeypatch)
    monkeypatch.setattr(config, "CASHCUP_ENABLED", True)
    _use_service(monkeypatch, _FakeSettingsService())
    caps = await capabilities.resolve_capabilities(GUILD)
    assert "cashcup" in caps


@pytest.mark.asyncio
async def test_guild_none_resolves_global(monkeypatch):
    """guild_id=None → global-scope чтение, без guild_blocked."""
    _allow_guild(monkeypatch)
    _use_service(monkeypatch, _FakeSettingsService(
        {"feature.tournaments_enabled": True}))
    caps = await capabilities.resolve_capabilities(None)
    assert "tournaments" in caps


def test_registered_capabilities_derived_from_registry():
    names = capabilities.registered_capabilities()
    assert "tournaments" in names
    assert "matchmaking" in names
    assert "welcome" in names
    # bot_settings и пр. не являются feature.* — не должны попадать
    assert "bot_settings" not in names


def test_diagnostics_has_no_secrets():
    """Diagnostics не должен содержать значений секретов."""
    import dataclasses
    d = capabilities.CapabilitiesDiagnostics(
        guild_id=GUILD, guild_permitted=True, settings_available=True,
        degraded=False, capabilities=frozenset({"cashcup"}),
        statuses=(capabilities.CapabilityStatus(
            name="cashcup", enabled=True, source="env"),))
    blob = repr(dataclasses.asdict(d))
    for secret_word in ("token", "key", "secret", "password"):
        assert secret_word not in blob.lower()
