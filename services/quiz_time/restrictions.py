# ruff: noqa: BLE001, S110
"""Quiz Chat Control — permission overwrite ledger + slowmode helpers.

После правильного ответа обычного игрока ему ставится
``send_messages=False`` overwrite в игровом канале до конца вопроса.
Все операции идут через ``quiz_restrictions`` ledger: pending_apply →
active → pending_release → released|conflict. Снимаем ТОЛЬКО то, что
поставили мы; чужие изменения модераторов не перезаписываем.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

import discord

from storage.quiz_time_store import quiz_time_store

logger = logging.getLogger(__name__)

# Per-member serialization: apply/release/watchdog для одного
# (channel_id, user_id) не должны пересекаться — иначе поздний apply может
# перезаписать уже снятое ограничение или наоборот.
_MEMBER_LOCKS: dict[tuple[int, int], asyncio.Lock] = {}


def _member_lock(channel_id: int, user_id: int) -> asyncio.Lock:
    return _MEMBER_LOCKS.setdefault((channel_id, user_id), asyncio.Lock())


class RestrictionManager:
    """Apply/release per-user channel send restriction for one session."""

    def __init__(self, channel: discord.TextChannel | discord.Thread) -> None:
        self.channel = channel

    async def _fresh_channel(self
                             ) -> tuple[Any, str | None]:
        """Свежий канал через API (не cached overwrites).

        Возвращает (channel, None) или (None, reason):
        channel_not_found | forbidden | http | error | timeout.
        """
        try:
            ch = await self.channel.guild.fetch_channel(self.channel.id)
            return ch, None
        except discord.NotFound:
            return None, "channel_not_found"
        except discord.Forbidden:
            return None, "forbidden"
        except TimeoutError:
            return None, "timeout"
        except discord.HTTPException:
            return None, "http"
        except Exception:
            return None, "error"

    async def _member_overwrite(self, member: discord.Member,
                                channel: Any | None = None
                                ) -> tuple[discord.PermissionOverwrite | None,
                                           str | None]:
        """Overwrite участника на СВЕЖЕМ состоянии канала.

        (overwrite|None, error|None). Ошибки fetch не маскируем под
        «нет overwrite» — иначе recovery obligation теряется.
        """
        ch = channel if channel is not None else self.channel
        try:
            ow = ch.overwrites_for(member)
            return (ow if not ow.is_empty() else None), None
        except Exception:
            return None, "overwrites_error"

    async def _fetch_member(self, guild_id: int, user_id: int
                            ) -> tuple[Any, str | None]:
        """(member, None) или (None, reason). NotFound — member_left
        (терминально), прочее — временная ошибка, obligation сохраняем."""
        guild = self.channel.guild
        member = guild.get_member(user_id)
        if member is not None:
            return member, None
        try:
            return await guild.fetch_member(user_id), None
        except discord.NotFound:
            return None, "member_left"
        except TimeoutError:
            return None, "timeout"
        except discord.Forbidden:
            return None, "forbidden"
        except discord.HTTPException:
            return None, "http"
        except Exception:
            return None, "error"

    async def apply(self, *, guild_id: int, user_id: int,
                    session_id: str, round_id: str,
                    release_after) -> dict[str, Any]:
        """Поставить send_messages=False, сохранив ledger-запись.

        Сериализуется per-member с release_one/watchdog, чтобы поздний apply
        не мог перезаписать уже снятое ограничение (и наоборот).
        """
        async with _member_lock(self.channel.id, user_id):
            return await self._apply_locked(
                guild_id=guild_id, user_id=user_id, session_id=session_id,
                round_id=round_id, release_after=release_after)

    async def _apply_locked(self, *, guild_id: int, user_id: int,
                            session_id: str, round_id: str,
                            release_after) -> dict[str, Any]:
        """Поставить send_messages=False, сохранив ledger-запись.

        Возвращает dict с restriction_id и исходным overwrite (или None).
        """
        # Свежее состояние канала и участника: cached overwrites могут
        # быть устаревшими, а временные ошибки не должны маскироваться
        # под «нет overwrite»/«участник вышел».
        fresh_ch, ch_err = await self._fresh_channel()
        if ch_err == "channel_not_found":
            return {"ok": False, "reason": "channel_gone"}
        if ch_err is not None:
            # Временная ошибка — не применяем mute вслепую и не создаём
            # ledger-запись: восстанавливать будет нечего.
            return {"ok": False, "reason": f"state_unavailable:{ch_err}"}
        member, m_err = await self._fetch_member(guild_id, user_id)
        if m_err == "member_left":
            return {"ok": False, "reason": "member_not_found"}
        if m_err is not None:
            return {"ok": False, "reason": f"member_unavailable:{m_err}"}

        existing, ow_err = await self._member_overwrite(member, fresh_ch)
        if ow_err is not None:
            return {"ok": False, "reason": f"state_unavailable:{ow_err}"}
        original_send = None
        if existing is not None:
            original_send = existing.send_messages  # True/False/None

        # Fencing: если дедлайн уже прошёл (раунд закрыт или cleanup успел),
        # не ставим mute вообще — иначе получим «запоздалый mute».
        release_dt = release_after
        if release_dt is not None and getattr(release_dt, "tzinfo", None) is None:
            try:
                release_dt = release_dt.replace(tzinfo=UTC)
            except Exception:
                release_dt = None
        if release_dt is not None and release_dt <= datetime.now(UTC):
            return {"ok": False, "reason": "round_closed"}

        rid = await quiz_time_store.add_restriction(
            guild_id=guild_id, channel_id=self.channel.id, user_id=user_id,
            session_id=session_id, round_id=round_id,
            original_send_messages=original_send,
            release_after=release_after,
        )

        # Сохраняем полную копию overwrite, чтобы вернуть ровно её,
        # а не перезаписывать весь объект старыми правами.
        try:
            new_ow = discord.PermissionOverwrite()
            if existing is not None:
                # Копируем все выставленные значения.
                for name in discord.PermissionOverwrite.VALID_NAMES:
                    val = getattr(existing, name, None)
                    if val is not None:
                        setattr(new_ow, name, val)
            new_ow.send_messages = False
            await fresh_ch.set_permissions(
                member, overwrite=new_ow,
                reason=f"Quiz Time restrict {session_id[:8]} round {round_id[:8]}")
            applied = await quiz_time_store.mark_restriction_applied(rid)
            if not applied:
                # Ledger уже ушёл дальше (release/conflict) — откатываем mute,
                # чтобы не осталось «запоздалого» ограничения после раунда.
                # Lock уже удерживается — вызываем внутреннюю версию,
                # иначе deadlock на нереентерабельном asyncio.Lock.
                await self._release_one_locked({
                    "id": rid, "user_id": user_id,
                    "original_send_messages": original_send,
                    "applied_send_messages": False,
                    "status": "active"})
                return {"ok": False, "reason": "fenced_out",
                        "restriction_id": rid}
            if release_dt is not None and release_dt <= datetime.now(UTC):
                # Дедлайн прошёл за время HTTP-вызова — снимаем сразу.
                await self._release_one_locked({
                    "id": rid, "user_id": user_id,
                    "original_send_messages": original_send,
                    "applied_send_messages": False,
                    "status": "active"})
                return {"ok": True, "restriction_id": rid,
                        "original_send_messages": original_send,
                        "had_overwrite": existing is not None,
                        "released_late": True}
            return {"ok": True, "restriction_id": rid,
                    "original_send_messages": original_send,
                    "had_overwrite": existing is not None}
        except discord.Forbidden:
            await quiz_time_store.mark_restriction_failed(rid, "forbidden")
            return {"ok": False, "reason": "forbidden", "restriction_id": rid}
        except discord.HTTPException as e:
            await quiz_time_store.mark_restriction_failed(rid, str(e)[:300])
            return {"ok": False, "reason": "http", "restriction_id": rid}
        except Exception as e:
            await quiz_time_store.mark_restriction_failed(rid, repr(e)[:300])
            return {"ok": False, "reason": "error", "restriction_id": rid}

    async def release_one(self, row: dict[str, Any]) -> dict[str, Any]:
        """Снять одно ограничение. Не трогаем чужие overwrite."""
        async with _member_lock(self.channel.id, int(row["user_id"])):
            # Ledger мог измениться, пока ждали lock (другой release уже
            # отработал) — перечитываем актуальную запись.
            fresh = await quiz_time_store.get_restriction(int(row["id"]))
            if fresh is None:
                return {"ok": True, "released": False,
                        "reason": "already_gone"}
            if fresh.get("status") not in {
                    "pending_apply", "active", "pending_release", "failed"}:
                return {"ok": True, "released": False,
                        "reason": "already_done",
                        "status": fresh.get("status")}
            return await self._release_one_locked(fresh)

    async def _release_one_locked(self, row: dict[str, Any]) -> dict[str, Any]:
        """Снять одно ограничение. Вызывается с удерживаемым member lock."""
        member, m_err = await self._fetch_member(self.channel.guild.id,
                                                 int(row["user_id"]))
        if m_err == "member_left":
            await quiz_time_store.mark_restriction_released(
                int(row["id"]), conflict="member_left")
            return {"ok": True, "released": False, "reason": "member_left"}
        if m_err is not None:
            # Временная ошибка — obligation сохраняем, не помечаем released.
            await quiz_time_store.mark_restriction_failed(
                int(row["id"]), f"member_unavailable:{m_err}")
            return {"ok": False, "reason": f"member_unavailable:{m_err}"}

        fresh_ch, ch_err = await self._fresh_channel()
        if ch_err == "channel_not_found":
            # Канал удалён — восстанавливать overwrite некуда.
            await quiz_time_store.mark_restriction_released(
                int(row["id"]), conflict="channel_deleted")
            return {"ok": True, "released": False,
                    "reason": "channel_deleted"}
        if ch_err is not None:
            await quiz_time_store.mark_restriction_failed(
                int(row["id"]), f"state_unavailable:{ch_err}")
            return {"ok": False, "reason": f"state_unavailable:{ch_err}"}

        try:
            current, ow_err = await self._member_overwrite(member, fresh_ch)
            if ow_err is not None:
                raise RuntimeError(f"overwrites_error:{ow_err}")
            cur_send = current.send_messages if current is not None else None
            applied = row.get("applied_send_messages")
            # Если модератор поменял send_messages после нас — конфликт,
            # не перезаписываем его решение.
            if applied is not None and cur_send is not None and cur_send != applied:
                await quiz_time_store.mark_restriction_released(
                    int(row["id"]),
                    conflict=f"moderator_changed_send:{cur_send}")
                return {"ok": True, "released": False, "reason": "conflict"}

            original = row.get("original_send_messages")
            if original is None and current is None:
                # Уже нет overwrite — снимать нечего.
                await quiz_time_store.mark_restriction_released(int(row["id"]))
                return {"ok": True, "released": True}

            new_ow = discord.PermissionOverwrite()
            if current is not None:
                for name in discord.PermissionOverwrite.VALID_NAMES:
                    val = getattr(current, name, None)
                    if val is not None:
                        setattr(new_ow, name, val)
            # Восстанавливаем только send_messages; остальные поля текущие.
            if original is None:
                # Наследование: убираем send_messages из overwrite.
                try:
                    delattr(new_ow, "send_messages")
                except Exception:
                    pass
                new_ow.send_messages = None  # type: ignore[attr-defined]
            else:
                new_ow.send_messages = bool(original)

            if new_ow.is_empty():
                await fresh_ch.set_permissions(member, overwrite=None,
                                               reason="Quiz Time release")
            else:
                await fresh_ch.set_permissions(member, overwrite=new_ow,
                                               reason="Quiz Time release")
            await quiz_time_store.mark_restriction_released(int(row["id"]))
            return {"ok": True, "released": True}
        except discord.Forbidden:
            await quiz_time_store.mark_restriction_failed(
                int(row["id"]), "release_forbidden")
            return {"ok": False, "reason": "forbidden"}
        except Exception as e:
            await quiz_time_store.mark_restriction_failed(
                int(row["id"]), repr(e)[:300])
            return {"ok": False, "reason": "error"}

    async def release_all(self, session_id: str | None = None,
                          round_id: str | None = None) -> dict[str, int]:
        rows = await quiz_time_store.pending_release_restrictions(
            session_id=session_id, round_id=round_id)
        stats = {"released": 0, "conflict": 0, "failed": 0, "member_left": 0}
        for row in rows:
            try:
                res = await self.release_one(row)
                if res.get("released"):
                    stats["released"] += 1
                elif res.get("reason") == "conflict":
                    stats["conflict"] += 1
                elif res.get("reason") == "member_left":
                    stats["member_left"] += 1
                else:
                    stats["failed"] += 1
            except Exception:
                logger.exception("quiz restriction release failed id=%s",
                                 row.get("id"))
                stats["failed"] += 1
        return stats


async def apply_slowmode_zero(channel: discord.TextChannel) -> int | None:
    """Сохранить текущий slowmode и поставить 0. Возвращает оригинал."""
    original = int(getattr(channel, "slowmode_delay", 0) or 0)
    if original != 0:
        try:
            await channel.edit(slowmode_delay=0,
                               reason="Quiz Time question open")
        except Exception:
            logger.exception("quiz slowmode zero failed channel=%s",
                             channel.id)
            return None
    return original


async def restore_slowmode(channel: discord.TextChannel,
                           original: int | None) -> bool:
    if original is None:
        return False
    try:
        await channel.edit(slowmode_delay=int(original),
                           reason="Quiz Time restore")
        return True
    except Exception:
        logger.exception("quiz slowmode restore failed channel=%s",
                         channel.id)
        return False
