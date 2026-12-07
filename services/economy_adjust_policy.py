"""Validation for manual wallet adjustments. No financial arithmetic."""
import re
from uuid import UUID

MAX_ID = 2**63 - 1
MIN_AMOUNT, MAX_AMOUNT = -(2**31), 2**31 - 1


def adjustment(params, *, legacy=False):
    if not isinstance(params, dict) or set(params) - {"user_id", "amount", "reason"}:
        raise ValueError("unexpected adjustment fields")
    uid = params.get("user_id")
    if legacy and type(uid) is int:
        uid = str(uid)
    if not isinstance(uid, str) or not re.fullmatch(r"[1-9][0-9]{14,18}", uid) or int(uid) > MAX_ID:
        raise ValueError("invalid Discord user ID")
    amount = params.get("amount")
    if type(amount) is not int or not MIN_AMOUNT <= amount <= MAX_AMOUNT or amount == 0:
        raise ValueError("amount must be a non-zero signed 32-bit integer")
    reason = params.get("reason", "")
    if not isinstance(reason, str) or len(reason) > 500 or (not legacy and not reason.strip()):
        raise ValueError("reason required (1–500 characters)")
    return {"user_id": uid, "amount": amount, "reason": reason.strip()}


def checked_action_id(value):
    if not isinstance(value, str):
        raise ValueError("durable action ID required")
    return str(UUID(value))


def matches_request(row, gid, actor, action, key, params):
    return bool(row and row.get("guild_id") == gid and row.get("actor_id") == actor
                and row.get("action") == action and row.get("idempotency_key") == key
                and row.get("parameters") == params)
