"""REP-стоимость Presence-оформлений: real PostgreSQL end-to-end.

Тот же pgserver-инстанс для presence.* и public.* — как в проде
(одно общее PostgreSQL). Discord API замокан; REP — настоящий
rep_balance/shop_operations через storage.db.

Покрывает hardened-модель: атомарный commit_install (row-lock +
пересчёт цены + claim free), per-op install_ops доказательство,
settle/refund/unclaim, recovery по op_id, параллельные установки.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

os.environ.setdefault(
    "TOKEN_ENCRYPTION_KEY",
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("PRESENCE_INTERNAL_TOKEN", "test-internal-token")
os.environ.setdefault("PRESENCE_PUBLIC_URL", "http://test.local/status")

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

from presence.app import db as pdb  # noqa: E402
from presence.app import crypto, discord_api  # noqa: E402
from presence.app.config import SETTINGS as P_CFG  # noqa: E402
import presence.app.config as pconfig  # noqa: E402
from presence.app.routers import auth as auth_router  # noqa: E402
from presence.app.routers import internal as internal_router  # noqa: E402
from presence.app.routers.internal import PublishBody, ToggleBody  # noqa: E402
from presence.app import worker as presence_worker  # noqa: E402

from storage import db as dbmod  # noqa: E402
from storage import presence_cost_store as cost_store  # noqa: E402
from storage.rep_balance_store import rep_balance_store  # noqa: E402
from storage import shop_purchase_ops_store as ops_mod  # noqa: E402
from services.presence_status_policy import (  # noqa: E402
    INSTALL_COST_REP,
    install_cost,
    is_current_install,
)

pytestmark = pytest.mark.asyncio

GID = 1196165488565289012
UID = 777000111222333
DID = "333333333333333333"
TPL_A = "only_you"
TPL_B = "somewhere_with_you"
TPL_C = "love_endlessly"


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_presence_rep")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture(scope="module")
def patched(pg_uri):
    import dataclasses

    mp = pytest.MonkeyPatch()
    new = dataclasses.replace(
        P_CFG,
        database_url=pg_uri,
        token_encryption_key=os.environ["TOKEN_ENCRYPTION_KEY"],
        internal_token="test-internal-token",
        public_url="http://test.local/status",
        timer_mode="all",
    )
    for mod in (pdb, pconfig, discord_api, crypto, auth_router,
                internal_router, presence_worker):
        mp.setattr(mod, "SETTINGS", new)
    mp.setattr(dbmod, "DATABASE_URL", pg_uri)
    mp.setattr(dbmod, "_pool", None)
    yield
    mp.undo()


@pytest_asyncio.fixture(autouse=True)
async def clean(patched):
    await pdb.init()
    await dbmod.get_pool()
    for t in (
        "users", "link_sessions", "events", "kv", "oauth_states",
        "install_ops", "user_presence",
    ):
        await pdb.execute(f"DELETE FROM presence.{t}")
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        # Синглтоны помнят _ddl_done от других тестовых БД в полном
        # прогоне — сбрасываем, чтобы DDL выполнился на этом pgserver.
        # (merged classic: _ddl_done — set[str] по DATABASE_URL)
        ops_mod.purchase_ops_store._ddl_done.clear()
        rep_balance_store._ddl_done.clear()
        await ops_mod.purchase_ops_store._ensure_ddl(conn)
        await rep_balance_store._ensure_ddl(conn)
        await conn.execute("DELETE FROM shop_operations")
        await conn.execute("DELETE FROM rep_balance")
        await conn.execute("DELETE FROM rep_balance_grants")
    yield
    # Не оставлять _ddl_done для следующих тестовых БД.
    ops_mod.purchase_ops_store._ddl_done.clear()
    rep_balance_store._ddl_done.clear()
    await pdb.close()
    await dbmod.close_pool()


# ---------------------------------------------------------------- helpers


async def _connect(discord_id: str = DID) -> None:
    """OAuth link + callback → presence.users с токенами (mock Discord)."""
    state = "state-" + discord_id
    await pdb.execute(
        """INSERT INTO presence.link_sessions
             (link_id, discord_id, state, code_verifier, expires_at)
           VALUES ($1, $2, $3, 'verifier', now() + interval '15 minutes')""",
        state, discord_id, state,
    )

    async def fake_exchange(code, verifier, redirect_uri):
        return discord_api.TokenSet(
            access_token="at-" + discord_id,
            refresh_token="rt-" + discord_id,
            expires_in=3600,
            scope="openid sdk.social_layer_presence",
        )

    async def fake_user(access_token):
        return {"id": discord_id, "username": "u", "avatar": None}

    old_ex, old_usr = discord_api.exchange_code, discord_api.get_user
    discord_api.exchange_code, discord_api.get_user = fake_exchange, fake_user
    try:
        await auth_router.auth_callback(code="c", state=state, error=None)
    finally:
        discord_api.exchange_code, discord_api.get_user = old_ex, old_usr
    # Presence-gate: /publish публикует только при достоверном online —
    # по умолчанию «пользователь в сети», tracker жив.
    await _go_online(discord_id)


async def _go_online(discord_id: str = DID) -> None:
    """Достоверный online: gateway-статус + живой presence-tracker."""
    await pdb.execute(
        """INSERT INTO presence.user_presence
             (discord_id, status, online_since, offline_since, updated_at)
           VALUES ($1, 'online', now(), NULL, now())
           ON CONFLICT (discord_id) DO UPDATE SET
             status='online', online_since=now(), offline_since=NULL,
             updated_at=now()""",
        discord_id,
    )
    await pdb.execute(
        """INSERT INTO presence.kv (key, value, updated_at)
           VALUES ('presence_tracker_alive',
                   jsonb_build_object('at', extract(epoch from now()),
                                      'ok', true, 'state', 'ready',
                                      'seeded', true), now())
           ON CONFLICT (key) DO UPDATE
           SET value = EXCLUDED.value, updated_at = now()""",
    )


async def _go_offline(discord_id: str = DID) -> None:
    await pdb.execute(
        """UPDATE presence.user_presence
           SET status='offline', offline_since=now(), updated_at=now()
           WHERE discord_id=$1""",
        discord_id,
    )


def _mock_headless(monkeypatch, ok=True, status=200, calls=None):
    async def fake(access, activity, session_token):
        if calls is not None:
            calls["n"] = calls.get("n", 0) + 1
        return discord_api.HeadlessResult(
            ok=ok, session_token="sess", status=status,
            error=None if ok else "boom",
        )

    monkeypatch.setattr(discord_api, "headless_session", fake)


async def _publish(template_id: str, discord_id: str = DID, op_id=None):
    return await internal_router.publish(
        PublishBody(discord_id=discord_id, template_id=template_id, op_id=op_id)
    )


async def _status(discord_id: str = DID):
    return await internal_router.user_status(discord_id)


async def _seed_rep(amount: int, guild_id: int = GID, user_id: int = UID) -> None:
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await rep_balance_store._ensure_ddl(conn)
        await conn.execute(
            """INSERT INTO rep_balance
                 (guild_id, user_id, balance, earned_total, spent_total)
               VALUES ($1,$2,$3,$3,0)
               ON CONFLICT (guild_id,user_id)
               DO UPDATE SET balance=$3, earned_total=$3, spent_total=0""",
            guild_id, user_id, amount,
        )


async def _rep_info(guild_id: int = GID, user_id: int = UID):
    return await rep_balance_store.get_info(guild_id, user_id)


async def _install(
    template_id: str,
    discord_id: str = DID,
    guild_id: int = GID,
    user_id: int = UID,
    expected: int = 0,
    settle: bool = True,
    op_id: str | None = None,
):
    """Полный bot-flow: commit_install → publish(op_id) → settle/fail."""
    op_id = op_id or cost_store.new_op_id()
    res = await cost_store.commit_install(
        op_id=op_id, guild_id=guild_id, user_id=user_id,
        discord_id=discord_id, template_id=template_id,
        expected_cost=expected,
    )
    if res["status"] != "charged":
        return {"commit": res, "op_id": op_id}
    r = await _publish(template_id, discord_id, op_id=op_id)
    if r.get("ok") and settle:
        await cost_store.settle(op_id, template_id)
    elif not r.get("ok"):
        await cost_store.fail_install(
            op_id=op_id, guild_id=guild_id, user_id=user_id,
            discord_id=discord_id, cost=res["cost"],
            claimed_first=res["claimed_first"],
        )
    return {"commit": res, "publish": r, "op_id": op_id}


async def _install_ops(op_id: str):
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT * FROM presence.install_ops WHERE op_id=$1", op_id
        )


async def _age_op(op_id: str, interval: str = "1 hour") -> None:
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            f"UPDATE shop_operations SET updated_at = now() - interval '{interval}' WHERE op_id=$1",
            op_id,
        )


# ---------------------------------------------------------------- tests


async def test_first_install_free_claims_and_confirms(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    res = await _install(TPL_A, expected=0)
    assert res["commit"]["status"] == "charged"
    assert res["commit"]["cost"] == 0
    assert res["commit"]["claimed_first"] is True
    assert res["publish"]["ok"] is True

    st = await _status()
    assert st["first_install_used"] is True
    assert st["last_installed_template_id"] == TPL_A
    iop = await _install_ops(res["op_id"])
    assert iop["status"] == "confirmed"
    op = await ops_mod.purchase_ops_store.get(res["op_id"])
    assert op["status"] == "done"
    assert install_cost(st, TPL_A) == 0
    assert install_cost(st, TPL_B) == INSTALL_COST_REP
    assert is_current_install(st, TPL_A) is True


async def test_paid_switch_charges_settles_and_binds_op(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)

    res = await _install(TPL_B, expected=INSTALL_COST_REP)
    assert res["commit"]["cost"] == INSTALL_COST_REP
    assert res["commit"]["claimed_first"] is False
    assert res["publish"]["ok"] is True

    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP
    assert info["spent_total"] == INSTALL_COST_REP

    st = await _status()
    assert st["last_installed_template_id"] == TPL_B
    assert install_cost(st, TPL_A) == INSTALL_COST_REP  # A больше не «последнее»
    assert install_cost(st, TPL_B) == 0

    op = await ops_mod.purchase_ops_store.get(res["op_id"])
    assert op["status"] == "done"
    assert op["kind"] == "presence_template"
    iop = await _install_ops(res["op_id"])
    assert iop["status"] == "confirmed" and iop["template_id"] == TPL_B


async def test_insufficient_rep_blocks_before_publish(monkeypatch):
    calls = {"n": 0}
    _mock_headless(monkeypatch, calls=calls)
    await _connect()
    await _seed_rep(2)
    await _install(TPL_A)
    calls["n"] = 0

    res = await _install(TPL_B, expected=INSTALL_COST_REP)
    assert res["commit"]["status"] == "insufficient_rep"
    info = await _rep_info()
    assert info["balance"] == 2
    assert info["spent_total"] == 0
    assert calls["n"] == 0  # publish не вызывался
    op = await ops_mod.purchase_ops_store.get(res["op_id"])
    assert op["status"] == "failed"


async def test_failed_first_install_refunds_and_unclaims(monkeypatch):
    _mock_headless(monkeypatch, ok=True)
    await _connect()
    await _install(TPL_A)
    # Теперь paid switch падает → refund; затем и free-путь проверим
    # на новом пользователе ниже.
    await _seed_rep(10)
    _mock_headless(monkeypatch, ok=False, status=500)
    res = await _install(TPL_B, expected=INSTALL_COST_REP)
    assert res["publish"]["ok"] is False
    info = await _rep_info()
    assert info["balance"] == 10
    assert info["spent_total"] == 0
    op = await ops_mod.purchase_ops_store.get(res["op_id"])
    assert op["status"] == "refunded"
    st = await _status()
    assert st["last_installed_template_id"] == TPL_A


async def test_failed_first_install_restores_free_claim(monkeypatch):
    """Crash/fail первой установки: claim откатывается — free не сгорает."""
    _mock_headless(monkeypatch, ok=False, status=500)
    await _connect()
    res = await _install(TPL_A, expected=0)
    assert res["publish"]["ok"] is False
    st = await _status()
    assert st["first_install_used"] is False  # unclaim сработал
    iop = await _install_ops(res["op_id"])
    assert iop["status"] == "failed"
    # Повторная попытка снова бесплатна.
    _mock_headless(monkeypatch, ok=True)
    res2 = await _install(TPL_A, expected=0)
    assert res2["commit"]["cost"] == 0
    assert res2["publish"]["ok"] is True


async def test_same_template_reinstall_is_free(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(0)
    await _install(TPL_A)
    r = await _publish(TPL_A)
    assert r["ok"] is True
    info = await _rep_info()
    assert info["spent_total"] == 0


async def test_disable_keeps_history_reenable_free(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(0)
    await _install(TPL_A)
    await internal_router.toggle(ToggleBody(discord_id=DID, enabled=False))
    st = await _status()
    assert st["enabled"] is False
    assert st["first_install_used"] is True
    assert install_cost(st, TPL_A) == 0
    assert install_cost(st, TPL_B) == INSTALL_COST_REP
    r = await _install(TPL_A, expected=0)
    assert r["commit"]["cost"] == 0
    assert r["publish"]["ok"] is True
    assert (await _rep_info())["spent_total"] == 0


async def test_return_to_older_template_costs(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(20)
    await _install(TPL_A)
    await _install(TPL_B, expected=INSTALL_COST_REP)
    await _install(TPL_C, expected=INSTALL_COST_REP)
    info = await _rep_info()
    assert info["balance"] == 20 - 2 * INSTALL_COST_REP
    st = await _status()
    assert install_cost(st, TPL_A) == INSTALL_COST_REP


async def test_stale_free_confirmation_becomes_changed(monkeypatch):
    """Пользователь видел «Бесплатно», но free уже израсходован →
    commit возвращает changed, REP не тронуты."""
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)  # free израсходован
    # «Устаревший» клик со старой карточки: expected_cost=0.
    res = await _install(TPL_B, expected=0)
    assert res["commit"]["status"] == "changed"
    assert res["commit"]["cost"] == INSTALL_COST_REP
    info = await _rep_info()
    assert info["balance"] == 10 and info["spent_total"] == 0
    # op не создана — ничего не списано.
    op = await ops_mod.purchase_ops_store.get(res["op_id"])
    assert op is None


async def test_commit_idempotent_exists(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)  # free израсходован — дальше платно
    op_id = cost_store.new_op_id()
    r1 = await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP,
    )
    assert r1["status"] == "charged"
    r2 = await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP,
    )
    assert r2["status"] == "exists"
    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP
    assert info["spent_total"] == INSTALL_COST_REP


async def test_parallel_first_installs_only_one_free(monkeypatch):
    """Два параллельных commit на первую установку: row-lock +
    атомарный claim → ровно одна бесплатная."""
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(0)

    async def go(tpl):
        return await cost_store.commit_install(
            op_id=cost_store.new_op_id(), guild_id=GID, user_id=UID,
            discord_id=DID, template_id=tpl, expected_cost=0,
        )

    r1, r2 = await asyncio.gather(go(TPL_A), go(TPL_B))
    statuses = sorted(x["status"] for x in (r1, r2))
    costs = [x.get("cost") for x in (r1, r2)]
    # Один — charged cost=0 (claim), второй — changed (cost=3>expected=0)
    # либо insufficient/charged по факту сериализации.
    charged = [x for x in (r1, r2) if x["status"] == "charged"]
    assert len(charged) == 1
    assert charged[0]["cost"] == 0
    other = r2 if charged[0] is r1 else r1
    assert other["status"] in ("changed", "insufficient_rep")
    st = await _status()
    assert st["first_install_used"] is True  # claim закоммичен


async def test_parallel_paid_switches_balance_lock(monkeypatch):
    _mock_headless(monkeypatch)
    """Два параллельных платных commit при балансе 4 REP (< 6):
    FOR UPDATE на rep_balance → ровно один charged."""
    await _connect()
    await _seed_rep(4)
    await _install(TPL_A)

    async def go(tpl):
        return await cost_store.commit_install(
            op_id=cost_store.new_op_id(), guild_id=GID, user_id=UID,
            discord_id=DID, template_id=tpl, expected_cost=INSTALL_COST_REP,
        )

    r1, r2 = await asyncio.gather(go(TPL_B), go(TPL_C))
    charged = [x for x in (r1, r2) if x["status"] == "charged"]
    insufficient = [x for x in (r1, r2) if x["status"] == "insufficient_rep"]
    assert len(charged) == 1
    assert len(insufficient) == 1
    info = await _rep_info()
    assert info["balance"] == 4 - INSTALL_COST_REP  # не ниже нуля
    assert info["spent_total"] == INSTALL_COST_REP


async def test_recover_refunds_charge_without_publish(monkeypatch):
    _mock_headless(monkeypatch)
    """Crash после списания, до publish: install_ops нет → refund."""
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)
    res = await cost_store.commit_install(
        op_id=(op := cost_store.new_op_id()), guild_id=GID, user_id=UID,
        discord_id=DID, template_id=TPL_B,
        expected_cost=INSTALL_COST_REP,
    )
    assert res["status"] == "charged"
    await _age_op(op)
    stats = await cost_store.recover_stale()
    assert stats["refunded"] == 1
    info = await _rep_info()
    assert info["balance"] == 10
    o = await ops_mod.purchase_ops_store.get(op)
    assert o["status"] == "refunded"


async def test_recover_settles_confirmed_without_refund(monkeypatch):
    """Crash после успешного publish, до settle: install_ops confirmed
    → recovery завершает op, REP НЕ возвращаются."""
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)
    op_id = cost_store.new_op_id()
    res = await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP,
    )
    assert res["status"] == "charged"
    r = await _publish(TPL_B, op_id=op_id)  # publish ok, settle «потерян»
    assert r["ok"] is True
    await _age_op(op_id)
    stats = await cost_store.recover_stale()
    assert stats["settled"] == 1
    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP  # списание сохранено
    o = await ops_mod.purchase_ops_store.get(op_id)
    assert o["status"] == "done"


async def test_recover_unknown_on_attempted_no_refund(monkeypatch):
    _mock_headless(monkeypatch)
    """Publish timeout, результат неизвестен (install_ops attempted):
    recovery → 'unknown', авто-refund запрещён."""
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)
    op_id = cost_store.new_op_id()
    await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP,
    )
    # Имитируем: сервис получил publish, записал attempted, ответ потерян.
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO presence.install_ops (op_id, discord_id, template_id, status)
               VALUES ($1,$2,$3,'attempted')""",
            op_id, DID, TPL_B,
        )
    await _age_op(op_id)
    stats = await cost_store.recover_stale()
    assert stats["unknown"] == 1
    assert stats["refunded"] == 0
    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP  # НЕ возвращено
    o = await ops_mod.purchase_ops_store.get(op_id)
    assert o["status"] == "unknown"
    # Повторный recovery — остаётся unknown, ничего не меняет.
    stats2 = await cost_store.recover_stale()
    assert stats2["unknown"] == 1 or stats2 == {"settled":0,"refunded":0,"unknown":0,"errors":0}


async def test_recover_idempotent_and_skips_fresh_ops(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)
    op_id = cost_store.new_op_id()
    await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP,
    )
    # Свежая операция — recovery не трогает (гонка с живым publish).
    stats = await cost_store.recover_stale()
    assert stats["refunded"] == 0
    await _age_op(op_id)
    s1 = await cost_store.recover_stale()
    s2 = await cost_store.recover_stale()
    assert s1["refunded"] == 1
    assert sum(s2.values()) == 0  # повторный recovery — no-op
    info = await _rep_info()
    assert info["balance"] == 10


async def test_recover_a_then_b_sequence(monkeypatch):
    """Успешная A, затем успешная B до recovery операции A:
    per-op install_ops различает — A settle, а не путается с B."""
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(20)
    await _install(TPL_A)
    op_a = cost_store.new_op_id()
    await cost_store.commit_install(
        op_id=op_a, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP,
    )
    await _publish(TPL_B, op_id=op_a)  # settle «потерян» — crashed
    # Пользователь переключился на C — новая оплаченная установка.
    await _install(TPL_C, expected=INSTALL_COST_REP)
    st = await _status()
    assert st["last_installed_template_id"] == TPL_C
    await _age_op(op_a)
    stats = await cost_store.recover_stale()
    assert stats["settled"] >= 1
    o = await ops_mod.purchase_ops_store.get(op_a)
    assert o["status"] == "done"  # A подтверждена по op_id, не по last_*
    info = await _rep_info()
    # A бесплатна; B и C оплачены (6 REP), B не возвращён.
    assert info["balance"] == 20 - 2 * INSTALL_COST_REP


async def test_migration_backfill_marks_existing_installs(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _install(TPL_A)
    await pdb.execute(
        """UPDATE presence.users
           SET first_install_used = false, last_installed_template_id = NULL"""
    )
    await pdb.execute("DELETE FROM presence.install_ops")
    await pdb.init()  # идемпотентная миграция — backfill снова
    st = await _status()
    assert st["first_install_used"] is True
    assert st["last_installed_template_id"] == TPL_A


async def test_publish_rejects_refunded_op(monkeypatch):
    """Запоздавший publish по возвращённой операции не устанавливает
    оформление: сервис отклоняет op_id не в статусе 'charged'."""
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)
    # Оплата прошла, publish не вызывался — op 'charged'.
    op_id = cost_store.new_op_id()
    res = await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP,
    )
    assert res["status"] == "charged"
    # Имитируем refund (publish «не дошёл») — op закрыта.
    await cost_store.fail_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        cost=res["cost"], claimed_first=res["claimed_first"],
    )
    # Запоздавший publish с тем же op_id → 409, установка не происходит.
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as ei:
        await _publish(TPL_B, op_id=op_id)
    assert ei.value.status_code == 409
    st = await _status()
    assert st["last_installed_template_id"] == TPL_A


async def test_publish_rejects_unknown_op_id(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _install(TPL_A)
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as ei:
        await _publish(TPL_B, op_id="nonexistentop123")
    assert ei.value.status_code == 409


async def test_publish_advisory_lock_serializes(monkeypatch):
    """Два publish на одного пользователя сериализуются advisory lock:
    второй ждёт завершения первого даже на уровне БД."""
    import asyncio as _aio

    _mock_headless(monkeypatch)
    await _connect()
    await _install(TPL_A)

    # Занимаем advisory lock вручную — publish должен ждать.
    conn = await pdb.pool().acquire()
    try:
        await conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)",
            f"presence-publish:{DID}",
        )
        task = _aio.ensure_future(_publish(TPL_B))
        await _aio.sleep(0.4)
        assert not task.done()  # заблокирован замком
        await conn.execute(
            "SELECT pg_advisory_unlock(hashtext($1)::bigint)",
            f"presence-publish:{DID}",
        )
        r = await _aio.wait_for(task, timeout=10)
        assert r["ok"] is True
    finally:
        await pdb.pool().release(conn)


async def test_unknown_ops_list_and_resolve(monkeypatch):
    """Владелец видит 'unknown' операции и может безопасно разрешить:
    refund возвращает REP, settle закрывает без возврата."""
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)
    # charged op + install_ops 'attempted' → recover → 'unknown'.
    op_id = cost_store.new_op_id()
    await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP,
    )
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO presence.install_ops (op_id, discord_id, template_id, status)
               VALUES ($1,$2,$3,'attempted')""",
            op_id, DID, TPL_B,
        )
    await _age_op(op_id)
    await cost_store.recover_stale()

    ops = await cost_store.list_unknown()
    assert any(o["op_id"] == op_id and o["status"] == "unknown" for o in ops)

    # settle — владелец подтвердил установку вручную.
    res = await cost_store.resolve_op(op_id, "settle", actor_id=42)
    assert res["ok"] is True
    o = await ops_mod.purchase_ops_store.get(op_id)
    assert o["status"] == "done"
    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP  # без возврата

    # refund-путь на второй неизвестной операции.
    op2 = cost_store.new_op_id()
    await cost_store.commit_install(
        op_id=op2, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_C, expected_cost=INSTALL_COST_REP,
    )
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO presence.install_ops (op_id, discord_id, template_id, status)
               VALUES ($1,$2,$3,'attempted')""",
            op2, DID, TPL_C,
        )
        await conn.execute(
            "UPDATE shop_operations SET status='unknown', "
            "updated_at = now() - interval '1 hour' WHERE op_id=$1",
            op2,
        )
    res2 = await cost_store.resolve_op(op2, "refund", actor_id=42)
    assert res2["ok"] and res2["rep_repaid"] == INSTALL_COST_REP
    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP  # op2 возвращён


async def test_catalog_advertises_install_ops_feature(monkeypatch):
    resp = await internal_router.get_catalog()
    assert resp["features"]["install_ops"] is True
    assert len(resp["templates"]) == 15


async def test_concurrent_rep_spend_shop_and_presence(monkeypatch):
    _mock_headless(monkeypatch)
    """Одновременное списание REP «магазином» (тот же примитив
    spend_in_tx) и Presence: баланс не уходит в минус."""
    await _connect()
    await _seed_rep(3)
    await _install(TPL_A)

    pool = await dbmod.get_pool()

    async def shop_spend():
        async with pool.acquire() as conn:
            async with conn.transaction():
                bal = await rep_balance_store._migrate_and_lock(conn, GID, UID)
                if bal < INSTALL_COST_REP:
                    return False
                await rep_balance_store.spend_in_tx(
                    conn, GID, UID, INSTALL_COST_REP
                )
                return True

    pres, shop = await asyncio.gather(
        cost_store.commit_install(
            op_id=cost_store.new_op_id(), guild_id=GID, user_id=UID,
            discord_id=DID, template_id=TPL_B,
            expected_cost=INSTALL_COST_REP,
        ),
        shop_spend(),
    )
    info = await _rep_info()
    assert info["balance"] >= 0
    # Ровно один из двух спишет 3 REP при балансе 3.
    winners = (pres["status"] == "charged") + (1 if shop else 0)
    assert winners == 1
    assert info["balance"] == 0


async def test_stale_op_publish_rejected_as_superseded(monkeypatch):
    """Запоздавший publish старой операции не перезаписывает более
    новую подтверждённую установку: 409 'superseded', шаблон и REP
    остаются у новой операции."""
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(20)
    await _install(TPL_A)
    # Op A оплачена, publish «задержан» (например, ретрай после таймаута).
    op_a = cost_store.new_op_id()
    ra = await cost_store.commit_install(
        op_id=op_a, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP,
    )
    assert ra["status"] == "charged"
    # Op B — более новая, проходит полный цикл и подтверждается.
    await _install(TPL_C, expected=INSTALL_COST_REP)
    st = await _status()
    assert st["last_installed_template_id"] == TPL_C

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as ei:
        await _publish(TPL_B, op_id=op_a)
    assert ei.value.status_code == 409
    assert ei.value.detail == "superseded"
    # C не перезаписан; template_id тоже не тронут отклонённым publish.
    st = await _status()
    assert st["last_installed_template_id"] == TPL_C
    assert st["template_id"] == TPL_C
    # Bot-side fail_install вернёт REP за A.
    await cost_store.fail_install(
        op_id=op_a, guild_id=GID, user_id=UID, discord_id=DID,
        cost=ra["cost"], claimed_first=ra["claimed_first"],
    )
    info = await _rep_info()
    # 20 − A(3) − C(3) + refund A(3) = 17.
    assert info["balance"] == 20 - INSTALL_COST_REP


async def test_fail_install_after_confirmed_publish_settles(monkeypatch):
    """Publish фактически прошёл на сервере, но ответ потерян
    (timeout): bot зовёт fail_install — install_ops 'confirmed'
    → settle done, REP НЕ возвращаются."""
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)
    op_id = cost_store.new_op_id()
    res = await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP,
    )
    assert res["status"] == "charged"
    r = await _publish(TPL_B, op_id=op_id)  # ok, settle «не дошёл»
    assert r["ok"] is True
    await cost_store.fail_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        cost=res["cost"], claimed_first=res["claimed_first"],
    )
    o = await ops_mod.purchase_ops_store.get(op_id)
    assert o["status"] == "done"
    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP


async def test_publish_heartbeat_blocks_recovery_race(monkeypatch):
    """Publish освежает updated_at операции под замком до начала
    publish_user + пишет install_ops 'attempted' — recovery не
    может refund'ить оп, чей publish выполняется прямо сейчас."""
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)
    op_id = cost_store.new_op_id()
    await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP,
    )
    # Операция «старая» — до heartbeat recovery её видит как stale.
    await _age_op(op_id)
    r = await _publish(TPL_B, op_id=op_id)
    assert r["ok"] is True
    # Heartbeat освежил updated_at — recovery пропускает свежую op;
    # после повторного старения видит install_ops confirmed → settle.
    stats = await cost_store.recover_stale()
    assert stats["refunded"] == 0
    await _age_op(op_id)
    stats = await cost_store.recover_stale()
    assert stats["settled"] == 1 and stats["refunded"] == 0
    o = await ops_mod.purchase_ops_store.get(op_id)
    assert o["status"] == "done"


async def test_deferred_publish_offline_preserves_install(monkeypatch):
    """Presence-gate: пользователь offline → /publish deferred.

    Выбор оформления и REP-операция сохраняются, headless не
    вызывается, install_ops='deferred'. Recovery трактует deferred
    как подтверждённую операцию → done, без refund.
    """
    calls = {"n": 0}
    _mock_headless(monkeypatch, calls=calls)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)          # free install, confirmed
    calls["n"] = 0
    await _go_offline()

    op_id = cost_store.new_op_id()
    res = await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP)
    assert res["status"] == "charged"
    assert res["cost"] == INSTALL_COST_REP

    r = await _publish(TPL_B, op_id=op_id)
    assert r["ok"] is True and r.get("deferred") is True
    assert calls["n"] == 0                     # publish не выполнялся
    iop = await _install_ops(op_id)
    assert iop["status"] == "deferred"

    st = await _status()
    assert st["template_id"] == TPL_B          # выбор сохранён
    # Discord-сторона не тронута: last_installed — прежнее оформление.
    assert st["last_installed_template_id"] == TPL_A

    # «crash» до settle: op остаётся 'charged' → recovery.
    await _age_op(op_id)
    stats = await cost_store.recover_stale()
    assert stats["settled"] == 1
    op = await ops_mod.purchase_ops_store.get(op_id)
    assert op["status"] == "done"
    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP  # refund не было


async def test_fail_install_deferred_settles_without_refund(monkeypatch):
    """Ответ /publish потерян (timeout), install_ops='deferred':
    fail_install завершает операцию как done — REP не возвращаются,
    установка будет опубликована worker'ом при online."""
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)
    await _go_offline()

    op_id = cost_store.new_op_id()
    res = await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP)
    assert res["status"] == "charged"
    r = await _publish(TPL_B, op_id=op_id)
    assert r.get("deferred") is True

    # Бот не увидел ответ → fail_install.
    await cost_store.fail_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        cost=INSTALL_COST_REP, claimed_first=False)
    op = await ops_mod.purchase_ops_store.get(op_id)
    assert op["status"] == "done"
    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP


async def test_deferred_repurchase_same_template_is_free(monkeypatch):
    """Deferred-выбор уже оплачен: повторная покупка того же
    pending-шаблона НЕ списывает REP повторно.

    last_installed_template_id обновляется только при фактическом
    publish — без проверки install_ops 'deferred' второе списание
    было бы двойным за одну выбранную установку.
    """
    calls = {"n": 0}
    _mock_headless(monkeypatch, calls=calls)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)                 # free, confirmed → last_installed=A
    await _go_offline()

    op1 = cost_store.new_op_id()
    res1 = await cost_store.commit_install(
        op_id=op1, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP)
    assert res1["status"] == "charged"
    assert res1["cost"] == INSTALL_COST_REP
    r1 = await _publish(TPL_B, op_id=op1)
    assert r1.get("deferred") is True
    await cost_store.settle(op1, TPL_B)
    bal = (await _rep_info())["balance"]
    assert bal == 10 - INSTALL_COST_REP

    # Повтор того же ещё-не-опубликованного шаблона — бесплатен.
    op2 = cost_store.new_op_id()
    res2 = await cost_store.commit_install(
        op_id=op2, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP)
    assert res2["status"] == "charged"
    assert res2["cost"] == 0               # уже оплачено deferred-ops
    r2 = await _publish(TPL_B, op_id=op2)
    assert r2.get("deferred") is True
    await cost_store.settle(op2, TPL_B)
    assert (await _rep_info())["balance"] == bal
    assert (await _install_ops(op2))["status"] == "deferred"

    # Другой шаблон — по-прежнему платный.
    op3 = cost_store.new_op_id()
    res3 = await cost_store.commit_install(
        op_id=op3, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_C, expected_cost=INSTALL_COST_REP)
    assert res3["status"] == "charged"
    assert res3["cost"] == INSTALL_COST_REP


async def test_worker_publish_confirms_deferred_install_op(monkeypatch):
    """Worker публикует deferred-выбор при online → install_ops
    'deferred'→'confirmed': deferred не остаётся вечным pending,
    дальнейшая экономика governed by last_installed_template_id."""
    calls = {"n": 0}
    _mock_headless(monkeypatch, calls=calls)

    async def fake_vanity(gid):
        return None

    monkeypatch.setattr(discord_api, "guild_vanity", fake_vanity)
    await _connect()
    await _seed_rep(10)
    await _install(TPL_A)
    await _go_offline()

    op_id = cost_store.new_op_id()
    await cost_store.commit_install(
        op_id=op_id, guild_id=GID, user_id=UID, discord_id=DID,
        template_id=TPL_B, expected_cost=INSTALL_COST_REP)
    r = await _publish(TPL_B, op_id=op_id)
    assert r.get("deferred") is True
    assert (await _install_ops(op_id))["status"] == "deferred"
    await cost_store.settle(op_id, TPL_B)

    # Пользователь онлайн → worker доводит отложенную установку.
    await _go_online()
    stats = await presence_worker._tick()
    assert int(stats.get("published", 0)) >= 1
    assert calls["n"] >= 1
    assert (await _install_ops(op_id))["status"] == "confirmed"
    st = await _status()
    assert st["last_installed_template_id"] == TPL_B
