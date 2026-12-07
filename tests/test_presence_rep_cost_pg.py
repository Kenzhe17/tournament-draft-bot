"""REP-стоимость Presence-оформлений: real PostgreSQL end-to-end.

Тот же pgserver-инстанс для presence.* и public.* — как в проде
(одно общее PostgreSQL). Discord API замокан; REP — настоящий
rep_balance/shop_operations через storage.db.
"""

from __future__ import annotations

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
    )
    for mod in (pdb, pconfig, discord_api, crypto, auth_router, internal_router):
        mp.setattr(mod, "SETTINGS", new)
    mp.setattr(dbmod, "DATABASE_URL", pg_uri)
    mp.setattr(dbmod, "_pool", None)
    yield
    mp.undo()


@pytest_asyncio.fixture(autouse=True)
async def clean(patched):
    await pdb.init()
    await dbmod.get_pool()
    for t in ("users", "link_sessions", "events", "kv", "oauth_states"):
        await pdb.execute(f"DELETE FROM presence.{t}")
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await ops_mod.purchase_ops_store._ensure_ddl(conn)
        await rep_balance_store._ensure_ddl(conn)
        await conn.execute("DELETE FROM shop_operations")
        await conn.execute("DELETE FROM rep_balance")
        await conn.execute("DELETE FROM rep_balance_grants")
    yield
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


def _mock_headless(monkeypatch, ok=True, status=200):
    async def fake(access, activity, session_token):
        return discord_api.HeadlessResult(
            ok=ok, session_token="sess", status=status,
            error=None if ok else "boom",
        )

    monkeypatch.setattr(discord_api, "headless_session", fake)


async def _publish(template_id: str, discord_id: str = DID):
    return await internal_router.publish(
        PublishBody(discord_id=discord_id, template_id=template_id)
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


async def _charge_flow(discord_id: str, template_id: str, guild_id: int = GID):
    """Эмуляция bot-side ветки _mutate: cost → op → charge → publish → settle/refund."""
    st = await _status(discord_id)
    cost = install_cost(st, template_id)
    if not cost:
        r = await _publish(template_id, discord_id)
        return {"cost": 0, "rep": None, "publish": r}
    op_id = cost_store.new_op_id()
    await cost_store.create_op(
        op_id, guild_id, UID, discord_id, template_id, cost
    )
    charge = await cost_store.charge_rep(op_id, guild_id, UID, cost)
    assert charge == "charged"
    r = await _publish(template_id, discord_id)
    if r.get("ok"):
        await cost_store.settle(op_id, template_id)
    else:
        await cost_store.refund(op_id, guild_id, UID, cost)
    return {"cost": cost, "rep": op_id, "publish": r}


# ---------------------------------------------------------------- tests


async def test_first_install_is_free_and_marks_history(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    st = await _status()
    assert install_cost(st, TPL_A) == 0

    r = await _publish(TPL_A)
    assert r["ok"] is True

    st = await _status()
    assert st["first_install_used"] is True
    assert st["last_installed_template_id"] == TPL_A
    # Повтор последнего — бесплатно; смена — 3 REP.
    assert install_cost(st, TPL_A) == 0
    assert install_cost(st, TPL_B) == INSTALL_COST_REP
    assert is_current_install(st, TPL_A) is True


async def test_paid_switch_charges_settles_and_updates_history(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _publish(TPL_A)  # бесплатно

    res = await _charge_flow(DID, TPL_B)
    assert res["cost"] == INSTALL_COST_REP
    assert res["publish"]["ok"] is True

    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP
    assert info["spent_total"] == INSTALL_COST_REP

    st = await _status()
    assert st["last_installed_template_id"] == TPL_B
    # Возврат к A теперь платный — бесплатным было только последнее (B).
    assert install_cost(st, TPL_A) == INSTALL_COST_REP
    assert install_cost(st, TPL_B) == 0

    op = await ops_mod.purchase_ops_store.get(res["rep"])
    assert op["status"] == "done"
    assert op["kind"] == "presence_template"
    assert op["payload"]["rep_amount"] == INSTALL_COST_REP


async def test_insufficient_rep_blocks_before_publish(monkeypatch):
    calls = {"n": 0}

    async def fake(access, activity, session_token):
        calls["n"] += 1
        return discord_api.HeadlessResult(ok=True, session_token="s", status=200)

    monkeypatch.setattr(discord_api, "headless_session", fake)
    await _connect()
    await _seed_rep(2)
    await _publish(TPL_A)

    st = await _status()
    cost = install_cost(st, TPL_B)
    assert cost == INSTALL_COST_REP
    op_id = cost_store.new_op_id()
    await cost_store.create_op(op_id, GID, UID, DID, TPL_B, cost)
    charge = await cost_store.charge_rep(op_id, GID, UID, cost)
    assert charge == "insufficient_rep"
    info = await _rep_info()
    assert info["balance"] == 2  # ничего не списано
    assert info["spent_total"] == 0
    # publish не вызывался — headless только для первой установки
    assert calls["n"] == 1


async def test_failed_publish_refunds_rep(monkeypatch):
    _mock_headless(monkeypatch, ok=True)
    await _connect()
    await _seed_rep(10)
    await _publish(TPL_A)

    # Вторая установка падает на стороне Discord.
    _mock_headless(monkeypatch, ok=False, status=500)
    res = await _charge_flow(DID, TPL_B)
    assert res["cost"] == INSTALL_COST_REP
    assert res["publish"]["ok"] is False

    info = await _rep_info()
    assert info["balance"] == 10  # REP возвращены
    assert info["spent_total"] == 0
    op = await ops_mod.purchase_ops_store.get(res["rep"])
    assert op["status"] == "refunded"
    # Неудачная установка не считается: last_installed остался A.
    st = await _status()
    assert st["last_installed_template_id"] == TPL_A


async def test_same_template_reinstall_is_free(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(0)
    await _publish(TPL_A)
    # Повторная установка того же оформления — без списания даже при 0 REP.
    r = await _publish(TPL_A)
    assert r["ok"] is True
    info = await _rep_info()
    assert info["spent_total"] == 0


async def test_disable_keeps_history_and_reenable_is_free(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(0)
    await _publish(TPL_A)
    await internal_router.toggle(ToggleBody(discord_id=DID, enabled=False))
    st = await _status()
    assert st["enabled"] is False
    assert st["first_install_used"] is True
    assert install_cost(st, TPL_A) == 0  # повтор последнего — бесплатно
    assert install_cost(st, TPL_B) == INSTALL_COST_REP

    # Вернуться к A после отключения — бесплатно.
    r = await _publish(TPL_A)
    assert r["ok"] is True
    info = await _rep_info()
    assert info["spent_total"] == 0


async def test_charge_idempotent_no_double_spend(monkeypatch):
    await _connect()
    await _seed_rep(10)
    op_id = cost_store.new_op_id()
    await cost_store.create_op(op_id, GID, UID, DID, TPL_B, INSTALL_COST_REP)
    assert await cost_store.charge_rep(op_id, GID, UID, INSTALL_COST_REP) == "charged"
    # Повтор той же операции — 'exists', баланс не меняется.
    assert await cost_store.charge_rep(op_id, GID, UID, INSTALL_COST_REP) == "exists"
    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP
    assert info["spent_total"] == INSTALL_COST_REP


async def test_return_to_older_template_costs(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(20)
    await _publish(TPL_A)
    await _charge_flow(DID, TPL_B)   # A→B платно
    await _charge_flow(DID, TPL_C)   # B→C платно
    info = await _rep_info()
    assert info["balance"] == 20 - 2 * INSTALL_COST_REP
    st = await _status()
    assert st["last_installed_template_id"] == TPL_C
    # Возврат к A (не последнему) — снова 3 REP.
    assert install_cost(st, TPL_A) == INSTALL_COST_REP


async def test_migration_backfill_marks_existing_installs(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _publish(TPL_A)
    # Имитируем «старые» данные: сбрасываем флаги, затем миграция init()
    # должна восстановить first_install_used по publish-событию/сессии.
    await pdb.execute(
        """UPDATE presence.users
           SET first_install_used = false, last_installed_template_id = NULL"""
    )
    await pdb.init()  # SCHEMA_SQL идемпотентен — backfill прогоняется снова
    st = await _status()
    assert st["first_install_used"] is True
    assert st["last_installed_template_id"] == TPL_A


async def test_recover_stale_refunds_unpublished_charge(monkeypatch):
    await _connect()
    await _seed_rep(10)
    op_id = cost_store.new_op_id()
    await cost_store.create_op(op_id, GID, UID, DID, TPL_B, INSTALL_COST_REP)
    assert await cost_store.charge_rep(op_id, GID, UID, INSTALL_COST_REP) == "charged"
    # «Старим» операцию и запускаем recovery — publish не было.
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE shop_operations SET updated_at = now() - interval '1 hour' WHERE op_id=$1",
            op_id,
        )
    restored = await cost_store.recover_stale()
    assert restored == 1
    info = await _rep_info()
    assert info["balance"] == 10
    op = await ops_mod.purchase_ops_store.get(op_id)
    assert op["status"] == "refunded"
    # Повторный recovery — ничего не делает (идемпотентно).
    assert await cost_store.recover_stale() == 0


async def test_recover_stale_settles_if_install_actually_happened(monkeypatch):
    _mock_headless(monkeypatch)
    await _connect()
    await _seed_rep(10)
    await _publish(TPL_A)
    # Оплата прошла, publish прошёл, но процесс «умер» до settle.
    op_id = cost_store.new_op_id()
    await cost_store.create_op(op_id, GID, UID, DID, TPL_B, INSTALL_COST_REP)
    assert await cost_store.charge_rep(op_id, GID, UID, INSTALL_COST_REP) == "charged"
    # last_installed = A ≠ B → возврат. Для settle-кейса публикуем B
    # напрямую (минуя settle) и старим op.
    await _publish(TPL_B)
    pool = await dbmod.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE shop_operations SET updated_at = now() - interval '1 hour' WHERE op_id=$1",
            op_id,
        )
    await cost_store.recover_stale()
    op = await ops_mod.purchase_ops_store.get(op_id)
    assert op["status"] == "done"  # установка подтверждена — REP не возвращены
    info = await _rep_info()
    assert info["balance"] == 10 - INSTALL_COST_REP
