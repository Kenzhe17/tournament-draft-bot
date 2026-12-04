"""Discord Administration Hub — SESSION 19 (Social Experience 5.0).

Единая компактная точка входа в администрирование внутри Discord.
Хаб — READ-ONLY диагностика поверх существующих authoritative
сервисов: он не дублирует Control Center, не создаёт второй
settings-авторитет и не обходит бизнес-сервисы.

Принципы:

- Все разделы собираются из уже существующих store/service
  (vac_service, admin_snapshots, shop_purchase_ops_store,
  item_reservations, minigame_store, event_store,
  voice_control_store, ui_bindings_store, settings_service,
  admin_config_store, binding_diagnostics, card_repair).
- Любая ошибка источника → явный статус «недоступно», секция
  не падает и не выдаёт частичные данные за полные.
- Никаких мутаций: финансовые/VAC/tournament-операции остаются
  в существующих командах, Control Center action requests и
  card_repair-контрактах.
- Авторизация — на каждый callback (см. views/admin_hub_view.py);
  tier-модель ниже синхронизирована с control_center/rbac.py и
  utils/permissions.py.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

# ----------------------------------------------------------------------
# Уровни доступа (tier)
# ----------------------------------------------------------------------

TIER_OWNER = "owner"        # BOT_OWNER_ID — полный доступ
TIER_ADMIN = "admin"        # guild owner / Administrator / ADMIN_USER_IDS
TIER_ORGANIZER = "organizer"  # org-роли без admin-пермов
TIER_NONE = "none"

_TIER_RANK = {TIER_NONE: 0, TIER_ORGANIZER: 1, TIER_ADMIN: 2,
              TIER_OWNER: 3}


def tier_at_least(tier: str, needed: str) -> bool:
    return _TIER_RANK.get(tier, 0) >= _TIER_RANK.get(needed, 0)


def resolve_tier(member: Any, guild: Any) -> str:
    """Определить tier Discord-пользователя в guild.

    Fail-closed: любой сбой проверки → TIER_NONE. Отдельная
    owner-роль НЕ даёт admin-уровень Discord, но owner видит всё
    (как в control_center/rbac.py: owner → "*").
    """
    try:
        uid = int(getattr(member, "id", 0) or 0)
        if not uid or guild is None:
            return TIER_NONE
        from config import ADMIN_USER_IDS, BOT_OWNER_ID
        if uid == BOT_OWNER_ID:
            return TIER_OWNER
        perms = getattr(member, "guild_permissions", None)
        is_guild_owner = bool(
            getattr(guild, "owner_id", None) == uid
            or getattr(guild, "owner", None) is member
        )
        has_admin_perm = bool(
            perms is not None
            and getattr(perms, "administrator", False)
        )
        in_admin_ids = uid in set(ADMIN_USER_IDS or ())
        if is_guild_owner or has_admin_perm or in_admin_ids:
            return TIER_ADMIN
        # Организаторские роли — без admin-уровня.
        try:
            from utils.permissions import is_org_check
            if is_org_check(member, guild):
                return TIER_ORGANIZER
        except Exception:
            logger.debug("is_org_check failed", exc_info=True)
        return TIER_NONE
    except Exception:
        logger.debug("resolve_tier failed", exc_info=True)
        return TIER_NONE


# ----------------------------------------------------------------------
# Разделы хаба
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class HubSection:
    key: str
    label: str          # компактная русская подпись
    emoji: str          # ключ из utils.design.emojis
    min_tier: str       # минимальный tier для просмотра
    collector: str      # имя функции-коллектора
    note: str = ""      # короткая подпись под заголовком


SECTIONS: tuple[HubSection, ...] = (
    HubSection(
        "participants", "Участники", "profile", TIER_ORGANIZER,
        "collect_participants",
        "VAC, доступ, профили — только чтение"),
    HubSection(
        "tournaments", "Турниры", "trophy", TIER_ORGANIZER,
        "collect_tournaments",
        "Classic / BR / Ultimatum / Cash Cup"),
    HubSection(
        "economy", "Экономика", "money", TIER_ADMIN,
        "collect_economy",
        "Операции, резервы, возвраты — без мутаций"),
    HubSection(
        "entertainment", "Развлечения", "game", TIER_ORGANIZER,
        "collect_entertainment",
        "Мини-игры, события, Whoami"),
    HubSection(
        "voice", "Голосовые", "music", TIER_ORGANIZER,
        "collect_voice",
        "Voice Control Center — статус"),
    HubSection(
        "cards", "Карточки", "screenshot", TIER_ADMIN,
        "collect_cards",
        "Bindings и repair-интенты"),
    HubSection(
        "settings", "Настройки", "settings", TIER_ADMIN,
        "collect_settings",
        "Реестр настроек (без секретов)"),
    HubSection(
        "system", "Система", "security", TIER_ADMIN,
        "collect_system",
        "Сервисы, аудит, привязки"),
)

SECTION_BY_KEY = {s.key: s for s in SECTIONS}
PANEL_KIND = "admin_hub"


def visible_sections(tier: str) -> list[HubSection]:
    return [s for s in SECTIONS if tier_at_least(tier, s.min_tier)]


# ----------------------------------------------------------------------
# Форматирование
# ----------------------------------------------------------------------

_STATUS_ICON = {
    "ok": "✅", "warning": "⚠️", "critical": "⛔",
    "unknown": "❔", "unset": "—", "info": "ℹ️",
}


def _ts(ts: Any) -> str:
    try:
        return time.strftime("%d.%m %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return "—"


def _short_id(value: Any) -> str:
    s = str(value or "")
    return s if len(s) <= 12 else s[:12] + "…"


# ----------------------------------------------------------------------
# Коллекторы (read-only). Каждый возвращает list[str] markdown-строк.
# Все ошибки источника → явная строка «недоступно», не traceback.
# ----------------------------------------------------------------------

async def _safe(lines: list[str], coro: Awaitable[Any],
                render: Callable[[Any], list[str]]) -> None:
    try:
        data = await coro
    except Exception as exc:  # noqa: BLE001 — fail-closed диагностика
        logger.warning("admin_hub collector failed: %s", exc)
        lines.append(f"- ⛔ источник недоступен: `{type(exc).__name__}`")
        return
    try:
        lines.extend(render(data))
    except Exception as exc:  # noqa: BLE001
        logger.warning("admin_hub render failed: %s", exc)
        lines.append("- ⛔ ошибка форматирования")


async def collect_participants(bot: Any, guild: Any) -> list[str]:
    """Участники: VAC-статистика, роли доступа, недавние кейсы."""
    gid = int(guild.id)
    lines: list[str] = []

    async def _vac() -> Any:
        from services import vac_service
        return await vac_service.list_active_vacs(gid)

    def _vac_lines(rows: list[dict]) -> list[str]:
        out = [f"- Активных VAC: **{len(rows)}**"]
        for r in rows[:5]:
            exp = r.get("expires_at")
            ts = int(exp.timestamp()) if hasattr(exp, "timestamp") \
                else int(exp or 0)
            out.append(f"  · <@{r.get('user_id')}> до <t:{ts}:R>")
        return out

    await _safe(lines, _vac(), _vac_lines)

    # Access Academy: канал ротации и активный прогон.
    async def _access() -> Any:
        from services import access_rotation as rot
        ch = await rot.resolve_panel_channel(guild)
        return ch

    await _safe(lines, _access(), lambda ch: [
        f"- Access-панель: {ch.mention if ch else 'канал не настроен'}",
    ])

    # Роли организаторов (ORG_ROLE_MAP) — счётчик привязок.
    try:
        from config import ORG_ROLE_MAP
        mapped = len(ORG_ROLE_MAP or {})
        lines.append(f"- Каналов с орг-ролью (ORG_ROLE_MAP): **{mapped}**")
    except Exception:  # noqa: BLE001
        lines.append("- ORG_ROLE_MAP: недоступен")

    lines.append("_Мутации (выдача/снятие VAC, роли) — через "
                 "существующие команды и Control Center._")
    return lines


async def collect_tournaments(bot: Any, guild: Any) -> list[str]:
    """Турниры: снапшот bot_state, отфильтрованный по guild."""
    from services.admin_snapshots import collect_snapshot
    snap = await collect_snapshot(bot)
    gid = str(guild.id)
    rows = (snap.get("tournaments") or {}).get(gid) or []
    vac_count = (snap.get("vac_active_count") or {}).get(gid)
    lines = [f"- Активных турниров: **{len(rows)}**"]
    for t in rows[:10]:
        players = t.get("players") or {}
        total = sum(int(v or 0) for v in players.values())
        lines.append(
            f"  · `{_short_id(t.get('id'))}` канал `{t.get('channel_id')}` "
            f"— {t.get('size')}, фаза `{t.get('phase')}`, "
            f"регистрация `{t.get('registration')}`, "
            f"игроков ~{total}, тест={t.get('is_test')}"
        )
    if vac_count is not None:
        lines.append(f"- VAC в снапшоте: **{vac_count}**")
    lines.append("_Отмена/управление — через существующие organizer-"
                 "команды и tournament.cancel action._")
    return lines


async def collect_economy(bot: Any, guild: Any) -> list[str]:
    """Экономика: pending-операции, резервы, review-состояния.

    Только агрегированные счётчики authoritative store — никаких
    прямых балансов и никаких мутаций. Pending/review никогда не
    трактуются как завершённые.
    """
    gid = int(guild.id)
    lines: list[str] = []

    async def _ops() -> Any:
        from storage.shop_purchase_ops_store import purchase_ops_store
        # guild_id NOT NULL в shop_operations; фильтр в SQL —
        # чужие guild не попадают в выборку вообще.
        ops = await purchase_ops_store.pending(
            include_review=True, guild_id=gid)
        by_status: dict[str, int] = {}
        for o in ops:
            st = str(o.get("status") or "?")
            by_status[st] = by_status.get(st, 0) + 1
        return by_status

    await _safe(lines, _ops(), lambda by_status: [
        "- Shop-операции (pending+review, этот guild): "
        + (", ".join(f"`{k}`={v}" for k, v in sorted(by_status.items()))
           or "нет"),
        "  _pending/review ≠ завершено — решается recovery._",
    ])

    # item_reservations: reserved и review — раздельные счётчики,
    # guild-фильтр в SQL до LIMIT (чужие строки не «съедают»
    # лимит этого guild).
    _RESERVATION_LIMIT = 200

    async def _reservations() -> Any:
        from storage import item_reservations as ir
        return await ir.pending_reviews(
            limit=_RESERVATION_LIMIT, guild_id=gid)

    def _reservation_lines(rows: list[dict]) -> list[str]:
        reserved = sum(1 for r in rows
                       if str(r.get("status")) == "reserved")
        review = sum(1 for r in rows
                     if str(r.get("status")) == "review")
        out = [
            f"- Резервы предметов (этот guild): "
            f"reserved=**{reserved}**, review=**{review}**",
        ]
        if len(rows) >= _RESERVATION_LIMIT:
            out.append(
                f"  _показаны первые {_RESERVATION_LIMIT} — "
                "выборка усечена_")
        return out

    await _safe(lines, _reservations(), _reservation_lines)

    # Недавние финансовые audit-записи (только счётчик и типы).
    async def _audit() -> Any:
        from storage import admin_config_store as store
        return await store.list_audit(guild_id=gid, limit=25)

    await _safe(lines, _audit(), lambda rows: [
        f"- Записей аудита (последние 25): **{len(rows)}**",
        *[f"  · `{r.get('action')}` actor `{r.get('actor_id')}` "
          f"{_ts(r.get('created_at'))}" for r in rows[:5]],
    ])

    lines.append("_Финансовые мутации — только через "
                 "shop_purchase_service durable-ops и Control Center "
                 "(economy.finance)._")
    return lines


async def collect_entertainment(bot: Any, guild: Any) -> list[str]:
    """Развлечения: мини-игры, события, Whoami — статусы конфигурации."""
    gid = int(guild.id)
    lines: list[str] = []

    async def _games() -> Any:
        from storage.minigame_store import minigame_store
        return await minigame_store.get_available_games()

    await _safe(lines, _games(), lambda games: [
        f"- Запускаемых мини-игр: **{len(games)}**"
        + (": " + ", ".join(str(g.name) for g in games[:8])
           if games else ""),
    ])

    try:
        from storage.games_config import get_all_games
        all_games = get_all_games()
        ready = [g for g in all_games
                 if str(getattr(g, "status", "")).lower()
                 in ("ready", "available")]
        lines.append(
            f"- games_config: {len(ready)}/{len(all_games)} ready")
    except Exception:  # noqa: BLE001
        lines.append("- games_config: недоступен")

    async def _events() -> Any:
        from storage.event_store import event_store
        # guild-фильтр в SQL — чужие события не загружаются.
        active = await event_store.list_active(guild_id=gid)
        overdue = await event_store.overdue(guild_id=gid)
        return active, overdue

    await _safe(lines, _events(), lambda data: [
        f"- Активных событий (этот guild): **{len(data[0])}**",
        f"- Просроченных событий (этот guild): **{len(data[1])}**",
    ])

    try:
        from storage.whoami_catalog import get_catalog
        cat = get_catalog()
        entries = getattr(cat, "entries", None) or []
        lines.append(f"- Whoami каталог: **{len(entries)}** записей")
    except Exception:  # noqa: BLE001
        lines.append("- Whoami каталог: недоступен")

    lines.append("_Скрытые/удалённые игры не реактивируются — "
                 "управление через games_config и Control Center._")
    return lines


async def collect_voice(bot: Any, guild: Any) -> list[str]:
    """Голосовые: статус Voice Control Center (без мутаций)."""
    gid = int(guild.id)
    lines: list[str] = []

    try:
        import config as _cfg
        lines.append(
            f"- Voice Control: "
            f"`{'вкл' if _cfg.VOICE_CONTROL_ENABLED else 'выкл'}` "
            "(env-флаг)")
    except Exception:  # noqa: BLE001
        lines.append("- Voice Control: флаг неизвестен")

    async def _settings() -> Any:
        from storage.voice_control_store import voice_control_store
        return await voice_control_store.settings(gid)

    await _safe(lines, _settings(), lambda s: [
        "- Guild-настройки voice control: "
        + ("заданы" if s else "по умолчанию"),
    ])

    async def _restrictions() -> Any:
        from storage.voice_control_store import voice_control_store
        return await voice_control_store.restrictions(gid)

    await _safe(lines, _restrictions(), lambda rows: [
        f"- Активных голосовых ограничений: **{len(rows)}**",
    ])

    async def _pending() -> Any:
        from storage.voice_control_store import voice_control_store
        # guild-фильтр в SQL — emergency-сводка остаётся
        # глобальной (guild_id=None), диагностика — per-guild.
        return await voice_control_store.pending_states(guild_id=gid)

    await _safe(lines, _pending(), lambda states: [
        "- Pending delivery (этот guild): "
        + (", ".join(f"`{k}`={v}" for k, v in sorted(states.items()))
           or "нет"),
    ])

    lines.append("_Управление — существующий Voice Control Center "
                 "(owner открывает, admin действует в рамках "
                 "permissions)._")
    return lines


# Известные kinds ui_bindings (см. SESSION_OWNERSHIP / handoff).
_BINDING_KINDS = ("info_panel", "squad_hub", "admin_hub")


async def collect_cards(bot: Any, guild: Any) -> list[str]:
    """Карточки: ui_bindings + repair-интенты (read-only).

    Показывает card kind, channel/message id, версию, состояние
    pending publication и repair-state. Никаких force-republish —
    только диагностика по существующим контрактам.
    """
    gid = int(guild.id)
    lines: list[str] = []

    async def _bindings() -> Any:
        from storage.ui_bindings_store import ui_bindings_store
        out: dict[str, list[dict[str, Any]]] = {}
        for kind in _BINDING_KINDS:
            try:
                out[kind] = await ui_bindings_store.get(gid, kind)
            except Exception:  # noqa: BLE001
                out[kind] = []
        return out

    await _safe(lines, _bindings(), lambda data: _render_bindings(data))

    # Repair-интенты активных турниров (Classic JsonStore).
    async def _repair() -> Any:
        from storage.json_store import store as json_store
        rows = []
        for t in json_store.all():
            if int(getattr(t, "guild_id", 0) or 0) != gid:
                continue
            rep = getattr(t, "card_repair", None)
            if rep:
                rows.append({
                    "tournament_id": str(t.id),
                    "channel_id": t.channel_id,
                    "state": rep.get("state"),
                    "recovery": bool(rep.get("recovery")),
                    "known_message_id": rep.get("known_message_id"),
                    "attempts": rep.get("attempts"),
                    "claimed_at": rep.get("claimed_at"),
                    "updated_at": rep.get("updated_at"),
                })
        return rows

    def _repair_lines(rows: list[dict[str, Any]],
                      title: str) -> list[str]:
        lines = [f"- Repair-интентов ({title}): **{len(rows)}**"]
        for r in rows[:5]:
            flags = []
            if r.get("recovery"):
                flags.append("recovery")
            if r.get("known_message_id"):
                flags.append(f"receipt#{r['known_message_id']}")
            fl = f" ({', '.join(flags)})" if flags else ""
            lines.append(
                f"  · `{r['tournament_id']}` канал "
                f"`{r['channel_id']}` state=`{r['state']}`{fl} "
                f"claim={_ts(r.get('claimed_at'))} "
                f"upd={_ts(r.get('updated_at'))}")
        if len(rows) > 5:
            lines.append(f"  · … ещё {len(rows) - 5} "
                         "(показаны первые 5)")
        return lines

    await _safe(lines, _repair(),
                lambda rows: _repair_lines(rows, "Classic"))

    # Ultimatum: repair_state активных турниров этого guild.
    async def _ult_repair() -> Any:
        from ultimatum.store import ultimatum_store
        rows = []
        for t in await ultimatum_store.list_active_all():
            if int(getattr(t, "guild_id", 0) or 0) != gid:
                continue
            rep = getattr(t, "repair_state", None)
            if rep:
                rows.append({
                    "tournament_id": t.id,
                    "channel_id": t.channel_id,
                    "state": rep.get("state"),
                    "recovery": bool(rep.get("recovery")),
                    "known_message_id": rep.get("known_message_id"),
                    "attempts": rep.get("attempts"),
                    "claimed_at": rep.get("claimed_at"),
                    "updated_at": rep.get("updated_at"),
                })
        return rows

    await _safe(lines, _ult_repair(),
                lambda rows: _repair_lines(rows, "Ultimatum"))

    lines.append("_Repair-действия — только через проверенные "
                 "card_repair/message_repair контракты; из хаба "
                 "мутаций нет._")
    return lines


def _binding_state(item: dict[str, Any]) -> str:
    mid = int(item.get("message_id") or 0)
    if mid == 0:
        return "intent"
    state = str((item.get("payload") or {}).get("state")
                or "published")
    return state


def _render_bindings(data: dict[str, list[dict[str, Any]]]) -> list[str]:
    lines: list[str] = []
    total = sum(len(v) for v in data.values())
    lines.append(f"- UI bindings: **{total}** записей")
    for kind, items in data.items():
        if not items:
            continue
        # Группируем по state: published / intent / relocated /
        # прочее — stale и unknown видны явно.
        by_state: dict[str, int] = {}
        for it in items:
            st = _binding_state(it)
            by_state[st] = by_state.get(st, 0) + 1
        summary = ", ".join(
            f"{st}={n}" for st, n in sorted(by_state.items()))
        latest = items[0]
        lines.append(
            f"  · `{kind}`: {len(items)} шт. ({summary}), "
            f"последний ch=`{latest.get('channel_id')}` "
            f"msg=`{latest.get('message_id')}` "
            f"v{latest.get('version')} ({_ts(latest.get('updated_at'))})"
        )
        if len(items) > 3:
            lines.append(f"    … показана сводка, записей "
                         f"{len(items)}")
    return lines


async def collect_settings(bot: Any, guild: Any) -> list[str]:
    """Настройки: сводка реестра без значений секретов.

    Feature-флаги показываются со значением; остальные ключи —
    только модуль/тип/статус consumers (значения могут быть
    чувствительными — не выгружаются в Discord).
    """
    from services import settings_registry as registry
    gid = int(guild.id)
    lines: list[str] = ["- Реестр настроек (без секретов):"]

    modules: dict[str, dict[str, int]] = {}
    for d in registry.all_defs():
        modules.setdefault(d.module, {"total": 0, "pending": 0})
        modules[d.module]["total"] += 1
        if d.consumers_pending:
            modules[d.module]["pending"] += 1
    for mod in sorted(modules):
        m = modules[mod]
        lines.append(
            f"  · `{mod}`: {m['total']} ключей"
            + (f" ({m['pending']} ожидают consumer)"
               if m["pending"] else ""))

    # Feature-флаги — публично-значимые, показываем значения.
    from services.settings_service import settings_service
    flags = [d for d in registry.all_defs()
             if d.key.startswith("feature.")]
    flag_lines = []
    for d in flags:
        try:
            val = await settings_service.get(gid, d.key)
            flag_lines.append(f"`{d.key}`={'on' if val else 'off'}")
        except Exception:  # noqa: BLE001
            flag_lines.append(f"`{d.key}`=?")
    if flag_lines:
        lines.append("- Флаги: " + ", ".join(flag_lines))

    try:
        gate = await settings_service.get(gid, "migration.operations_enabled")
        lines.append(
            f"- Migration gate: **{'ON' if gate else 'OFF'}** "
            "(должен оставаться OFF вне миграции)")
    except Exception:  # noqa: BLE001
        lines.append("- Migration gate: неизвестно")

    lines.append("_Изменение настроек — через Control Center "
                 "(settings.manage) или существующие команды._")
    return lines


async def collect_system(bot: Any, guild: Any) -> list[str]:
    """Система: service status, аудит, health привязок (без fetch)."""
    gid = int(guild.id)
    lines: list[str] = []

    async def _status() -> Any:
        from storage import admin_config_store as store
        return await store.list_service_status()

    await _safe(lines, _status(), lambda rows: [
        f"- Сервисов со статусом (глобально, все guild): "
        f"**{len(rows)}**",
        *[f"  · `{r.get('service')}` last_seen={_ts(r.get('last_seen'))}"
          for r in rows[:8]],
    ])

    async def _audit_count() -> Any:
        from storage import admin_config_store as store
        return await store.list_audit(guild_id=gid, limit=100)

    await _safe(lines, _audit_count(), lambda rows: [
        f"- Записей аудита guild (до 100): **{len(rows)}**",
    ])

    async def _bindings_health() -> Any:
        from services import binding_diagnostics as bd
        return await bd.diagnose_bindings(guild, fetch=False)

    await _safe(lines, _bindings_health(), lambda report: [
        "- Привязки (конфиг, без сетевой проверки): "
        + _render_binding_summary(report),
    ])

    lines.append("_Действия — Control Center /api/actions → "
                 "admin_action_requests (bot-side handlers)._")
    return lines


def _render_binding_summary(report: dict[str, Any]) -> str:
    summary = (report or {}).get("summary") or {}
    if not summary:
        return "нет данных"
    parts = [f"`{k}`={v}" for k, v in sorted(summary.items())]
    return ", ".join(parts) or "нет данных"


# ----------------------------------------------------------------------
# Диспетчер
# ----------------------------------------------------------------------

_COLLECTORS: dict[str, Callable[[Any, Any], Awaitable[list[str]]]] = {
    s.collector: globals()[s.collector] for s in SECTIONS
}


# Bounded-таймаут одного коллектора: зависший источник не должен
# держать Discord-interaction до истечения 3s/15m окна.
COLLECTOR_TIMEOUT = 15.0


async def collect_section(bot: Any, guild: Any,
                          section_key: str) -> list[str]:
    """Собрать строки раздела. Неизвестный key → [].

    Коллектор ограничен COLLECTOR_TIMEOUT — таймаут/ошибка
    источника → явный статус «недоступно», не пустые данные."""
    section = SECTION_BY_KEY.get(section_key)
    if section is None:
        return []
    fn = _COLLECTORS.get(section.collector)
    if fn is None:
        return ["- ⛔ коллектор не реализован"]
    try:
        return await asyncio.wait_for(
            fn(bot, guild), timeout=COLLECTOR_TIMEOUT)
    except asyncio.TimeoutError:
        logger.warning("admin_hub section %s timed out", section_key)
        return [f"- ⛔ раздел недоступен: `timeout "
                f"{int(COLLECTOR_TIMEOUT)}s`"]
    except Exception as exc:  # noqa: BLE001 — fail closed
        logger.warning("admin_hub section %s failed: %s",
                       section_key, exc)
        return [f"- ⛔ раздел недоступен: `{type(exc).__name__}`"]
