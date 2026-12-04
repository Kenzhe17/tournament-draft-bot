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
        "add_balance_once", "grant_stats",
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




# ------------------------------------------------- round-3 regressions


@pytest.mark.asyncio
async def test_gift_replace_then_exception_no_refund(env, monkeypatch):
    """P0.2: atomic replace файла ВЫПОЛНЕН, затем исключение —
    исход классифицируется committed по фактическому содержимому;
    комиссия НЕ возвращается, передача подтверждена."""
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 100
    iid = next(
        c.iid for c in env["inv"].get_player_inventory(1, 10)
        if c.item_id == "tag_test")

    real_write = ss.atomic_write_json

    def _write_then_fail(path, obj, **kw):
        real_write(path, obj, **kw)  # replace реально произошёл
        raise OSError("post-replace crash")

    monkeypatch.setattr(ss, "atomic_write_json", _write_then_fail)
    res = await cs.gift_item(1, 10, 20, "tag_test")
    assert res.ok
    # Комиссия 50 сгорела — возврата не было.
    assert env["bal"].balances[(1, 10)] == 50
    recs = [
        c for c in env["inv"].get_player_inventory(1, 20)
        if c.item_id == "tag_test"
    ]
    assert len(recs) == 1
    assert recs[0].iid == iid
    assert recs[0].origin_op == f"gift:{res.op_id}"


@pytest.mark.asyncio
async def test_recovery_corrupt_inventory_stays_pending(env):
    """P0.3: повреждённый инвентарь — НЕ «пустое доказанное
    состояние»: gift/sell recovery не делает финансовых
    решений — операции остаются charged."""
    import storage.shop_store as ss_mod
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 0
    iid = next(
        c.iid for c in env["inv"].get_player_inventory(1, 10)
        if c.item_id == "tag_test")

    # gift charged op
    gop = env["pops"].new_op_id()
    await env["pops"].create(
        gop, 1, 10, "gift", "tag_test", 50,
        payload={"item_id": "tag_test", "item_iid": iid,
                 "from_user": 10, "to_user": 20, "to_guild": 1,
                 "fee": 50},
    )
    await env["pops"].set_status(gop, "charged")
    # sell charged op
    sop = env["pops"].new_op_id()
    await env["pops"].create(
        sop, 1, 10, "sell", "tag_test", 250,
        payload={"ready": True, "item_iid": iid,
                 "cosmetic": {"item_id": "tag_test", "iid": iid}},
    )
    await env["pops"].set_status(sop, "charged")

    ss_mod.INVENTORY_FILE.write_text("{corrupt", encoding="utf-8")
    env["inv"].load()
    assert env["inv"].corrupt is True

    gstatus = await cs.recover_gift_op(await env["pops"].get(gop))
    assert gstatus == "charged"
    assert (await env["pops"].get(gop))["status"] == "charged"
    # Никакого возврата комиссии по недоказанному состоянию.
    assert env["bal"].balances[(1, 10)] == 0

    sresult = await svc._recover_sell_op(await env["pops"].get(sop))
    assert sresult == "charged"
    assert (await env["pops"].get(sop))["status"] == "charged"


@pytest.mark.asyncio
async def test_pending_op_cross_guild_isolated(env):
    """P1: pending sell в guild=2 НЕ блокирует продажу в guild=1
    даже при совпадении user_id/item_id."""
    _give(env, 2, 10)
    env["bal"].balances[(2, 10)] = 0
    iid2 = next(
        c.iid for c in env["inv"].get_player_inventory(2, 10)
        if c.item_id == "tag_test")
    op_id = env["pops"].new_op_id()
    await env["pops"].create(
        op_id, 2, 10, "sell", "tag_test", 250,
        payload={"ready": True, "item_iid": iid2,
                 "cosmetic": {"item_id": "tag_test", "iid": iid2}},
    )
    await env["pops"].set_status(op_id, "charged")

    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 0
    res = await cs.sell_item(1, 10, "tag_test")
    assert res.ok  # guild-1 операция не заблокирована
    assert env["bal"].balances[(1, 10)] == 250
    assert cs._owns(2, 10, "tag_test")  # guild-2 предмет цел


@pytest.mark.asyncio
async def test_pending_ops_reservation_contract(env):
    """P1: reservation покрывает case-награду, review-операции,
    bundle-компоненты и стороны gift — sell блокируется,
    чужой guild — нет."""
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 0

    # 1) case-операция с case_reward.item_id блокирует sell.
    cop = env["pops"].new_op_id()
    await env["pops"].create(
        cop, 1, 10, "case", "case_x", 100,
        payload={"case_reward": {"kind": "item",
                                 "item_id": "tag_test"}},
    )
    await env["pops"].set_status(cop, "charged")
    res = await cs.sell_item(1, 10, "tag_test")
    assert not res.ok and res.pending
    assert await cs.item_op_pending(1, 10, "tag_test")

    # 2) review-операция тоже блокирует (владение не доказано).
    await env["pops"].transition(cop, ("charged",), "review")
    res = await cs.sell_item(1, 10, "tag_test")
    assert not res.ok

    # 3) purchase с bundle-компонентом блокирует операцию над ним.
    await env["pops"].transition(cop, ("review",), "failed")
    pop = env["pops"].new_op_id()
    await env["pops"].create(
        pop, 1, 10, "purchase", "bundle_x", 300,
        payload={"components": ["tag_test"], "bundle": True},
    )
    await env["pops"].set_status(pop, "charged")
    res = await cs.sell_item(1, 10, "tag_test")
    assert not res.ok and res.pending

    # 4) gift pending блокирует sell отправителя.
    await env["pops"].transition(pop, ("charged",), "failed")
    gop = env["pops"].new_op_id()
    await env["pops"].create(
        gop, 1, 10, "gift", "tag_test", 50,
        payload={"item_id": "tag_test", "from_user": 10,
                 "to_user": 20, "to_guild": 1, "fee": 50},
    )
    await env["pops"].set_status(gop, "charged")
    res = await cs.sell_item(1, 10, "tag_test")
    assert not res.ok and res.pending


@pytest.mark.asyncio
async def test_sell_recovery_reacquired_item_id(env):
    """P0.4: recovery не удаляет повторно приобретённый предмет
    с тем же item_id (другой iid) и не платит повторно."""
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 0
    iid_x = next(
        c.iid for c in env["inv"].get_player_inventory(1, 10)
        if c.item_id == "tag_test")
    op_id = env["pops"].new_op_id()
    await env["pops"].create(
        op_id, 1, 10, "sell", "tag_test", 250,
        payload={"ready": True, "item_iid": iid_x,
                 "cosmetic": {"item_id": "tag_test", "iid": iid_x}},
    )
    await env["pops"].set_status(op_id, "charged")

    # Кредит прошёл, старый экземпляр удалён, done потерян;
    # новый экземпляр того же item_id уже у игрока.
    await cs._credit_sale_once(1, 10, 250, op_id)
    env["inv"].remove_cosmetic(1, 10, "tag_test", iid=iid_x)
    _give(env, 1, 10)  # новый iid
    new_iid = next(
        c.iid for c in env["inv"].get_player_inventory(1, 10)
        if c.item_id == "tag_test")
    assert new_iid != iid_x

    op = await env["pops"].get(op_id)
    assert await svc._recover_sell_op(op) == "done"
    recs = [
        c for c in env["inv"].get_player_inventory(1, 10)
        if c.item_id == "tag_test"
    ]
    assert [c.iid for c in recs] == [new_iid]
    assert env["bal"].balances[(1, 10)] == 250
    assert (await env["pops"].get(op_id))["status"] == "done"


@pytest.mark.asyncio
async def test_sell_legacy_op_without_iid_goes_review(env):
    """P0.4: legacy sell-op без доказанной идентичности —
    manual review, автоматическое удаление item_id-записи
    запрещено."""
    _give(env, 1, 10)
    env["bal"].balances[(1, 10)] = 0
    op_id = env["pops"].new_op_id()
    await env["pops"].create(
        op_id, 1, 10, "sell", "tag_test", 250,
        payload={"ready": True,
                 "cosmetic": {"item_id": "tag_test"}},  # без iid
    )
    await env["pops"].set_status(op_id, "charged")
    op = await env["pops"].get(op_id)
    result = await svc._recover_sell_op(op)
    assert result == "review"
    assert (await env["pops"].get(op_id))["status"] == "review"
    # Предмет НЕ удалён автоматически.
    assert cs._owns(1, 10, "tag_test")


@pytest.mark.asyncio
async def test_role_grant_inventory_write_failed_uncertain(
        env, monkeypatch):
    """P1: роль назначена, запись инвентаря не подтверждена —
    _grant_item НЕ возвращает success и НЕ уходит в refund:
    outcome=unknown → purchase → op unknown (reconciliation)."""
    from models.shop_item import (
        CosmeticType, CosmeticRarity, ShopItem,
    )
    from storage.shop_store import WRITE_NOT_COMMITTED
    env["shop"].add_item(ShopItem(
        id="role_inv", name="Role", description="", price=100,
        cosmetic_type=CosmeticType.ICON, rarity=CosmeticRarity.BASIC,
        value="", category="roles", item_type="role", role_id=777,
    ))
    env["bal"].balances[(1, 10)] = 500
    # REP-цена → 0: JSON-режим ops store не выполняет REP-операции
    # (PG-only по контракту) — тестируем coin-only контур.
    monkeypatch.setattr(svc, "rep_price_for_item", lambda i: 0)

    async def _role_ok(guild, user_id, role_id):
        return True
    monkeypatch.setattr(
        "utils.role_manager.apply_role", _role_ok, raising=False)

    def _fail_add(cosmetic):
        return WRITE_NOT_COMMITTED
    monkeypatch.setattr(env["inv"], "add_cosmetic", _fail_add)

    class _G:
        pass
    result = await svc.purchase(1, 10, "role_inv", guild=_G())
    # Не «успех» и не «ошибка с refund» — pending-исход.
    assert result.ok
    assert "проверяется" in result.message
    # Деньги списаны (charge прошёл), refund НЕ выполнен.
    assert env["bal"].balances[(1, 10)] == 400
    shopref = [k for k in env["bal"].grants if k.startswith("shopref")]
    assert shopref == []
    ops = [
        o for o in await env["pops"].recent(guild_id=1)
        if o["kind"] == "purchase"
    ]
    assert ops and ops[0]["status"] == "unknown"
