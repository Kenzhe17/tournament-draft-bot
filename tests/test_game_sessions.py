"""P0 tests for durable paid-game sessions (guess_number / high_low).

FakePG — минимальный asyncpg-совместимый стенд, исполняющий SQL-паттерны
services.game_sessions и user_balance_store на dict-хранилищах.
Транзакции сериализуются Lock'ом; падение внутри transaction() откатывает
snapshot — позволяет проверять атомарность списаний/выплат/возвратов.

ВНИМАНИЕ: FakePG — не доказательство race safety. Реальные
конкурентные PostgreSQL-тесты — tests/test_game_sessions_pg.py
(pgserver, реальные независимые connections).
"""

from __future__ import annotations

import asyncio
import copy
import json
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
            copy.deepcopy(self._db.actions),
        )
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is not None:
            (self._db.balances, self._db.sessions,
             self._db.grants, self._db.actions) = self._snap
        self._db.mu.release()
        return False


class _Acquire:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *a):
        return False


def _parse_state(v):
    if v is None:
        return None
    if isinstance(v, str):
        return json.loads(v)
    return v


class FakeConn:
    def __init__(self, db):
        self.db = db

    def transaction(self):
        return _Tx(self.db)

    async def execute(self, sql, *args):
        s = " ".join(sql.split())
        if s.startswith("INSERT INTO user_balance") or (
            "ON CONFLICT" in s and "user_balance" in s):
            self.db.balances.setdefault((args[0], args[1]), 0)
            return "INSERT 0 1"
        if s.startswith("UPDATE user_balance SET balance="):
            self.db.balances[(args[1], args[2])] = args[0]
            return "UPDATE 1"
        if s.startswith("INSERT INTO minigame_sessions"):
            (sid, gid, gu, uid, bet, op, state, deadline,
             channel_id, message_id) = args
            self.db.sessions[sid] = {
                "session_id": sid, "game_id": gid, "guild_id": gu,
                "player1_id": uid, "player1_bet": bet, "player2_id": None,
                "player2_bet": None, "status": "active",
                "created_at": datetime.now(timezone.utc),
                "completed_at": None, "winner_id": None, "winnings": 0,
                "payout_processed": False, "attempts": 0,
                "committed_at": None, "ended_reason": None,
                "settled_amount": 0, "debit_op_id": op,
                "settle_op_id": None, "state": _parse_state(state),
                "state_version": 0, "deadline": deadline,
                "channel_id": channel_id, "message_id": message_id,
                "recovery_claimed_at": None,
            }
            return "INSERT 0 1"
        if s.startswith("INSERT INTO minigame_actions"):
            self.db.actions[(args[0], args[1])] = _parse_state(args[4])
            return "INSERT 0 1"
        if "INSERT INTO admin_audit_log" in s:
            return "INSERT 0 1"
        if "_resume_failures" in s and "SET state" in s:
            sess = self.db.sessions.get(args[0])
            if sess and sess["status"] == "active":
                sess.setdefault("state", {})["_resume_failures"] = 0
                sess["state"]["_delivery_pending"] = False
            return "UPDATE 1"
        if s.startswith("UPDATE match_coin_grants SET amount="): 
            self.db.grants[(args[1], args[2])] = args[0]
            return "UPDATE 1"
        if "UPDATE minigame_sessions SET channel_id" in s:
            sess = self.db.sessions.get(args[0])
            if sess and sess["status"] == "active":
                sess["channel_id"], sess["message_id"] = args[1], args[2]
            return "UPDATE 1"
        return "OK"

    async def fetchval(self, sql, *args):
        return 1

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
        if "FROM minigame_sessions" in s and "SELECT session_id" in s \
                and ("status='active'" in s or "manual_review" in s):
            for sess in self.db.sessions.values():
                if (sess["guild_id"] == args[0] and sess["player1_id"] == args[1]
                        and sess["game_id"] == args[2]
                        and sess["status"] in ("active", "manual_review")):
                    return {"session_id": sess["session_id"]}
            return None
        if "UPDATE minigame_sessions" in s and "attempts = attempts + 1" in s:
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] != "active":
                return None
            sess["attempts"] += 1
            if sess["committed_at"] is None:
                sess["committed_at"] = datetime.now(timezone.utc)
            if args[1] is not None:
                sess["state"] = _parse_state(args[1])
            sess["state_version"] += 1
            if args[2] is not None:
                sess["deadline"] = args[2]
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
                "payout_processed": True,
            })
            return {"session_id": args[0]}
        if "UPDATE minigame_sessions" in s and "status='completed'" in s \
                and "winner_id" in s:
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] != "active":
                return None
            sess.update({
                "status": "completed",
                "completed_at": datetime.now(timezone.utc),
                "winner_id": args[1], "winnings": args[2],
                "ended_reason": args[3], "settled_amount": args[4],
                "settle_op_id": args[5], "payout_processed": True,
            })
            return {"session_id": args[0]}
        if "UPDATE minigame_sessions" in s and "attempts=attempts" in s:
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] != "active":
                return None
            if args[4] is not None and sess["state_version"] != args[4]:
                return None
            sess["state"] = _parse_state(args[1])
            sess["state_version"] += 1
            sess["attempts"] += args[2]
            if args[2] > 0 and sess["committed_at"] is None:
                sess["committed_at"] = datetime.now(timezone.utc)
            if args[3] > 0:
                sess["deadline"] = datetime.now(timezone.utc) + timedelta(
                    seconds=args[3])
            return {"state_version": sess["state_version"],
                    "attempts": sess["attempts"]}
        if "UPDATE minigame_sessions" in s and "recovery_claimed_at=now()" in s:
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] != "active" \
                    or sess["state_version"] != args[3]:
                return None
            sess["state"] = _parse_state(args[1])
            sess["state_version"] += 1
            sess["recovery_claimed_at"] = datetime.now(timezone.utc)
            sess["deadline"] = datetime.now(timezone.utc) + timedelta(
                seconds=args[2])
            return {"state_version": sess["state_version"]}
        if "UPDATE minigame_sessions" in s and "SET deadline = now()" in s:
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] != "active":
                return None
            sess["deadline"] = datetime.now(timezone.utc) + timedelta(
                seconds=args[1])
            return {"session_id": args[0]}
        if "UPDATE minigame_sessions" in s and "jsonb_build_object" in s:
            # defer_orphan / fail_resume_delivery
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] != "active":
                return None
            key = ("_defer_count" if "_defer_count" in s
                   else "_resume_failures")
            sess.setdefault("state", {})
            sess["state"][key] = int(sess["state"].get(key, 0)) + 1
            sess["deadline"] = datetime.now(timezone.utc) + timedelta(
                seconds=args[1])
            if "manual_review" in s and key == "_resume_failures"                     and sess["state"][key] >= args[2]:
                sess["status"] = "manual_review"
                sess["ended_reason"] = "manual_review:resume_delivery_failed"
            return {"n": sess["state"][key], "status": sess["status"],
                    "guild_id": sess["guild_id"],
                    "player1_id": sess["player1_id"],
                    "player1_bet": sess["player1_bet"],
                    "game_id": sess["game_id"]}
        if "UPDATE minigame_sessions" in s and "SET status=$2" in s \
                and "ended_reason=$3" in s:
            # mark_manual_review
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] != "active":
                return None
            sess["status"] = args[1]
            sess["ended_reason"] = args[2]
            return {"session_id": args[0]}
        if "UPDATE minigame_sessions" in s and "ended_reason=$2" in s:
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] not in (
                    "active", "manual_review"):
                return None
            sess.update({
                "status": "completed",
                "completed_at": datetime.now(timezone.utc),
                "ended_reason": args[1], "settled_amount": args[2],
                "settle_op_id": args[3], "payout_processed": True,
            })
            return {"session_id": args[0]}
        if "UPDATE minigame_sessions" in s and "state=$2::jsonb" in s:
            sess = self.db.sessions.get(args[0])
            if not sess or sess["status"] != "active":
                return None
            sess["state"] = _parse_state(args[1])
            sess["state_version"] += 1
            if args[2] is not None:
                sess["deadline"] = args[2]
            return {"session_id": args[0]}
        if "FROM minigame_actions" in s and "SELECT result" in s:
            v = self.db.actions.get((args[0], args[1]))
            return {"result": v} if v is not None else None
        if "FROM match_coin_grants" in s and "SELECT amount" in s:
            return {"amount": self.db.grants.get((args[0], args[1]), 0)}
        if "FROM minigame_sessions" in s and "SELECT *" in s:
            return self.db.sessions.get(args[0])
        if "FROM admin_config_values" in s:
            return None
        if "INSERT INTO economy_ledger" in s:
            op_id = args[0]
            if op_id in self.db.ledger:
                return None
            self.db.ledger[op_id] = {
                "operation_id": op_id, "tx_id": args[1],
                "guild_id": args[2], "user_id": args[3],
                "account": args[4], "amount": args[6],
                "balance_before": args[7], "balance_after": args[8],
                "op_type": args[9], "source": args[10],
            }
            return {"entry_id": len(self.db.ledger)}
        if "FROM economy_ledger" in s and "operation_id" in s:
            e = self.db.ledger.get(args[0])
            return e
        return None

    async def fetch(self, sql, *args):
        s = " ".join(sql.split())
        if "FROM minigame_sessions" in s and "status='active'" in s:
            now = datetime.now(timezone.utc)
            out = []
            for x in self.db.sessions.values():
                if x["status"] != "active":
                    continue
                dl = x.get("deadline")
                expired = (dl is not None and dl < now) or (
                    dl is None and x["created_at"] < now - timedelta(minutes=10))
                if expired:
                    out.append(dict(x))
            return out[: args[0] if args else None]
        if "status='manual_review'" in s:
            return [dict(x) for x in self.db.sessions.values()
                    if x["status"] == "manual_review"][: args[0] if args else None]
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
        self.actions = {}
        self.ledger = {}
        self.conn = FakeConn(self)
        self.pool = FakePool(self)


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(game_sessions, "get_pool", AsyncMock(return_value=fake.pool))
    monkeypatch.setattr(
        ubs, "_apply_decay",
        AsyncMock(side_effect=lambda conn, g, u, b: b),
    )
    monkeypatch.setattr(
        ubs, "_ensure_row",
        AsyncMock(side_effect=lambda conn, g, u: None),
    )
    monkeypatch.setattr(
        game_sessions.admin_config_store, "get_value",
        AsyncMock(return_value=None),
    )
    return fake


def _bal(db, user=U, guild=G):
    return db.balances.get((guild, user), 0)


async def _start(db, bet=100, user=U, guild=G, game="guess_number",
                 state=None, **kw):
    return await game_sessions.start_paid_session(
        guild_id=guild, user_id=user, game_id=game, bet=bet, state=state,
        **kw)


# ---------------------------------------------------------------------------
# start_paid_session
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_start_debits_and_creates_session(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300, state={"secret_number": 42})
    assert res.ok and res.session_id
    assert _bal(db) == 700
    sess = db.sessions[res.session_id]
    assert sess["status"] == "active" and sess["player1_bet"] == 300
    assert sess["attempts"] == 0 and sess["committed_at"] is None
    st = dict(sess["state"])
    assert st.pop("_boot") == game_sessions.BOOT_ID
    assert st == {"secret_number": 42}
    assert sess["deadline"] is not None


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
async def test_kill_switch_fail_closed_on_error(db, monkeypatch):
    db.balances[(G, U)] = 1000
    monkeypatch.setattr(
        game_sessions.admin_config_store, "get_value",
        AsyncMock(side_effect=RuntimeError("pg down")),
    )
    res = await _start(db)
    assert not res.ok and res.error == "disabled"


@pytest.mark.asyncio
async def test_kill_switch_fail_closed_on_malformed(db, monkeypatch):
    db.balances[(G, U)] = 1000
    monkeypatch.setattr(
        game_sessions.admin_config_store, "get_value",
        AsyncMock(return_value={"value": ["not", "a", "dict"]}),
    )
    res = await _start(db)
    assert not res.ok and res.error == "disabled"


# ---------------------------------------------------------------------------
# refund policy
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_cancel_before_first_action_refunds(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    credited = await game_sessions.refund_if_uncommitted(res.session_id)
    assert credited == 300 and _bal(db) == 1000
    assert db.sessions[res.session_id]["ended_reason"] == "cancel_refund"
    assert db.sessions[res.session_id]["payout_processed"] is True


@pytest.mark.asyncio
async def test_cancel_after_attempt_no_refund(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    await game_sessions.record_attempt(res.session_id)
    assert await game_sessions.refund_if_uncommitted(res.session_id) is None
    assert _bal(db) == 700


@pytest.mark.asyncio
async def test_refund_idempotent(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    c1 = await game_sessions.refund_if_uncommitted(res.session_id)
    c2 = await game_sessions.refund_if_uncommitted(res.session_id)
    assert c1 == 300 and c2 is None
    assert _bal(db) == 1000


@pytest.mark.asyncio
async def test_surrender_after_commit_finishes_without_credit(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    await game_sessions.record_attempt(res.session_id)
    credited = await game_sessions.finish_session(
        res.session_id, result="surrendered", reason="surrender")
    assert credited == 0 and _bal(db) == 700
    assert db.sessions[res.session_id]["ended_reason"] == "surrender"


# ---------------------------------------------------------------------------
# settlement atomicity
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
    assert w1 == 250 and w2 is None
    assert _bal(db) == 1150
    sess = db.sessions[res.session_id]
    assert sess["winner_id"] == U and sess["winnings"] == 250
    assert sess["settle_op_id"] == f"mgsettle:{res.session_id}"
    assert sess["payout_processed"] is True


@pytest.mark.asyncio
async def test_single_terminal_outcome(db):
    """win vs refund/surrender — только один терминальный исход."""
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=100)
    await game_sessions.record_attempt(res.session_id)
    w = await game_sessions.finish_session(
        res.session_id, result="won", credit_amount=250, reason="win")
    s = await game_sessions.finish_session(
        res.session_id, result="surrendered", reason="surrender")
    r = await game_sessions.refund_if_uncommitted(res.session_id)
    assert w == 250 and s is None and r is None
    assert _bal(db) == 1150


@pytest.mark.asyncio
async def test_concurrent_finish_single_settlement(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=100)
    await game_sessions.record_attempt(res.session_id)
    r1, r2 = await asyncio.gather(
        game_sessions.finish_session(res.session_id, result="won",
                                     credit_amount=250, reason="win"),
        game_sessions.finish_session(res.session_id, result="surrendered",
                                     reason="surrender"),
    )
    outcomes = [x for x in (r1, r2) if x is not None]
    assert len(outcomes) == 1
    # либо победа (250), либо сдача (0) — но не оба и не дубли
    assert _bal(db) in (1150, 900)


@pytest.mark.asyncio
async def test_invalid_result_rejected(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=100)
    with pytest.raises(ValueError):
        await game_sessions.finish_session(res.session_id, result="cancelled")
    with pytest.raises(ValueError):
        await game_sessions.finish_session(
            res.session_id, result="lost", credit_amount=50)
    with pytest.raises(ValueError):
        await game_sessions.finish_session(
            res.session_id, result="bogus")
    assert _bal(db) == 900 and db.sessions[res.session_id]["status"] == "active"


@pytest.mark.asyncio
async def test_attempt_recording_and_state(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=100)
    n1 = await game_sessions.record_attempt(
        res.session_id, state={"attempts": 1, "min_range": 5})
    n2 = await game_sessions.record_attempt(res.session_id)
    assert (n1, n2) == (1, 2)
    sess = db.sessions[res.session_id]
    assert sess["attempts"] == 2 and sess["committed_at"] is not None
    assert sess["state"]["min_range"] == 5
    await game_sessions.finish_session(res.session_id, result="lost")
    assert await game_sessions.record_attempt(res.session_id) is None


@pytest.mark.asyncio
async def test_save_state_and_bind_message(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=100)
    ok = await game_sessions.save_state(
        res.session_id, {"phase": "playing", "round": 2})
    assert ok
    sess = db.sessions[res.session_id]
    assert sess["state"]["phase"] == "playing"
    await game_sessions.bind_message(res.session_id, 555, 777)
    assert sess["channel_id"] == 555 and sess["message_id"] == 777


# ---------------------------------------------------------------------------
# recovery: expired sessions
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_expired_uncommitted_refunded(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    db.sessions[res.session_id]["deadline"] = (
        datetime.now(timezone.utc) - timedelta(seconds=1))
    expired = await game_sessions.expired_active_sessions()
    assert [r["session_id"] for r in expired] == [res.session_id]
    credited = await game_sessions.refund_if_uncommitted(res.session_id)
    assert credited == 300 and _bal(db) == 1000


@pytest.mark.asyncio
async def test_expired_committed_not_touched_by_refund(db):
    """Committed orphan: refund_if_uncommitted отказывает — только resume."""
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    await game_sessions.record_attempt(res.session_id)
    db.sessions[res.session_id]["deadline"] = (
        datetime.now(timezone.utc) - timedelta(seconds=1))
    expired = await game_sessions.expired_active_sessions()
    assert len(expired) == 1
    assert await game_sessions.refund_if_uncommitted(res.session_id) is None
    assert _bal(db) == 700  # committed — безавтовозврат
    assert db.sessions[res.session_id]["status"] == "active"


@pytest.mark.asyncio
async def test_live_session_not_expired(db):
    db.balances[(G, U)] = 1000
    res = await _start(db, bet=300)
    expired = await game_sessions.expired_active_sessions()
    assert expired == []


# ---------------------------------------------------------------------------
# rev.5 — View + recovery worker lifecycle integration
# ---------------------------------------------------------------------------

_GUESS_ST = {"secret_number": 42, "min_range": 1, "max_range": 100,
             "attempts": 0, "max_attempts": 5, "game_over": False,
             "_gen": 0}
_HL_ST = {"current_number": 50, "round": 1, "wins": 0,
          "phase": "playing", "max_rounds": 5, "game_over": False,
          "_gen": 0}


def _expire(db, sid):
    db.sessions[sid]["deadline"] = datetime.now(timezone.utc) - timedelta(seconds=1)


def _view(game, sid, state, bet=100):
    if game == "guess_number":
        from cogs.games.guess_number import GuessNumberView
        return GuessNumberView(G, U, bet, int(state["secret_number"]),
                               session_id=sid, state=state)
    from cogs.games.high_low import HighLowView
    return HighLowView(G, U, bet, session_id=sid, state=state)


class _Msg:
    def __init__(self):
        self.edits = []

    async def edit(self, **kw):
        self.edits.append(kw)


class _Chan:
    def __init__(self):
        self.message = _Msg()
        # R5.3: recovery проверяет guild карточки перед fetch/edit.
        self.guild = types.SimpleNamespace(id=G)

    async def fetch_message(self, mid):
        return self.message


class _Bot:
    def __init__(self):
        self.channel = _Chan()

    def get_channel(self, cid):
        return self.channel

    async def fetch_channel(self, cid):
        return self.channel


def _recovery():
    from cogs.games.recovery import GameRecoveryCog
    return GameRecoveryCog(_Bot())


async def _tick(db):
    rows = await game_sessions.expired_active_sessions()
    cog = _recovery()
    for row in rows:
        await cog._handle(row)
    return rows


@pytest.mark.asyncio
async def test_gn_inactivity_after_commit_forfeits(db):
    """Guess Number: committed session, view dead, deadline passed ->
    recovery same-boot -> terminal forfeit, no resume."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST))
    await game_sessions.record_attempt(res.session_id)
    _expire(db, res.session_id)
    rows = await _tick(db)
    assert len(rows) == 1
    sess = db.sessions[res.session_id]
    assert sess["status"] == "completed"
    assert sess["ended_reason"] == "timeout"
    assert _bal(db) == 9900  # ставка потеряна, возврата нет
    # Повторный tick — сессия завершена, не трогается.
    assert await _tick(db) == []


@pytest.mark.asyncio
async def test_hl_inactivity_after_commit_forfeits(db):
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, game="high_low", state=dict(_HL_ST))
    await game_sessions.record_attempt(res.session_id)
    _expire(db, res.session_id)
    await _tick(db)
    sess = db.sessions[res.session_id]
    assert sess["status"] == "completed"
    assert sess["ended_reason"] == "timeout"
    assert _bal(db) == 9900


@pytest.mark.asyncio
async def test_precommit_inactivity_refunds(db):
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST))
    _expire(db, res.session_id)
    await _tick(db)
    sess = db.sessions[res.session_id]
    assert sess["status"] == "completed"
    assert sess["ended_reason"] in ("cancel_refund", "timeout_refund")
    assert _bal(db) == 10000


@pytest.mark.asyncio
async def test_restart_before_deadline_untouched(db):
    """Restart до deadline: сессия не expired — recovery не трогает."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST))
    await game_sessions.record_attempt(res.session_id)
    assert await _tick(db) == []
    assert db.sessions[res.session_id]["status"] == "active"
    assert _bal(db) == 9900


@pytest.mark.asyncio
async def test_cross_boot_resume_once_then_terminal(db):
    """Технический сбой (другой boot): один resume с gen-fencing,
    затем обычный timeout -> terminal settle. Stale View отклонён."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST),
                       channel_id=111, message_id=222)
    await game_sessions.record_attempt(res.session_id)
    sess = db.sessions[res.session_id]
    sess["state"]["_boot"] = "other-boot"
    _expire(db, res.session_id)

    await _tick(db)
    sess = db.sessions[res.session_id]
    assert sess["status"] == "active"  # resumed, не завершена
    assert sess["state"]["_gen"] == 1
    assert sess["state"]["_recoveries"] == 1
    assert sess["state"]["_boot"] == game_sessions.BOOT_ID
    assert sess["recovery_claimed_at"] is not None

    # Stale View (старый _gen) не может завершить восстановленную сессию.
    stale = await game_sessions.lifecycle_settle(
        res.session_id, kind="cancel", expected_gen=0)
    assert not stale.settled and stale.error == "stale_view"
    assert db.sessions[res.session_id]["status"] == "active"

    # Следующий expiry в ТОМ ЖЕ boot -> обычный timeout -> forfeit.
    _expire(db, res.session_id)
    await _tick(db)
    sess = db.sessions[res.session_id]
    assert sess["status"] == "completed"
    assert sess["ended_reason"] == "timeout"
    assert _bal(db) == 9900


@pytest.mark.asyncio
async def test_resume_budget_exhausted_settles(db):
    """_recoveries >= MAX -> даже cross-boot expiry -> terminal."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST),
                       channel_id=111, message_id=222)
    await game_sessions.record_attempt(res.session_id)
    sess = db.sessions[res.session_id]
    sess["state"]["_boot"] = "old"
    sess["state"]["_recoveries"] = game_sessions.MAX_SESSION_RESUMES
    _expire(db, res.session_id)
    await _tick(db)
    sess = db.sessions[res.session_id]
    assert sess["status"] == "completed"
    assert sess["ended_reason"] == "timeout"


@pytest.mark.asyncio
async def test_view_on_timeout_committed_forfeit(db):
    """Реальный View.on_timeout после commitment -> forfeit."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST))
    await game_sessions.record_attempt(res.session_id)
    sess = db.sessions[res.session_id]
    _expire(db, res.session_id)
    v = _view("guess_number", res.session_id, sess["state"])
    await v.on_timeout()
    sess = db.sessions[res.session_id]
    assert sess["status"] == "completed"
    assert sess["ended_reason"] == "timeout"
    assert _bal(db) == 9900


@pytest.mark.asyncio
async def test_view_on_timeout_precommit_refund(db):
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_HL_ST), game="high_low")
    sess = db.sessions[res.session_id]
    _expire(db, res.session_id)
    v = _view("high_low", res.session_id, sess["state"])
    await v.on_timeout()
    sess = db.sessions[res.session_id]
    assert sess["status"] == "completed"
    assert sess["ended_reason"] == "timeout_refund"
    assert _bal(db) == 10000


@pytest.mark.asyncio
async def test_view_on_timeout_before_deadline_noop(db):
    """Timeout до durable deadline не списывает ставку."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST))
    sess = db.sessions[res.session_id]
    v = _view("guess_number", res.session_id, sess["state"])
    await v.on_timeout()
    sess = db.sessions[res.session_id]
    assert sess["status"] == "active"
    assert _bal(db) == 9900


# ---------------------------------------------------------------------------
# Post-release hardening: manual_review, bounded defer, resume failures
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_coord_less_orphan_bounded_to_manual_review(db):
    """Coord-less committed orphan: MAX_ORPHAN_DEFERS backoffs, затем
    manual_review — не бесконечное ожидание."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST))
    await game_sessions.record_attempt(res.session_id)
    # Coord-less + cross-boot (технический сбой без coords) —
    # same-boot timeout завершился бы раньше terminal settle.
    db.sessions[res.session_id]["state"]["_boot"] = "old-boot"
    _expire(db, res.session_id)
    cog = _recovery()
    for i in range(game_sessions.MAX_ORPHAN_DEFERS):
        rows = await game_sessions.expired_active_sessions()
        assert len(rows) == 1
        await cog._handle(rows[0])
        if i < game_sessions.MAX_ORPHAN_DEFERS - 1:
            assert db.sessions[res.session_id]["status"] == "active"
            _expire(db, res.session_id)
    sess = db.sessions[res.session_id]
    assert sess["status"] == "manual_review"
    assert sess["ended_reason"] == "manual_review:coord_less_orphan"
    # expired_active_sessions больше не видит её.
    assert await game_sessions.expired_active_sessions() == []
    # stuck_sessions видит.
    stuck = await game_sessions.stuck_sessions()
    assert [r["session_id"] for r in stuck] == [res.session_id]


@pytest.mark.asyncio
async def test_resume_delivery_failure_not_forfeit_then_manual(db):
    """Resume claim успешен, но edit упал: НЕ поражение — bounded
    retry, затем manual_review."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST),
                       channel_id=111, message_id=222)
    await game_sessions.record_attempt(res.session_id)
    sess = db.sessions[res.session_id]
    sess["state"]["_boot"] = "old-boot"
    _expire(db, res.session_id)

    # Бот с падающим edit.
    class _BadBot(_Bot):
        class _BadChan(_Chan):
            async def fetch_message(self, mid):
                m = _Msg()
                async def _edit(**kw):
                    raise RuntimeError("discord down")
                m.edit = _edit
                return m
        def __init__(self):
            super().__init__()
            self.channel = self._BadChan()
    from cogs.games.recovery import GameRecoveryCog
    cog = GameRecoveryCog(_BadBot())

    for i in range(game_sessions.MAX_RESUME_DELIVERY_FAILURES + 1):
        rows = await game_sessions.expired_active_sessions()
        if not rows:
            break
        await cog._handle(rows[0])
        if db.sessions[res.session_id]["status"] != "active":
            break
        _expire(db, res.session_id)
    sess = db.sessions[res.session_id]
    # После всех неудачных доставок — manual_review, НЕ forfeit.
    assert sess["status"] == "manual_review"
    assert sess["ended_reason"] == "manual_review:resume_delivery_failed"
    assert _bal(db) == 9900  # ставка не сгорела


@pytest.mark.asyncio
async def test_technical_refund_on_manual_review(db):
    """game_abort работает и для manual_review сессий."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST))
    await game_sessions.record_attempt(res.session_id)
    await game_sessions.mark_manual_review(res.session_id,
                                           reason="test", actor_id=1)
    credited = await game_sessions.technical_refund(
        res.session_id, reason="owner_abort", actor_id=1,
        expected_guild_id=G)
    assert credited == 100
    assert _bal(db) == 10000
    assert db.sessions[res.session_id]["status"] == "completed"


@pytest.mark.asyncio
async def test_mark_manual_review_idempotent_and_blocks_actions(db):
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST))
    assert await game_sessions.mark_manual_review(
        res.session_id, reason="x") is True
    assert await game_sessions.mark_manual_review(
        res.session_id, reason="y") is False
    out = await game_sessions.apply_action(
        res.session_id, action_id="a1", guild_id=G, user_id=U,
        compute=lambda st, sess: {"state": dict(st)})
    assert not out.ok and out.error == "not_active"
    lc = await game_sessions.lifecycle_settle(
        res.session_id, kind="cancel")
    assert not lc.settled


@pytest.mark.asyncio
async def test_recovery_fetch_failure_bounded_manual_review(db):
    """fetch_channel failure после claim — тот же bounded путь,
    manual_review вместо forfeit."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST),
                       channel_id=111, message_id=222)
    await game_sessions.record_attempt(res.session_id)
    db.sessions[res.session_id]["state"]["_boot"] = "old"
    _expire(db, res.session_id)

    class _NoChanBot:
        def get_channel(self, cid):
            return None
        async def fetch_channel(self, cid):
            raise RuntimeError("channel gone")
    from cogs.games.recovery import GameRecoveryCog
    cog = GameRecoveryCog(_NoChanBot())
    for _ in range(game_sessions.MAX_RESUME_DELIVERY_FAILURES + 1):
        rows = await game_sessions.expired_active_sessions()
        if not rows:
            break
        await cog._handle(rows[0])
        if db.sessions[res.session_id]["status"] != "active":
            break
        _expire(db, res.session_id)
    sess = db.sessions[res.session_id]
    assert sess["status"] == "manual_review"
    assert _bal(db) == 9900


@pytest.mark.asyncio
async def test_start_blocked_by_unresolved_manual_review(db):
    """Новый старт той же игры блокируется unresolved manual_review."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST))
    await game_sessions.record_attempt(res.session_id)
    await game_sessions.mark_manual_review(res.session_id, reason="x")
    r2 = await _start(db, bet=100, state=dict(_GUESS_ST))
    assert not r2.ok and r2.error == "already_active"
    assert _bal(db) == 9900


@pytest.mark.asyncio
async def test_timeout_blocked_during_delivery_pending(db):
    """lifecycle_settle timeout не форфейтит сессию с неподтверждённой
    доставкой восстановленной карточки."""
    db.balances[(G, U)] = 10000
    res = await _start(db, bet=100, state=dict(_GUESS_ST))
    await game_sessions.record_attempt(res.session_id)
    sess = db.sessions[res.session_id]
    sess["state"]["_delivery_pending"] = True
    _expire(db, res.session_id)
    res_l = await game_sessions.lifecycle_settle(
        res.session_id, kind="timeout")
    assert not res_l.settled and res_l.error == "delivery_pending"
    assert db.sessions[res.session_id]["status"] == "active"
    assert _bal(db) == 9900
    # После подтверждения доставки таймаут работает нормально.
    sess["state"]["_delivery_pending"] = False
    res_l2 = await game_sessions.lifecycle_settle(
        res.session_id, kind="timeout")
    assert res_l2.settled and res_l2.ended_reason == "timeout"


def test_stuck_pager_first_page_and_nav():
    from cogs.games.control import _StuckPager
    rows = [{"session_id": f"sid-{i:04d}-full-id", "game_id": "guess_number",
             "player1_id": U, "player1_bet": 100, "committed_at": None,
             "ended_reason": "manual_review:x"} for i in range(25)]
    p = _StuckPager(rows, G)
    text = p._page_text()
    assert "sid-0000-full-id" in text and "стр. 1/3" in text
    # prev disabled on first page, next enabled
    states = {getattr(i, "label", ""): i.disabled for i in p.children}
    assert states.get("◀") is True and states.get("▶") is False
    p.page = 2
    p._clamp(); p._sync_nav()
    states = {getattr(i, "label", ""): i.disabled for i in p.children}
    assert states.get("◀") is False and states.get("▶") is True
    p.page = 99
    p._clamp()
    assert p.page == 2


# ---------------------------------------------------------------------------
# P0 hotfix — HighLowView.clear() -> clear_items() + card-create protection
# ---------------------------------------------------------------------------

import types


class _Resp:
    def __init__(self):
        self.sent, self.edited, self.deferred = [], [], []

    async def send_message(self, *a, **kw):
        self.sent.append((a, kw))

    async def edit_message(self, *a, **kw):
        self.edited.append((a, kw))

    async def defer(self, **kw):
        self.deferred.append(kw)


class _Followup:
    def __init__(self):
        self.sent = []

    async def send(self, *a, **kw):
        self.sent.append((a, kw))


class _Interaction:
    def __init__(self, user=U, guild=G, channel=555, mid=777, iid=4242):
        self.user = types.SimpleNamespace(id=user)
        self.guild_id = guild
        self.channel_id = channel
        self.id = iid
        self.message = types.SimpleNamespace(id=mid)
        self.response = _Resp()
        self.followup = _Followup()

    async def original_response(self):
        return types.SimpleNamespace(id=8888)


@pytest.mark.asyncio
async def test_hl_view_sync_buttons_real_view_all_phases():
    """Реальный HighLowView (без mock View): sync_buttons для
    awaiting_start / playing / game_over — регрессия на .clear()."""
    from cogs.games.high_low import (
        HighLowView, HighLowStartButton, HighLowHigherButton,
        HighLowLowerButton, HighLowCancelButton)

    # awaiting_start — реальный View без state.
    v = HighLowView(G, U, 100)
    assert v.phase == "awaiting_start"
    v.sync_buttons()  # до фикса: AttributeError 'HighLowView' has no 'clear'
    kinds = [type(i) for i in v.children]
    assert HighLowStartButton in kinds and HighLowCancelButton in kinds
    assert len(v.children) == 2

    # playing — кнопки хода + «Сдаться».
    st = dict(_HL_ST)
    v2 = HighLowView(G, U, 100, session_id="s1", state=st)
    v2.sync_buttons()
    v2._sync_cancel_label()
    kinds = [type(i) for i in v2.children]
    assert HighLowHigherButton in kinds and HighLowLowerButton in kinds
    cancel = next(i for i in v2.children
                  if isinstance(i, HighLowCancelButton))
    assert cancel.label == "Сдаться"

    # awaiting_start -> sync после state restore: phase из state.
    st2 = dict(_HL_ST); st2["phase"] = "awaiting_start"
    v3 = HighLowView(G, U, 100, session_id="s2", state=st2)
    v3.sync_buttons()
    kinds = [type(i) for i in v3.children]
    assert HighLowStartButton in kinds and HighLowHigherButton not in kinds

    # game_over — кнопок нет.
    v4 = HighLowView(G, U, 100, session_id="s3",
                     state={**_HL_ST, "game_over": True})
    v4.sync_buttons()
    assert v4.children == []

    # Повторный sync не накапливает кнопки.
    v.sync_buttons()
    assert len(v.children) == 2


@pytest.mark.asyncio
async def test_hl_command_card_create_failure_refunds(db, monkeypatch):
    """Ошибка создания карточки ПОСЛЕ списания ставки ->
    идемпотентный refund_if_uncommitted, баланс восстановлен."""
    from cogs.games import high_low as hl_mod
    from cogs.games.high_low import HighLowCog, HighLowView

    db.balances[(G, U)] = 1000
    monkeypatch.setattr(
        HighLowView, "create_embed",
        lambda self, *a, **kw: (_ for _ in ()).throw(
            RuntimeError("card build failed")))
    cog = HighLowCog(None)
    inter = _Interaction()
    await HighLowCog.high_low.callback(cog, inter, bet=100)
    assert _bal(db) == 1000  # ставка возвращена
    sess = next(iter(db.sessions.values()))
    assert sess["status"] == "completed"
    assert sess["ended_reason"] == "cancel_refund"
    # Карточка не отправлялась.
    assert inter.response.sent == []


@pytest.mark.asyncio
async def test_hl_command_card_send_failure_refunds(db, monkeypatch):
    """Ошибка send_message после debit -> refund."""
    from cogs.games.high_low import HighLowCog

    db.balances[(G, U)] = 1000

    class _BadResp(_Resp):
        async def send_message(self, *a, **kw):
            raise RuntimeError("discord send failed")

    inter = _Interaction()
    inter.response = _BadResp()
    cog = HighLowCog(None)
    await HighLowCog.high_low.callback(cog, inter, bet=100)
    assert _bal(db) == 1000
    sess = next(iter(db.sessions.values()))
    assert sess["ended_reason"] == "cancel_refund"


@pytest.mark.asyncio
async def test_hl_replay_card_failure_refunds(db, monkeypatch):
    """Replay (PlayAgain): ошибка создания карточки после debit ->
    refund, без повторного списания."""
    from cogs.games.high_low import (
        HighLowPlayAgainButton, HighLowView)

    db.balances[(G, U)] = 1000
    btn = HighLowPlayAgainButton(100, U)
    monkeypatch.setattr(
        HighLowView, "create_embed",
        lambda self, *a, **kw: (_ for _ in ()).throw(
            RuntimeError("card build failed")))
    inter = _Interaction(user=U)
    await btn.callback(inter)
    assert _bal(db) == 1000
    sess = next(iter(db.sessions.values()))
    assert sess["ended_reason"] == "cancel_refund"
    assert inter.response.edited == []


@pytest.mark.asyncio
async def test_gn_command_card_failure_refunds(db, monkeypatch):
    """Guess Number: та же защита — ошибка карточки после debit ->
    refund_if_uncommitted."""
    from cogs.games.guess_number import GuessNumberCog, GuessNumberView

    db.balances[(G, U)] = 1000
    monkeypatch.setattr(
        GuessNumberView, "create_embed",
        lambda self, *a, **kw: (_ for _ in ()).throw(
            RuntimeError("card build failed")))
    cog = GuessNumberCog(None)
    inter = _Interaction()
    await GuessNumberCog.guess_number.callback(cog, inter, bet=100)
    assert _bal(db) == 1000
    sess = next(iter(db.sessions.values()))
    assert sess["ended_reason"] == "cancel_refund"


@pytest.mark.asyncio
async def test_gn_replay_card_failure_refunds(db, monkeypatch):
    from cogs.games.guess_number import (
        GuessNumberPlayAgainButton, GuessNumberView)

    db.balances[(G, U)] = 1000
    btn = GuessNumberPlayAgainButton(100, U)
    monkeypatch.setattr(
        GuessNumberView, "create_embed",
        lambda self, *a, **kw: (_ for _ in ()).throw(
            RuntimeError("card build failed")))
    inter = _Interaction(user=U)
    await btn.callback(inter)
    assert _bal(db) == 1000
    sess = next(iter(db.sessions.values()))
    assert sess["ended_reason"] == "cancel_refund"


def test_recovery_build_view_high_low_sync_buttons():
    """Recovery _build_view для high_low вызывает sync_buttons —
    регрессия: раньше падал на .clear() и ломал resume."""
    from cogs.games.recovery import GameRecoveryCog
    from cogs.games.high_low import (
        HighLowView, HighLowHigherButton, HighLowCancelButton)

    cog = GameRecoveryCog(_Bot())
    row = {"guild_id": G, "player1_id": U, "player1_bet": 100,
           "session_id": "s-hl", "game_id": "high_low"}
    state = dict(_HL_ST)
    view = cog._build_view(row, state)
    assert isinstance(view, HighLowView)
    kinds = [type(i) for i in view.children]
    assert HighLowHigherButton in kinds
    assert any(isinstance(i, HighLowCancelButton) for i in view.children)
