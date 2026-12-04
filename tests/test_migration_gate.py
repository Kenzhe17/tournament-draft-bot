"""P0 migration gate: default OFF, fail-closed, без обходов.

Проверяет services/migration_gate.py и точки применения:
- флаг default OFF; ошибка чтения настроек = gate закрыт;
- env MIGRATION_OPERATIONS_ENABLED — явный ops-enable;
- recover_pending при выключенном gate НЕ трогает операции
  удалённых систем (pet/egg/wardrobe) и minigame_refund-долги;
- обычный recovery (purchase/sell) gate не затрагивает.
"""

from __future__ import annotations

import pytest

import services.migration_gate as gate
import services.shop_purchase_service as svc
from services.settings_service import settings_service


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(gate.ENV_VAR, raising=False)


@pytest.mark.asyncio
async def test_gate_default_off(monkeypatch):
    """Без env и без настройки — OFF; ошибка чтения = OFF."""
    async def _boom(gid, key):
        raise RuntimeError("db down")
    monkeypatch.setattr(settings_service, "get", _boom)
    assert await gate.migration_ops_enabled() is False


@pytest.mark.asyncio
async def test_gate_settings_flag(monkeypatch):
    """Явное включение через settings (scope=global)."""
    seen = {}

    async def _get(gid, key):
        seen["key"] = key
        return True
    monkeypatch.setattr(settings_service, "get", _get)
    assert await gate.migration_ops_enabled() is True
    assert seen["key"] == gate.FLAG_KEY


@pytest.mark.asyncio
async def test_gate_env_override(monkeypatch):
    """Env — явный enable для изолированного ops-запуска."""
    monkeypatch.setenv(gate.ENV_VAR, "1")
    assert await gate.migration_ops_enabled() is True
    monkeypatch.setenv(gate.ENV_VAR, "yes")
    assert await gate.migration_ops_enabled() is True
    monkeypatch.setenv(gate.ENV_VAR, "0")
    # "0" не truthy → fallback на settings; ошибка = OFF.
    async def _boom(gid, key):
        raise RuntimeError("db down")
    monkeypatch.setattr(settings_service, "get", _boom)
    assert await gate.migration_ops_enabled() is False


def test_is_migration_op_kind():
    assert gate.is_migration_op_kind("minigame_refund")
    assert not gate.is_migration_op_kind("purchase")
    assert not gate.is_migration_op_kind("pet")  # kind-гейт в recover_pending
    assert not gate.is_migration_op_kind(None)


class _FakeOpsStore:
    """Минимальный stub purchase_ops_store для recover_pending."""

    def __init__(self, ops):
        self._ops = ops

    async def pending(self):
        return list(self._ops)

    async def with_refund_debt(self, limit=200, after=None):
        return []


@pytest.mark.asyncio
async def test_recover_pending_gate_off_skips_removed_ops(monkeypatch):
    """Gate OFF: charged pet-op остаётся charged (обязательство
    сохранено), recover_removed_op не вызывается."""
    calls = []

    async def _no_recover(op):
        calls.append(op["op_id"])
        return "done"

    monkeypatch.setattr(svc, "_recover_removed_op", _no_recover)
    monkeypatch.setattr(svc, "settle_refund_debts", _noop_sweep)
    ops = [{
        "op_id": "op-pet-1", "guild_id": 1, "user_id": 2,
        "kind": "pet", "item_id": "wolf", "price": 500,
        "status": "charged", "created_at": 1.0, "payload": {},
    }]
    monkeypatch.setattr(svc, "purchase_ops_store", _FakeOpsStore(ops))
    async def _boom(gid, key):
        raise RuntimeError("db down")
    monkeypatch.setattr(settings_service, "get", _boom)

    await svc.recover_pending(bot=None)
    assert calls == []


@pytest.mark.asyncio
async def test_recover_pending_gate_on_runs_removed_ops(monkeypatch):
    """Gate ON (env): removed-op recovery выполняется."""
    monkeypatch.setenv(gate.ENV_VAR, "1")
    calls = []

    async def _recover(op):
        calls.append(op["op_id"])
        return "refunded"

    monkeypatch.setattr(svc, "_recover_removed_op", _recover)
    monkeypatch.setattr(svc, "settle_refund_debts", _noop_sweep)
    ops = [{
        "op_id": "op-pet-2", "guild_id": 1, "user_id": 2,
        "kind": "pet", "item_id": "wolf", "price": 500,
        "status": "charged", "created_at": 1.0, "payload": {},
    }]
    monkeypatch.setattr(svc, "purchase_ops_store", _FakeOpsStore(ops))

    await svc.recover_pending(bot=None)
    assert calls == ["op-pet-2"]


@pytest.mark.asyncio
async def test_settle_refund_debts_gate_off_skips_minigame(monkeypatch):
    """Gate OFF: minigame_refund-долг не досчитывается sweep'ом;
    обычный refund-долг — досчитывается."""
    settled = []

    class _DebtOps(_FakeOpsStore):
        async def with_refund_debt(self, limit=200, after=None):
            if after is None:
                return self._ops
            return []

        async def get(self, op_id):
            return next(
                (o for o in self._ops if o["op_id"] == op_id), None)

        async def transition(self, *a, **kw):
            return True

        async def settle_pending_refund(self, op):
            settled.append(op["op_id"])
            return 0

        async def set_status(self, *a, **kw):
            pass

    ops = [
        {"op_id": "mg-1", "kind": "minigame_refund", "status": "unknown",
         "guild_id": 1, "user_id": 2, "created_at": 1.0,
         "payload": {}},
        {"op_id": "norm-1", "kind": "purchase", "status": "unknown",
         "guild_id": 1, "user_id": 2, "created_at": 2.0,
         "payload": {}},
    ]
    monkeypatch.setattr(svc, "purchase_ops_store", _DebtOps(ops))
    async def _boom(gid, key):
        raise RuntimeError("db down")
    monkeypatch.setattr(settings_service, "get", _boom)

    await svc.settle_refund_debts()
    assert settled == ["norm-1"]


async def _noop_sweep():
    return 0
