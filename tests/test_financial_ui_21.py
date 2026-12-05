"""SESSION 21 — Financial UI contract (service → Discord payload).

End-to-end проверка финансового UI-контракта поверх реальной
PostgreSQL (pgserver):

- ``PurchaseResult.state`` — единственный источник истины для
  рендерера; ``ok=True`` без ``state="confirmed"`` НЕ является
  успехом (pending-despite-ok regression).
- ``_do_purchase`` / ``_case_result_view`` показывают честные
  confirmed/pending/refunded/failed состояния в актуальных
  Discord-компонентах (LayoutView → to_components()).
- ``open_case_safe`` блокирует повторное открытие кейса при
  незавершённой операции (нет двойного списания/гранта).
- История кейсов строится по авторитетным durable-данным:
  подтверждённые done-операции с закоммиченным ``case_reward``
  (+ recovery-завершённые), дедупликация по op identity,
  исключение pending/refunded/failed/review.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as dbmod
import storage.shop_ops_store as ops_mod
import storage.shop_purchase_ops_store as pops_mod
import storage.shop_store as shop_store_mod
import storage.user_balance_store as ubs_mod
import storage.case_store as case_store_mod
from models.case import Case
from models.shop_item import (
    CosmeticRarity,
    CosmeticType,
    ShopItem,
)
from storage.shop_purchase_ops_store import purchase_ops_store
from storage.shop_store import InventoryStore, ShopStore
from storage.user_balance_store import user_balance_store
from storage.case_store import CaseStore
from services import shop_purchase_service as svc
from services import collection_service as cs
from views import shop2_view as v2

G = 777001
U1, U2 = 8801, 8802

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS user_balance (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    balance INTEGER DEFAULT 100,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS match_coin_grants (
    match_id TEXT NOT NULL,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    amount INTEGER NOT NULL,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (match_id, user_id)
);
CREATE TABLE IF NOT EXISTS shop_operations (
    op_id TEXT PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    price INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS player_stats (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    name TEXT DEFAULT '',
    reputation INTEGER DEFAULT 0,
    games INTEGER DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS rep_balance (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    balance INTEGER NOT NULL DEFAULT 0,
    earned_total INTEGER NOT NULL DEFAULT 0,
    spent_total INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS rep_balance_grants (
    grant_key TEXT PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    amount INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_finui21")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=10)
    async with pool.acquire() as conn:
        # Страховочная очистка: case_openings/item_reservations
        # создаются лениво и могут существовать от прошлых тестов.
        for table in (
            "case_openings", "item_reservations",
            "user_balance", "match_coin_grants", "shop_operations",
            "player_stats", "rep_balance", "rep_balance_grants",
        ):
            await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
        await conn.execute(SCHEMA_DDL)
    # item_reservations/economy_ledger создаются лениво через
    # ensure_schema — поднимаем сразу, чтобы active_for не падал.
    from storage.economy_ledger import ensure_schema
    async with pool.acquire() as conn:
        await ensure_schema(conn)
        for table in ("item_reservations", "economy_ops_v2",
                      "economy_transactions"):
            await conn.execute(f"DELETE FROM {table}")
    prev_url = dbmod.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    try:
        yield pool
    finally:
        dbmod._pool = None
        dbmod.DATABASE_URL = prev_url
        await pool.close()


@pytest.fixture
def env(monkeypatch, tmp_path, pg_pool):
    """JSON-хранилища в tmp + реальный PG для баланса/операций."""
    monkeypatch.setattr(
        shop_store_mod, "SHOP_FILE", tmp_path / "shop_items.json")
    monkeypatch.setattr(
        shop_store_mod, "INVENTORY_FILE", tmp_path / "player_inventory.json")
    monkeypatch.setattr(pops_mod, "OPS_JSON", tmp_path / "ops.json")
    monkeypatch.setattr(ops_mod, "OPS_FILE", tmp_path / "shop_ops.json")
    monkeypatch.setattr(
        case_store_mod, "CASES_FILE", tmp_path / "cases.json")
    monkeypatch.setattr(
        case_store_mod, "CASE_HISTORY_FILE",
        tmp_path / "case_history.json")
    monkeypatch.setattr(
        ubs_mod.decay_tracker, "should_apply_decay", lambda g, u: False)
    monkeypatch.setattr(
        ubs_mod.decay_tracker, "mark_processed", lambda g, u: None)

    shop = ShopStore()
    inv = InventoryStore()
    ops = ops_mod.ShopOpsStore()
    cases = CaseStore()

    # Детерминированный кейс: единственный drop — coins_100.
    cases._cases["tcase"] = Case(
        id="tcase", name="TestCase", description="",
        price=200,
        drop_rates={"coins_100": 1.0},
        is_active=True,
    )

    monkeypatch.setattr(cs, "shop_store", shop)
    monkeypatch.setattr(cs, "inventory_store", inv)
    monkeypatch.setattr(cs, "shop_ops_store", ops)
    monkeypatch.setattr(svc, "shop_store", shop)
    monkeypatch.setattr(svc, "inventory_store", inv)
    monkeypatch.setattr(svc, "shop_ops_store", ops)
    monkeypatch.setattr(svc, "purchase_ops_store", purchase_ops_store)
    monkeypatch.setattr(shop_store_mod, "shop_store", shop)
    monkeypatch.setattr(shop_store_mod, "inventory_store", inv)
    monkeypatch.setattr(case_store_mod, "case_store", cases)
    monkeypatch.setattr(case_store_mod, "shop_store", shop)
    # views.shop2_view держит собственные bound-ссылки на сторы.
    monkeypatch.setattr(v2, "shop_store", shop)
    monkeypatch.setattr(v2, "inventory_store", inv)
    purchase_ops_store._use_db = True
    purchase_ops_store._ddl_done = False
    user_balance_store._use_db = True

    item = ShopItem(
        id="icon_ui", name="[UI Icon]", description="", price=1000,
        cosmetic_type=CosmeticType.ICON, rarity=CosmeticRarity.PREMIUM,
        value="ui_icon", category="icons", is_sellable=True,
    )
    shop.add_item(item)

    async def _fake_stats(guild_id, user_id):
        class _S:
            games = 3
        return _S()

    monkeypatch.setattr(
        "storage.player_stats_store.player_stats_store.get",
        _fake_stats,
    )
    return {
        "shop": shop, "inv": inv, "item": item, "ops": ops,
        "cases": cases, "pool": pg_pool,
    }


async def _set_balance(pool, amount, g=G, u=U1):
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO user_balance (guild_id, user_id, balance)
            VALUES ($1,$2,$3)
            ON CONFLICT (guild_id, user_id) DO UPDATE SET balance=$3
            """,
            g, u, amount,
        )


async def _set_rep(pool, amount, g=G, u=U1):
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO rep_balance (guild_id, user_id, balance)
            VALUES ($1,$2,$3)
            ON CONFLICT (guild_id, user_id)
            DO UPDATE SET balance=$3
            """,
            g, u, amount,
        )


async def _balance(pool, g=G, u=U1):
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT balance FROM user_balance "
            "WHERE guild_id=$1 AND user_id=$2", g, u)


async def _mk_op(pool, op_id, status="charged", kind="case",
                 payload=None, price=200, g=G, u=U1):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO shop_operations (op_id, guild_id, user_id,"
            " kind, item_id, price, status, payload)"
            " VALUES ($1,$2,$3,$4,'tcase',$5,$6,$7::jsonb)",
            op_id, g, u, kind, price, status,
            json.dumps(payload or {}))


async def _op_status(pool, op_id):
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT status FROM shop_operations WHERE op_id=$1",
            op_id)


def _view_texts(view) -> str:
    """Весь текст Discord-карточки (TextDisplay/Section content)."""
    parts = []

    def _walk(items):
        for it in items:
            content = getattr(it, "content", None)
            if isinstance(content, str):
                parts.append(content)
            children = getattr(it, "children", None)
            if children:
                _walk(children)

    _walk(view.container.children)
    return "\n".join(parts)


def _view_labels(view) -> list[str]:
    labels = []

    def _walk(items):
        for it in items:
            label = getattr(it, "label", None)
            if isinstance(label, str):
                labels.append(label)
            children = getattr(it, "children", None)
            if children:
                _walk(children)

    _walk(view.container.children)
    return labels


def _fake_interaction():
    return SimpleNamespace(
        guild_id=G,
        guild=None,
        user=SimpleNamespace(id=U1),
        response=SimpleNamespace(
            is_done=lambda: False,
            edit_message=AsyncMock(),
            defer=AsyncMock(),
        ),
        followup=SimpleNamespace(
            edit_message=AsyncMock(), send=AsyncMock()),
    )


async def _render_purchase(env, monkeypatch):
    """Прогнать _do_purchase с захватом итоговой Discord-карточки."""
    views = []

    async def fake(interaction, view, **kw):
        views.append(view)

    monkeypatch.setattr(v2, "edit_card", fake)
    await v2._do_purchase(
        _fake_interaction(), G, U1, env["item"], back=None)
    assert views, "renderer must produce a card"
    return views


# ---------------------------------------------------------------------------
# PurchaseResult.state — service contract
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_confirmed_purchase_state_and_payload(env, monkeypatch):
    """Подтверждённая покупка: state=confirmed, рендер — успех.
    Service→renderer e2e: реальный PurchaseResult от purchase()
    прогоняется через _do_purchase."""
    await _set_balance(env["pool"], 5000)
    await _set_rep(env["pool"], 100)

    result = await svc.purchase(G, U1, "icon_ui")
    assert result.ok
    assert result.state == "confirmed"
    assert result.op_id

    async def fake_purchase(*a, **kw):
        return result

    monkeypatch.setattr(svc, "purchase", fake_purchase)
    views = await _render_purchase(env, monkeypatch)

    text = json.dumps(views[-1].to_components(), ensure_ascii=False)
    assert "ПОКУПКА УСПЕШНА" in text
    assert "ОБРАБАТЫВАЕТСЯ" not in text
    assert await _op_status(env["pool"], result.op_id) == "done"


@pytest.mark.asyncio
async def test_pending_purchase_unconfirmed_done(env, monkeypatch):
    """done-переход не подтверждён → state=pending, ok=False;
    рендер — «обрабатывается», НЕ «успешна»."""
    await _set_balance(env["pool"], 5000)
    await _set_rep(env["pool"], 100)

    async def _no_confirm(op_id, status, payload=None):
        return None  # и commit не виден, и статус не совпал

    monkeypatch.setattr(
        purchase_ops_store, "set_status_verified", _no_confirm)

    result = await svc.purchase(G, U1, "icon_ui")
    assert not result.ok
    assert result.state == "pending"
    assert result.op_id
    # Операция осталась charged — recovery доведёт.
    assert await _op_status(env["pool"], result.op_id) == "charged"

    async def fake_purchase(*a, **kw):
        return result

    monkeypatch.setattr(svc, "purchase", fake_purchase)
    views = await _render_purchase(env, monkeypatch)

    text = json.dumps(views[-1].to_components(), ensure_ascii=False)
    assert "ОБРАБАТЫВАЕТСЯ" in text
    assert "ПОКУПКА УСПЕШНА" not in text
    assert result.op_id in text


@pytest.mark.asyncio
async def test_pending_state_wins_over_legacy_ok(env, monkeypatch):
    """Регрессия SESSION 21 review: PurchaseResult(ok=True) для
    pending-операции. Рендерер обязан ориентироваться на state,
    а не на ok."""
    pending_result = svc.PurchaseResult(
        True, "Выдача проверяется — операция завершится "
        "автоматически.",
        item=env["item"], granted=["icon_ui"],
        state="pending", op_id="op_pending_1",
    )

    async def fake_purchase(*a, **kw):
        return pending_result

    monkeypatch.setattr(svc, "purchase", fake_purchase)
    views = await _render_purchase(env, monkeypatch)

    text = json.dumps(views[-1].to_components(), ensure_ascii=False)
    assert "ПОКУПКА УСПЕШНА" not in text
    assert "ОБРАБАТЫВАЕТСЯ" in text
    assert "op_pending_1" in text


# ---------------------------------------------------------------------------
# Cases — pending/confirmed rendering + dedupe + history
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_pending_case_result_view(env):
    """type='pending' — отдельный статус: не «открыт», не «пусто»,
    не «возврат», нет reroll; показан op reference."""
    case = env["cases"].get_case("tcase")
    view = v2._case_result_view(G, U1, case, {
        "type": "pending",
        "value": "Операция открытия кейса сохраняется.",
        "op_id": "caseop123",
    })
    text = _view_texts(view)
    payload = json.dumps(view.to_components(), ensure_ascii=False)
    assert "НЕ ЗАВЕРШЕНА" in text
    assert "caseop123" in payload
    assert "КЕЙС ОТКРЫТ" not in text
    assert "ничего" not in text.lower()
    # Нет кнопки повторного открытия — только История/К кейсам.
    labels = _view_labels(view)
    assert not any("Открыть" in lb for lb in labels)


@pytest.mark.asyncio
async def test_confirmed_case_result_view(env):
    case = env["cases"].get_case("tcase")
    view = v2._case_result_view(G, U1, case, {
        "type": "coins", "value": 100, "rarity": "common",
        "op_id": "op_ok",
    })
    text = _view_texts(view)
    assert "КЕЙС ОТКРЫТ" in text
    assert "ПОДТВЕРЖДЕНО" in text
    assert "100" in text


@pytest.mark.asyncio
async def test_open_case_safe_confirmed(env):
    """E2E: открытие кейса → state подтверждён, op done,
    журнал case_openings записан."""
    await _set_balance(env["pool"], 5000)
    await _set_rep(env["pool"], 100)

    res = await svc.open_case_safe(G, U1, "tcase", None)
    assert res["type"] in ("coins", "nothing", "item")
    assert res.get("op_id")

    assert await _op_status(env["pool"], res["op_id"]) == "done"
    hist = await env["cases"].get_case_history_pg(G, U1)
    assert len(hist) == 1
    assert hist[0]["op_ref"] == res["op_id"]


@pytest.mark.asyncio
async def test_open_case_pending_blocks_reopen(env, monkeypatch):
    """Потерянный ответ done → pending; повторное открытие того
    же кейса заблокировано — нет второго списания/операции."""
    await _set_balance(env["pool"], 5000)
    await _set_rep(env["pool"], 100)

    real_verified = purchase_ops_store.set_status_verified
    calls = {"n": 0}

    async def flaky(op_id, status, payload=None):
        calls["n"] += 1
        if status == "done":
            return None  # done не подтверждён → pending
        return await real_verified(op_id, status, payload=payload)

    monkeypatch.setattr(
        purchase_ops_store, "set_status_verified", flaky)

    res1 = await svc.open_case_safe(G, U1, "tcase", None)
    assert res1["type"] == "pending"
    assert res1.get("op_id")
    bal1 = await _balance(env["pool"])

    # Повторное открытие — блокируется dedupe-гардом.
    res2 = await svc.open_case_safe(G, U1, "tcase", None)
    assert res2["type"] == "pending"
    assert res2.get("op_id") == res1["op_id"]
    assert await _balance(env["pool"]) == bal1

    async with env["pool"].acquire() as conn:
        n_ops = await conn.fetchval(
            "SELECT COUNT(*) FROM shop_operations "
            "WHERE guild_id=$1 AND user_id=$2 AND kind='case'",
            G, U1)
    assert n_ops == 1


@pytest.mark.asyncio
async def test_recovery_completed_case_in_history(env):
    """Recovery-доведённая до done операция попадает в историю
    даже без live-path записи case_openings."""
    await _set_balance(env["pool"], 5000)
    await _set_rep(env["pool"], 100)

    op_id = "rec_case_1"
    await _mk_op(
        env["pool"], op_id, status="charged", kind="case",
        price=200,
        payload={
            "case_id": "tcase",
            "case_reward": {"kind": "coins", "amount": 100,
                            "gkey": f"caseop:{op_id}"},
        })
    op = {
        "op_id": op_id, "guild_id": G, "user_id": U1,
        "kind": "case", "item_id": "tcase", "price": 200,
        "status": "charged",
        "payload": {
            "case_id": "tcase",
            "case_reward": {"kind": "coins", "amount": 100,
                            "gkey": f"caseop:{op_id}"},
        },
    }
    out = await svc._recover_case_op(op)
    assert out == "done"
    assert await _op_status(env["pool"], op_id) == "done"

    hist = await env["cases"].get_case_history_pg(G, U1)
    assert len(hist) == 1
    row = hist[0]
    assert row["op_ref"] == op_id
    assert row["result_type"] == "coins"
    assert row["result_value"] == "100"
    assert row["case_id"] == "tcase"


@pytest.mark.asyncio
async def test_history_dedup_by_op_identity(env):
    """Журнал + op-derived строка с тем же op_id → одна запись."""
    op_id = "dup_op_1"
    await _mk_op(
        env["pool"], op_id, status="done", kind="case",
        payload={
            "case_id": "tcase",
            "case_reward": {"kind": "coins", "amount": 100},
        })
    async with env["pool"].acquire() as conn:
        await conn.execute(env["cases"]._PG_DDL)
        await conn.execute(
            """
            INSERT INTO case_openings
                (guild_id, user_id, case_id, case_name, price,
                 result_type, result_value, rarity, item_id, op_ref)
            VALUES ($1,$2,'tcase','TestCase',200,'coins','100',
                    'common',NULL,$3)
            """,
            G, U1, op_id)

    hist = await env["cases"].get_case_history_pg(G, U1)
    assert len(hist) == 1
    assert await env["cases"].count_case_history_pg(G, U1) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status", ["pending_x", "charged", "unknown", "refunded",
               "failed", "review"])
async def test_history_excludes_non_done_ops(env, status):
    """Только done-операции с case_reward — в истории.
    pending/refunded/failed/review исключены."""
    op_id = f"excl_{status}"
    await _mk_op(
        env["pool"], op_id, status=status, kind="case",
        payload={
            "case_id": "tcase",
            "case_reward": {"kind": "coins", "amount": 100},
        })
    hist = await env["cases"].get_case_history_pg(G, U1)
    assert hist == []


@pytest.mark.asyncio
async def test_history_done_without_reward_evidence_excluded(env):
    """status='done' БЕЗ case_reward в payload — не подтверждённая
    награда: set_status_verified проверяет статус, а не каждый
    payload-филд — такая операция НЕ считается открытием."""
    await _mk_op(
        env["pool"], "no_reward", status="done", kind="case",
        payload={"case_id": "tcase"})
    hist = await env["cases"].get_case_history_pg(G, U1)
    assert hist == []


@pytest.mark.asyncio
async def test_history_journal_row_requires_authoritative_op(env):
    """Журнальная строка с op_ref, чей op НЕ done+case_reward,
    исключается — presentation journal не является доказательством."""
    op_id = "journal_bad"
    await _mk_op(
        env["pool"], op_id, status="refunded", kind="case",
        payload={"case_id": "tcase"})
    async with env["pool"].acquire() as conn:
        await conn.execute(env["cases"]._PG_DDL)
        await conn.execute(
            """
            INSERT INTO case_openings
                (guild_id, user_id, case_id, case_name, price,
                 result_type, result_value, rarity, item_id, op_ref)
            VALUES ($1,$2,'tcase','TestCase',200,'coins','100',
                    'common',NULL,$3)
            """,
            G, U1, op_id)
    hist = await env["cases"].get_case_history_pg(G, U1)
    assert hist == []


@pytest.mark.asyncio
async def test_manual_review_op_excluded_and_blocks_reopen(env):
    """review-операция: не в истории, повторное открытие кейса
    заблокировано (владение не доказано)."""
    op_id = "review_op"
    await _mk_op(
        env["pool"], op_id, status="review", kind="case",
        payload={"case_id": "tcase",
                 "case_reward": {"kind": "coins", "amount": 100}})
    hist = await env["cases"].get_case_history_pg(G, U1)
    assert hist == []

    res = await svc.open_case_safe(G, U1, "tcase", None)
    assert res["type"] == "pending"
    assert res.get("op_id") == op_id


@pytest.mark.asyncio
async def test_case_history_view_payload(env):
    """Рендер истории: только подтверждённые строки, читаемый
    Discord-payload."""
    await _mk_op(
        env["pool"], "hist_op", status="done", kind="case",
        payload={
            "case_id": "tcase",
            "case_reward": {"kind": "coins", "amount": 100},
        })
    view = await v2._case_history_view(G, U1)
    text = _view_texts(view)
    assert "TestCase" in text
    assert "100 монет" in text
    payload = json.dumps(view.to_components(), ensure_ascii=False)
    assert "ИСТОРИЯ КЕЙСОВ" in payload


# ---------------------------------------------------------------------------
# Ephemeral delivery
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_shop_open_is_ephemeral(env, monkeypatch):
    """Карточка магазина (вместилище purchase/sell/case результатов)
    отправляется ephemeral — финансовые результаты наследуют
    ephemeral-контекст исходного сообщения."""
    interaction = SimpleNamespace(
        guild_id=G, user=SimpleNamespace(id=U1),
        followup=SimpleNamespace(send=AsyncMock()),
    )
    await v2.open_shop(interaction)
    interaction.followup.send.assert_awaited_once()
    _, kwargs = interaction.followup.send.await_args
    assert kwargs.get("ephemeral") is True
