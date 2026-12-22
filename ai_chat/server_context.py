"""Живой контекст сервера и бота для ответов r!z3 AI.

Собирает структурированные сведения из реальных источников:
- команды бота — из ``bot.tree`` (актуальный список на момент запроса);
- каналы/роли/категории — из кэша ``discord.Guild``;
- панели сервера (роли, тикеты, рейтинги, правила и т.д.) — через
  ``services.channel_routing`` (настройки ``discord.*`` на гильдию);
- правила выдачи ролей — из ``services.role_catalog`` (каталог I8.8).

Контекст передаётся в AI только когда вопрос релевантен (см.
``detect_topics``), кэшируется наguild с TTL и никогда не
выдумывает: отсутствующие данные помечаются явно.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 300.0
_MAX_CHANNELS = 60
_MAX_ROLES = 40
_guild_cache: dict[int, tuple[float, str]] = {}
_commands_cache: tuple[float, str] | None = None

# ---------------------------------------------------------------------------
# Темы вопроса → фрагменты контекста
# ---------------------------------------------------------------------------

_TOPIC_RES = {
    "roles": re.compile(r"рол[ьиюе]|\broles?\b|рөл", re.IGNORECASE),
    "channels": re.compile(r"канал[аыу]?\b|\bchannels?\b", re.IGNORECASE),
    "commands": re.compile(
        r"команд[аыу]\b|\bcommands?\b|бұйрық|slash", re.IGNORECASE),
    "shop": re.compile(r"магазин|\bshop\b|дүкeн", re.IGNORECASE),
    "boost": re.compile(r"буст|\bboost", re.IGNORECASE),
    "levels": re.compile(
        r"уровен[ьи]|\blevels?\b|деңгей|ранг|\branks?\b|\bxp\b",
        re.IGNORECASE),
    "tickets": re.compile(
        r"тикет|\btickets?\b|шағым|обращени", re.IGNORECASE),
    "rules": re.compile(r"правил|\brules\b|ереж|регламент", re.IGNORECASE),
    "tournament": re.compile(
        r"турнир|\btournaments?\b|randomizer", re.IGNORECASE),
    "self": re.compile(
        r"кто ты|who are you|what can you|что ты умеешь|"
        r"не умеешь|\bcannot\b|\bcan'?t\b",
        re.IGNORECASE),
}

_ROUTE_LABELS = {
    "roles": "панель ролей",
    "tickets": "панель тикетов",
    "ratings": "панель рейтингов",
    "rules": "канал правил",
    "info": "инфо-панель",
    "status": "статус-канал",
    "chat": "основной чат",
    "ticket": "канал тикетов",
    "files": "канал файлов",
    "squad": "хаб отрядов",
    "recruitment": "рекрутинг",
    "welcome": "welcome-канал",
    "notifications": "уведомления",
    "logs": "логи",
    "rep_logs": "логи репутации",
    "social": "соц-панель",
    "bots": "панель ботов",
    "org": "орг-панель",
}

_SELF_TOPICS = {"commands", "self", "shop", "tournament"}


# ---------------------------------------------------------------------------
# Источники данных
# ---------------------------------------------------------------------------


def detect_topics(text: str) -> set[str]:
    """Какие темы серверного контекста релевантны сообщению."""
    topics: set[str] = set()
    for name, pattern in _TOPIC_RES.items():
        if pattern.search(text or ""):
            topics.add(name)
    return topics


def _walk_commands(commands: list[Any], prefix: str = "") -> list[str]:
    lines: list[str] = []
    for cmd in commands or []:
        name = getattr(cmd, "name", "") or ""
        desc = (getattr(cmd, "description", "") or "").strip()
        full = f"{prefix}/{name}" if prefix else f"/{name}"
        children = getattr(cmd, "commands", None)
        if children:
            for sub in _walk_commands(children, full):
                lines.append(sub)
        elif desc:
            lines.append(f"{full} — {desc}")
        else:
            lines.append(full)
    return lines


def _commands_text(bot: Any) -> str:
    """Актуальный список slash-команд бота (кэш 5 мин)."""
    global _commands_cache
    tree = getattr(getattr(bot, "tree", None), "get_commands", None)
    if tree is None:
        return "Команды бота: список недоступен."
    now = time.monotonic()
    if _commands_cache and now - _commands_cache[0] < _CACHE_TTL_SECONDS:
        return _commands_cache[1]
    try:
        lines = _walk_commands(tree())
        text = "Команды бота:\n" + "\n".join(f"- {line}" for line in lines)
    except Exception:
        logger.debug("server_context: command tree walk failed", exc_info=True)
        text = "Команды бота: список недоступен."
    _commands_cache = (now, text)
    return text


def _channel_line(channel: Any) -> str:
    cid = getattr(channel, "id", 0)
    name = getattr(channel, "name", "?") or "?"
    category = getattr(getattr(channel, "category", None), "name", None)
    topic = (getattr(channel, "topic", "") or "").strip()
    parts = [f"- {name} (<#{cid}>)"]
    if category:
        parts.append(f"категория: {category}")
    if topic:
        parts.append(f"о канале: {topic[:120]}")
    return " | ".join(parts)


def _role_line(role: Any) -> str:
    rid = getattr(role, "id", 0)
    name = getattr(role, "name", "?") or "?"
    return f"- {name} (<@&{rid}>)"


def _guild_structure(guild: Any, guild_id: int) -> str:
    """Каналы, роли и привязанные панели гильдии (кэш 5 мин)."""
    now = time.monotonic()
    cached = _guild_cache.get(guild_id)
    if cached and now - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]

    sections: list[str] = []

    channels = [c for c in (getattr(guild, "channels", []) or [])
                if getattr(c, "id", None)]
    if channels:
        lines = [_channel_line(c) for c in channels[:_MAX_CHANNELS]]
        more = f" …и ещё {len(channels) - _MAX_CHANNELS}" if len(channels) > _MAX_CHANNELS else ""
        sections.append("Каналы сервера:\n" + "\n".join(lines) + more)
    else:
        sections.append("Каналы сервера: данные недоступны (кэш Discord пуст).")

    roles = [r for r in (getattr(guild, "roles", []) or [])
             if getattr(r, "id", 0) and not getattr(r, "is_default", False)
             and getattr(r, "name", "") != "@everyone"]
    if roles:
        lines = [_role_line(r) for r in roles[:_MAX_ROLES]]
        more = f" …и ещё {len(roles) - _MAX_ROLES}" if len(roles) > _MAX_ROLES else ""
        sections.append("Роли сервера:\n" + "\n".join(lines) + more)
    else:
        sections.append("Роли сервера: данные недоступны (кэш Discord пуст).")

    panels = _panel_routes_text(guild_id, guild)
    if panels:
        sections.append("Панели и служебные каналы:\n" + panels)

    text = "\n\n".join(sections)
    _guild_cache[guild_id] = (now, text)
    return text


def _panel_routes_text(guild_id: int, guild: Any) -> str:
    try:
        from services import channel_routing
    except Exception:
        return ""
    lines: list[str] = []
    for route in channel_routing.ROUTE_SETTINGS:
        try:
            cid = channel_routing.configured_id(guild_id, route)
        except Exception:
            cid = 0
        if not cid:
            continue
        channel = None
        try:
            channel = guild.get_channel(cid)
        except Exception:
            channel = None
        label = _ROUTE_LABELS.get(route, route)
        if channel is not None:
            name = getattr(channel, "name", "") or ""
            lines.append(f"- {label}: {name} (<#{cid}>)")
        else:
            # ID настроен, но канал не виден в кэше — не утверждаем,
            # что его нет: помечаем как требующее проверки.
            lines.append(
                f"- {label}: настроен ID {cid}, канал не найден "
                "в кэше — возможно удалён или переименован"
            )
    return "\n".join(lines)


def _role_rules_text(guild_id: int) -> str:
    """Правила выдачи ролей из утверждённого каталога I8.8."""
    try:
        from services import role_catalog
    except Exception:
        return "Правила выдачи ролей: каталог недоступен."
    try:
        rmap = role_catalog.role_map(guild_id)
    except Exception:
        rmap = {}

    def mention(key: str) -> str:
        rid = rmap.get(key)
        return f" (<@&{rid}>)" if rid else ""

    lines = ["Как выдаются роли (панель ролей):"]
    regular = role_catalog.by_group(role_catalog.GROUP_REGULAR)
    if regular:
        names = ", ".join(
            f"{a.name}{mention(a.id)}" for a in regular[:15]
        )
        lines.append(f"- Цветовые роли (self-assign): {names}")
    booster = role_catalog.by_group(role_catalog.GROUP_BOOSTER)
    if booster:
        names = ", ".join(
            f"{a.name}{mention(a.id)}" for a in booster[:5]
        )
        lines.append(
            "- Бустерские цвета (self-assign, нужен буст-сервер): "
            + names
        )
    notif = role_catalog.by_group(role_catalog.GROUP_NOTIFICATION)
    if notif:
        names = ", ".join(
            f"{a.name}{mention(a.id)}" for a in notif[:3]
        )
        lines.append(f"- Роли уведомлений (self-assign): {names}")
    functional = role_catalog.by_group(role_catalog.GROUP_FUNCTIONAL)
    if functional:
        self_assign = [
            a for a in functional
            if a.id in role_catalog.GENDER_KEYS or a.self_assign
        ]
        admin_only = [
            a for a in functional
            if a.id in role_catalog.ADMIN_ONLY_KEYS
        ]
        if self_assign:
            names = ", ".join(
                f"{a.name}{mention(a.id)}" for a in self_assign[:6]
            )
            lines.append(f"- Self-assign (пол и др.): {names}")
        if admin_only:
            names = ", ".join(a.name for a in admin_only[:6])
            lines.append(
                f"- Только администрация выдают вручную: {names}"
            )
    return "\n".join(lines)


def _levels_text() -> str:
    try:
        from utils.ranks import RANKS
        top = RANKS[-1][0] if RANKS else "?"
        bottom = RANKS[0][0] if RANKS else "?"
        return (
            "Уровни и ранги: уровень 1–100, ранг от "
            f"{bottom} до {top} (лестница Free Fire CS). "
            "Текущий уровень, XP и ранг видны в профиле "
            "(/profile). XP начисляется за события и активность "
            "на сервере."
        )
    except Exception:
        return (
            "Уровни и ранги: уровень и XP начисляются за активность "
            "и события; ранг виден в профиле (/profile)."
        )


def _boost_text() -> str:
    return (
        "Бустерство: роль бустера сервера открывает эксклюзивные "
        "цветовые роли на панели ролей (раздел «цвет бустера»), "
        "а также некоторые функции, требующие буст (например, "
        "редактирование presence-статуса). Точный список "
        "бустерских преимуществ зависит от настроек сервера."
    )


def _shop_text() -> str:
    return (
        "Магазин: команда /shop — покупка предметов за внутреннюю "
        "валюту (баланс). Некоторые предметы требуют определённый "
        "уровень. Баланс и инвентарь — через профиль и магазин."
    )


def _tickets_text(guild_id: int, guild: Any) -> str:
    panels = _panel_routes_text(guild_id, guild)
    ticket_line = next(
        (ln for ln in panels.splitlines() if "тикет" in ln.lower()),
        None,
    )
    base = (
        "Тикеты: обращения в администрацию оформляются через "
        "тикет-панель — там создаётся личный канал для диалога "
        "с администрацией."
    )
    return base + (f"\n{ticket_line}" if ticket_line else "")


def _rules_text(guild_id: int, guild: Any) -> str:
    panels = _panel_routes_text(guild_id, guild)
    rule_line = next(
        (ln for ln in panels.splitlines() if "правил" in ln.lower()),
        None,
    )
    base = "Правила сервера: читайте канал правил перед участием."
    return base + (f"\n{rule_line}" if rule_line else "")


def _tournament_text() -> str:
    return (
        "Турниры: /tournament create — создать турнир, "
        "/tournament delete — удалить, /randomizer — случайное "
        "распределение по командам. Карточка турнира показывает "
        "фазы, матчи и кнопку выбора победителя для организатора."
    )


def _self_text(commands_block: str) -> str:
    return (
        "r!z3 — Discord-бот этого сервера: турниры, роли, "
        "рейтинги, магазин, тикеты, AI-чат (ответы по mention/reply), "
        "presence-статусы. Ограничения: нет доступа к реальному "
        "времени, личным данным и действиям вне Discord; "
        "не может выдавать роли, менять настройки сервера или "
        "выполнять действия администратора.\n\n" + commands_block
    )


# ---------------------------------------------------------------------------
# Сборка контекста
# ---------------------------------------------------------------------------


async def build_server_context(
    bot: Any,
    guild: Any,
    text: str,
) -> str | None:
    """Сформировать блок «Server context» для user-content.

    Возвращает None, если вопрос не про сервер/бота — тогда
    контекст не передаётся и промпт работает как раньше.
    """
    topics = detect_topics(text)
    if not topics:
        return None
    if guild is None:
        return None
    guild_id = getattr(guild, "id", None)
    if guild_id is None:
        return None

    parts: list[str] = []

    wants_structure = bool(topics & {"channels", "roles", "tickets", "rules"})
    if wants_structure:
        parts.append(_guild_structure(guild, int(guild_id)))

    if "roles" in topics:
        parts.append(_role_rules_text(int(guild_id)))

    if "commands" in topics or "self" in topics:
        parts.append(_commands_text(bot))

    if "self" in topics:
        parts.append(_self_text(""))

    if "levels" in topics:
        parts.append(_levels_text())

    if "boost" in topics:
        parts.append(_boost_text())

    if "shop" in topics:
        parts.append(_shop_text())

    if "tickets" in topics:
        parts.append(_tickets_text(int(guild_id), guild))

    if "rules" in topics:
        parts.append(_rules_text(int(guild_id), guild))

    if "tournament" in topics:
        parts.append(_tournament_text())

    if not parts:
        return None
    return (
        "Server context (live data from Discord/config — the only "
        "source of truth for names and IDs; it may be incomplete):\n"
        + "\n\n".join(parts)
    )
