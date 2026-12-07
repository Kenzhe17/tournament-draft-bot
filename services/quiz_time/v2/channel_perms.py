# ruff: noqa: BLE001
"""Quiz Time V2 — временные channel permission restrictions.

На время активной сессии (announcement → voting → вопросы →
intermissions → results) в игровом канале запрещаются::

    create_public_threads, create_private_threads, send_voice_messages

Модель угроз/прав:

- Discord Administrator, server owner и Manage-roles-пользователи
  обходят overwrite'ы по дизайну платформы — зафиксировано в
  документации, заблокировать их overwrite'ами нельзя (и не нужно:
  это privileged-роли, а не обычные участники).
- ``@everyone`` deny — база, но НЕ достаточна: role/member
  allow-overwrite'ы (на уровне канала ИЛИ категории) повторно
  выдают разрешение. Поэтому для КАЖДОГО overwrite-таргета
  (channel + category), у которого ``allow`` пересекается с
  запрещаемыми правами, ставится channel-level DENY — deny на
  канале побеждает allow категории, а deny на роли/участнике
  побеждает allow других ролей.
- Снимок ВСЕХ исходных channel overwrites + список затронутых
  таргетов (``applied``) пишется в ``quiz_sessions.channel_overwrites``
  (JSONB) ДО первого edit — durable obligation, как
  ``slowmode_original``.
- Restore — побитовый: для каждого затронутого таргета
  восстанавливаются ТОЛЬКО биты трёх запрещённых прав к
  snapshot-значениям (или unset для созданных overwrite'ов);
  все остальные биты сохраняют ТЕКУЩИЕ значения — изменения
  администраторов во время сессии не затираются.
- Применение — один ``channel.edit(overwrites=...)``: атомарно,
  частичного применения не бывает. При любой ошибке apply —
  abort startup (caller решает), obligation остаётся для
  watchdog/emergency.
"""

from __future__ import annotations

import logging
from typing import Any

import discord

from services.quiz_time.v2.restrictions import channel_lock, fresh_channel
from storage.quiz_time_store import quiz_time_store

logger = logging.getLogger(__name__)

# Права, запрещаемые на время сессии.
SESSION_DENY_PERMISSIONS: tuple[str, ...] = (
    "create_public_threads",
    "create_private_threads",
    "send_voice_messages",
)

_DENY_MASK = int(discord.Permissions(
    **{p: True for p in SESSION_DENY_PERMISSIONS}).value)

_SNAPSHOT_VERSION = 1


def _overwrites_map(channel: Any) -> dict[Any, Any]:
    return dict(getattr(channel, "overwrites", None) or {})


def _category_overwrites(channel: Any) -> dict[Any, Any]:
    cat = getattr(channel, "category", None)
    if cat is None:
        return {}
    return dict(getattr(cat, "overwrites", None) or {})


def _is_everyone(target: Any, guild_id: int) -> bool:
    """@everyone role имеет id == guild_id."""
    return int(getattr(target, "id", -1) or -1) == int(guild_id)


def _target_key(target: Any, guild_id: int) -> str:
    kind = "everyone" if _is_everyone(target, guild_id) else (
        "member" if isinstance(target, discord.Member) else "role")
    return f"{kind}:{int(getattr(target, 'id', 0) or 0)}"


def _snapshot_overwrites(channel: Any) -> list[dict[str, Any]]:
    """Полный снимок ТЕКУЩИХ channel overwrites (allow/deny биты)."""
    guild_id = int(getattr(getattr(channel, "guild", None), "id", 0) or 0)
    out: list[dict[str, Any]] = []
    for target, ow in _overwrites_map(channel).items():
        allow, deny = ow.pair()
        out.append({
            "key": _target_key(target, guild_id),
            "id": int(getattr(target, "id", 0) or 0),
            "kind": ("everyone" if _is_everyone(target, guild_id)
                     else "member" if isinstance(target, discord.Member)
                     else "role"),
            "allow": int(allow.value),
            "deny": int(deny.value),
        })
    return out


def _mask_bits(value: int) -> int:
    return int(value) & _DENY_MASK


def _granting_keys(channel: Any, guild_id: int) -> set[str]:
    """Ключи таргетов, у которых allow (channel ИЛИ category level)
    выдаёт хоть одно из запрещаемых прав."""
    granting: set[str] = set()
    for source in (_overwrites_map(channel), _category_overwrites(channel)):
        for target, ow in source.items():
            allow, _deny = ow.pair()
            if _mask_bits(int(allow.value)):
                granting.add(_target_key(target, guild_id))
    return granting


def _resolve_target(guild: Any, key: str) -> Any | None:
    """key 'kind:id' -> Role/Member/@everyone-role объект для edit."""
    kind, _, sid = key.partition(":")
    tid = int(sid or 0)
    get_role = getattr(guild, "get_role", None)
    get_member = getattr(guild, "get_member", None)
    if kind == "everyone":
        return getattr(guild, "default_role", None) or (
            get_role(int(guild.id)) if get_role else None)
    if kind == "member":
        return get_member(tid) if get_member else None
    # "role" покрывает и uncached-member Object'ы (discord.py кладёт
    # Object когда member не в кэше) — пробуем оба резолвера.
    role = get_role(tid) if get_role else None
    return role or (get_member(tid) if get_member else None)


async def _resolve_target_full(guild: Any, key: str
                               ) -> tuple[Any | None, str | None]:
    """Полный резолв таргета: sync-кэш -> fetch_member для
    uncached-member Object'ов.

    Возвращает (target, status): status None = resolved;
    "inert" = таргет доказуемо не существует (удалённая роль /
    вышедший member — Discord инертит такой overwrite, skip safe);
    "error:<type>" = временная ошибка API (fail closed)."""
    target = _resolve_target(guild, key)
    if target is not None:
        return target, None
    kind, _, sid = key.partition(":")
    tid = int(sid or 0)
    fetch_member = getattr(guild, "fetch_member", None)
    if kind in ("member", "role") and fetch_member is not None:
        try:
            return await fetch_member(tid), None
        except discord.NotFound:
            return None, "inert"
        except Exception as e:
            return None, f"error:{type(e).__name__}"
    return None, "unresolved"


async def _desired_apply(channel: Any, guild_id: int
                         ) -> tuple[dict[Any, Any], list[str],
                                    list[str], str | None]:
    """(новая карта overwrites, applied keys, inert-skipped keys,
    error). deny на @everyone и на каждый таргет, разрешающий
    запрещённые права.

    Неразрешённый granting-таргет — НЕ silent skip: member-таргеты
    доезжают через fetch_member; доказуемо инертные (deleted role /
    departed member) пропускаются с записью в inert; временная
    ошибка API -> error (caller abort, fail closed)."""
    desired = dict(_overwrites_map(channel))
    guild = getattr(channel, "guild", None)
    needed = _granting_keys(channel, guild_id) | {f"everyone:{guild_id}"}
    applied: list[str] = []
    inert: list[str] = []
    for key in sorted(needed):
        target = None
        for t in desired:
            if _target_key(t, guild_id) == key:
                target = t
                break
        status = None
        if target is None and guild is not None:
            target, status = await _resolve_target_full(guild, key)
        if target is None:
            if status == "inert":
                inert.append(key)
                continue
            if key == f"everyone:{guild_id}":
                # @everyone проверяется applied-контролем ниже —
                # здесь просто не резолвится.
                continue
            # granting-таргет не резолвится и не доказан inert —
            # deny применить нельзя -> fail closed, не silent skip.
            return desired, applied, inert, \
                f"target_unresolved:{key}:{status or 'no_resolver'}"
        ow = desired.get(target)
        if ow is not None:
            allow, deny = ow.pair()
            allow = discord.Permissions(int(allow.value) & ~_DENY_MASK)
            deny = discord.Permissions(int(deny.value) | _DENY_MASK)
        else:
            allow = discord.Permissions()
            deny = discord.Permissions(_DENY_MASK)
        desired[target] = discord.PermissionOverwrite.from_pair(
            allow, deny)
        applied.append(key)
    return desired, applied, inert, None


async def apply_session_permissions(
        channel: Any, *, session_id: str,
        store: Any | None = None) -> dict[str, Any]:
    """Применить session restrictions. Идемпотентно к повторному
    вызову (уже стоящий snapshot не перезаписывается оригиналом).

    Никогда не бросает: ``{"ok": False, "reason": ...}`` — caller
    обязан abort startup (fail closed)."""
    store = store or quiz_time_store
    if channel is None:
        return {"ok": False, "reason": "channel_unresolved"}
    if getattr(channel, "overwrites", None) is None:
        return {"ok": False, "reason": "unsupported_channel"}
    guild = getattr(channel, "guild", None)
    guild_id = int(getattr(guild, "id", 0) or 0)
    if not guild_id:
        return {"ok": False, "reason": "channel_has_no_guild"}
    cid = int(getattr(channel, "id", 0) or 0)
    async with channel_lock(cid):
        ch = await fresh_channel(channel)
        try:
            session = await store.get_session(session_id)
        except Exception:
            session = None
        if session is None:
            return {"ok": False, "reason": "session_not_found"}
        existing = session.get("channel_overwrites")
        if existing:
            # Уже применено (retry после crash между edit и verify):
            # snapshot — источник истины, повторный edit не нужен.
            return {"ok": True, "already": True,
                    "snapshot": existing}
        desired, applied, inert, err = await _desired_apply(
            ch, guild_id)
        if err:
            return {"ok": False, "reason": err}
        if inert:
            logger.info("qt2 perms inert targets skipped session=%s "
                        "keys=%s", session_id, inert)
        if f"everyone:{guild_id}" not in applied:
            # @everyone — базовый deny; без него ограничения не
            # применены безопасно -> abort startup (fail closed).
            return {"ok": False,
                    "reason": "everyone_target_unresolved"}
        snapshot = {
            "version": _SNAPSHOT_VERSION,
            "channel_id": cid,
            "guild_id": guild_id,
            "applied": applied,
            "overwrites": _snapshot_overwrites(ch),
        }
        # Durable obligation ДО изменения канала.
        try:
            await store.update_session(
                session_id, channel_overwrites=snapshot)
        except Exception:
            logger.exception("qt2 perms obligation persist failed "
                             "session=%s", session_id)
            return {"ok": False, "reason": "obligation_persist_failed"}
        try:
            await ch.edit(overwrites=desired,
                          reason="Quiz Time session restrictions")
        except Exception as e:
            logger.exception("qt2 perms apply failed channel=%s", cid)
            return {"ok": False,
                    "reason": f"apply_failed:{type(e).__name__}"}
        # Подтверждение факта свежим fetch — только по applied keys.
        try:
            verify = await fresh_channel(ch)
            ok = _verify_applied(verify, guild_id, applied)
        except Exception:
            ok = False
        if not ok:
            logger.warning("qt2 perms apply unverified session=%s",
                           session_id)
            return {"ok": False, "reason": "verify_failed"}
        return {"ok": True, "snapshot": snapshot}


def _verify_applied(channel: Any, guild_id: int,
                    applied: list[str]) -> bool:
    """Каждый applied-таргет имеет deny на все 3 права."""
    by_key = {_target_key(t, guild_id): ow
              for t, ow in _overwrites_map(channel).items()}
    for key in applied:
        ow = by_key.get(key)
        if ow is None:
            return False
        _a, d = ow.pair()
        if _mask_bits(int(d.value)) != _DENY_MASK:
            return False
    return True


def _desired_restore(channel: Any, snapshot: dict[str, Any]
                           ) -> dict[Any, Any] | None:
    """Целевая карта overwrites после restore.

    Трогаем ТОЛЬКО ``applied``-таргеты: биты 3 прав -> snapshot
    (для созданных overwrite'ов -> unset). Все прочие overwrites
    передаются как есть — чужие/admin-изменения сохраняются."""
    guild = getattr(channel, "guild", None)
    guild_id = int(snapshot.get("guild_id")
                   or getattr(guild, "id", 0) or 0)
    if guild is None:
        return None
    snap_by_key = {str(o["key"]): o for o in
                   snapshot.get("overwrites") or []}
    applied = {str(k) for k in (snapshot.get("applied") or [])}
    current = _overwrites_map(channel)
    desired: dict[Any, Any] = dict(current)

    for target, ow in current.items():
        key = _target_key(target, guild_id)
        if key not in applied:
            continue
        allow, deny = ow.pair()
        a_val, d_val = int(allow.value), int(deny.value)
        snap = snap_by_key.get(key)
        if snap is not None:
            new_a = (a_val & ~_DENY_MASK) | \
                (int(snap["allow"]) & _DENY_MASK)
            new_d = (d_val & ~_DENY_MASK) | \
                (int(snap["deny"]) & _DENY_MASK)
        else:
            # Созданный нами overwrite: unset/inherited — снимаем
            # биты 3 прав, чужие сохраняем.
            new_a = a_val & ~_DENY_MASK
            new_d = d_val & ~_DENY_MASK
        if new_a == a_val and new_d == d_val:
            continue
        if not new_a and not new_d:
            desired.pop(target, None)  # пустой -> unset
        else:
            desired[target] = discord.PermissionOverwrite.from_pair(
                discord.Permissions(new_a), discord.Permissions(new_d))
    return desired


async def restore_session_permissions(
        channel: Any, session: dict[str, Any] | None, *,
        store: Any | None = None) -> str:
    """Восстановить overwrites по snapshot. Статусы как у slowmode:

    "none" — обязательства не было; "restored" — подтверждено;
    "already" — текущее состояние совпадает с целевым;
    "pending" — временная ошибка API или guild недоступен,
    obligation сохраняется для watchdog/emergency.
    """
    store = store or quiz_time_store
    snapshot = (session or {}).get("channel_overwrites")
    if not snapshot:
        return "none"
    cid = int(getattr(channel, "id", 0) or 0)
    async with channel_lock(cid):
        ch = await fresh_channel(channel)
        desired = _desired_restore(ch, snapshot)
        if desired is None:
            # Guild/таргеты недоступны — obligation сохраняем,
            # watchdog/emergency повторит позже.
            return "pending"
        if _overwrites_equal(ch, desired):
            await _cas_clear(store, session)
            return "already"
        try:
            await ch.edit(overwrites=desired,
                          reason="Quiz Time session restore")
        except Exception:
            logger.exception("qt2 perms restore failed channel=%s", cid)
            return "pending"
        try:
            verify = await fresh_channel(ch)
        except Exception:
            verify = None
        if verify is None or not _verify_restored(
                verify, snapshot):
            # Обязательство НЕ снимаем: либо fetch не подтвердил
            # состояние, либо биты не совпали — watchdog/emergency
            # повторит restore.
            logger.warning("qt2 perms restore unverified session=%s",
                           session.get("id"))
            return "pending"
        await _cas_clear(store, session)
        return "restored"


def _overwrites_equal(channel: Any, desired: dict[Any, Any]) -> bool:
    cur = _overwrites_map(channel)
    # desired содержит ВСЕ текущие таргеты (снимок-модификации
    # applied только); равенство проверяем по applied-ключам +
    # отсутствию лишних deny на наших правах.
    snap = desired  # noqa: F841 — desired уже полная карта
    if set(cur) != set(desired):
        return False
    for t, ow in desired.items():
        a, d = ow.pair()
        ca, cd = cur[t].pair()
        if int(a.value) != int(ca.value) or \
                int(d.value) != int(cd.value):
            return False
    return True


def _verify_restored(channel: Any, snapshot: dict[str, Any]) -> bool:
    """Биты 3 прав каждого applied-таргета соответствуют snapshot
    (или unset для созданных)."""
    guild_id = int(snapshot.get("guild_id") or 0)
    snap_by_key = {str(o["key"]): o for o in
                   snapshot.get("overwrites") or []}
    applied = {str(k) for k in (snapshot.get("applied") or [])}
    by_key = {_target_key(t, guild_id): ow
              for t, ow in _overwrites_map(channel).items()}
    for key in applied:
        ow = by_key.get(key)
        snap = snap_by_key.get(key)
        if snap is None:
            # Созданный overwrite должен исчезнуть или не иметь
            # deny на 3 права.
            if ow is None:
                continue
            _a, d = ow.pair()
            if _mask_bits(int(d.value)):
                return False
            continue
        if ow is None:
            # Snapshot-таргет, которого нет в current — admin удалил
            # overwrite целиком: состояние «unset» отличается от
            # snapshot, но трогать удалённое нельзя — считаем ok
            # (нельзя восстановить удалённый чужой overwrite).
            continue
        allow, deny = ow.pair()
        if (_mask_bits(int(allow.value))
                != (int(snap["allow"]) & _DENY_MASK)) or \
                (_mask_bits(int(deny.value))
                 != (int(snap["deny"]) & _DENY_MASK)):
            return False
    return True


async def _cas_clear(store: Any, session: dict[str, Any] | None) -> None:
    """Очистить obligation только если в ledger всё ещё наш snapshot."""
    sid = str((session or {}).get("id") or "")
    if not sid:
        return
    snap = (session or {}).get("channel_overwrites")
    try:
        fresh = await store.get_session(sid)
        if fresh is not None and \
                fresh.get("channel_overwrites") == snap:
            await store.update_session(sid, channel_overwrites=None)
    except Exception:
        logger.exception("qt2 perms CAS clear failed %s", sid)
