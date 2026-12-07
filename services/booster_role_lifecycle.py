"""I9.6 — Booster Role Lifecycle: безопасное авто-снятие бустерского
цветового оформления при потере BOOSTER_ROLE_ID.

Принципы:
- Снимаются ТОЛЬКО управляемые бустерские цветовые роли: ключи группы
  ``booster`` из ``services/role_catalog`` + ``discord.role_map``.
  Обычные/административные/системные/сторонние роли не трогаются.
- Перед изменением состояние участника перепроверяется свежим
  fetch_member — гонки и повторные события безопасны.
- Неопределённое состояние (Discord недоступен, fetch не удался,
  роли не резолвятся) → ничего не снимаем.
- Rate limit + per-member lock + аудит в JSONL.
- Механизм ВЫКЛЮЧЕН по умолчанию: env ``RIZ3_BOOSTER_STRIP_ENABLED``
  (truthy) включает. До разрешения владельца в production не
  активируется.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
try:
    from config import DATA_DIR  # type: ignore
except Exception:  # noqa: BLE001
    DATA_DIR = ROOT / "data"
AUDIT_PATH = Path(DATA_DIR) / "booster_role_audit.jsonl"

# Rate limit: не более MAX_OPS_PER_WINDOW снятий за WINDOW секунд
# (глобально) и не чаще MEMBER_COOLDOWN на участника.
MAX_OPS_PER_WINDOW = 30
WINDOW_SECONDS = 60.0
MEMBER_COOLDOWN = 5.0

_enabled_cache: tuple[float, bool] = (0.0, False)
_ops_timestamps: list[float] = []
_member_locks: dict[int, asyncio.Lock] = {}
_member_last_op: dict[int, float] = {}


def enabled() -> bool:
    """Флаг механизма. Читается из env при каждом вызове с кэшем 5с —
    включение/выключение не требует рестарта."""
    global _enabled_cache
    now = time.monotonic()
    ts, val = _enabled_cache
    if now - ts > 5.0:
        val = os.getenv("RIZ3_BOOSTER_STRIP_ENABLED", "").strip().lower() \
            in ("1", "true", "yes", "on")
        _enabled_cache = (now, val)
    return val


def _member_lock(user_id: int) -> asyncio.Lock:
    lock = _member_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _member_locks[user_id] = lock
    return lock


def _rate_ok() -> bool:
    now = time.monotonic()
    cutoff = now - WINDOW_SECONDS
    while _ops_timestamps and _ops_timestamps[0] < cutoff:
        _ops_timestamps.pop(0)
    return len(_ops_timestamps) < MAX_OPS_PER_WINDOW


def _record_op() -> None:
    _ops_timestamps.append(time.monotonic())


def _audit(entry: dict[str, Any]) -> None:
    entry = {"ts": time.time(), **entry}
    try:
        AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        logger.warning("booster lifecycle audit write failed")
    logger.info("booster-lifecycle: %s", entry)


def managed_booster_role_ids(guild_id: int, guild=None) -> set[int]:
    """Discord role ID управляемых бустерских цветов этого guild.

    Только ключи группы booster, настроенные в discord.role_map и
    реально существующие на guild. Пустое множество — fail-closed.
    """
    from services import role_catalog
    from config import BOOSTER_ROLE_ID  # noqa: F401  (документирует гейт)

    ids: set[int] = set()
    rmap = role_catalog.role_map(guild_id)
    for asset in role_catalog.by_group(role_catalog.GROUP_BOOSTER):
        rid = rmap.get(asset.id)
        if rid is None:
            continue
        if guild is not None:
            role = guild.get_role(rid)
            if role is None:
                continue
        ids.add(rid)
    return ids


def _has_booster_role(member, booster_role_id: int) -> Optional[bool]:
    """True/False по текущим ролям member; None — состояние неизвестно."""
    roles = getattr(member, "roles", None)
    if roles is None:
        return None
    try:
        return any(getattr(r, "id", None) == booster_role_id for r in roles)
    except Exception:  # noqa: BLE001
        return None


async def _fresh_member(guild, user_id: int):
    """Свежий Member или None при любой неопределённости."""
    try:
        cached = guild.get_member(user_id)
    except Exception:  # noqa: BLE001
        cached = None
    try:
        return await guild.fetch_member(user_id)
    except Exception:  # noqa: BLE001
        return cached


async def reconcile_member(
    guild,
    member,
    *,
    dry_run: bool = False,
    reason: str = "manual",
) -> dict[str, Any]:
    """Снять бустерские цветовые роли у member, если права бустера нет.

    Возвращает отчёт {action, removed, skipped, reason}. Никогда не
    бросает наружу — ошибки Discord логируются и конвертируются в
    skipped. dry_run=True — только план, без мутаций.
    """
    from config import BOOSTER_ROLE_ID

    gid = guild.id
    uid = member.id
    report: dict[str, Any] = {
        "guild_id": gid, "user_id": uid, "action": "none",
        "removed": [], "skipped": None, "reason": reason,
        "dry_run": dry_run,
    }

    lock = _member_lock(uid)
    if lock.locked():
        report["skipped"] = "busy"
        return report
    async with lock:
        # Перепроверка актуального состояния перед любыми действиями.
        fresh = await _fresh_member(guild, uid)
        if fresh is None:
            report["skipped"] = "member_unavailable"
            _audit({**report, "event": "skip"})
            return report

        booster_state = _has_booster_role(fresh, BOOSTER_ROLE_ID)
        if booster_state is None:
            report["skipped"] = "roles_unknown"
            _audit({**report, "event": "skip"})
            return report
        if booster_state:
            report["skipped"] = "still_booster"
            return report

        # Кандидаты: только managed booster-цвета, реально висящие
        # на участнике.
        managed = managed_booster_role_ids(gid, guild)
        if not managed:
            report["skipped"] = "no_managed_roles"
            return report
        member_role_ids = {r.id for r in getattr(fresh, "roles", [])}
        targets = managed & member_role_ids
        if not targets:
            report["skipped"] = "no_booster_colors"
            return report

        # Иерархия: роль должна быть ниже top_role бота.
        bot_member = getattr(guild, "me", None)
        bot_top = getattr(
            getattr(bot_member, "top_role", None), "position", 0)
        removable = []
        for rid in sorted(targets):
            role = guild.get_role(rid)
            if role is None:
                continue
            if getattr(role, "position", 10**6) >= bot_top:
                report.setdefault("warnings", []).append(
                    f"role {rid} above bot top — skipped")
                continue
            removable.append(role)
        if not removable:
            report["skipped"] = "hierarchy"
            _audit({**report, "event": "skip"})
            return report

        if dry_run:
            report["action"] = "would_remove"
            report["removed"] = [r.id for r in removable]
            _audit({**report, "event": "dry_run"})
            return report

        # Rate limit.
        now = time.monotonic()
        last = _member_last_op.get(uid, 0.0)
        if now - last < MEMBER_COOLDOWN or not _rate_ok():
            report["skipped"] = "rate_limited"
            _audit({**report, "event": "skip"})
            return report

        # Финальная перепроверка НЕПОСРЕДСТВЕННО перед снятием —
        # участник мог вернуть бустера между проверками.
        recheck = await _fresh_member(guild, uid)
        if recheck is None or _has_booster_role(recheck, BOOSTER_ROLE_ID):
            report["skipped"] = "state_changed"
            _audit({**report, "event": "skip"})
            return report
        still = {r.id for r in getattr(recheck, "roles", [])}
        removable = [r for r in removable if r.id in still]
        if not removable:
            report["skipped"] = "state_changed"
            return report

        removed_names = []
        for role in removable:
            try:
                await recheck.remove_roles(
                    role, reason="booster role lost (I9.6 lifecycle)")
                removed_names.append(role.name)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "booster lifecycle remove failed g=%s u=%s r=%s: %s",
                    gid, uid, role.id, exc)
                report.setdefault("warnings", []).append(
                    f"remove {role.id} failed")
        if removed_names:
            _record_op()
            _member_last_op[uid] = time.monotonic()
        report["action"] = "removed" if removed_names else "none"
        report["removed"] = removed_names
        _audit({**report, "event": "reconcile"})
        return report


async def on_booster_role_lost(guild, member, *, reason: str = "event"):
    """Точка входа из on_member_update: вызывать только когда
    BOOSTER_ROLE_ID реально исчез из ролей. При выключенном флаге —
    no-op."""
    if not enabled():
        return {"action": "disabled"}
    return await reconcile_member(guild, member, reason=reason)


async def sweep_guild(guild, *, dry_run: bool = True,
                      limit: int = 500) -> dict[str, Any]:
    """Восстановление после рестарта/пропущенных событий: обход всех
    участников guild, у которых есть managed booster-цвет, но нет
    BOOSTER_ROLE_ID. dry_run=True по умолчанию — безопасный аудит."""
    from config import BOOSTER_ROLE_ID

    managed = managed_booster_role_ids(guild.id, guild)
    results = {"checked": 0, "actionable": 0, "reports": []}
    if not managed:
        return results
    members = []
    try:
        members = list(guild.members)
    except Exception:  # noqa: BLE001
        members = []
    if not members:
        try:
            async for m in guild.fetch_members(limit=limit):
                members.append(m)
        except Exception:  # noqa: BLE001
            logger.warning("booster sweep: cannot list members g=%s",
                           guild.id)
            return results

    for m in members[:limit]:
        try:
            role_ids = {r.id for r in getattr(m, "roles", [])}
        except Exception:  # noqa: BLE001
            continue
        if BOOSTER_ROLE_ID in role_ids:
            continue
        if not (role_ids & managed):
            continue
        results["actionable"] += 1
        rep = await reconcile_member(
            guild, m, dry_run=dry_run, reason="sweep")
        results["reports"].append(rep)
        results["checked"] += 1
        # Не ддосим Discord: пауза между мутациями.
        if rep.get("action") in ("removed", "would_remove"):
            await asyncio.sleep(0.25)
    _audit({
        "event": "sweep", "guild_id": guild.id, "dry_run": dry_run,
        "checked": results["checked"],
        "actionable": results["actionable"],
    })
    return results
