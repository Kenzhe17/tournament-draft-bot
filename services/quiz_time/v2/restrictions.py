# ruff: noqa: BLE001
"""Quiz Time V2 — игровые ограничения канала (chat restrictions).

Семантика V1 сохранена и переиспользована через
``services.quiz_time.restrictions`` (per-member lock, fresh channel
overwrites, ledger quiz_restrictions, conflict detection), но API
адаптирован под V2-раунды:

- после принятого ответа игрок получает индивидуальный
  ``send_messages=False`` overwrite ТОЛЬКО в игровом канале до конца
  вопроса — НЕ server timeout и НЕ смена ролей (эти API здесь не
  используются вообще);
- slowmode: обязательство восстановления пишется в ledger ДО
  изменения канала (durable intents), подтверждённое восстановление —
  барьер перед intermission;
- mute-ошибка никогда не «молчаливый успех»: apply возвращает
  ``{"ok": False, "reason": ...}``, obligation остаётся в ledger;
- cleanup снимает ТОЛЬКО собственные ограничения сессии/раунда;
  чужие overwrite и slowmode модераторов не перезаписываются.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import discord

from services.quiz_time import restrictions as _v1
from storage.quiz_time_store import quiz_time_store

logger = logging.getLogger(__name__)

# Per-session сериализация cleanup barrier: одновременные вызовы
# (deadline + cancel + watchdog) не должны перемежать release/delete/
# restore так, чтобы поздний шаг откатил уже подтверждённое
# восстановление.
_CLEANUP_LOCKS: dict[str, asyncio.Lock] = {}

# Общая блокировка на КАНАЛ для open/restore/watchdog slowmode и
# restriction-release: snapshot->edit->verify не должны перемежать
# с параллельным restore другого обязательства (P0.3).
_CHANNEL_LOCKS: dict[int, asyncio.Lock] = {}


def _cleanup_lock(session_id: str) -> asyncio.Lock:
    return _CLEANUP_LOCKS.setdefault(session_id, asyncio.Lock())


def channel_lock(channel_id: int) -> asyncio.Lock:
    """Общая per-channel asyncio.Lock для slowmode/restriction
    операций (open, restore, watchdog, emergency)."""
    return _CHANNEL_LOCKS.setdefault(int(channel_id), asyncio.Lock())


async def fresh_channel(channel: Any) -> Any:
    """Свежий fetch канала перед snapshot/edit/restore (P0.3):
    cached-объект может нести устаревшие overwrites/slowmode.
    При недоступности API — возвращаем переданный объект
    (fail-операции ниже всё равно проверят результат)."""
    guild = getattr(channel, "guild", None)
    cid = getattr(channel, "id", None)
    fetch = getattr(guild, "fetch_channel", None)
    if fetch is None or cid is None:
        return channel
    try:
        fresh = await fetch(int(cid))
        return fresh if fresh is not None else channel
    except Exception:
        return channel

# Публичный seam для Agent 04: менеджер overwrite'ов — тот же класс,
# что в V1 (ledger, per-member lock, conflict-safe release).
RestrictionManager = _v1.RestrictionManager

ChannelResolver = Callable[[int, int], Awaitable[Any]]


async def apply_answer_restriction(
        channel: Any, *, guild_id: int, user_id: int,
        session_id: str, round_id: str,
        release_after: datetime | float | None) -> dict[str, Any]:
    """Поставить send_messages=False одному игроку до конца вопроса.

    Никогда не бросает: любая ошибка — ``{"ok": False, "reason"}``,
    недоapply не считается успехом (mute_error не молчаливый).
    """
    if release_after is None:
        return {"ok": False, "reason": "no_deadline"}
    if isinstance(release_after, (int, float)):
        release_after = datetime.fromtimestamp(float(release_after),
                                               tz=UTC)
    elif isinstance(release_after, datetime) \
            and release_after.tzinfo is None:
        release_after = release_after.replace(tzinfo=UTC)
    if not isinstance(release_after, datetime):
        return {"ok": False, "reason": "bad_deadline"}
    try:
        mgr = RestrictionManager(channel)
        res = await mgr.apply(
            guild_id=guild_id, user_id=user_id, session_id=session_id,
            round_id=round_id, release_after=release_after)
        # Поздний apply (дедлайн прошёл во время HTTP) — снимаем
        # ТОЛЬКО собственное ограничение (P0.8): release_all по
        # round_id задел бы ограничения других игроков раунда.
        if res.get("ok") and release_after <= datetime.now(UTC):
            try:
                await mgr.release_one({
                    "id": res.get("restriction_id"),
                    "user_id": user_id})
            except Exception:
                logger.exception("qt2 late restriction release failed")
            res["released_late"] = True
        return res
    except Exception as e:
        logger.exception("qt2 restriction apply crashed user=%s",
                         user_id)
        return {"ok": False, "reason": f"crash:{type(e).__name__}"}


async def open_question_channel(channel: Any, *, session_id: str,
                                store: Any | None = None
                                ) -> dict[str, Any]:
    """Подготовить канал к вопросу: durable slowmode-обязательство,
    затем slowmode=0.

    Обязательство (исходный slowmode) пишется в БД ДО edit — рестарт
    между записью и edit не оставляет канал с slowmode=0 навсегда.
    """
    store = store or quiz_time_store
    original = int(getattr(channel, "slowmode_delay", 0) or 0)
    try:
        session = await store.get_session(session_id)
    except Exception:
        session = None
    if session is not None and session.get("slowmode_original") is None:
        try:
            await store.update_session(
                session_id, slowmode_original=original)
        except Exception:
            logger.exception("qt2 slowmode obligation persist failed "
                             "session=%s", session_id)
            return {"ok": False, "reason": "obligation_persist_failed"}
    elif session is None:
        return {"ok": False, "reason": "session_not_found"}
    if original != 0:
        try:
            await channel.edit(slowmode_delay=0,
                               reason="Quiz Time V2 question open")
        except Exception as e:
            logger.exception("qt2 slowmode zero failed channel=%s",
                             getattr(channel, "id", "?"))
            return {"ok": False,
                    "reason": f"slowmode_failed:{type(e).__name__}"}
    return {"ok": True, "slowmode_original": original}


async def restore_session_slowmode(channel: Any, session: dict[str, Any],
                                   *, store: Any | None = None) -> str:
    """Подтверждённое восстановление slowmode с conflict-awareness.

    "none" — обязательства не было; "restored" — slowmode возвращён
    и флаг очищен; "already" — канал уже в исходном состоянии, флаг
    очищен; "conflict" — модератор изменил slowmode после нас, чужое
    значение НЕ перезаписываем, флаг закрываем с warning;
    "pending" — временная ошибка API, обязательство сохраняется
    (intermission запускать нельзя).
    """
    store = store or quiz_time_store
    orig = session.get("slowmode_original") if session else None
    if orig is None:
        return "none"
    orig = int(orig)
    cid = int(getattr(channel, "id", 0) or 0)
    async with channel_lock(cid):
        ch = await fresh_channel(channel)
        cur = int(getattr(ch, "slowmode_delay", 0) or 0)
        sid = str(session["id"])

        async def _cas_clear() -> None:
            """Очистить obligation только если в ledger всё ещё наше
            значение — stale snapshot не затирает более свежее
            обязательство (P0.3)."""
            try:
                fresh = await store.get_session(sid)
                if fresh is not None and \
                        fresh.get("slowmode_original") == orig:
                    await store.update_session(
                        sid, slowmode_original=None)
            except Exception:
                logger.exception("qt2 slowmode CAS clear failed %s", sid)

        if cur == orig:
            await _cas_clear()
            return "already"
        if cur != 0:
            # Модератор выставил свой slowmode — не перезаписываем.
            logger.warning("qt2 slowmode conflict session=%s current=%s "
                           "original=%s", sid, cur, orig)
            await _cas_clear()
            return "conflict"
        try:
            await ch.edit(slowmode_delay=orig,
                          reason="Quiz Time V2 restore")
        except Exception:
            logger.exception("qt2 slowmode restore failed channel=%s",
                             cid)
            return "pending"
        # Подтверждение фактического восстановления свежим fetch —
        # без него обязательство НЕ закрываем.
        try:
            verify = await fresh_channel(ch)
            actual = getattr(verify, "slowmode_delay", None)
            actual = -1 if actual is None else int(actual)
        except Exception:
            actual = -1
        if actual != orig:
            logger.warning("qt2 slowmode restore unverified session=%s "
                           "expected=%s actual=%s", sid, orig, actual)
            return "pending"
        await _cas_clear()
        return "restored"


async def cleanup_round_state(
        *, channel: Any, session_id: str, round_id: str | None,
        guild_id: int, store: Any | None = None,
        automod_guard: Any | None = None,
        automod_states: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Cleanup barrier конца вопроса/отмены.

    Снимает ТОЛЬКО собственные обязательства сессии: индивидуальные
    overwrite (release_all по session_id+round_id), AutoMod-правила
    (active+creating), slowmode. ``ok=False`` — хотя бы одно
    восстановление не подтверждено; caller НЕ должен писать «чат
    открыт» и запускать следующий вопрос. Обязательства остаются в
    ledger для watchdog/emergency_unlock.
    """
    store = store or quiz_time_store
    async with _cleanup_lock(session_id):
        return await _cleanup_round_state_locked(
            channel=channel, session_id=session_id, round_id=round_id,
            guild_id=guild_id, store=store, automod_guard=automod_guard,
            automod_states=automod_states)


async def _cleanup_round_state_locked(
        *, channel: Any, session_id: str, round_id: str | None,
        guild_id: int, store: Any, automod_guard: Any | None,
        automod_states: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    stats: dict[str, Any] = {"ok": True, "restrictions_failed": 0,
                             "automod_pending": 0,
                             "slowmode_pending": False}
    if channel is None:
        stats["ok"] = False
        stats["channel_missing"] = True
        return stats

    # 1) Индивидуальные overwrite — только записи этой сессии/раунда.
    try:
        mgr = RestrictionManager(channel)
        rel = await mgr.release_all(session_id=session_id,
                                    round_id=round_id)
        stats["restrictions"] = rel
        if rel.get("failed"):
            stats["restrictions_failed"] = rel["failed"]
            stats["ok"] = False
    except Exception:
        logger.exception("qt2 restriction cleanup failed")
        stats["restrictions_failed"] = -1
        stats["ok"] = False

    # 2) AutoMod-правила сессии (active + creating).
    try:
        if automod_guard is None:
            from services.quiz_time.v2.automod import AutoModGuard
            automod_guard = AutoModGuard(store=store)
        if automod_states is None:
            del_stats = await automod_guard.delete_session_rules(
                session_id, channel)
        else:
            # Точечная очистка по заранее получённым строкам (например,
            # уже загруженным runtime'ом) — тот же путь статусов.
            del_stats = {"deleted": 0, "pending": 0, "errors": 0}
            from services.quiz_time.v2 import automod as _am
            async with _am._RULE_LOCK:
                for st in automod_states:
                    res = await automod_guard.delete_rule(st, channel)
                    if res in {"deleted", "notfound"}:
                        await store.update_automod_state(
                            int(st["id"]), status="deleted")
                        del_stats["deleted"] += 1
                    else:
                        del_stats["pending"] += 1
                        del_stats["errors"] += 1
        stats["automod"] = del_stats
        if del_stats.get("pending") or del_stats.get("errors"):
            stats["automod_pending"] = del_stats.get("pending", 0) \
                + del_stats.get("errors", 0)
            stats["ok"] = False
    except Exception:
        logger.exception("qt2 automod cleanup failed")
        stats["automod_pending"] = -1
        stats["ok"] = False

    # 3) Slowmode — только после подтверждённого восстановления.
    try:
        session = await store.get_session(session_id)
        res = await restore_session_slowmode(channel, session, store=store)
        stats["slowmode"] = res
        if res == "pending":
            stats["slowmode_pending"] = True
            stats["ok"] = False
    except Exception:
        logger.exception("qt2 slowmode cleanup failed")
        stats["slowmode_pending"] = True
        stats["ok"] = False
    return stats


class QuizChannelControl:
    """ChannelControl-seam для session engine (Agent 04): slowmode
    на уровне канала/группы.

    ``slowmode_zero`` — durable intent (исходное значение в ledger)
    ДО edit; возвращает оригинал или None при сбое (engine тогда
    пропускает группу — fail closed). ``restore_slowmode`` —
    conflict-aware: slowmode модератора не перезаписываем.
    """

    def __init__(self, *, session_id: str,
                 resolve_channel: ChannelResolver,
                 store: Any | None = None) -> None:
        self.session_id = session_id
        self.resolve_channel = resolve_channel
        self.store = store or quiz_time_store
        self._guild_id: int | None = None
        self._channel_id: int | None = None

    def bind(self, guild_id: int, channel_id: int) -> None:
        self._guild_id = int(guild_id)
        self._channel_id = int(channel_id)

    async def _channel(self) -> Any | None:
        if self._guild_id is None or self._channel_id is None:
            return None
        try:
            return await self.resolve_channel(self._guild_id,
                                              self._channel_id)
        except Exception:
            return None

    async def slowmode_zero(self) -> int | None:
        ch = await self._channel()
        if ch is None:
            return None
        cid = int(getattr(ch, "id", 0) or 0)
        async with channel_lock(cid):
            ch = await fresh_channel(ch)
            try:
                session = await self.store.get_session(self.session_id)
            except Exception:
                session = None
            if session is None:
                # Нет durable-intent места — fail closed (engine
                # пропустит группу, а не оставит slowmode=0 без
                # обязательства).
                return None
            original = int(getattr(ch, "slowmode_delay", 0) or 0)
            if session.get("slowmode_original") is None:
                try:
                    await self.store.update_session(
                        self.session_id, slowmode_original=original)
                except Exception:
                    logger.exception(
                        "qt2 slowmode obligation persist failed")
                    return None
            if original != 0:
                try:
                    await ch.edit(slowmode_delay=0,
                                  reason="Quiz Time V2 question open")
                except Exception:
                    logger.exception("qt2 slowmode zero failed")
                    return None
            # Подтверждение факта: slowmode реально 0 на свежем fetch.
            try:
                verify = await fresh_channel(ch)
                actual = getattr(verify, "slowmode_delay", None)
                actual = -1 if actual is None else int(actual)
            except Exception:
                actual = -1
            if actual != 0:
                logger.warning("qt2 slowmode zero unverified ch=%s "
                               "actual=%s", cid, actual)
                return None
            return original

    async def apply_session_permissions(self) -> bool:
        """Session-level channel permission restrictions
        (threads/voice) — durable snapshot в quiz_sessions
        .channel_overwrites ДО edit. False — caller обязан
        abort startup (fail closed)."""
        from services.quiz_time.v2 import channel_perms as _cp
        ch = await self._channel()
        if ch is None:
            return False
        res = await _cp.apply_session_permissions(
            ch, session_id=self.session_id, store=self.store)
        return bool(res.get("ok"))

    async def reconcile_session_permissions(self) -> bool:
        """Periodic in-session drift check: admin может добавить
        granting overwrite или снять deny mid-session — restrictions
        обязаны держаться до конца сессии. True — clean/reapplied
        или обязательства нет; False — transient API failure
        (следующий pass повторит)."""
        from services.quiz_time.v2 import channel_perms as _cp
        ch = await self._channel()
        if ch is None:
            return False
        try:
            session = await self.store.get_session(self.session_id)
        except Exception:
            session = None
        if session is None or not session.get("channel_overwrites"):
            return True
        res = await _cp.reconcile_session_permissions(
            ch, session_id=self.session_id, store=self.store)
        return bool(res.get("ok"))

    async def restore_session_permissions(self) -> bool:
        """Восстановить overwrites по snapshot (conflict-aware,
        admin-изменения сохраняются). True — подтверждено или
        обязательства не было."""
        from services.quiz_time.v2 import channel_perms as _cp
        ch = await self._channel()
        if ch is None:
            return False
        try:
            session = await self.store.get_session(self.session_id)
        except Exception:
            session = None
        if session is None or not session.get("channel_overwrites"):
            return True
        res = await _cp.restore_session_permissions(
            ch, session, store=self.store)
        return res in {"restored", "already", "none"}

    async def restore_slowmode(self, original: int | None) -> bool:
        if original is None:
            return False
        ch = await self._channel()
        if ch is None:
            return False
        cid = int(getattr(ch, "id", 0) or 0)
        async with channel_lock(cid):
            ch = await fresh_channel(ch)
            cur = int(getattr(ch, "slowmode_delay", 0) or 0)
            orig = int(original)
            if cur == orig:
                return True
            if cur != 0:
                # Модератор изменил slowmode — не перезаписываем, но
                # обязательство закрываем (engine сам очистит флаг).
                logger.warning("qt2 slowmode conflict session=%s "
                               "current=%s original=%s",
                               self.session_id, cur, orig)
                return True
            try:
                await ch.edit(slowmode_delay=orig,
                              reason="Quiz Time V2 restore")
            except Exception:
                logger.exception("qt2 slowmode restore failed")
                return False
            # Фактическое подтверждение свежим fetch (P0.3).
            try:
                verify = await fresh_channel(ch)
                actual = getattr(verify, "slowmode_delay", None)
                actual = -1 if actual is None else int(actual)
            except Exception:
                actual = -1
            if actual != orig:
                logger.warning("qt2 slowmode restore unverified "
                               "session=%s expected=%s actual=%s",
                               self.session_id, orig, actual)
                return False
            return True


async def resolve_game_channel(resolve_channel: ChannelResolver,
                               guild_id: int, channel_id: int) -> Any | None:
    """Толерантный resolver канала для cleanup/watchdog: NotFound,
    Forbidden, timeout, любой сбой -> None (обязательства сохраняются,
    не «успех»)."""
    try:
        ch = await resolve_channel(guild_id, channel_id)
    except Exception:
        return None
    if isinstance(ch, (discord.TextChannel, discord.Thread)):
        return ch
    return ch
