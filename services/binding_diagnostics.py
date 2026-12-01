"""Read-only diagnostics привязок Discord-ресурсов (SESSION 01).

Проверяет существование и тип каналов/ролей, на которые ссылаются
runtime bindings (config-атрибуты и ``discord.*`` настройки из
Control Center), с явным разделением статусов:

- ``ok``            — ресурс найден, тип совпадает;
- ``wrong_type``    — найден, но тип не тот (напр. text вместо voice);
- ``missing``       — Discord вернул 404 (ресурс точно отсутствует);
- ``forbidden``     — 403: бот не может прочитать ресурс;
- ``unknown``       — сеть/429/timeout/прочие ошибки: состояние
                      НЕИЗВЕСТНО, никогда не считается missing.

Только чтение. Модуль не меняет настройки, не чинит привязки и не
пишет в Discord. Все fetch ограничены таймаутом и семафором;
результаты кэшируются на короткий TTL, чтобы повторные вызовы
(например, из /admin server_audit) не дёргали API.

Используется диагностическими выгрузками; runtime consumers не
зависят от этого модуля.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

# ----------------------------------------------------------------------
# Спецификация bindings
# ----------------------------------------------------------------------

# kind → ожидаемый тип ресурса Discord (для channel kind).
_CHANNEL_TYPE_NAMES = {
    "text": ("text",),
    "voice": ("voice", "stage_voice"),
    "any": None,
}


@dataclass(frozen=True)
class BindingSpec:
    """Описание одной проверяемой привязки."""

    key: str                       # имя в отчёте (config attr или discord.*)
    kind: str                      # channel | role | channel_list | role_list
    source: str                    # "config" | "discord_setting"
    config_attr: str | None        # config-атрибут с env-default
    discord_key: str | None        # discord.* ключ в settings registry
    expected: str | None           # text | voice | any (только channel)
    classification: str            # required | optional | legacy | dead
    consumers: tuple[str, ...] = ()
    note: str = ""


# Таблица составлена по consumers в services/cogs/utils (SESSION 01).
# "dead" = атрибут существует в config и в audit-allowlist, но
# runtime-потребителей нет — кандидат на удаление или на
# подключение consumer'а (решение за владельцем конфигурации).
BINDING_SPECS: tuple[BindingSpec, ...] = (
    # --- каналы: турнирная комната ---------------------------------
    BindingSpec("ROOM_DATA_CHANNEL_ID", "channel", "config",
                "ROOM_DATA_CHANNEL_ID", None, "any", "required",
                ("cogs/tournament.py", "services/tournament_journal.py"),
                "Комната турнира: создание/управление матчами"),
    BindingSpec("ROOM_OPEN_NOTIFY_CHANNEL_ID", "channel", "config",
                "ROOM_OPEN_NOTIFY_CHANNEL_ID", None, "any", "optional",
                ("cogs/tournament.py",),
                "Уведомления об открытии комнат"),
    BindingSpec("TOURNAMENT_AUDIT_CHANNEL_ID", "channel", "config",
                "TOURNAMENT_AUDIT_CHANNEL_ID", None, "any", "optional",
                ("services/tournament_audit_service.py",
                 "services/tournament_journal.py"),
                "Журнал аудита турниров"),
    BindingSpec("MOD_LOG_CHANNEL_ID", "channel", "config",
                "MOD_LOG_CHANNEL_ID", None, "any", "optional",
                ("services/voice_control.py", "services/moderation_service.py"),
                "Лог модерации (voice control, варны)"),
    BindingSpec("MATCH_FOUND_CHANNEL_ID", "channel", "config",
                "MATCH_FOUND_CHANNEL_ID", None, "any", "legacy",
                (),
                "Legacy MM-привязка: runtime consumers нет, "
                "оставлена только для миграционного планирования"),
    BindingSpec("TOURNAMENT_CHANNELS", "channel_list", "config",
                "TOURNAMENT_CHANNELS", None, "any", "required",
                ("cogs/tournament.py", "services/tournament_channels.py"),
                "Список каналов, где живут команды турниров"),
    BindingSpec("MM_MATCH_CHANNEL_POOL", "channel_list", "config",
                "MM_MATCH_CHANNEL_POOL", None, "any", "required",
                ("services/match_channel_pool.py", "cogs/mm.py"),
                "Пул каналов для MM-матчей (атомарные слоты в PG)"),
    # --- BR / ULT / прочие фичи ------------------------------------
    BindingSpec("BR_ROOM_CHANNEL_ID", "channel", "config",
                "BR_ROOM_CHANNEL_ID", None, "any", "optional",
                ("cogs/br.py", "cogs/br_view.py"),
                "BR-комнаты"),
    BindingSpec("BR_TEAM_CHANNEL_ID", "channel", "config",
                "BR_TEAM_CHANNEL_ID", None, "any", "optional",
                ("cogs/br.py",),
                "BR-команды"),
    BindingSpec("BR_DATA_CHANNEL_ID", "channel", "config",
                "BR_DATA_CHANNEL_ID", None, "any", "dead",
                (),
                "Нет runtime consumers (только audit-allowlist)"),
    BindingSpec("ULT_ROOM_CHANNEL_ID", "channel", "config",
                "ULT_ROOM_CHANNEL_ID", None, "any", "optional",
                ("cogs/ultimatum.py", "ultimatum/"),
                "Комнаты Ultimatum"),
    BindingSpec("GAMES_CHANNEL_ID", "channel", "config",
                "GAMES_CHANNEL_ID", None, "any", "optional",
                ("cogs/games/", "services/minigames.py"),
                "Канал мини-игр"),
    BindingSpec("PET_HUNGER_CHANNEL_ID", "channel", "config",
                "PET_HUNGER_CHANNEL_ID", None, "any", "optional",
                ("cogs/pet.py", "services/pet_service.py"),
                "Уведомления о голоде питомцев"),
    BindingSpec("REP_LOG_CHANNEL_ID", "channel", "config",
                "REP_LOG_CHANNEL_ID", None, "any", "optional",
                ("services/rep_log.py",),
                "Публичный лог репутации; при 0 канал создаётся "
                "автоматически (bot.py setup)"),
    BindingSpec("INFO_CHANNEL_ID", "channel", "config",
                "INFO_CHANNEL_ID", None, "any", "optional",
                ("cogs/info.py",),
                "Инфо-панель (/info)"),
    BindingSpec("WELCOME_CHANNEL_ID", "channel", "config",
                "WELCOME_CHANNEL_ID", None, "any", "optional",
                ("services/welcome_card.py", "cogs/events.py"),
                "Welcome-сообщения; при 0 приветствие отключено"),
    BindingSpec("ACCESS_ROTATION_CHANNEL_ID", "channel", "config",
                "ACCESS_ROTATION_CHANNEL_ID", None, "any", "required",
                ("services/access_rotation.py",),
                "Ротация доступа (Access Academy)"),
    BindingSpec("VOICE_CONTROL_LOG_CHANNEL_ID", "channel", "config",
                "VOICE_CONTROL_LOG_CHANNEL_ID", None, "any", "optional",
                ("services/voice_control.py",),
                "Лог voice control (требует VOICE_CONTROL_ENABLED)"),
    BindingSpec("VOICE_CONTROL_PROTECTED_CHANNEL_IDS", "channel_list",
                "config", "VOICE_CONTROL_PROTECTED_CHANNEL_IDS", None,
                "any", "optional", ("services/voice_control.py",),
                "Каналы, защищённые от voice control"),
    BindingSpec("CASHCUP_BRACKET_CHANNEL_ID", "channel", "config",
                "CASHCUP_BRACKET_CHANNEL_ID", None, "any", "optional",
                ("services/cashcup.py", "cogs/cashcup.py"),
                "Сетка CASH CUP (требует CASHCUP_ENABLED)"),
    BindingSpec("CASHCUP_MATCH_CHANNEL_ID", "channel", "config",
                "CASHCUP_MATCH_CHANNEL_ID", None, "any", "optional",
                ("services/cashcup.py", "cogs/cashcup.py"),
                "Матчи CASH CUP (требует CASHCUP_ENABLED)"),
    # --- Control Center discord.* настройки (PG runtime) -----------
    BindingSpec("discord.tournament_channels", "channel_list",
                "discord_setting", None, "discord.tournament_channels",
                "any", "required",
                ("cogs/tournament.py",),
                "Runtime-каналы турниров из Control Center; "
                "fallback TOURNAMENT_CHANNELS"),
    BindingSpec("discord.notification_channel_id", "channel",
                "discord_setting", "NOTIFICATION_CHANNEL_ID",
                "discord.notification_channel_id", "any", "optional",
                ("services/notifications.py", "cogs/admin_config.py"),
                "Уведомления; fallback NOTIFICATION_CHANNEL_ID"),
    BindingSpec("discord.log_channel_id", "channel", "discord_setting",
                "MOD_LOG_CHANNEL_ID", "discord.log_channel_id", "any",
                "optional", ("cogs/admin_config.py",),
                "Общий лог; fallback MOD_LOG_CHANNEL_ID"),
    BindingSpec("discord.rep_log_channel_id", "channel",
                "discord_setting", "REP_LOG_CHANNEL_ID",
                "discord.rep_log_channel_id", "any", "optional",
                ("services/rep_log.py",),
                "Лог репутации; fallback REP_LOG_CHANNEL_ID"),
    BindingSpec("discord.welcome_channel_id", "channel",
                "discord_setting", "WELCOME_CHANNEL_ID",
                "discord.welcome_channel_id", "any", "optional",
                ("services/welcome_card.py",),
                "Welcome-канал; fallback WELCOME_CHANNEL_ID"),
    BindingSpec("discord.squad_hub_channel_id", "channel",
                "discord_setting", None, "discord.squad_hub_channel_id",
                "any", "optional", ("services/squad_service.py",),
                "Канал Squad Hub (без config-fallback: 0 = выкл)"),
    BindingSpec("discord.recruitment_channel_id", "channel",
                "discord_setting", None, "discord.recruitment_channel_id",
                "any", "optional", ("services/squad_service.py",),
                "Канал рекрутинга команд (0 = выкл)"),
    # --- роли -------------------------------------------------------
    BindingSpec("ORG_ROLE_ID", "role", "config", "ORG_ROLE_ID", None,
                None, "required", ("utils/permissions.py",
                                   "services/access_rotation.py"),
                "Организаторская роль"),
    BindingSpec("MANAGER_ROLE_ID", "role", "config", "MANAGER_ROLE_ID",
                None, None, "required",
                ("utils/permissions.py", "services/moderation_service.py",
                 "cogs/mm.py", "services/access_academy.py"),
                "Менеджерская роль"),
    BindingSpec("ORG_1_ROLE_ID", "role", "config", "ORG_1_ROLE_ID", None,
                None, "required", ("utils/permissions.py",),
                "Роль орга 1"),
    BindingSpec("ORG_2_ROLE_ID", "role", "config", "ORG_2_ROLE_ID", None,
                None, "required", ("utils/permissions.py",),
                "Роль орга 2"),
    BindingSpec("ORG_3_ROLE_ID", "role", "config", "ORG_3_ROLE_ID", None,
                None, "required", ("utils/permissions.py",),
                "Роль орга 3"),
    BindingSpec("NOTIFICATION_ROLE_ID", "role", "config",
                "NOTIFICATION_ROLE_ID", None, None, "optional",
                ("services/notifications.py",),
                "Роль для пингов уведомлений"),
    BindingSpec("BR_ROLE_ID", "role", "config", "BR_ROLE_ID", None,
                None, "optional", ("cogs/br.py", "services/br_service.py"),
                "BR-роль"),
    BindingSpec("ULT_ROLE_ID", "role", "config", "ULT_ROLE_ID", None,
                None, "dead", (),
                "Нет runtime consumers (только audit-allowlist)"),
    BindingSpec("MUTE_ROLE_ID", "role", "config", "MUTE_ROLE_ID", None,
                None, "dead", (),
                "Нет runtime consumers: mute реализован через "
                "timeout/флаги, а не роль — проверить у владельца"),
    BindingSpec("ACCESS_ROLE_ID", "role", "config", "ACCESS_ROLE_ID",
                None, None, "required",
                ("services/access_rotation.py", "services/access_academy.py"),
                "Access Academy: выдаваемая роль"),
    BindingSpec("ORG_ROLE_MAP", "channel_role_map", "config",
                "ORG_ROLE_MAP", None, None, "required",
                ("services/access_rotation.py", "utils/permissions.py"),
                "Канал → роль орг-структуры"),
    BindingSpec("VOICE_CONTROL_ALLOWED_ROLE_IDS", "role_list",
                "config", "VOICE_CONTROL_ALLOWED_ROLE_IDS", None, None,
                "dead", (),
                "Определён в config, но НЕ импортируется "
                "voice_control.py — вероятный баг доступа, "
                "см. fix_verification/diagnostics отчёт"),
    BindingSpec("discord.organizer_role_ids", "role_list",
                "discord_setting", None, "discord.organizer_role_ids",
                None, "required", ("utils/permissions.py",),
                "Runtime-роли организаторов; fallback ORG_ROLE_*"),
    BindingSpec("discord.notification_role_id", "role",
                "discord_setting", "NOTIFICATION_ROLE_ID",
                "discord.notification_role_id", None, "optional",
                ("services/notifications.py",),
                "Роль уведомлений; fallback NOTIFICATION_ROLE_ID"),
)


# ----------------------------------------------------------------------
# Разрешение эффективных ID
# ----------------------------------------------------------------------

def _config_value(attr: str | None) -> Any:
    if not attr:
        return None
    import config
    return getattr(config, attr, None)


def _effective_ids(spec: BindingSpec, guild_id: int | None) -> list[int]:
    """Список ID, которые реально будут использоваться в runtime."""
    if spec.kind == "channel_role_map":
        raw = _config_value(spec.config_attr) or {}
        pairs = []
        for cid, rid in raw.items():
            pairs.append((int(cid), int(rid)))
        return pairs  # type: ignore[return-value]

    raw: Any
    if spec.source == "discord_setting" and spec.discord_key:
        raw = _discord_resolve(spec, guild_id)
    else:
        raw = _config_value(spec.config_attr)
    return _ids_from_raw(spec, raw)


def _discord_resolve(spec: BindingSpec, guild_id: int | None) -> Any:
    from services import discord_cfg
    default = _config_value(spec.config_attr)
    key = spec.discord_key or ""
    if spec.kind in ("channel_list", "role_list"):
        d = default if isinstance(default, list) else []
        fn = discord_cfg.channel_ids if spec.kind == "channel_list" \
            else discord_cfg.role_ids
        return fn(guild_id, key, list(d))
    if spec.kind == "role":
        return int(discord_cfg.channel_id(guild_id, key,
                                          int(default or 0)) or 0)
    return int(discord_cfg.channel_id(guild_id, key,
                                      int(default or 0)) or 0)


def _ids_from_raw(spec: BindingSpec, raw: Any) -> list[int]:
    if spec.kind == "channel_list" or spec.kind == "role_list":
        if not isinstance(raw, (list, tuple, set)):
            return []
        out = []
        for v in raw:
            try:
                iv = int(v)
            except (TypeError, ValueError):
                continue
            if iv > 0:
                out.append(iv)
        return out
    try:
        iv = int(raw or 0)
    except (TypeError, ValueError):
        return []
    return [iv] if iv > 0 else []


# ----------------------------------------------------------------------
# Probing
# ----------------------------------------------------------------------

STATUS_OK = "ok"
STATUS_WRONG_TYPE = "wrong_type"
STATUS_MISSING = "missing"
STATUS_FORBIDDEN = "forbidden"
STATUS_UNKNOWN = "unknown"
STATUS_UNSET = "unset"  # ID не сконфигурирован (0 / пусто)

_PROBE_TIMEOUT = 8.0
_PROBE_CONCURRENCY = 4
_CACHE_TTL = 120.0
_MAX_CACHE = 2048

_cache: dict[tuple[int, str, int], tuple[str, float, str]] = {}


def clear_binding_cache() -> None:
    _cache.clear()


def _cached(guild_id: int, key: str, rid: int) -> tuple[str, str] | None:
    hit = _cache.get((guild_id, key, rid))
    if hit and time.monotonic() - hit[1] < _CACHE_TTL:
        return hit[0], hit[2]
    return None


def _store(guild_id: int, key: str, rid: int,
           status: str, detail: str = "") -> None:
    if len(_cache) >= _MAX_CACHE:
        _cache.clear()
    _cache[(guild_id, key, rid)] = (status, time.monotonic(), detail)


async def _probe_channel(guild: Any, channel_id: int,
                         expected: str | None) -> tuple[str, str]:
    import discord
    try:
        ch = await asyncio.wait_for(
            guild.fetch_channel(channel_id), timeout=_PROBE_TIMEOUT)
    except discord.NotFound:
        return STATUS_MISSING, "discord 404"
    except discord.Forbidden:
        return STATUS_FORBIDDEN, "discord 403"
    except asyncio.TimeoutError:
        return STATUS_UNKNOWN, "timeout"
    except discord.HTTPException as exc:
        if getattr(exc, "status", None) == 429:
            return STATUS_UNKNOWN, "rate_limited"
        return STATUS_UNKNOWN, f"http_{getattr(exc, 'status', '?')}"
    except Exception as exc:  # noqa: BLE001 — fail closed к unknown
        logger.debug("binding probe channel %s failed: %s",
                     channel_id, exc)
        return STATUS_UNKNOWN, type(exc).__name__

    if expected and expected != "any":
        allowed = _CHANNEL_TYPE_NAMES.get(expected)
        if allowed:
            actual = str(getattr(getattr(ch, "type", None), "name",
                                 getattr(ch, "type", ""))).lower()
            if actual not in allowed:
                return STATUS_WRONG_TYPE, f"type={actual or 'unknown'}"
    return STATUS_OK, ""


async def _probe_role(guild: Any, role_id: int) -> tuple[str, str]:
    import discord
    try:
        await asyncio.wait_for(guild.fetch_role(role_id),
                               timeout=_PROBE_TIMEOUT)
    except discord.NotFound:
        return STATUS_MISSING, "discord 404"
    except discord.Forbidden:
        return STATUS_FORBIDDEN, "discord 403"
    except asyncio.TimeoutError:
        return STATUS_UNKNOWN, "timeout"
    except discord.HTTPException as exc:
        if getattr(exc, "status", None) == 429:
            return STATUS_UNKNOWN, "rate_limited"
        return STATUS_UNKNOWN, f"http_{getattr(exc, 'status', '?')}"
    except Exception as exc:  # noqa: BLE001
        logger.debug("binding probe role %s failed: %s", role_id, exc)
        return STATUS_UNKNOWN, type(exc).__name__
    return STATUS_OK, ""


async def _probe_one(guild: Any, spec: BindingSpec, rid: int) -> dict:
    cached = _cached(int(guild.id), spec.key, rid)
    if cached:
        status, detail = cached
    elif spec.kind in ("channel", "channel_list", "channel_role_map"):
        # channel_role_map: канал проверяем как channel, роль — отдельно
        status, detail = await _probe_channel(guild, rid, spec.expected)
        _store(int(guild.id), spec.key, rid, status, detail)
    else:
        status, detail = await _probe_role(guild, rid)
        _store(int(guild.id), spec.key, rid, status, detail)
    return {"id": rid, "status": status, "detail": detail}


# ----------------------------------------------------------------------
# Публичный API
# ----------------------------------------------------------------------

def _resource_statuses(r: dict) -> list[str]:
    """Статусы ресурса: плоские {"status": ...} или вложенные
    channel/role для channel_role_map."""
    if "status" in r:
        return [r["status"]]
    out = []
    for sub in ("channel", "role"):
        v = r.get(sub)
        if isinstance(v, dict) and v.get("status"):
            out.append(v["status"])
    return out


def _severity(spec: BindingSpec, results: list[dict]) -> str:
    statuses = {s for r in results for s in _resource_statuses(r)}
    if not results:
        return "unset" if spec.classification != "dead" else "info"
    if STATUS_MISSING in statuses:
        if spec.classification in ("required", "dead"):
            return "critical" if spec.classification == "required" \
                else "info"
        return "warning"
    if STATUS_FORBIDDEN in statuses:
        return "warning"
    if STATUS_WRONG_TYPE in statuses:
        return "critical" if spec.classification == "required" \
            else "warning"
    if STATUS_UNKNOWN in statuses:
        return "unknown"
    return "ok"


async def diagnose_bindings(
    guild: Any,
    *,
    guild_id: int | None = None,
    specs: tuple[BindingSpec, ...] = BINDING_SPECS,
    fetch: bool = True,
) -> dict[str, Any]:
    """Проверить все bindings для guild. Только чтение.

    Возвращает JSON-safe dict:
      {"guild_id", "generated_at", "mode": "read_only",
       "bindings": [{key, kind, source, classification, expected,
                     consumers, note, severity, resources: [...]}],
       "summary": {counts по severity}}

    ``fetch=False`` — только разрешить эффективные ID без сетевых
    запросов (быстрый inventory для тестов/доков).
    """
    from datetime import datetime, timezone

    gid = int(guild_id if guild_id is not None else guild.id)
    entries: list[dict[str, Any]] = []
    sem = asyncio.Semaphore(_PROBE_CONCURRENCY)

    for spec in specs:
        effective = _effective_ids(spec, gid)
        resources: list[dict] = []
        if fetch and effective:
            async def _one(rid: int, _spec: BindingSpec = spec) -> dict:
                async with sem:
                    return await _probe_one(guild, _spec, rid)
            if spec.kind == "channel_role_map":
                for cid, rid in effective:  # type: ignore[misc]
                    ch = await _probe_one(guild, spec, cid)
                    # роль из карты проверяется role-пробом
                    role_status, role_detail = (
                        await _probe_role_cached(guild, spec.key, rid))
                    resources.append({
                        "channel_id": cid, "role_id": rid,
                        "channel": ch, "role": {
                            "id": rid, "status": role_status,
                            "detail": role_detail},
                    })
            else:
                resources = list(await asyncio.gather(
                    *(_one(rid) for rid in effective)))
        entries.append({
            "key": spec.key,
            "kind": spec.kind,
            "source": spec.source,
            "classification": spec.classification,
            "expected_type": spec.expected,
            "consumers": list(spec.consumers),
            "note": spec.note,
            "configured": bool(effective),
            "resources": resources,
            "severity": _severity(spec, resources),
        })

    summary: dict[str, int] = {}
    for e in entries:
        summary[e["severity"]] = summary.get(e["severity"], 0) + 1

    return {
        "guild_id": gid,
        "generated_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"),
        "mode": "read_only",
        "bindings": entries,
        "summary": summary,
    }


async def _probe_role_cached(guild: Any, key: str,
                             rid: int) -> tuple[str, str]:
    cached = _cached(int(guild.id), key, rid)
    if cached:
        return cached
    status, detail = await _probe_role(guild, rid)
    _store(int(guild.id), key, rid, status, detail)
    return status, detail
