"""P0 tests for durable paid-game sessions (guess_number / high_low).

FakePG — минимальный asyncpg-совместимый стенд, исполняющий SQL-паттерны
services.game_sessions и user_balance_store на dict-хранилищах.
Транзакции сериализуются Lock'ом; падение внутри transaction() откатывает
snapshot — позволяет проверять атомарность списаний/выплат/возвратов.
"""

from __future__ import annotations

import asyncio
import copy
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from services import game_sessions
from storage.user_balance_store import user_balance_store as ubs

G, U = 1196165488565289012, 1490987771861401611


# ---------------------------------------------------------------------------
# Fake asyncpg
# ---------------------------------------------------------------------------

class _Tx:
    def __init__(self, db):
        self._db = db
        self._snap = None

    async def __aenter__(self):
        await self._db.mu.acquire()
        self._snap = (
            copy.deepcopy(self._db.balances),
            copy.deepcopy(self._db.sessions),
            copy.deepcopy(self._db.grants),
        )
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is not None:
            (self._db.balances, self._db.sessions,
             self._db.grants) = self._snap
        self._db.mu.release()
        return False


class _Acquire:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *a):
        return False


class FakeConn:
    def __init__(self, db):
        self.db = db

    def transaction(self):
        return _Tx(self.db)

    async def execute(self, sql, *args):
        s = " ".join(sql.split())
        if s.startswith("INSERT INTO user_balance") or "ON CONFLICT" in s and "user_balance" in s:
            key = (args[0], args[1])
            self.db.balances.setdefault(key, 0)
            return "INSERT 0 1"
        if s.startswith("UPDATE user_balance SET balance="):
            key = (args[1], args[2])
            self.db.balances[key] = args[0]
            return "UPDATE 1"
        if s.startswith("INSERT INTO minigame_sessions"):
            sid, gid, gu, uid, bet, op = args
            self.db.sessions[sid] = {
                "session_id": sid, "game_id": gid, "guild_id": gu,
                "player1_id": uid, "player1_bet": bet, "player2_id": None,
                "player2_bet": None, "status": "active",
                "created_at": datetime.now(timezone.utc),
                "completed_at": None, "winner_id": None, "winnings": 0,
                "payout_processed": False, "attempts": 0,
                "committed_at": None, "ended_reason": None,
                "settled_amount": 0, "debit_op_id": op,
                "settle_op_id": None,
            }
            return "INSERT 0 1"
        if s.startswith("INSERT INTO match_coin_grants"):
            mid, gid, uid, amount = args
            key = (mid, uid)
            if key in self.db.grants:
                return "INSERT 0 0"
            self.db.grants[key] = amount
            return "INSERT 0 1"
        if s.startswith("UPDATE match_coin_grants SET amount="):
            self.db.grants[(args[1], args[2])] = args[0]
            return "UPDATE 1"
        # DDL / _ensure_row / misc no-ops
        return "OK"

    async def fetchrow(self, sql, *args):
        s = " ".join(sql.split())
        if "INSERT INTO match_coin_grants" in s:
            mid, gid, uid, amount = args
            key = (mid, uid)
            if key in self.db.grants:
                return None
            self.db.grants[key] = amount
            return {"amount": amount}
        if "FROM user_balance" in s and "FOR UPDATE" in s:
            return {"balance": self.db.balances.get((args[0], args[1]), 0)}
        if "FROM minigame_sessions" in s and "FOR UPDATE" in s:
            return self.db.sessions.get(args[0])
        if "FROM minigame_sessions" in s and "status='active'" in s and "SELECT session_id" in s:
            for sess in self.db.sessions.values():
                if (sess["guild_id"] == args[0] and sess["player1_id"] == args[1]
                        and sess["game_id"] == args[2] and sess["status"] == "active"):
                    return {"session_id": sess["session_id"]}
            return None
        if "UPDATE minigame_sessions" in s and "attempts = attempts + 1" in s:
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] != "active":
                return None
            sess["attempts"] += 1
            if sess["committed_at"] is None:
                sess["committed_at"] = datetime.now(timezone.utc)
            return {"attempts": sess["attempts"]}
        if "UPDATE minigame_sessions" in s and "ended_reason='cancel_refund'" in s:
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] != "active":
                return None
            sess.update({
                "status": "completed",
                "completed_at": datetime.now(timezone.utc),
                "ended_reason": "cancel_refund",
                "settled_amount": args[1], "settle_op_id": args[2],
            })
            return {"session_id": args[0]}
        if "UPDATE minigame_sessions" in s and "status='completed'" in s and "winner_id" in s:
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] != "active":
                return None
            sess.update({
                "status": "completed",
                "completed_at": datetime.now(timezone.utc),
                "winner_id": args[1], "winnings": args[2],
                "ended_reason": args[3], "settled_amount": args[4],
                "settle_op_id": args[5],
            })
            return {"session_id": args[0]}
        if "FROM match_coin_grants" in s and "SELECT amount" in s:
            return {"amount": self.db.grants.get((args[0], args[1]), 0)}
        if "FROM minigame_sessions" in s and "SELECT *" in s:
            return self.db.sessions.get(args[0])
        if "FROM minigame_sessions" in s and "committed_at" in s:
            sess = self.db.sessions.get(args[0])
            if sess and sess["status"] == "active":
                return {"committed_at": sess["committed_at"]}
            return None
        if "FROM minigame_sessions" in s and "player1_bet" in s and "status" in s:
            sess = self.db.sessions.get(args[0])
            if sess:
                return {"guild_id": sess["guild_id"], "player1_id": sess["player1_id"],
                        "player1_bet": sess["player1_bet"], "status": sess["status"]}
            return None
        if "FROM admin_config_values" in s:
            return None  # kill switch: enabled by default in tests
        return None

    async def fetch(self, sql, *args):
        s = " ".join(sql.split())
        if "FROM minigame_sessions" in s and "status='active'" in s:
            return [
                {"session_id": x["session_id"], "guild_id": x["guild_id"],
                 "player1_id": x["player1_id"], "player1_bet": x["player1_bet"],
                 "game_id": x["game_id"]}
                for x in self.db.sessions.values()
                if x["status"] == "active" and x["created_at"] < args[0]
            ]
        return []


class FakePool:
    def __init__(self, db):
        self._conn = FakeConn(db)

    def acquire(self):
        return _Acquire(self._conn)


class FakeDB:
    def __init__(self):
        self.mu = asyncio.Lock()
        self.balances = {}
        self.sessions = {}
        self.grants = {}
        self.conn = FakeConn(self)
        self.pool = FakePool(self)


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(game_sessions, "get_pool", AsyncMock(return_value=fake.pool))
    # decay не участвует в тестах
    monkeypatch.setattr(
        ubs, "_apply_decay",
        AsyncMock(side_effect=lambda conn, g, u, b: b),
    )
    monkeypatch.setattr(
        ubs, "_ensure_row",
        AsyncMock(side_effect=lambda conn, g, u: None),
    )
    # kill switch: выключен (enabled) по умолчанию
    monkeypatch.setattr(
        game_sessions.admin_config_store, "get_value",
        AsyncMock(return_value=None),
    )
    return fake


def _bal(db, user=U, guild=G):
    return db.balances.get((guild, user), 0)


async def _start(db, bet=100, user=U, guild=G, game="guess_number"):
    return await game_sessions.start_paid_session(
        guild_id=guild, user_id=user, game_id=game, bet=bet)


# ---------------------------------------------------------------------------
# start_paid_session
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_start_debits_and_creates_session(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    assert res.ok and res.session_id
    assert _bal(db) == 700
    sess = db.sessions[res.session_id]
    assert sess["status"] == "active" and sess["player1_bet"] == 300
    assert sess["attempts"] == 0 and sess["committed_at"] is None


@pytest.mark.asyncio
async def test_start_insufficient_no_side_effects(db):
    db.balances[(G, U)] = 50
    res = await _start(db, bet=300)
    assert not res.ok and res.error == "insufficient"
    assert _bal(db) == 50 and not db.sessions


@pytest.mark.asyncio
async def test_start_duplicate_active_rejected(db):
    db.balances[(G, U)] = 1000
    r1 = await _start(db, bet=100)
    r2 = await _start(db, bet=100)
    assert r1.ok and not r2.ok and r2.error == "already_active"
    assert _bal(db) == 900 and len(db.sessions) == 1


@pytest.mark.asyncio
async def test_start_disabled_game_rejected(db, monkeypatch):
    db.balances[(G, U)] = 1000
    monkeypatch.setattr(
        game_sessions.admin_config_store, "get_value",
        AsyncMock(return_value={"value": {"guess_number": True}}),
    )
    res = await _start(db)
    assert not res.ok and res.error == "disabled"
    assert _bal(db) == 1000 and not db.sessions


@pytest.mark.asyncio
async def test_kill_switch_fail_closed(db, monkeypatch):
    db.balances[(G, U)] = 1000
    monkeypatch.setattr(
        game_sessions.admin_config_store, "get_value",
        AsyncMock(side_effect=RuntimeError("pg down")),
    )
    res = await _start(db)
    assert not res.ok and res.error == "disabled"


# ---------------------------------------------------------------------------
# refund policy: pre-commit refund vs post-commit surrender/loss
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_cancel_before_first_action_refunds(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    ok = await game_sessions.refund_if_uncommitted(res.session_id)
    assert ok and _bal(db) == 1000
    assert db.sessions[res.session_id]["ended_reason"] == "cancel_refund"


@pytest.mark.asyncio
async def test_cancel_after_attempt_no_refund(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    await game_sessions.record_attempt(res.session_id)
    ok = await game_sessions.refund_if_uncommitted(res.session_id)
    assert not ok
    assert _bal(db) == 700  # ставка сгорела


@pytest.mark.asyncio
async def test_surrender_after_commit_finishes_without_credit(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    await game_sessions.record_attempt(res.session_id)
    ok = await game_sessions.finish_session(
        res.session_id, result="surrendered", reason="surrender")
    assert ok and _bal(db) == 700
    assert db.sessions[res.session_id]["ended_reason"] == "surrender"


# ---------------------------------------------------------------------------
# idempotent settlement
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_win_payout_idempotent(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=100)
    await game_sessions.record_attempt(res.session_id)
    w1 = await game_sessions.finish_session(
        res.session_id, result="won", credit_amount=250, reason="win")
    w2 = await game_sessions.finish_session(
        res.session_id, result="won", credit_amount=250, reason="win")
    assert w1 and not w2
    # 1000 - 100 + 250 = 1150, не 1400
    assert _bal(db) == 1150
    assert db.sessions[res.session_id]["winner_id"] == U
    assert db.sessions[res.session_id]["winnings"] == 250


@pytest.mark.asyncio
async def test_timeout_forfeit_no_refund(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    await game_sessions.record_attempt(res.session_id)
    ok = await game_sessions.finish_session(
        res.session_id, result="timeout", reason="timeout")
    assert ok and _bal(db) == 700


@pytest.mark.asyncio
async def test_concurrent_finish_single_settlement(db):
    """Два параллельных finish (double-click / гонка) → одна выплата."""
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=100)
    await game_sessions.record_attempt(res.session_id)
    r1, r2 = await asyncio.gather(
        game_sessions.finish_session(res.session_id, result="won",
                                     credit_amount=250, reason="win"),
        game_sessions.finish_session(res.session_id, result="won",
                                     credit_amount=250, reason="win"),
    )
    assert sorted([r1, r2]) == [False, True]
    assert _bal(db) == 1150


@pytest.mark.asyncio
async def test_attempt_recording_and_commitment(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=100)
    n1 = await game_sessions.record_attempt(res.session_id)
    n2 = await game_sessions.record_attempt(res.session_id)
    assert (n1, n2) == (1, 2)
    sess = db.sessions[res.session_id]
    assert sess["attempts"] == 2 and sess["committed_at"] is not None
    # после завершения попытки не записываются
    await game_sessions.finish_session(res.session_id, result="lost")
    assert await game_sessions.record_attempt(res.session_id) is None


# ---------------------------------------------------------------------------
# startup sweep
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_sweep_refunds_orphans(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    # состарить сессию за пределы timeout+grace
    db.sessions[res.session_id]["created_at"] = (
        datetime.now(timezone.utc)
        - timedelta(seconds=game_sessions.GAME_VIEW_TIMEOUT["guess_number"]
                    + game_sessions.SWEEP_GRACE_SECONDS + 10)
    )
    n = await game_sessions.sweep_stale_sessions()
    assert n == 1 and _bal(db) == 1000
    assert db.sessions[res.session_id]["ended_reason"] == "restart_orphan"
    # повторный sweep — no-op (идемпотентность)
    assert await game_sessions.sweep_stale_sessions() == 0
    assert _bal(db) == 1000
