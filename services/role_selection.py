"""Role Selection 5.0 — безопасная самовыдача allowlist-ролей.

SESSION 21 §P0.3: панель #роли позволяет участнику выдать/снять
только ЯВНО разрешённые роли. Организационные и административные
роли никогда не попадают в allowlist и отсекаются дополнительными
проверками на каждый клик.

Конфигурация — setting ``discord.role_select_allowlist`` (json):
``[{"role_id": <int>, "label": "<str>", "description": "<str>"}]``.
Пустой/невалидный конфиг → fail closed: панель показывает
«не настроено», кнопок нет, toggle отклоняется.

Проверки на каждый toggle (порядок fail-fast):
1. guild + member существуют;
2. role_id присутствует в ТЕКУЩЕМ allowlist (конфиг мог смениться
   после публикации карточки — актуальный allowlist авторитетен);
3. роль существует в guild, не managed (интеграционные/boost —
   Discord сам управляет, трогать нельзя);
4. у роли нет privileged permissions (administrator и
   management-набор) — самовыдача таких ролей запрещена;
5. иерархия: bot.top_role > role и role < @everyone;
6. у бота есть manage_roles;
7. toggle: есть роль → снять, нет → выдать.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import discord

logger = logging.getLogger(__name__)

SETTING_KEY = "discord.role_select_allowlist"

# Права, делающие роль непригодной для самовыдачи: админские и
# управляющие permissions. mention_everyone тоже исключаем —
# публичная самовыдача пинга недопустима.
_FORBIDDEN_PERMISSIONS = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_webhooks",
    "manage_messages",
    "manage_nicknames",
    "manage_emojis",
    "manage_events",
    "moderate_members",
    "mention_everyone",
    "ban_members",
    "kick_members",
    "view_audit_log",
    "priority_speaker",
    "stream",
    "mute_members",
    "deafen_members",
    "move_members",
)


def _parse_allowlist(raw: Any) -> list[dict[str, Any]]:
    """Нормализовать setting → [{role_id,label,description}].

    Fail closed: не список / битые записи пропускаются; role_id
    обязан быть положительным int."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        try:
            rid = int(entry.get("role_id") or 0)
        except (TypeError, ValueError):
            continue
        if rid <= 0 or rid in seen:
            continue
        seen.add(rid)
        out.append({
            "role_id": rid,
            "label": str(entry.get("label") or "")[:80],
            "description": str(entry.get("description") or "")[:100],
        })
    return out


async def allowlist(guild_id: int) -> list[dict[str, Any]]:
    """Текущий allowlist самовыдачи (пустой — конфиг отсутствует)."""
    try:
        from services.settings_service import settings_service
        raw = await settings_service.get(int(guild_id), SETTING_KEY)
    except Exception:
        logger.debug("role_select allowlist read failed", exc_info=True)
        return []
    return _parse_allowlist(raw)


def _role_is_safe(role: discord.Role) -> bool:
    """Роль пригодна для самовыдачи: не managed, без privileged
    permissions, не @everyone."""
    if role.is_default() or role.managed:
        return False
    perms = role.permissions
    for name in _FORBIDDEN_PERMISSIONS:
        if getattr(perms, name, False):
            return False
    return True


# Per-(guild,user,role) locks: конкурентные toggle одного
# пользователя не гонятся за member.roles snapshot.
_toggle_locks: dict[str, Any] = {}
_locks_guard = None


async def _toggle_lock(guild_id: int, user_id: int,
                       role_id: int):
    import asyncio

    global _locks_guard
    if _locks_guard is None:
        _locks_guard = asyncio.Lock()
    key = f"{guild_id}:{user_id}:{role_id}"
    async with _locks_guard:
        lock = _toggle_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _toggle_locks[key] = lock
        return lock


async def toggle_role(
    interaction: discord.Interaction, role_id: int
) -> tuple[bool, str]:
    """Выдать/снять allowlist-роль. True — состояние изменено.

    Возвращает (changed, user-facing message). Любой отказ —
    fail closed с безопасным текстом (без внутренних деталей)."""
    guild = interaction.guild
    if guild is None:
        return False, "Доступно только на сервере."

    async with await _toggle_lock(
        int(guild.id), int(interaction.user.id), int(role_id)
    ):
        return await _toggle_role_locked(interaction, role_id)


async def _toggle_role_locked(
    interaction: discord.Interaction, role_id: int
) -> tuple[bool, str]:
    guild = interaction.guild
    # Свежий member: кэш guild.get_member может отставать
    # (только что выданная/снятая роль) — fetch_member
    # авторитетен; при сбое API — cache fallback.
    member = None
    try:
        member = await guild.fetch_member(interaction.user.id)
    except Exception:
        member = guild.get_member(interaction.user.id)
    if member is None or member.bot:
        return False, "Участник не найден."

    entries = await allowlist(int(guild.id))
    entry = next(
        (e for e in entries if int(e["role_id"]) == int(role_id)),
        None,
    )
    if entry is None:
        # Конфиг сменился после публикации — кнопка устарела.
        return False, "Эта роль больше не доступна для выбора."

    role = guild.get_role(int(role_id))
    if role is None:
        return False, "Роль не найдена на сервере."
    if not _role_is_safe(role):
        logger.warning(
            "role_select: unsafe role %s rejected guild=%s",
            role_id, guild.id)
        return False, "Эта роль недоступна для самовыдачи."

    bot_member = guild.me
    if bot_member is None:
        return False, "Бот не готов — попробуйте позже."
    if not bot_member.guild_permissions.manage_roles:
        return False, "У бота нет права управлять ролями."
    if role >= bot_member.top_role:
        return False, "Роль выше роли бота — выдать нельзя."

    label = entry.get("label") or role.name
    try:
        if role in member.roles:
            await member.remove_roles(
                role, reason="role_select self-remove")
            return True, f"Роль **{label}** снята."
        await member.add_roles(
            role, reason="role_select self-assign")
        return True, f"Роль **{label}** выдана."
    except discord.Forbidden:
        return False, "Не удалось изменить роли — проверьте иерархию."
    except discord.HTTPException:
        logger.warning(
            "role_select toggle failed guild=%s role=%s user=%s",
            guild.id, role_id, member.id)
        return False, "Discord отклонил изменение — попробуйте позже."
