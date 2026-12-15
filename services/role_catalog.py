"""I8.8 — утверждённый каталог ролей и эмодзи (read-only источник).

Данные: ``assets/roles/catalog.json`` — точная копия утверждённого
``roles.json`` из riz3_I8_8_release_bundle (имена, HEX-пары,
группы, файлы иконок). Никакой генерации/изменения утверждённых
названий, цветов и силуэтов здесь нет и не будет.

Discord-роль для каждого ключа задаётся владельцем через настройку
``discord.role_map`` (JSON ``{"iskra": 123, ...}``) или env
``DISCORD_ROLE_MAP``. Без подтверждённого ID роль считается
ненастроенной — любые операции fail-closed, ничего не создаётся
и не назначается.

Группы:
- ``regular``   — 15 обычных цветовых ролей (взаимоисключающие).
- ``booster``   — 5 эксклюзивных цветовых ролей бустеров
                  (взаимоисключающие с regular и между собой;
                  требуют BOOSTER_ROLE_ID при каждом взаимодействии).
- ``notification`` — 3 роли уведомлений, независимый multi-assign.
- ``functional``   — boy/girl (self-assign, взаимоисключающие),
                  organizer/admin/bot/member — только админские,
                  через пользовательский select не выдаются.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

CATALOG_PATH = (
    Path(__file__).resolve().parents[1]
    / "assets" / "roles" / "catalog.json"
)

GROUP_REGULAR = "regular"
GROUP_BOOSTER = "booster"
GROUP_NOTIFICATION = "notification"
GROUP_FUNCTIONAL = "functional"

COLOR_GROUPS = (GROUP_REGULAR, GROUP_BOOSTER)
SELF_ASSIGN_GROUPS = COLOR_GROUPS + (GROUP_NOTIFICATION, GROUP_FUNCTIONAL)

# Функциональные роли, которые пользователь НЕ может выбрать сам.
ADMIN_ONLY_KEYS = frozenset({"organizer", "admin", "bot", "member"})
# Пол — взаимоисключающая пара внутри functional.
GENDER_KEYS = ("boy", "girl")

_HEX = frozenset("0123456789ABCDEFabcdef")


@dataclass(frozen=True)
class RoleAsset:
    id: str
    name: str
    colors: tuple[str, str]
    group: str
    file: str
    self_assign: bool

    @property
    def color_key(self) -> str:
        return f"{self.colors[0]},{self.colors[1]}"


def _validate_entry(raw: dict) -> RoleAsset:
    rid = raw.get("id")
    name = raw.get("name")
    group = raw.get("group")
    colors = raw.get("colors")
    icon = raw.get("file")
    if not isinstance(rid, str) or not rid:
        raise ValueError("role id")
    if not isinstance(name, str) or not name:
        raise ValueError(f"role {rid}: name")
    if group not in (GROUP_REGULAR, GROUP_BOOSTER,
                     GROUP_NOTIFICATION, GROUP_FUNCTIONAL):
        raise ValueError(f"role {rid}: group {group!r}")
    if (not isinstance(colors, list) or len(colors) != 2
            or any(not isinstance(c, str) or len(c) != 7
                   or not c.startswith("#")
                   or any(ch not in _HEX for ch in c[1:])
                   for c in colors)):
        raise ValueError(f"role {rid}: colors")
    if not isinstance(icon, str) or not icon.endswith(".png"):
        raise ValueError(f"role {rid}: icon file")
    # self-assign: всё, кроме admin-only функциональных ролей.
    self_assign = not (group == GROUP_FUNCTIONAL and rid in ADMIN_ONLY_KEYS)
    return RoleAsset(
        id=rid, name=name, colors=(colors[0].upper(), colors[1].upper()),
        group=group, file=icon, self_assign=self_assign)


@lru_cache(maxsize=1)
def load_catalog() -> tuple[RoleAsset, ...]:
    """Утверждённый каталог. При ошибке — пустой кортеж (fail-closed)."""
    try:
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("role catalog load failed")
        return ()
    if not isinstance(data, list):
        logger.error("role catalog: not a list")
        return ()
    out = []
    for raw in data:
        try:
            out.append(_validate_entry(raw))
        except ValueError:
            logger.exception("role catalog: invalid entry %r", raw)
            return ()
    return tuple(out)


def get(key: str) -> Optional[RoleAsset]:
    for r in load_catalog():
        if r.id == key:
            return r
    return None


def by_group(group: str) -> tuple[RoleAsset, ...]:
    return tuple(r for r in load_catalog() if r.group == group)


def self_assignable() -> tuple[RoleAsset, ...]:
    return tuple(r for r in load_catalog() if r.self_assign)


# ---------------------------------------------------------------- role map


def _env_role_map() -> dict:
    raw = os.getenv("DISCORD_ROLE_MAP", "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("DISCORD_ROLE_MAP: invalid JSON, ignored")
        return {}
    return data if isinstance(data, dict) else {}


def role_map(guild_id: Optional[int]) -> dict[str, int]:
    """key -> Discord role ID. Settings ``discord.role_map`` (json),
    fallback env ``DISCORD_ROLE_MAP``. Только int-значения."""
    data: dict = {}
    try:
        from services.settings_service import settings_service
        val = settings_service.peek(guild_id, "discord.role_map")
        if isinstance(val, dict):
            data = val
        elif isinstance(val, str) and val.strip():
            data = json.loads(val)
    except Exception:
        data = {}
    if not data:
        data = _env_role_map()
    out: dict[str, int] = {}
    for k, v in data.items():
        try:
            out[str(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def role_id_for(guild_id: Optional[int], key: str) -> Optional[int]:
    return role_map(guild_id).get(key)


def configured_keys(guild_id: Optional[int]) -> set[str]:
    known = {r.id for r in load_catalog()}
    return {k for k in role_map(guild_id) if k in known}


# ------------------------------------------------------------- assignment


class RoleError(Exception):
    """Ожидаемый отказ назначения (показывается пользователю)."""


def _check_member(asset: RoleAsset, member) -> None:
    """self-assign + бустер-гейт (вызывается при каждом взаимодействии)."""
    if not asset.self_assign:
        raise RoleError("Эта роль назначается администрацией.")
    if asset.group == GROUP_BOOSTER:
        from config import BOOSTER_ROLE_ID
        if not any(r.id == BOOSTER_ROLE_ID for r in member.roles):
            raise RoleError("Роль доступна только бустерам сервера.")


def _check_bot(guild) -> None:
    bot_member = guild.me
    if bot_member is None or not bot_member.guild_permissions.manage_roles:
        raise RoleError("Бот не может управлять ролями.")


async def _resolve_role(guild, guild_id: int, key: str):
    asset = get(key)
    if asset is None:
        raise RoleError("Неизвестная роль.")
    rid = role_id_for(guild_id, key)
    if rid is None:
        raise RoleError("Роль ещё не настроена на сервере.")
    role = guild.get_role(rid)
    if role is None:
        try:
            role = await guild.fetch_role(rid)
        except Exception:
            role = None
    if role is None:
        raise RoleError("Роль не найдена на сервере.")
    return asset, role


async def _swap_roles(guild, member, target, remove_ids: set[int]) -> list[str]:
    """Снять перечисленные роли, выдать target. Возвращает warnings."""
    warnings: list[str] = []
    bot_member = guild.me
    member_role_ids = {r.id for r in member.roles}
    for rid in remove_ids:
        if rid == target.id or rid not in member_role_ids:
            continue
        role = guild.get_role(rid)
        if role is None:
            continue
        if role.position >= bot_member.top_role.position:
            warnings.append(f"не удалось снять «{role.name}»")
            continue
        try:
            await member.remove_roles(role)
        except Exception:
            warnings.append(f"ошибка снятия «{role.name}»")
    if any(r.id == target.id for r in member.roles):
        return warnings
    if target.position >= bot_member.top_role.position:
        raise RoleError("Роль выше роли бота — назначить нельзя.")
    try:
        await member.add_roles(target)
    except Exception:
        raise RoleError("Discord запретил назначение роли.")
    return warnings


async def assign_color(guild, member, key: str) -> tuple[bool, str]:
    """Выбрать цвет ника: снимает ВСЕ остальные цветовые роли
    (regular + booster), выдаёт target. Booster-цвет требует
    BOOSTER_ROLE_ID — проверяется здесь, при каждом вызове."""
    guild_id = guild.id
    asset, target = await _resolve_role(guild, guild_id, key)
    if asset.group not in COLOR_GROUPS:
        raise RoleError("Это не цветовая роль.")
    _check_member(asset, member)
    _check_bot(guild)

    # Все настроенные цветовые роли кроме target — кандидаты на снятие.
    remove_ids = set()
    for other in by_group(GROUP_REGULAR) + by_group(GROUP_BOOSTER):
        if other.id == key:
            continue
        rid = role_id_for(guild_id, other.id)
        if rid is not None:
            remove_ids.add(rid)
    # Плюс роли, которых нет в каталоге, но числятся color_items
    # магазина — не трогаем: это другой механизм (shop cosmetics).

    warnings = await _swap_roles(guild, member, target, remove_ids)
    warn = (" " + " ".join(warnings)) if warnings else ""
    return True, warn


async def assign_notifications(guild, member, keys: list[str]) -> tuple[bool, str]:
    """Независимый multi-assign ролей уведомлений.
    Добавляет выбранные, снимает notification-роли, которых нет
    в выборе. Не трогает цветовые и функциональные роли."""
    guild_id = guild.id
    wanted: set[int] = set()
    _check_bot(guild)
    for key in keys:
        asset, role = await _resolve_role(guild, guild_id, key)
        if asset.group != GROUP_NOTIFICATION:
            raise RoleError("Это не роль уведомлений.")
        _check_member(asset, member)
        wanted.add(role.id)
    # Снять notification-роли вне выбора
    remove_ids = set()
    for other in by_group(GROUP_NOTIFICATION):
        rid = role_id_for(guild_id, other.id)
        if rid is not None and rid not in wanted:
            remove_ids.add(rid)
    bot_member = guild.me
    for rid in remove_ids:
        role = guild.get_role(rid)
        if role is None or not any(r.id == rid for r in member.roles):
            continue
        if role.position >= bot_member.top_role.position:
            continue
        try:
            await member.remove_roles(role)
        except Exception:
            pass
    for rid in wanted:
        role = guild.get_role(rid)
        if role is None or any(r.id == rid for r in member.roles):
            continue
        if role.position >= bot_member.top_role.position:
            raise RoleError("Роль выше роли бота — назначить нельзя.")
        try:
            await member.add_roles(role)
        except Exception:
            raise RoleError("Discord запретил назначение роли.")
    return True, ""


async def clear_keys(guild, member, keys) -> tuple[bool, str]:
    """Снять все настроенные роли каталога из keys (self-service
    «убрать роль» из селекта). Не трогает роли вне ключей."""
    guild_id = guild.id
    _check_bot(guild)
    remove_ids = set()
    for key in keys:
        if get(key) is None:
            continue
        rid = role_id_for(guild_id, key)
        if rid is not None:
            remove_ids.add(rid)
    bot_member = guild.me
    warnings: list[str] = []
    for rid in remove_ids:
        role = guild.get_role(rid)
        if role is None or not any(r.id == rid for r in member.roles):
            continue
        if role.position >= bot_member.top_role.position:
            warnings.append(f"не удалось снять «{role.name}»")
            continue
        try:
            await member.remove_roles(role)
        except Exception:
            warnings.append(f"ошибка снятия «{role.name}»")
    warn = (" " + " ".join(warnings)) if warnings else ""
    return True, warn


async def assign_gender(guild, member, key: str) -> tuple[bool, str]:
    """boy/girl — взаимоисключающие роли пола."""
    guild_id = guild.id
    asset, target = await _resolve_role(guild, guild_id, key)
    if asset.id not in GENDER_KEYS:
        raise RoleError("Это не роль пола.")
    _check_member(asset, member)
    _check_bot(guild)
    other_key = "girl" if key == "boy" else "boy"
    remove_ids = set()
    rid = role_id_for(guild_id, other_key)
    if rid is not None:
        remove_ids.add(rid)
    await _swap_roles(guild, member, target, remove_ids)
    return True, ""


# ------------------------------------------------------------- dry-run


async def dry_run_plan(guild) -> dict:
    """Read-only план: текущие роли guild vs каталог.

    Ничего не создаёт, не перемещает, не назначает. Возвращает
    структурированный отчёт для владельца/CI."""
    guild_id = guild.id
    rmap = role_map(guild_id)
    bot_member = guild.me
    bot_top = bot_member.top_role.position if bot_member else 0
    can_manage = bool(
        bot_member and bot_member.guild_permissions.manage_roles)

    entries = []
    for asset in load_catalog():
        rid = rmap.get(asset.id)
        role = guild.get_role(rid) if rid else None
        entries.append({
            "key": asset.id,
            "name": asset.name,
            "group": asset.group,
            "colors": list(asset.colors),
            "icon_file": asset.file,
            "self_assign": asset.self_assign,
            "configured": rid is not None,
            "role_id": rid,
            "exists_on_guild": role is not None,
            "position": role.position if role else None,
            "below_bot_top": (
                role is not None and role.position < bot_top),
            "has_icon": bool(role and role.icon),
            "is_colored": bool(role and role.color.value),
        })

    missing = [e["key"] for e in entries if not e["configured"]]
    not_found = [e["key"] for e in entries
                 if e["configured"] and not e["exists_on_guild"]]
    too_high = [e["key"] for e in entries
                if e["exists_on_guild"] and not e["below_bot_top"]]
    return {
        "guild_id": guild_id,
        "catalog_size": len(entries),
        "configured": len(entries) - len(missing),
        "missing_role_ids": missing,
        "configured_but_missing_on_guild": not_found,
        "above_bot_top_role": too_high,
        "bot_can_manage_roles": can_manage,
        "color_groups": list(COLOR_GROUPS),
        "admin_only": sorted(ADMIN_ONLY_KEYS),
        "entries": entries,
        "notes": [
            "Роли создаются владельцем в Discord; бот их не создаёт.",
            "Gradient/role-icon поддержка зависит от уровня буста "
            "сервера — проверяется в staging.",
            "Цветовые роли не дают прав — только цвет ника/иконку.",
        ],
    }
