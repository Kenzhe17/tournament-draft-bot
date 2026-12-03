# ruff: noqa: BLE001
"""Quiz Time V2 — recovery: watchdog, emergency unlock, orphan sweep.

Переносит контур V1 (cogs/quiz_time._watchdog_loop / _emergency_cleanup)
на уровень сервиса с инъекцией зависимостей — движок (Agent 04) передаёт
resolver'ы каналов/гильдий и callback живости сессии, store по умолчанию
— общий ``quiz_time_store`` (ledger-таблицы общие с V1, что намеренно:
обязательства V1 и V2 восстанавливаются одним watchdog).

Инварианты:
- удаляются ТОЛЬКО правила ``QuizTimeV2-*``, созданные этим ботом
  (creator_id), и только ledger-строки quiz_automod_state;
- чужие moderation rules, overwrite и slowmode не трогаем;
- неподтверждённое восстановление — не «успех»: строки остаются в
  ledger, stats отражают pending.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import discord

from services.quiz_time.v2 import automod as _am
from services.quiz_time.v2 import restrictions as _res
from storage.quiz_time_store import quiz_time_store

logger = logging.getLogger(__name__)

ChannelResolver = Callable[[int, int], Awaitable[Any]]
GuildResolver = Callable[[int], Awaitable[Any]]
SessionActive = Callable[[str], bool]

_STALE_CREATING_SECONDS = 600


async def _resolve(resolve_channel: ChannelResolver | None,
                   guild_id: int, channel_id: int) -> Any | None:
    if resolve_channel is None:
        return None
    try:
        return await resolve_channel(guild_id, channel_id)
    except Exception:
        return None


async def release_overdue_restrictions(
        *, store: Any | None = None,
        resolve_channel: ChannelResolver | None = None,
        limit: int = 200) -> dict[str, int]:
    """Watchdog-часть 1: просроченные ограничения -> release_one.

    Недоступный канал — пропуск (обязательство живо), не «успех».
    """
    store = store or quiz_time_store
    stats = {"released": 0, "conflict": 0, "failed": 0,
             "member_left": 0, "skipped": 0}
    for row in await store.overdue_restrictions(limit):
        ch = await _resolve(resolve_channel, int(row["guild_id"]),
                            int(row["channel_id"]))
        if ch is None:
            stats["skipped"] += 1
            continue
        try:
            res = await _res.RestrictionManager(ch).release_one(row)
        except Exception:
            logger.exception("qt2 watchdog release failed id=%s",
                             row.get("id"))
            stats["failed"] += 1
            continue
        if res.get("released"):
            stats["released"] += 1
        elif res.get("reason") == "conflict":
            stats["conflict"] += 1
        elif res.get("reason") == "member_left":
            stats["member_left"] += 1
        else:
            stats["failed"] += 1
    return stats


async def reconcile_automod_states(
        *, store: Any | None = None,
        resolve_channel: ChannelResolver | None = None,
        is_session_active: SessionActive | None = None,
        guard: _am.AutoModGuard | None = None,
        keep_rule_ids: dict[int, set[int]] | None = None,
) -> dict[str, int]:
    """Watchdog-часть 2: stale/creating/active правила + orphan sweep.

    ``is_session_active(session_id) -> bool`` сообщает, что сессия
    жива (preparing/question_open/cleanup/intermission/paused).
    ``keep_rule_ids`` — {guild_id: {rule_id}} правил, которые трогать
    нельзя (живая сессия); если None — вычисляется из active-строк
    живых сессий.
    """
    store = store or quiz_time_store
    guard = guard or _am.AutoModGuard(store=store)
    stats = {"deleted": 0, "pending": 0, "failed_intents": 0,
             "orphans": 0, "skipped": 0}

    def _active(sid: str) -> bool:
        if is_session_active is None:
            return False
        try:
            return bool(is_session_active(sid))
        except Exception:
            return False

    states = await store.active_automod_states()
    creating = await store.creating_automod_states(
        older_than_seconds=0)

    keep: dict[int, set[int]] = dict(keep_rule_ids or {})
    for st in states + creating:
        sid = str(st.get("session_id") or "")
        if _active(sid):
            rid = st.get("rule_id")
            if rid:
                keep.setdefault(int(st["guild_id"]), set()).add(
                    int(rid))

    # Creating-зависшие: сессия не жива + старше порога -> failed.
    for st in creating:
        sid = str(st.get("session_id") or "")
        if _active(sid):
            continue
        created = st.get("created_at")
        if created is not None:
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            if (datetime.now(UTC) - created).total_seconds() \
                    < _STALE_CREATING_SECONDS:
                continue
        await store.update_automod_state(int(st["id"]), status="failed")
        stats["failed_intents"] += 1

    # Active-строки мёртвых сессий -> delete.
    async with _am._RULE_LOCK:
        for st in states:
            sid = str(st.get("session_id") or "")
            if _active(sid):
                continue
            ch = await _resolve(resolve_channel, int(st["guild_id"]),
                                int(st["channel_id"]))
            res = await guard.delete_rule(st, ch)
            if res in {"deleted", "notfound"}:
                await store.update_automod_state(int(st["id"]),
                                                 status="deleted")
                stats["deleted"] += 1
            else:
                stats["pending"] += 1

    # Orphan sweep по имени: QuizTimeV2-* созданные ботом, которых нет
    # в ledger keep. Чужие правила (другой префикс/creator) не трогаем.
    guild_ids = set(keep) | {int(s["guild_id"]) for s in states + creating}
    for gid in guild_ids:
        guild = await _resolve_guild(gid, resolve_channel, states + creating)
        if guild is None:
            stats["skipped"] += 1
            continue
        try:
            rules = await guild.fetch_automod_rules()
        except Exception:
            logger.exception("qt2 automod rule list failed guild=%s", gid)
            stats["skipped"] += 1
            continue
        kept = keep.get(gid, set())
        bot_id = _bot_id(guild)
        if bot_id is None:
            # Владельца правил подтвердить нельзя — sweep пропускаем
            # целиком (fail safe: orphan останется, но чужие правила
            # гарантированно не пострадают).
            stats["skipped"] += 1
            continue
        for rule in rules or []:
            if not str(getattr(rule, "name", "")).startswith(
                    _am.RULE_PREFIX):
                continue
            if int(getattr(rule, "id", 0) or 0) in kept:
                continue
            creator = getattr(rule, "creator_id", None)
            if creator is not None and int(creator) != int(bot_id):
                continue  # чужое правило — не трогаем
            try:
                await rule.delete(reason="Quiz Time V2 orphan sweep")
                stats["orphans"] += 1
            except discord.NotFound:
                pass
            except Exception:
                logger.exception("qt2 orphan rule delete failed %s",
                                 getattr(rule, "id", "?"))
                stats["pending"] += 1
    return stats


async def _resolve_guild(guild_id: int,
                         resolve_channel: ChannelResolver | None,
                         states: list[dict[str, Any]]) -> Any | None:
    """Guild для guild_id: через любой известный канал гильдии."""
    for st in states:
        if int(st.get("guild_id") or 0) != int(guild_id):
            continue
        ch = await _resolve(resolve_channel, guild_id,
                            int(st["channel_id"]))
        guild = getattr(ch, "guild", None)
        if guild is not None:
            return guild
    return None


def _bot_id(guild: Any) -> int | None:
    """ID бота-владельца guild (``guild.me`` в discord.py)."""
    me = getattr(guild, "me", None)
    if me is not None and getattr(me, "id", None):
        return int(me.id)
    return None


async def restore_pending_slowmodes(
        *, store: Any | None = None,
        resolve_channel: ChannelResolver | None = None,
        guild_id: int | None = None) -> dict[str, int]:
    """Watchdog-часть 3: незавершённые slowmode-обязательства по ВСЕМ
    сессиям (terminal state не отменяет обязательство)."""
    store = store or quiz_time_store
    stats = {"restored": 0, "already": 0, "conflict": 0,
             "pending": 0, "none": 0, "skipped": 0}
    sessions = await store.sessions_with_slowmode_original(guild_id)
    for s in sessions:
        ch = await _resolve(resolve_channel, int(s["guild_id"]),
                            int(s["channel_id"]))
        if ch is None:
            stats["skipped"] += 1
            continue
        try:
            res = await _res.restore_session_slowmode(ch, s, store=store)
        except Exception:
            logger.exception("qt2 slowmode watchdog failed session=%s",
                             s.get("id"))
            res = "pending"
        stats[{"restored": "restored", "already": "already",
               "conflict": "conflict", "pending": "pending"}.get(
                   res, "none")] += 1
    return stats


async def watchdog_pass(*, store: Any | None = None,
                        resolve_channel: ChannelResolver | None = None,
                        is_session_active: SessionActive | None = None,
                        guard: _am.AutoModGuard | None = None,
                        guild_resolver: GuildResolver | None = None,
                        limit: int = 200) -> dict[str, Any]:
    """Один проход watchdog: restrictions + automod reconcile +
    slowmode. Каждая часть независима — ошибка одной не блокирует
    остальные; stats всегда возвращается."""
    store = store or quiz_time_store
    out: dict[str, Any] = {"ok": True}
    try:
        out["restrictions"] = await release_overdue_restrictions(
            store=store, resolve_channel=resolve_channel, limit=limit)
    except Exception:
        logger.exception("qt2 watchdog restrictions failed")
        out["restrictions"] = {"error": True}
    try:
        # guild_resolver если передан — предпочитаем его для sweep.
        rc = resolve_channel
        if guild_resolver is not None:
            from types import SimpleNamespace

            async def rc(gid, cid, _gr=guild_resolver):
                g = await _gr(gid)
                if g is None:
                    return None
                ch = None
                getter = getattr(g, "get_channel", None)
                if getter is not None:
                    try:
                        ch = getter(cid)
                    except Exception:
                        ch = None
                if ch is not None:
                    return ch
                # delete_rule нужен только channel.guild — отдаём
                # минимальный адаптер.
                return SimpleNamespace(guild=g, id=cid)
        out["automod"] = await reconcile_automod_states(
            store=store, resolve_channel=rc,
            is_session_active=is_session_active, guard=guard)
    except Exception:
        logger.exception("qt2 watchdog automod failed")
        out["automod"] = {"error": True}
    try:
        out["slowmode"] = await restore_pending_slowmodes(
            store=store, resolve_channel=resolve_channel)
    except Exception:
        logger.exception("qt2 watchdog slowmode failed")
        out["slowmode"] = {"error": True}
    return out


async def emergency_unlock(guild_id: int, channel: Any | None, *,
                           store: Any | None = None,
                           guard: _am.AutoModGuard | None = None,
                           resolve_channel: ChannelResolver | None = None
                           ) -> dict[str, Any]:
    """Принудительная разблокировка гильдии: снять все игровые
    ограничения V1/V2-ledger'а этой гильдии.

    - restrictions: все pending_release строки гильдии на этом канале;
    - automod: все active/creating состояния гильдии + orphan sweep
      QuizTimeV2-* этого guild (keep=∅ — сессии считаются мёртвыми);
    - slowmode: все обязательства гильдии.
    Возвращает stats; pending>0 — часть не подтверждена, повторить.
    """
    store = store or quiz_time_store
    guard = guard or _am.AutoModGuard(store=store)
    stats: dict[str, Any] = {"ok": True}

    # Restrictions
    try:
        rows = [r for r in await store.pending_release_restrictions()
                if int(r["guild_id"]) == int(guild_id)]
        released = failed = 0
        if channel is not None:
            mgr = _res.RestrictionManager(channel)
            for row in rows:
                if int(row["channel_id"]) != int(channel.id):
                    continue
                try:
                    res = await mgr.release_one(row)
                    if res.get("released") or res.get("reason") in {
                            "already_done", "already_gone", "member_left",
                            "channel_deleted"}:
                        released += 1
                    else:
                        failed += 1
                except Exception:
                    failed += 1
        stats["restrictions"] = {"released": released, "failed": failed,
                                 "total": len(rows)}
        if failed:
            stats["ok"] = False
    except Exception:
        logger.exception("qt2 emergency restrictions failed")
        stats["restrictions"] = {"error": True}
        stats["ok"] = False

    # AutoMod states гильдии
    try:
        states = await store.active_automod_states(guild_id)
        states += await store.creating_automod_states(
            older_than_seconds=0, guild_id=guild_id)
        pending = 0
        async with _am._RULE_LOCK:
            for st in states:
                ch = channel if channel is not None and \
                    int(st["channel_id"]) == int(channel.id) else \
                    await _resolve(resolve_channel, guild_id,
                                   int(st["channel_id"]))
                res = await guard.delete_rule(st, ch)
                if res in {"deleted", "notfound"}:
                    await store.update_automod_state(int(st["id"]),
                                                     status="deleted")
                else:
                    pending += 1
        stats["automod"] = {"states": len(states), "pending": pending}
        if pending:
            stats["ok"] = False
    except Exception:
        logger.exception("qt2 emergency automod failed")
        stats["automod"] = {"error": True}
        stats["ok"] = False

    # Slowmode гильдии
    try:
        stats["slowmode"] = await restore_pending_slowmodes(
            store=store, resolve_channel=resolve_channel,
            guild_id=guild_id)
        if stats["slowmode"].get("pending") or \
                stats["slowmode"].get("skipped"):
            stats["ok"] = False
    except Exception:
        logger.exception("qt2 emergency slowmode failed")
        stats["slowmode"] = {"error": True}
        stats["ok"] = False
    return stats
