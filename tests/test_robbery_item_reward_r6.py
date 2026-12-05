"""R6 — robbery item_reward: фактические credited-amounts.

``_settle_item_reward`` обязан потреблять возвращаемое
``add_balance_once`` (durable actual credited: cap-clamp +
идемпотентный повтор) и сохранять per-recipient credits;
result UI показывает actual, а не теоретический sale.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from services.robbery import RobberyEngine
from storage.user_balance_store import user_balance_store


def _engine() -> RobberyEngine:
    return RobberyEngine()


def _session() -> SimpleNamespace:
    return SimpleNamespace(guild_id=555, session_id="sid_r6")


def _result(payouts: dict[str, int], sale: int) -> dict:
    return {
        "item_reward": {
            "sale": sale,
            "payouts": {str(k): v for k, v in payouts.items()},
            "settled": False,
        },
    }


def _patch_grants(monkeypatch, returns: dict[int, int] | None = None,
                  fail: set[int] | None = None):
    """Подменить add_balance_once: returns[uid] — фактический
    credited; fail — uid бросает исключение."""
    calls: list[tuple[int, int, str]] = []
    returns = returns or {}
    fail = fail or set()

    async def fake(gid, uid, amount, key):
        calls.append((gid, uid, amount, key))
        if uid in fail:
            raise RuntimeError("pg lost")
        return returns.get(uid, amount)

    monkeypatch.setattr(
        user_balance_store, "add_balance_once", fake)
    monkeypatch.setattr(user_balance_store, "_use_db", True)
    return calls


@pytest.mark.asyncio
async def test_settle_records_actual_credits_below_cap(monkeypatch):
    """Ниже cap: actual == theoretical, credits сохранены,
    op считается settled."""
    calls = _patch_grants(monkeypatch)
    eng = _engine()
    result = _result({101: 300}, sale=300)
    ok = await eng._settle_item_reward(_session(), result)
    assert ok is True
    reward = result["item_reward"]
    assert reward["settled"] is True
    assert reward["credits"] == {"101": 300}
    # grant-ключ идемпотентен: robitem:{sid}:{uid}
    assert calls == [(555, 101, 300, "robitem:sid_r6:101")]


@pytest.mark.asyncio
async def test_settle_records_cap_clamped_credit(monkeypatch):
    """Выше cap: add_balance_once вернул меньше amount —
    credits отражают ФАКТ (не theoretical)."""
    _patch_grants(monkeypatch, returns={101: 120})
    eng = _engine()
    result = _result({101: 300}, sale=300)
    ok = await eng._settle_item_reward(_session(), result)
    assert ok is True
    assert result["item_reward"]["credits"] == {"101": 120}
    # theoretical payout сохранён отдельно
    assert result["item_reward"]["payouts"] == {"101": 300}


@pytest.mark.asyncio
async def test_settle_zero_credit_reported(monkeypatch):
    """Нулевое начисление (полный cap) корректно отражается."""
    _patch_grants(monkeypatch, returns={101: 0})
    eng = _engine()
    result = _result({101: 300}, sale=300)
    ok = await eng._settle_item_reward(_session(), result)
    assert ok is True
    assert result["item_reward"]["credits"] == {"101": 0}


@pytest.mark.asyncio
async def test_settle_partial_fanout_failure_stays_pending(
        monkeypatch):
    """Частичный сбой fanout: один грант упал — op НЕ settled,
    credits содержат только подтверждённые начисления."""
    calls = _patch_grants(
        monkeypatch, returns={101: 100, 102: 200}, fail={102})
    eng = _engine()
    result = _result({101: 100, 102: 200}, sale=300)
    ok = await eng._settle_item_reward(_session(), result)
    assert ok is False
    reward = result["item_reward"]
    assert reward.get("settled") is not True
    assert reward["credits"] == {"101": 100}

    # Retry после восстановления PG: второй uid получает грант,
    # settled фиксируется; grant-ключи не дублируют первый uid.
    _patch_grants(monkeypatch, returns={101: 100, 102: 200})
    ok2 = await eng._settle_item_reward(_session(), result)
    assert ok2 is True
    assert result["item_reward"]["credits"] == {
        "101": 100, "102": 200}


@pytest.mark.asyncio
async def test_settle_retry_returns_same_committed_amount(
        monkeypatch):
    """Идемпотентный retry: add_balance_once по grant-ключу
    возвращает ту же committed-сумму — duplicates невозможны."""
    state = {"calls": 0}

    async def fake(gid, uid, amount, key):
        state["calls"] += 1
        return 77  # committed amount (cap-clamped), стабилен

    monkeypatch.setattr(user_balance_store, "add_balance_once", fake)
    monkeypatch.setattr(user_balance_store, "_use_db", True)
    eng = _engine()
    result = _result({101: 300}, sale=300)
    # Первый прогон «теряет» settled (имитация краша после grant).
    await eng._settle_item_reward(_session(), result)
    result["item_reward"]["settled"] = False
    credits_before = dict(result["item_reward"]["credits"])
    await eng._settle_item_reward(_session(), result)
    assert result["item_reward"]["credits"] == credits_before
    assert result["item_reward"]["credits"] == {"101": 77}


# ---------------------------------------------------------------------------
# UI — actual credited amount
# ---------------------------------------------------------------------------

def _embed(result: dict):
    from views.economy_view import _robbery_result_embed
    session = SimpleNamespace(leader_id=1, victim_id=2)
    return _robbery_result_embed(session, result)


def test_ui_shows_actual_credited_amount():
    result = {
        "success": True, "item_id": "ico", "item_name": "Icon",
        "stolen": 300,
        "item_reward": {
            "sale": 300, "payouts": {"1": 300},
            "credits": {"1": 120}, "settled": True,
        },
    }
    desc = _embed(result).description
    assert "Начислено" in desc
    assert "`120`" in desc
    assert "теоретически 300" in desc


def test_ui_zero_credit_shown_truthfully():
    result = {
        "success": True, "item_id": "ico", "item_name": "Icon",
        "stolen": 300,
        "item_reward": {
            "sale": 300, "payouts": {"1": 300},
            "credits": {"1": 0}, "settled": True,
        },
    }
    desc = _embed(result).description
    assert "`0`" in desc


def test_ui_pending_not_shown_as_completed():
    result = {
        "success": True, "item_id": "ico", "item_name": "Icon",
        "stolen": 300,
        "item_reward": {
            "sale": 300, "payouts": {"1": 300},
            "settled": False,
        },
    }
    desc = _embed(result).description
    assert "ожидает подтверждения" in desc
    assert "Продан за" not in desc
    assert "Начислено" not in desc


def test_ui_legacy_settled_without_credits():
    result = {
        "success": True, "item_id": "ico", "item_name": "Icon",
        "stolen": 300,
        "item_reward": {"sale": 300, "settled": True},
    }
    desc = _embed(result).description
    assert "Продан за" in desc
