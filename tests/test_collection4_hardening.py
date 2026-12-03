"""Collection Integrity Hardening — регрессии P0.x/P1.x.

JSON-режим (InventoryStore + JSON ops fallback):
- конкурентные live-операции vs sweeper;
- durable-записи инвентаря при сбоях;
- частичный возврат комиссии и дедупликация refund-путей.
"""

import asyncio

import pytest

import services.collection_service as cs
import services.shop_purchase_service as svc
import storage.shop_store as ss
import storage.user_balance_store as ubs
from models.shop_item import PlayerCosmetic
from storage.shop_store import InventoryStore
from tests.test_collection4 import (  # noqa: F401 — фикстуры/хелперы
    _Balance,
    _give,
    env,
)


def _patch_balance(monkeypatch, bal):
    for name in (
        "get_balance", "subtract_balance", "add_balance",
        "add_balance_once",
    ):
        monkeypatch.setattr(
            ubs.user_balance_store, name, getattr(bal, name))


# ------------------------------------------------- concurrency vs sweeper


@pytest.mark.asyncio
async def test_concurrent_gift_and_sweeper(env):
    """Live gift vs periodic sweeper: ровно один исход — либо
    done (передача), либо refunded (не передано); двойной
    комиссии/возврата/экземпляра предмета нет."""
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 100

    async def _sweep():
        await asyncio.sleep(0.01)
        return await svc.recover_sell_pending(None)

    res, _ = await asyncio.gather(
        cs.gift_item(1, 10, 20, "tag_test"),
        _sweep(),
    )
    assert res.ok
    recs20 = [
        c for c in env["inv"].get_player_inventory(1, 20)
        if c.item_id == "tag_test"
    ]
    assert len(recs20) == 1
    assert recs20[0].origin_op == f"gift:{res.op_id}"
    assert not cs._owns(1, 10, "tag_test")
    assert env["bal"].balances[(1, 10)] == 50
    ops = [
        o for o in await env["pops"].recent(guild_id=1)
        if o["kind"] == "gift"
    ]
    assert ops and ops[0]["status"] == "done"


@pytest.mark.asyncio
async def test_concurrent_sell_and_sweeper(env):
    """Live sell vs sweeper: одна выплата, предмет удалён,
    op done — без двойного кредита и без «воскресшего» предмета."""
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 0

    async def _sweep():
        await asyncio.sleep(0.01)
        return await svc.recover_sell_pending(None)

    res, _ = await asyncio.gather(
        cs.sell_item(1, 10, "tag_test"),
        _sweep(),
    )
    assert res.ok
    assert env["bal"].balances[(1, 10)] == 250
    assert not cs._owns(1, 10, "tag_test")
    ops = [
        o for o in await env["pops"].recent(guild_id=1)
        if o["kind"] == "sell"
    ]
    assert ops and ops[0]["status"] == "done"


@pytest.mark.asyncio
async def test_sell_pending_blocks_repeated_sell(env):
    """P1.1: charged sell-op без завершения блокирует повторную
    продажу того же предмета — оплата не дублируется."""
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 0
    op_id = env["pops"].new_op_id()
    await env["pops"].create(
        op_id, 1, 10, "sell", "tag_test", 250,
        payload={"item_id": "tag_test", "item_name": "[TEST]",
                 "item_type": "cosmetic", "role_id": None,
                 "ready": True},
    )
    await env["pops"].set_status(op_id, "charged")

    res = await cs.sell_item(1, 10, "tag_test")
    assert not res.ok and res.pending
    assert env["bal"].balances[(1, 10)] == 0

    res2 = await cs.sell_item(1, 10, "tag_test")
    assert not res2.ok


@pytest.mark.asyncio
async def test_gift_pending_blocks_conflicting_gift(env):
    """P1.1: pending gift блокирует вторую передачу того же
    предмета."""
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 100
    op_id = env["pops"].new_op_id()
    await env["pops"].create(
        op_id, 1, 10, "gift", "tag_test", 50,
        payload={"item_id": "tag_test", "from_user": 10,
                 "to_user": 30, "to_guild": 1, "fee": 50},
    )
    await env["pops"].set_status(op_id, "charged")

    res = await cs.gift_item(1, 10, 20, "tag_test")
    assert not res.ok and res.pending
    assert env["bal"].balances[(1, 10)] == 100


# ------------------------------------------------- inventory durability


def test_inventory_save_failure_keeps_memory(env, monkeypatch):
    """P0.3: ошибка записи файла — мутация НЕ считается
    выполненной, in-memory состояние не меняется."""
    _give(env, 1, 10)

    def _boom(path, obj, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(ss, "atomic_write_json", _boom)

    inv = env["inv"]
    assert not inv.add_cosmetic(PlayerCosmetic(
        guild_id=1, user_id=11, item_id="tag_test2"))
    assert not inv.remove_cosmetic(1, 10, "tag_test")
    assert not inv.move_cosmetic(1, 10, 1, 20, "tag_test")
    assert not inv.equip_cosmetic(1, 10, "tag_test")
    assert cs._owns(1, 10, "tag_test")
    assert not cs._owns(1, 20, "tag_test")


def test_inventory_corrupt_file_fail_closed(env):
    """P0.3: повреждённый JSON — мутации отклоняются, файл не
    затирается пустым инвентарём."""
    import storage.shop_store as ss_mod
    path = ss_mod.INVENTORY_FILE
    path.write_text("{corrupt!!!", encoding="utf-8")
    env["inv"].load()
    assert env["inv"]._corrupt is True

    assert not env["inv"].add_cosmetic(PlayerCosmetic(
        guild_id=1, user_id=10, item_id="tag_test"))
    assert not env["inv"].remove_cosmetic(1, 10, "tag_test")
    assert path.read_text(encoding="utf-8") == "{corrupt!!!"


def test_inventory_restart_consistency(env):
    """Restart после мутации: новое InventoryStore видит ровно
    то, что на диске, включая provenance-метку."""
    _give(env, 1, 10)
    env["inv"].move_cosmetic(1, 10, 1, 20, "tag_test",
                             origin_op="gift:x")
    fresh = InventoryStore()
    assert not any(
        c.item_id == "tag_test"
        for c in fresh.get_player_inventory(1, 10))
    recs = [
        c for c in fresh.get_player_inventory(1, 20)
        if c.item_id == "tag_test"
    ]
    assert len(recs) == 1 and recs[0].origin_op == "gift:x"


# ------------------------------------------------- gift refund debt


@pytest.mark.asyncio
async def test_gift_partial_refund_then_settle(env, monkeypatch):
    """P0.5: частичный возврат комиссии (cap) — долг остаётся,
    повторное погашение возвращает ТОЛЬКО остаток по новым
    ключам, без повторного полного grant."""
    cap = 1000

    class _CapBalance(_Balance):
        async def add_balance_once(self, g, u, amount, key):
            if key in self.grants:
                return self.grants[key]
            cur = self.balances.get((g, u), 0)
            add = min(amount, max(0, cap - cur))
            self.balances[(g, u)] = cur + add
            self.grants[key] = add
            return add

    bal = _CapBalance()
    bal.balances[(1, 10)] = cap
    _patch_balance(monkeypatch, bal)

    _give(env, 1, 10)
    op_id = env["pops"].new_op_id()
    await env["pops"].create(
        op_id, 1, 10, "gift", "tag_test", 50,
        payload={"item_id": "tag_test", "from_user": 10,
                 "to_user": 20, "to_guild": 1, "fee": 50},
    )
    await env["pops"].set_status(op_id, "charged")
    op = await env["pops"].get(op_id)

    remaining = await cs.settle_gift_refund(op)
    assert remaining == 50
    op = await env["pops"].get(op_id)
    assert op["payload"].get("refund_pending") == 50

    bal.balances[(1, 10)] = 0
    op = await env["pops"].get(op_id)
    remaining = await cs.settle_gift_refund(op)
    assert remaining == 0
    assert bal.balances[(1, 10)] == 50
    assert "giftref:" + op_id in bal.grants
    # Суммарно по всем giftref*-ключам зачислено ровно 50 —
    # остаток долга, а не полная сумма повторно.
    credited_total = sum(
        v for k, v in bal.grants.items()
        if k.startswith("giftref")
    )
    assert credited_total == 50


@pytest.mark.asyncio
async def test_gift_duplicate_refund_paths_single_grant(env):
    """P0.5: один и тот же возврат через settle_gift_refund и
    recover_gift_op — ровно один giftref-грант, баланс не
    удваивается."""
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 0
    op_id = env["pops"].new_op_id()
    await env["pops"].create(
        op_id, 1, 10, "gift", "tag_test", 50,
        payload={"item_id": "tag_test", "from_user": 10,
                 "to_user": 20, "to_guild": 1, "fee": 50},
    )
    await env["pops"].set_status(op_id, "charged")

    op = await env["pops"].get(op_id)
    assert await cs.settle_gift_refund(op) == 0
    stale = await env["pops"].get(op_id)
    status = await cs.recover_gift_op(stale)
    assert status in ("refunded", "charged", "done")
    assert env["bal"].balances[(1, 10)] == 50
    gift_grants = [
        k for k in env["bal"].grants if k.startswith("giftref")
    ]
    assert len(gift_grants) == 1
