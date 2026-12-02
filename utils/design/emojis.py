"""Централизованная библиотека эмодзи дизайн-системы r!z3 Social 5.0.

EMOJI_IDS — словарь «имя -> ID кастомного эмодзи Discord».
Пользователь заполняет ID после загрузки эмодзи на сервер.
Пока ID не задан — используется unicode-fallback из FALLBACKS.

RZ_EMOJI_SPECS — provisional registry для Soft Matte / Duotone
эмодзи с префиксом ``rz_``. Окончательный каталог формируется после
SESSION 10; до этого все записи работают через Unicode fallback.

Формат значения:
- "1234567890123456789" — ID, имя эмодзи на сервере = ключу/``rz_*``
- "emoji_name:1234567890123456789" — ID + имя эмодзи на сервере
  отличается от ключа (например PNG assets/emojis/coins.png
  загружен как эмодзи "coins", а ключ остаётся "coin").
- "<:name:id>" / "<a:name:id>" — полный Discord custom emoji tag.

Env-конфигурация (production/staging независимы, ID не коммитятся):

    RZ3_EMOJI_PROFILE=production|staging
    RZ3_EMOJI_PRODUCTION_HEART=1234567890123456789
    RZ3_EMOJI_STAGING_HEART=2234567890123456789:rz_heart_staging
    RZ3_EMOJI_HEART=<a:rz_heart:1234567890123456789>   # generic override

Порядок разрешения для ``rz_*``/aliases: profile env -> generic env ->
EMOJI_IDS -> Unicode fallback. Для legacy-ключей сохраняется старый
путь EMOJI_IDS -> config.get_emoji -> FALLBACKS.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

# Заполнить после загрузки эмодзи на Discord-сервер.
# Пример: "coin": "1234567890123456789",
# Пример с другим именем: "coin": "coins:1234567890123456789",
EMOJI_IDS: dict[str, str] = {
    # --- Экономика ---
    "coin": "",
    "money": "",
    "bank": "",
    "shop": "",
    "gift": "",
    "daily": "",
    "bet": "",
    # --- Профиль / рейтинг ---
    "profile": "",
    "rating": "",
    "trophy": "",
    "medal": "",
    "target": "",
    "crown": "",
    # --- Турнир ---
    "tournament": "",
    "sword": "",
    "team": "",
    "room": "",
    "winner": "",
    "skull": "",
    # --- Статус / уведомления ---
    "success": "",
    "error": "",
    "warning": "",
    "info": "",
    "loading": "",
    "check": "",
    "cross": "",
    "pin": "",
    "megaphone": "",
    # --- Навигация ---
    "back": "",
    "forward": "",
    "refresh": "",
    "dropdown": "",
    "arrow_left": "",
    "arrow_right": "",
    "settings": "",
    "eye": "",
    # --- Игры ---
    "game": "",
    "dice": "",
    "slots": "",
    "roulette": "",
    "rps": "",
    "brain": "",
    # --- Драфт / матч ---
    "draft": "",
    "match": "",
    "screenshot": "",
    "stats": "",
    "damage": "",
    # --- Free Fire ---
    "freefire": "",
    # --- Кейсы / питомцы ---
    "case_basic": "",
    "case_premium": "",
    "case_elite": "",
    "pet": "",
    # --- Прочее ---
    "sparkle": "",
    "star": "",
    "clock": "",
    "fire": "",
    "ice": "",
    "comment": "",
    "announce": "",
    "new": "",
    "delete": "",
    "block": "",
    "question": "",
    "link": "",
    # --- Assets 2.0 (PNG в assets/emojis/, см. EMOJI_ASSETS_V2.md) ---
    "arcade": "",
    "boost": "",
    "favorite": "",
    "home": "",
    "inventory": "",
    "moderation": "",
    "music": "",
    "partners": "",
    "rules": "",
    "security": "",
    "streams": "",
    "support": "",
}

# Unicode-fallback на случай, если кастомный эмодзи не загружен.
FALLBACKS: dict[str, str] = {
    "coin": "🪙",
    "money": "💰",
    "bank": "🏦",
    "shop": "🛒",
    "gift": "🎁",
    "daily": "📅",
    "bet": "🎲",
    "profile": "👤",
    "rating": "📈",
    "trophy": "🏆",
    "medal": "🏅",
    "target": "🎯",
    "crown": "👑",
    "tournament": "🏆",
    "sword": "⚔️",
    "team": "👥",
    "room": "🚪",
    "winner": "🥇",
    "skull": "💀",
    "success": "✅",
    "error": "❌",
    "warning": "⚠️",
    "info": "ℹ️",
    "loading": "⏳",
    "check": "☑️",
    "cross": "❎",
    "pin": "📌",
    "megaphone": "📢",
    "back": "◀️",
    "forward": "▶️",
    "refresh": "🔄",
    "dropdown": "🔽",
    "arrow_left": "⬅️",
    "arrow_right": "➡️",
    "settings": "⚙️",
    "eye": "👁️",
    "game": "🎮",
    "dice": "🎲",
    "slots": "🎰",
    "roulette": "🎡",
    "rps": "✊",
    "brain": "🧠",
    "draft": "📝",
    "match": "⚔️",
    "screenshot": "📸",
    "stats": "📊",
    "damage": "💥",
    "freefire": "🔥",
    "case_basic": "📦",
    "case_premium": "🎁",
    "case_elite": "💎",
    "pet": "🐾",
    "sparkle": "✨",
    "star": "⭐",
    "clock": "🕐",
    "fire": "🔥",
    "ice": "❄️",
    "comment": "💬",
    "announce": "📣",
    "new": "🆕",
    "delete": "🗑️",
    "block": "🚫",
    "question": "❓",
    "link": "🔗",
    # --- Assets 2.0 ---
    "arcade": "🕹️",
    "boost": "⬆️",
    "favorite": "❤️",
    "home": "🏠",
    "inventory": "🎒",
    "moderation": "🛡️",
    "music": "🎵",
    "partners": "🤝",
    "rules": "📜",
    "security": "🔒",
    "streams": "📺",
    "support": "🛟",
}


# ---------------------------------------------------------------------------
# r!z3 Social 5.0 emoji registry (provisional until SESSION 10 catalog)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EmojiSpec:
    """Описание одного ``rz_*`` emoji.

    ``key`` — логический ключ без префикса (``heart``);
    ``discord_name`` — имя на Discord-сервере (``rz_heart``).
    ``fallback`` может быть ``None`` для чисто декоративных эмодзи:
    тогда при отсутствии custom ID текст остаётся без эмодзи.
    ``style``: matte | duotone | rank — визуальная иерархия для
    будущих ассетов; ``category``: decorative|social|gaming|economy|system.
    """

    key: str
    discord_name: str
    category: str
    fallback: str | None
    animated: bool = False
    aliases: tuple[str, ...] = ()
    style: str = "matte"
    decorative: bool = False
    hierarchy: str = "base"
    provisional: bool = True


def _rz(
    key: str,
    category: str,
    fallback: str | None,
    *,
    aliases: tuple[str, ...] = (),
    animated: bool = False,
    style: str = "matte",
    decorative: bool = False,
    hierarchy: str = "base",
) -> EmojiSpec:
    return EmojiSpec(
        key=key,
        discord_name=f"rz_{key}",
        category=category,
        fallback=fallback,
        animated=animated,
        aliases=aliases,
        style=style,
        decorative=decorative,
        hierarchy=hierarchy,
    )


RZ_EMOJI_SPECS: dict[str, EmojiSpec] = {
    spec.key: spec
    for spec in (
        # Decorative — Soft Matte, минимум в тексте.
        _rz("heart", "decorative", "❤️", aliases=("favorite",), decorative=True),
        _rz("sparkle", "decorative", "✨", aliases=("a_sparkle",), decorative=True),
        _rz("moon", "decorative", "🌙", decorative=True),
        _rz("flower", "decorative", "🌸", decorative=True),
        _rz("star", "decorative", "⭐", aliases=("a_star",), decorative=True),
        _rz("cloud", "decorative", None, decorative=True),
        # Social — duotone, социальная идентичность важнее рейтинга.
        _rz("profile", "social", "👤", style="duotone"),
        _rz("friends", "social", "👥", aliases=("team", "partners"), style="duotone"),
        _rz("ring", "social", "💍", style="duotone"),
        _rz("cake", "social", "🎂", style="duotone"),
        _rz("chat", "social", "💬", aliases=("comment",), style="duotone"),
        _rz("rep", "social", "🌟", style="duotone", hierarchy="social"),
        # Gaming — duotone functional icons.
        _rz("trophy", "gaming", "🏆", aliases=("tournament",), style="duotone"),
        _rz("match", "gaming", "⚔️", aliases=("sword",), style="duotone"),
        _rz("shield", "gaming", "🛡️", aliases=("moderation",), style="duotone"),
        _rz("kill", "gaming", "💀", aliases=("skull",), style="duotone"),
        _rz("crown", "gaming", "👑", aliases=("winner",), style="duotone", hierarchy="rank"),
        _rz("streak", "gaming", "🔥", aliases=("fire",), style="matte"),
        # Economy — duotone functional icons.
        _rz("coin", "economy", "🪙", aliases=("money",), style="duotone"),
        _rz("wallet", "economy", "👛", aliases=("bank",), style="duotone"),
        _rz("gift", "economy", "🎁", style="duotone"),
        _rz("shop", "economy", "🛒", style="duotone"),
        _rz("item", "economy", "🎒", aliases=("inventory",), style="duotone"),
        _rz("gem", "economy", "💎", aliases=("case_elite",), style="duotone", hierarchy="reward"),
        # System — duotone functional icons.
        _rz("check", "system", "✅", aliases=("success",), style="duotone"),
        _rz("cross", "system", "❌", aliases=("error",), style="duotone"),
        _rz("warn", "system", "⚠️", aliases=("warning",), style="duotone"),
        _rz("time", "system", "🕐", aliases=("clock",), style="duotone"),
        _rz("lock", "system", "🔒", aliases=("security", "block"), style="duotone"),
        _rz("info", "system", "ℹ️", style="duotone"),
    )
}

_RZ_BY_NAME = {spec.discord_name: spec for spec in RZ_EMOJI_SPECS.values()}
_RZ_ALIASES: dict[str, str] = {}
for _spec in RZ_EMOJI_SPECS.values():
    for _alias in (_spec.key, _spec.discord_name, *_spec.aliases):
        _RZ_ALIASES[_alias] = _spec.key


@dataclass(frozen=True)
class ParsedEmoji:
    name: str
    emoji_id: int
    animated: bool


@dataclass(frozen=True)
class EmojiResolution:
    """Результат разрешения эмодзи для текста и компонентов."""

    text: str
    custom: bool = False
    discord_name: str | None = None
    emoji_id: int | None = None
    animated: bool = False
    fallback: str | None = None
    source: str = "fallback"
    fallback_used: bool = False


_FULL_TAG_RE = re.compile(r"^<(?P<anim>a?):(?P<name>[A-Za-z0-9_]+):(?P<id>\d+)>$")
_NAME_RE = re.compile(r"^[a-z0-9_]{2,32}$")
_ANIM_TRUE = {"a", "animated", "true", "1", "yes"}


def _spec_for(name: str) -> EmojiSpec | None:
    key = _RZ_ALIASES.get(name)
    return RZ_EMOJI_SPECS.get(key) if key else None


def _emoji_profile() -> str:
    raw = os.getenv("RZ3_EMOJI_PROFILE", "production").strip().lower()
    if raw in {"production", "prod"}:
        return "production"
    if raw == "staging":
        return "staging"
    if raw:
        logger.warning("Invalid RZ3_EMOJI_PROFILE=%r; using production", raw)
    return "production"


def _valid_name(name: str, *, require_rz: bool) -> bool:
    if not _NAME_RE.fullmatch(name):
        return False
    return not require_rz or name.startswith("rz_")


def _valid_id(emoji_id: str) -> bool:
    return emoji_id.isdigit() and 15 <= len(emoji_id) <= 20


def _parse_custom_value(
    raw: str,
    *,
    default_name: str,
    require_rz: bool = False,
    source: str = "env",
) -> ParsedEmoji | None:
    """Распарсить ID/name:id/<:name:id>/<a:name:id> в ParsedEmoji."""
    value = str(raw or "").strip()
    if not value:
        return None

    name = default_name
    emoji_id = ""
    animated = False

    tag = _FULL_TAG_RE.fullmatch(value)
    if tag:
        animated = bool(tag.group("anim"))
        name = tag.group("name")
        emoji_id = tag.group("id")
    else:
        parts = value.split(":")
        if len(parts) == 1:
            emoji_id = parts[0]
        elif len(parts) == 2:
            left, right = parts
            if left.isdigit() and right.lower() in _ANIM_TRUE:
                emoji_id, animated = left, True
            elif right.isdigit():
                name, emoji_id = left, right
            else:
                logger.warning("Invalid emoji value %r from %s", value, source)
                return None
        elif len(parts) == 3:
            name, emoji_id, flag = parts
            animated = flag.lower() in _ANIM_TRUE
        else:
            logger.warning("Invalid emoji value %r from %s", value, source)
            return None

    if not _valid_id(emoji_id):
        logger.warning("Invalid emoji ID %r from %s", emoji_id, source)
        return None
    if not _valid_name(name, require_rz=require_rz):
        logger.warning(
            "Invalid emoji name %r from %s (rz_* names required for registry)",
            name,
            source,
        )
        return None
    return ParsedEmoji(name=name, emoji_id=int(emoji_id), animated=animated)


def _tag(parsed: ParsedEmoji) -> str:
    if parsed.animated:
        return f"<a:{parsed.name}:{parsed.emoji_id}>"
    return f"<:{parsed.name}:{parsed.emoji_id}>"


def _resolution_custom(parsed: ParsedEmoji, *, source: str) -> EmojiResolution:
    return EmojiResolution(
        text=_tag(parsed),
        custom=True,
        discord_name=parsed.name,
        emoji_id=parsed.emoji_id,
        animated=parsed.animated,
        source=source,
        fallback_used=False,
    )


def _resolution_text(
    text: str | None,
    *,
    source: str,
    fallback_used: bool = True,
) -> EmojiResolution:
    value = text or ""
    return EmojiResolution(
        text=value,
        fallback=value or None,
        source=source,
        fallback_used=fallback_used,
    )


def _guild_has_emoji(guild: Any, discord_name: str, emoji_id: int) -> bool:
    """Проверить кэш guild.emojis, если guild передан.

    Если guild или кэш недоступны — не блокируем custom emoji
    (Discord сам не отдаёт список до готовности клиента). Известное
    отсутствие emoji переводит resolver на fallback.
    """
    if guild is None:
        return True
    emojis = getattr(guild, "emojis", None)
    if emojis is None:
        return True
    try:
        for emoji in emojis:
            if int(getattr(emoji, "id", 0) or 0) == int(emoji_id):
                return True
            if getattr(emoji, "name", None) == discord_name:
                return True
        return False
    except Exception:  # noqa: BLE001 — не ломать рендер из-за кэша
        return True


def _custom_or_fallback(
    parsed: ParsedEmoji | None,
    *,
    guild: Any,
    fallback: str | None,
    source: str,
) -> EmojiResolution:
    if parsed is not None and _guild_has_emoji(guild, parsed.name, parsed.emoji_id):
        return _resolution_custom(parsed, source=source)
    if parsed is not None:
        source = "guild_missing"
    return _resolution_text(fallback, source=source)


def _rz_custom(spec: EmojiSpec, requested: str) -> tuple[ParsedEmoji | None, str]:
    """Найти custom ID для rz-spec: env profile -> generic -> EMOJI_IDS."""
    profile = _emoji_profile()
    profile_var = f"RZ3_EMOJI_{profile.upper()}_{spec.key.upper()}"
    generic_var = f"RZ3_EMOJI_{spec.key.upper()}"
    for var in (profile_var, generic_var):
        raw = os.getenv(var)
        if not raw:
            continue
        parsed = _parse_custom_value(
            raw,
            default_name=spec.discord_name,
            require_rz=True,
            source=var,
        )
        if parsed is not None:
            return parsed, f"env:{var}"

    candidates = [spec.discord_name, spec.key]
    if requested not in candidates:
        candidates.append(requested)
    seen: set[str] = set()
    for key in candidates:
        if key in seen:
            continue
        seen.add(key)
        raw = EMOJI_IDS.get(key)
        if not raw:
            continue
        parsed = _parse_custom_value(
            raw,
            default_name=spec.discord_name,
            require_rz=False,
            source=f"EMOJI_IDS[{key}]",
        )
        if parsed is not None:
            return parsed, f"emoji_ids:{key}"
    return None, "fallback"


def _legacy_custom(requested: str) -> tuple[ParsedEmoji | EmojiResolution | None, str]:
    raw = EMOJI_IDS.get(requested)
    if raw:
        parsed = _parse_custom_value(
            raw,
            default_name=requested,
            require_rz=False,
            source=f"EMOJI_IDS[{requested}]",
        )
        if parsed is not None:
            return parsed, f"emoji_ids:{requested}"

    try:
        from config import DECORATIVE_EMOJI_KEYS, get_emoji

        if requested not in DECORATIVE_EMOJI_KEYS:
            result = get_emoji(requested)
            if result and result != requested:
                if result.startswith("<"):
                    tag = _FULL_TAG_RE.fullmatch(result.strip())
                    if tag:
                        parsed = ParsedEmoji(
                            name=tag.group("name"),
                            emoji_id=int(tag.group("id")),
                            animated=bool(tag.group("anim")),
                        )
                        return parsed, "config"
                return _resolution_text(result, source="config"), "config"
    except Exception:  # config optional in tests/tools
        logger.debug("config emoji lookup failed for %r", requested, exc_info=True)
    return None, "fallback"


def resolve_emoji(name: str, *, guild: Any = None) -> EmojiResolution:
    """Разрешить логический ключ/alias/``rz_*`` в EmojiResolution.

    ``guild`` — опциональный guild для проверки доступности custom
    emoji по кэшу ``guild.emojis``; при известном отсутствии возвращается
    fallback вместо битого тега.
    """
    requested = str(name or "").strip().lower()
    if not requested:
        return _resolution_text("", source="empty")

    spec = _spec_for(requested)
    if spec is not None:
        parsed, source = _rz_custom(spec, requested)
        return _custom_or_fallback(
            parsed,
            guild=guild,
            fallback=spec.fallback,
            source=source,
        )

    legacy, source = _legacy_custom(requested)
    if isinstance(legacy, ParsedEmoji):
        return _custom_or_fallback(
            legacy,
            guild=guild,
            fallback=FALLBACKS.get(requested),
            source=source,
        )
    if isinstance(legacy, EmojiResolution):
        # config вернул unicode/текст — custom-часть не нужна.
        if legacy.custom and legacy.discord_name and legacy.emoji_id:
            parsed = ParsedEmoji(
                name=legacy.discord_name,
                emoji_id=legacy.emoji_id,
                animated=legacy.animated,
            )
            return _custom_or_fallback(
                parsed,
                guild=guild,
                fallback=legacy.fallback,
                source=source,
            )
        return legacy
    return _resolution_text(
        FALLBACKS.get(requested, requested),
        source="fallback",
    )


def em(name: str, *, guild: Any = None) -> str:
    """Получить строку эмодзи: кастомный <:`name`:id> или unicode-fallback.

    EMOJI_IDS[name] может быть "id" (имя эмодзи = ключу) или
    "discord_name:id", если имя загруженного эмодзи отличается.
    Для ``rz_*``/aliases приоритет — RZ3_EMOJI_* env, затем EMOJI_IDS,
    затем Unicode fallback.
    """
    return resolve_emoji(name, guild=guild).text


def _looks_like_unicode_emoji(text: str) -> bool:
    """Грубая проверка, что строка похожа на unicode emoji/текст-символ."""
    if not text:
        return False
    if text.startswith("<"):
        return bool(_FULL_TAG_RE.fullmatch(text.strip()))
    # Unicode emoji/символы не-ASCII; обычные буквы/цифры не считаем emoji.
    return any(ord(ch) > 0x2000 for ch in text)


def emoji_component(name: str, *, guild: Any = None) -> Any | None:
    """Emoji для Button/SelectOption.

    Возвращает ``discord.PartialEmoji`` для custom emoji, unicode-строку
    для fallback или ``None`` (чисто декоративный/неизвестный ключ без
    fallback). Использовать вместо вставки ``<:name:id>`` в label —
    Discord не рендерит custom tags внутри подписей кнопок/options.
    """
    res = resolve_emoji(name, guild=guild)
    if res.custom and res.discord_name and res.emoji_id:
        try:
            import discord

            return discord.PartialEmoji(
                name=res.discord_name,
                id=res.emoji_id,
                animated=res.animated,
            )
        except Exception:  # noqa: BLE001 — без discord в exotic env
            return res.text
    if res.fallback and _looks_like_unicode_emoji(res.fallback):
        return res.fallback
    return None
