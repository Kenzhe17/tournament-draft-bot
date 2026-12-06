# ruff: noqa: BLE001, S110
"""Quiz Time V2 — guard recovery: watchdog, emergency unlock, orphan sweep.

Бывший ``recovery.py`` Agent 05 — переименован в ``guard_recovery.py``
(имя ``recovery.py`` закреплено за Agent 06: reimport/publish
orchestration). См. docs/QUIZ_TIME_V2_CONTRACT.md §ownership.

Переносит контур V1 (cogs/quiz_time._watchdog_loop / _emergency_cleanup)
на уровень сервиса с инъекцией зависимостей — движок (Agent 04) передаёт
resolver'ы каналов/гильдий и callback живости сессии, store по умолчанию
— общий ``quiz_time_store`` (ledger-таблицы общие с V1, что намеренно:
обязательства V1 и V2 восстанавливаются одним watchdog).

Инварианты:
- удаляются ТОЛЬКО правила ``QuizTimeV2-*``, созданные этим ботом
  (creator_id + name prefix + trigger attributes), и только
  ledger-строки quiz_automod_state;
- чужие moderation rules, overwrite и slowmode не трогаем;
- неподтверждённое восстановление — не «успех»: строки остаются в
  ledger, stats отражают pending, ``ok`` агрегируется из этапов;
- slowmode живого открытого раунда НЕ восстанавливается (P0.3);
- неоднозначный create-outcome ('creating') — recovery obligation,
  а не terminal failed: сначала adopt по точной identity (P0.5).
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
StopSession = Callable[[str], Awaitable[Any]]

_STALE_CREATING_SECONDS = 600

# Состояния сессии, при которых slowmode=0 — НАМЕРЕННЫЙ (вопрос
# открыт/закрывается/cleanup): watchdog не должен его «восстанавливать»
# посреди раунда (P0.3). Терминальные и межраундовые состояния —
# обязательство реально ждёт восстановления.
_LIVE_ROUND_STATES = frozenset(
    {"question_open", "question_closing", "cleanup"})
_TERMINAL_STATES = frozenset({"finished", "cancelled", "failed"})


async def _resolve(resolve_channel: ChannelResolver | None,
                   guild_id: int, channel_id: int) -> Any | None:
    if resolve_channel is None:
        return None
    try:
        return await resolve_channel(guild_id, channel_id)
    except Exception:
        return None


def _session_live_round(session: dict[str, Any] | None) -> bool:
    """True — сессия в состоянии открытого/закрывающегося вопроса:
    slowmode=0 легитимен, восстанавливать нельзя."""
    if not session:
        return False
    return str(session.get("state") or "") in _LIVE_ROUND_STATES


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


async def _fresh_state(store: Any, st: dict[str, Any]
                       ) -> dict[str, Any] | None:
    """Свежая ledger-строка по id (stale snapshot не основание для
    delete — P0.5)."""
    try:
        rows = await store.automod_states_for_session(
            str(st.get("session_id") or ""), ("active", "creating"))
    except Exception:
        return None
    for r in rows:
        if int(r.get("id") or 0) == int(st.get("id") or 0):
            return r
    return None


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

    'creating'-строки: НЕ terminal failed — это recovery obligation.
    Сначала adopt по точной identity (name+creator+trigger patterns);
    adopt удался -> правило становится обычной active-строкой и
    обрабатывается дальше; нет -> только тогда failed.
    """
    store = store or quiz_time_store
    guard = guard or _am.AutoModGuard(store=store)
    stats = {"deleted": 0, "pending": 0, "failed_intents": 0,
             "adopted": 0, "orphans": 0, "skipped": 0}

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

    # Creating-зависшие у МЁРТВЫХ сессий: adopt -> active; нет
    # identity -> failed (обязательство исчерпано, правила нет).
    for st in list(creating):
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
        ch = await _resolve(resolve_channel, int(st["guild_id"]),
                            int(st["channel_id"]))
        guild = getattr(ch, "guild", None) if ch is not None else None
        adopted = None
        if guild is not None:
            pats = st.get("patterns") or []
            if isinstance(pats, str):
                import json as _json
                try:
                    pats = _json.loads(pats)
                except Exception:
                    pats = []
            cov = _am.AnswerCoverageV2(
                patterns=list(pats or []),
                contract_version=str(st.get("contract_version") or ""))
            try:
                adopted = await guard.adopt_orphaned_rule(
                    guild=guild, channel=ch, coverage=cov,
                    session_id=sid,
                    round_id=str(st.get("round_id") or ""),
                    generation=int(st.get("generation") or 0),
                    state=st)
            except Exception:
                logger.exception("qt2 adopt failed state=%s", st.get("id"))
        if adopted:
            stats["adopted"] += 1
            # Усыновлённое правило мёртвой сессии удаляем как active.
            st = dict(st)
            st["rule_id"] = adopted["rule_id"]
            st["status"] = "active"
            res = await guard.delete_rule(st, ch)
            if res in {"deleted", "notfound"}:
                await store.update_automod_state(int(st["id"]),
                                                 status="deleted")
                stats["deleted"] += 1
            else:
                stats["pending"] += 1
            continue
        await store.update_automod_state(int(st["id"]), status="failed")
        stats["failed_intents"] += 1

    # Active-строки мёртвых сессий -> delete (fresh state под lock).
    async with _am._RULE_LOCK:
        for st in states:
            sid = str(st.get("session_id") or "")
            if _active(sid):
                continue
            fresh = await _fresh_state(store, st)
            if fresh is None or fresh.get("status") != "active" \
                    or not state_matches_fresh(fresh, st):
                # Stale snapshot / уже обработано — не трогаем.
                stats["skipped"] += 1
                continue
            ch = await _resolve(resolve_channel, int(st["guild_id"]),
                                int(st["channel_id"]))
            res = await guard.delete_rule(fresh, ch)
            if res in {"deleted", "notfound"}:
                await store.update_automod_state(int(st["id"]),
                                                 status="deleted")
                stats["deleted"] += 1
            elif res == "foreign":
                # Правило не наше — state помечаем отдельно, не
                # deleted и не pending-удаление.
                await store.update_automod_state(int(st["id"]),
                                                 status="foreign")
                stats["skipped"] += 1
            else:
                stats["pending"] += 1

    # Orphan sweep по имени+attributes: QuizTimeV2-* созданные ботом,
    # которых нет в ledger keep. Чужие правила не трогаем.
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
            # целиком (fail safe).
            stats["skipped"] += 1
            continue
        async with _am._RULE_LOCK:
            for rule in rules or []:
                if not _orphan_rule_candidate(rule, bot_id):
                    continue
                if int(getattr(rule, "id", 0) or 0) in kept:
                    continue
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


def state_matches_fresh(fresh: dict[str, Any],
                        snapshot: dict[str, Any]) -> bool:
    """Generation/round fencing между stale snapshot и fresh state."""
    for k in ("session_id", "round_id", "generation", "rule_id"):
        if str(fresh.get(k) or "") != str(snapshot.get(k) or ""):
            return False
    return True


def _orphan_rule_candidate(rule: Any, bot_id: int) -> bool:
    """Строгая идентификация orphan-правила для sweep: наш префикс,
    наш creator, keyword-trigger, message_send event. Чужие правила
    (другой модуль/админ) не трогаем."""
    name = str(getattr(rule, "name", "") or "")
    if not name.startswith(_am.RULE_PREFIX):
        return False
    creator = getattr(rule, "creator_id", None)
    if creator is not None and int(creator) != int(bot_id):
        return False
    trig = getattr(rule, "trigger", None)
    rtype = getattr(trig, "type", None)
    if rtype is not None and getattr(rtype, "value", rtype) != \
            discord.AutoModRuleTriggerType.keyword.value:
        return False
    etype = getattr(rule, "event_type", None)
    return not (etype is not None
                and getattr(etype, "value", etype)
                != discord.AutoModRuleEventType.message_send.value)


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
        guild_id: int | None = None,
        is_session_active: SessionActive | None = None,
) -> dict[str, int]:
    """Watchdog-часть 3: незавершённые slowmode-обязательства.

    P0.3: slowmode ЖИВОГО открытого раунда не восстанавливается —
    проверяется актуальный lifecycle state сессии свежим get_session
    (state in {question_open, question_closing, cleanup} -> skip).
    ``is_session_active`` — дополнительный callback живости (engine
    runtime), если передан — побеждает state-check.
    """
    store = store or quiz_time_store
    stats = {"restored": 0, "already": 0, "conflict": 0,
             "pending": 0, "none": 0, "skipped": 0, "skipped_live": 0}
    sessions = await store.sessions_with_slowmode_original(guild_id)
    for s in sessions:
        sid = str(s.get("id") or "")
        # Актуальный lifecycle: свежая сессия, не stale snapshot.
        try:
            fresh = await store.get_session(sid)
        except Exception:
            fresh = None
        live = fresh if fresh is not None else s
        if is_session_active is not None:
            try:
                if is_session_active(sid):
                    stats["skipped_live"] += 1
                    continue
            except Exception:
                pass
        if _session_live_round(live):
            stats["skipped_live"] += 1
            continue
        ch = await _resolve(resolve_channel, int(s["guild_id"]),
                            int(s["channel_id"]))
        if ch is None:
            stats["skipped"] += 1
            continue
        try:
            res = await _res.restore_session_slowmode(ch, live, store=store)
        except Exception:
            logger.exception("qt2 slowmode watchdog failed session=%s",
                             sid)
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
    остальные; ``ok`` агрегируется из результатов этапов: любой
    pending/error/failed -> ok=False."""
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
            store=store, resolve_channel=resolve_channel,
            is_session_active=is_session_active)
    except Exception:
        logger.exception("qt2 watchdog slowmode failed")
        out["slowmode"] = {"error": True}
    # Агрегация: skipped_live — легитимный пропуск, не ошибка;
    # skipped (unresolved) — обязательство живо -> не «успех».
    for stage in ("restrictions", "automod", "slowmode"):
        st = out.get(stage)
        if st is None:
            out["ok"] = False
            continue
        if not isinstance(st, dict) or st.get("error"):
            out["ok"] = False
            continue
        bad = False
        for k in ("pending", "failed", "skipped"):
            if int(st.get(k) or 0) > 0:
                bad = True
        # restrictions: failed>0 — неуспех.
        if stage == "restrictions" and int(st.get("failed") or 0) > 0:
            bad = True
        # slowmode: pending/conflict — обязательство не закрыто.
        if stage == "slowmode" and (
                int(st.get("pending") or 0) > 0
                or int(st.get("skipped") or 0) > 0):
            bad = True
        if bad:
            out["ok"] = False
    return out


async def emergency_unlock(guild_id: int,
                           resolve_channel: ChannelResolver | None = None,
                           *,
                           store: Any | None = None,
                           guard: _am.AutoModGuard | None = None,
                           stop_session: StopSession | None = None,
                           is_session_active: SessionActive | None = None,
                           ) -> dict[str, Any]:
    """Принудительная разблокировка гильдии (P0.6).

    - Останавливает активные игры гильдии через ``stop_session``
      (если передан) ДО cleanup — in-flight apply не должен
      пережить принудительное снятие;
    - обрабатывает ВСЕ игровые каналы гильдии из ledger
      (automod states + restrictions + slowmode sessions), а не
      один переданный канал;
    - unresolved channel / pending restrictions / ошибки -> ok=False;
    - restrictions чужих гильдий не трогаем (filter по guild_id);
    - orphan reconciliation по строгой identity (name+creator+
      attributes);
    - два прохода restrictions: поздний in-flight apply, завершившийся
      между проходами, тоже снимается.
    """
    store = store or quiz_time_store
    guard = guard or _am.AutoModGuard(store=store)
    gid = int(guild_id)
    stats: dict[str, Any] = {"ok": True}

    # 0) Остановить активные сессии гильдии — до любого cleanup.
    stopped: list[str] = []
    try:
        active = await store.active_session_for_guild(gid)
        if active is not None and stop_session is not None:
            sid = str(active.get("id") or "")
            try:
                await stop_session(sid)
                stopped.append(sid)
            except Exception:
                logger.exception("qt2 emergency stop_session failed %s",
                                 sid)
                stats["ok"] = False
        elif active is not None and is_session_active is not None:
            try:
                if is_session_active(str(active.get("id") or "")):
                    # Нет stop callback — как минимум помечаем,
                    # что активная игра не остановлена.
                    stats.setdefault("warnings", []).append(
                        "active_session_not_stopped")
            except Exception:
                pass
    except Exception:
        logger.exception("qt2 emergency session lookup failed")
        stats["ok"] = False
    stats["stopped_sessions"] = stopped

    # Собрать все channel_id гильдии из ledger.
    channel_ids: set[int] = set()
    try:
        for st in await store.active_automod_states(gid):
            channel_ids.add(int(st["channel_id"]))
        for st in await store.creating_automod_states(
                older_than_seconds=0, guild_id=gid):
            channel_ids.add(int(st["channel_id"]))
        for r in await store.pending_release_restrictions():
            if int(r.get("guild_id") or 0) == gid:
                channel_ids.add(int(r["channel_id"]))
        for s in await store.sessions_with_slowmode_original(gid):
            channel_ids.add(int(s["channel_id"]))
    except Exception:
        logger.exception("qt2 emergency channel discovery failed")
        stats["ok"] = False

    # 1) Restrictions — два прохода (in-flight apply может завершиться
    # между ними); только строки ЭТОЙ гильдии.
    rel_stats = {"released": 0, "conflict": 0, "failed": 0,
                 "member_left": 0, "skipped": 0, "unresolved": 0}
    try:
        for _pass in range(2):
            rows = [r for r in
                    await store.pending_release_restrictions()
                    if int(r.get("guild_id") or 0) == gid]
            if not rows:
                break
            progressed = False
            for row in rows:
                cid = int(row["channel_id"])
                ch = await _resolve(resolve_channel, gid, cid)
                if ch is None:
                    rel_stats["unresolved"] += 1
                    continue
                try:
                    res = await _res.RestrictionManager(ch).release_one(
                        row)
                except Exception:
                    logger.exception("qt2 emergency release failed id=%s",
                                     row.get("id"))
                    rel_stats["failed"] += 1
                    continue
                if res.get("released"):
                    rel_stats["released"] += 1
                    progressed = True
                elif res.get("reason") in {"conflict", "member_left"}:
                    rel_stats[res["reason"]] += 1
                    progressed = True
                elif res.get("reason") in {"channel_deleted",
                                           "already_done",
                                           "already_gone"}:
                    rel_stats["released"] += 1
                    progressed = True
                else:
                    rel_stats["failed"] += 1
            if not progressed:
                break
        stats["restrictions"] = rel_stats
        if rel_stats["failed"] or rel_stats["unresolved"]:
            stats["ok"] = False
    except Exception:
        logger.exception("qt2 emergency restrictions failed")
        stats["restrictions"] = {"error": True}
        stats["ok"] = False

    # 2) AutoMod states гильдии — по всем её каналам; orphan sweep
    #    только QuizTimeV2-* с подтверждённым owner+attributes.
    try:
        states = await store.active_automod_states(gid)
        states += await store.creating_automod_states(
            older_than_seconds=0, guild_id=gid)
        pending = 0
        deleted = 0
        async with _am._RULE_LOCK:
            for st in states:
                ch = await _resolve(resolve_channel, gid,
                                    int(st["channel_id"]))
                # Fresh state — stale snapshot не удаляет active rule.
                fresh = await _fresh_state(store, st)
                if fresh is None:
                    continue
                res = await guard.delete_rule(fresh, ch)
                if res in {"deleted", "notfound"}:
                    await store.update_automod_state(int(st["id"]),
                                                     status="deleted")
                    deleted += 1
                elif res == "foreign":
                    await store.update_automod_state(int(st["id"]),
                                                     status="foreign")
                else:
                    pending += 1
        stats["automod"] = {"states": len(states), "deleted": deleted,
                            "pending": pending}
        if pending:
            stats["ok"] = False
        # Orphan sweep гильдии (keep=∅ — сессии остановлены).
        guild = await _resolve_guild(gid, resolve_channel, states)
        orphans = 0
        if guild is not None:
            try:
                rules = await guild.fetch_automod_rules()
            except Exception:
                rules = None
                stats["ok"] = False
            bot_id = _bot_id(guild)
            if bot_id is not None and rules is not None:
                async with _am._RULE_LOCK:
                    for rule in rules or []:
                        if not _orphan_rule_candidate(rule, bot_id):
                            continue
                        try:
                            await rule.delete(
                                reason="Quiz Time V2 emergency sweep")
                            orphans += 1
                        except discord.NotFound:
                            pass
                        except Exception:
                            logger.exception(
                                "qt2 emergency orphan delete failed %s",
                                getattr(rule, "id", "?"))
                            stats["ok"] = False
        stats["orphans"] = orphans
    except Exception:
        logger.exception("qt2 emergency automod failed")
        stats["automod"] = {"error": True}
        stats["ok"] = False

    # 3) Slowmode — все обязательства гильдии; unresolved/pending ->
    #    ok=False. Живые раунды уже остановлены stop_session, но state
    #    в ledger может ещё не обновиться — restore_pending_slowmodes
    #    сам проверяет lifecycle.
    try:
        stats["slowmode"] = await restore_pending_slowmodes(
            store=store, resolve_channel=resolve_channel, guild_id=gid,
            is_session_active=is_session_active)
        sm = stats["slowmode"]
        if int(sm.get("pending") or 0) or int(sm.get("skipped") or 0):
            stats["ok"] = False
    except Exception:
        logger.exception("qt2 emergency slowmode failed")
        stats["slowmode"] = {"error": True}
        stats["ok"] = False

    # 4) Финальная проверка: не осталось ли pending-обязательств.
    try:
        remaining = [r for r in
                     await store.pending_release_restrictions()
                     if int(r.get("guild_id") or 0) == gid]
        if remaining:
            stats["ok"] = False
            stats["restrictions_remaining"] = len(remaining)
    except Exception:
        stats["ok"] = False
    return stats
