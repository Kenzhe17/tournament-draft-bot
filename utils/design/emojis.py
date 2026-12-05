"""Централизованная библиотека эмодзи дизайн-системы r!z3 Social 5.0.

EMOJI_IDS — словарь «имя -> ID кастомного эмодзи Discord».
Пользователь заполняет ID после загрузки эмодзи на сервер.
Пока ID не задан — используется unicode-fallback из FALLBACKS.

RZ_EMOJI_SPECS — финальный каталог Server Makeover 5.0
(77 логических ключей): 73 статических + 4 анимированных.
Группы: identity(5), social(8), economy(10), competitive(7),
system(10), hof(8), hof_badge(5), whoami(6), shop_rarity(4),
rank(10), animated(4). Графические файлы и Discord IDs не
требуются — все записи работают через Unicode fallback до
загрузки ассетов (ассеты отложены, ASSET_MANIFEST.md).
Полный каталог и примеры: docs/design/EMOJI_REGISTRY.md.

Ключи снятого каталога (104 ключа) остаются разрешимыми через
``_RZ_COMPAT`` — compat-перенаправление на канонический ключ,
не являющееся членом реестра.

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
# r!z3 Server Makeover 5.0 emoji registry — ФИНАЛЬНЫЙ каталог (77 ключей)
#
# Группы (канонический счёт = 77):
#   identity(5) social(8) economy(10) competitive(7) system(10)
#   hof(8) hof_badge(5) whoami(6) shop_rarity(4) rank(10) animated(4)
# Снятые ключи каталога 104 → _RZ_COMPAT (compat, не канон).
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
    if category == "animated" and not animated:
        raise ValueError(f"rz_{key}: category 'animated' requires animated=True")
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
        provisional=False,
    )


RZ_EMOJI_SPECS: dict[str, EmojiSpec] = {
    spec.key: spec
    for spec in (
        # ===================== IDENTITY (5) =====================
        _rz("heart", "identity", "❤️", decorative=True),
        _rz("sparkle", "identity", "✨", decorative=True),
        _rz("moon", "identity", "🌙", decorative=True),
        _rz("flower", "identity", "🌸", decorative=True),
        _rz("star", "identity", "⭐", decorative=True),
        # ===================== SOCIAL (8) =====================
        _rz("profile", "social", "👤", style="duotone"),
        _rz("group", "social", "👪", style="duotone"),
        _rz("ring", "social", "💍", style="duotone"),
        _rz("cake", "social", "🎂", style="duotone"),
        _rz("rep", "social", "🌟", style="duotone", hierarchy="social"),
        _rz("invite", "social", "📩", style="duotone"),
        _rz("friends", "social", "🧑‍🤝‍🧑", style="duotone"),
        _rz("chat", "social", "💬", style="duotone"),
        # ===================== ECONOMY (10) =====================
        _rz("coin", "economy", "🪙", style="duotone"),
        _rz("wallet", "economy", "👛", style="duotone"),
        _rz("bank", "economy", "🏦", style="duotone"),
        _rz("gift", "economy", "🎁", style="duotone"),
        _rz("shop", "economy", "🛒", style="duotone"),
        _rz("item", "economy", "🎒", style="duotone"),
        _rz("daily", "economy", "📅", style="duotone"),
        _rz("case", "economy", "📦", style="duotone"),
        _rz("bet", "economy", "🎲", style="duotone"),
        _rz("transfer", "economy", "💸", style="duotone"),
        # ===================== COMPETITIVE (7) =====================
        _rz("trophy", "competitive", "🏆", style="duotone"),
        _rz("match", "competitive", "⚔️", style="duotone"),
        _rz("crown", "competitive", "👑", style="duotone", hierarchy="rank"),
        _rz("streak", "competitive", "🔥", style="matte"),
        _rz("shield", "competitive", "🛡️", style="duotone"),
        _rz("screenshot", "competitive", "📸", style="duotone"),
        _rz("blackjack", "competitive", "🃏", style="duotone"),
        # ===================== SYSTEM (10) =====================
        _rz("check", "system", "✅", style="duotone"),
        _rz("cross", "system", "❌", style="duotone"),
        _rz("warn", "system", "⚠️", style="duotone"),
        _rz("time", "system", "🕐", style="duotone"),
        _rz("lock", "system", "🔒", style="duotone"),
        _rz("info", "system", "ℹ️", style="duotone"),
        _rz("settings", "system", "⚙️", style="duotone"),
        _rz("bell", "system", "🔔", style="duotone"),
        _rz("history", "system", "🗂️", style="duotone"),
        _rz("search", "system", "🔍", style="duotone"),
        # ============ HALL OF FAME / PROGRESS (8) ============
        _rz("podium_gold", "hof", "🥇", style="duotone", hierarchy="rank"),
        _rz("podium_silver", "hof", "🥈", style="duotone", hierarchy="rank"),
        _rz("podium_bronze", "hof", "🥉", style="duotone", hierarchy="rank"),
        _rz("trend_up", "hof", "📈", style="duotone"),
        _rz("trend_down", "hof", "📉", style="duotone"),
        _rz("weekly", "hof", "🗓️", style="duotone"),
        _rz("achievement", "hof", "🏅", style="duotone", decorative=True),
        _rz("whoami", "hof", "🔮", style="duotone"),
        # ======== HALL OF FAME WINNER BADGES (5) ========
        _rz("hof_elo", "hof_badge", "🥇", style="duotone", hierarchy="rank"),
        _rz("hof_ultimatum", "hof_badge", "🎯", style="duotone", hierarchy="rank"),
        _rz("hof_economy", "hof_badge", "🪙", style="duotone", hierarchy="rank"),
        _rz("hof_rep", "hof_badge", "🌟", style="duotone", hierarchy="rank"),
        _rz("hof_xp", "hof_badge", "⭐", style="duotone", hierarchy="rank"),
        # ============ WHOAMI RARITIES (6) ============
        _rz("whoami_common", "whoami", "⚪", style="duotone", hierarchy="rarity"),
        _rz("whoami_uncommon", "whoami", "🟢", style="duotone", hierarchy="rarity"),
        _rz("whoami_rare", "whoami", "🔵", style="duotone", hierarchy="rarity"),
        _rz("whoami_epic", "whoami", "🟣", style="duotone", hierarchy="rarity"),
        _rz("whoami_legendary", "whoami", "🟠", style="duotone", hierarchy="rarity"),
        _rz("whoami_mythic", "whoami", "🔴", style="duotone", hierarchy="rarity"),
        # ============ SHOP RARITIES (4) ============
        _rz("shop_basic", "shop_rarity", "📦", style="duotone", hierarchy="rarity"),
        _rz("shop_premium", "shop_rarity", "⭐", style="duotone", hierarchy="rarity"),
        _rz("shop_elite", "shop_rarity", "💠", style="duotone", hierarchy="rarity"),
        _rz("shop_special", "shop_rarity", "✨", style="duotone", hierarchy="rarity"),
        # ============ FREE FIRE RANKS (10) ============
        _rz("rank_bronze", "rank", "🥉", style="duotone", hierarchy="rank"),
        _rz("rank_silver", "rank", "🥈", style="duotone", hierarchy="rank"),
        _rz("rank_gold", "rank", "🥇", style="duotone", hierarchy="rank"),
        _rz("rank_platinum", "rank", "💠", style="duotone", hierarchy="rank"),
        _rz("rank_diamond", "rank", "💎", style="duotone", hierarchy="rank"),
        _rz("rank_heroic", "rank", "🔱", style="duotone", hierarchy="rank"),
        _rz("rank_elite_heroic", "rank", "🌪️", style="duotone", hierarchy="rank"),
        _rz("rank_master", "rank", "🎯", style="duotone", hierarchy="rank"),
        _rz("rank_elite_master", "rank", "👑", style="duotone", hierarchy="rank"),
        _rz("rank_grandmaster", "rank", "🏆", style="duotone", hierarchy="rank"),
        # ============ ANIMATED (4) ============
        _rz("confetti", "animated", "🎊", animated=True, style="matte", decorative=True),
        _rz("anim_mythic", "animated", "🌠", animated=True, style="matte", decorative=True),
        _rz("anim_wedding", "animated", "💒", animated=True, style="matte", decorative=True),
        _rz("anim_case", "animated", "🎁", animated=True, style="matte"),
    )
}

# ---------------------------------------------------------------------------
# Compatibility map: retired 104-key catalog -> canonical 77-key catalog.
#
# Retired keys (and their old aliases) remain resolvable so existing UI
# consumers keep working without code changes. Compat entries are NOT
# canonical registry members — they only redirect resolution to the
# semantically closest canonical spec (env overrides, fallbacks and
# custom-emoji lookup all use the canonical key/spec).
# ---------------------------------------------------------------------------
_RZ_COMPAT: dict[str, str] = {
    # --- decorative (9 -> identity/social reuse) ---
    "cloud": "sparkle",
    "clover": "flower",
    "balloon": "confetti",
    "party": "confetti",
    # --- social retired aliases ---
    "online": "friends",
    # --- gaming retired ---
    "kill": "match",
    "dice": "bet",
    "slots": "bet",
    "target": "match",
    "controller": "blackjack",
    "game": "blackjack",
    # --- economy retired ---
    "gem": "coin",
    "chest": "case",
    "money": "coin",
    "case_basic": "case",
    "case_premium": "case",
    "case_elite": "case",
    "pet": "item",
    # --- system retired ---
    "eye": "search",
    "pin": "info",
    "question": "info",
    "link": "info",
    "filter": "search",
    "loading": "time",
    "dropdown": "settings",
    # --- navigation retired (were spec aliases) ---
    "back": "info",
    "forward": "info",
    "refresh": "settings",
    "arrow_left": "info",
    "arrow_right": "info",
    # --- misc legacy aliases of old specs ---
    "tournament": "trophy",
    "sword": "match",
    "team": "friends",
    "partners": "friends",
    "squad": "group",
    "room": "info",
    "winner": "crown",
    "skull": "match",
    "success": "check",
    "error": "cross",
    "warning": "warn",
    "clock": "time",
    "fire": "streak",
    "ice": "shield",
    "comment": "chat",
    "announce": "bell",
    "megaphone": "bell",
    "dm": "invite",
    "a_sparkle": "sparkle",
    "a_star": "star",
    "favorite": "heart",
    "stats": "achievement",
    "damage": "match",
    "freefire": "trophy",
    "moderation": "shield",
    "security": "lock",
    "block": "lock",
    "inventory": "item",
    "arcade": "blackjack",
    "boost": "trend_up",
    "home": "profile",
    "music": "chat",
    "streams": "screenshot",
    "support": "info",
    "rules": "info",
    # --- retired animated (6 -> 4 canonical) ---
    "fireworks": "confetti",
    "rocket": "sparkle",
    "tada": "confetti",
    "disco": "confetti",
    "jackpot": "coin",
    # --- retired collection badges (24) -> achievement ---
    "badge_duelist": "achievement",
    "badge_hunter": "achievement",
    "badge_streak": "achievement",
    "badge_marathon": "achievement",
    "badge_night_owl": "achievement",
    "badge_early_bird": "achievement",
    "badge_socialite": "achievement",
    "badge_economist": "achievement",
    "badge_sniper": "achievement",
    "badge_speedster": "achievement",
    "badge_perfectionist": "achievement",
    "badge_explorer": "achievement",
    "badge_veteran": "achievement",
    "badge_spring": "flower",
    "badge_summer": "star",
    "badge_autumn": "flower",
    "badge_winter": "moon",
    "badge_anniversary": "cake",
    "badge_beta": "sparkle",
    "badge_founder": "crown",
    "badge_streamer": "chat",
    "badge_mvp": "podium_gold",
    "badge_legend": "achievement",
    "badge_collector": "item",
}

_RZ_BY_NAME = {spec.discord_name: spec for spec in RZ_EMOJI_SPECS.values()}
_RZ_ALIASES: dict[str, str] = {}
for _spec in RZ_EMOJI_SPECS.values():
    for _alias in (_spec.key, _spec.discord_name, *_spec.aliases):
        _RZ_ALIASES[_alias] = _spec.key
# Compatibility redirects for retired catalog keys — never override
# canonical keys/aliases.
for _old, _new in _RZ_COMPAT.items():
    if _old not in _RZ_ALIASES and _new in RZ_EMOJI_SPECS:
        _RZ_ALIASES[_old] = _new


def _validate_rz_registry(
    specs: dict[str, EmojiSpec] | None = None,
) -> None:
    """Fail-fast проверка целостности каталога при импорте.

    Ловит edge-case'ы, которые иначе молча ломают разрешение:
    дубли discord_name и любые коллизии имён — каждый alias,
    key и discord_name может принадлежать только одной
    спецификации. Fallback-строки могут повторяться
    (unicode-fallback'и), это допустимо.
    """
    if specs is None:
        specs = RZ_EMOJI_SPECS
    owner: dict[str, str] = {}
    for spec in specs.values():
        if not spec.key or spec.discord_name != f"rz_{spec.key}":
            raise ValueError(f"invalid rz spec key/name: {spec!r}")
        names = (spec.key, spec.discord_name, *spec.aliases)
        for name in names:
            prev = owner.get(name)
            if prev is not None and prev != spec.key:
                raise ValueError(
                    f"emoji name {name!r} claimed by both "
                    f"rz_{prev} and rz_{spec.key}"
                )
            owner[name] = spec.key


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
    """Профиль emoji-настроек.

    ``production``/``staging`` включают profile-specific
    ``RZ3_EMOJI_<PROFILE>_*`` переменные. Пустое или неизвестное
    значение → ``generic``: применяются только generic
    ``RZ3_EMOJI_*`` overrides и ``rz_*`` записи EMOJI_IDS, без
    автоматического выбора production.
    """
    raw = os.getenv("RZ3_EMOJI_PROFILE", "").strip().lower()
    if raw in {"production", "prod"}:
        return "production"
    if raw == "staging":
        return "staging"
    if raw:
        logger.warning(
            "Invalid RZ3_EMOJI_PROFILE=%r; using generic emoji overrides",
            raw,
        )
    return "generic"


def _valid_name(name: str, *, require_rz: bool) -> bool:
    if not _NAME_RE.fullmatch(name):
        return False
    return not require_rz or name.startswith("rz_")


_DISCORD_SNOWFLAKE_MAX = (1 << 63) - 1


def _valid_id(emoji_id: str) -> bool:
    if not emoji_id.isdigit() or not 15 <= len(emoji_id) <= 19:
        return False
    return int(emoji_id) <= _DISCORD_SNOWFLAKE_MAX


def _parse_anim_flag(raw: str) -> bool | None:
    value = raw.strip().lower()
    if value in _ANIM_TRUE:
        return True
    if value in {"", "0", "false", "no", "static", "none"}:
        return False
    return None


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
            if left.isdigit():
                flag = _parse_anim_flag(right)
                if flag is None and not right.isdigit():
                    logger.warning("Invalid emoji value %r from %s", value, source)
                    return None
                if flag is not None:
                    emoji_id, animated = left, flag
                elif right.isdigit():
                    # name:id, где name пустой быть не может —
                    # трактуем как id:static только если left не id.
                    logger.warning("Invalid emoji value %r from %s", value, source)
                    return None
            elif right.isdigit():
                name, emoji_id = left, right
            else:
                logger.warning("Invalid emoji value %r from %s", value, source)
                return None
        elif len(parts) == 3:
            name, emoji_id, flag_raw = parts
            flag = _parse_anim_flag(flag_raw)
            if flag is None:
                logger.warning("Invalid emoji value %r from %s", value, source)
                return None
            animated = flag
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


def _guild_has_emoji(
    guild: Any,
    discord_name: str,
    emoji_id: int,
    *,
    animated: bool = False,
) -> bool:
    """Проверить доступность custom emoji по кэшу ``guild.emojis``.

    Если guild/кэш недоступны — не блокируем custom emoji (Discord
    может быть ещё не готов). Если кэш известен, требуем точное
    совпадение ID; имя и animated-флаг проверяем, когда они известны.
    Совпадение только по имени при другом ID считается отсутствием.
    """
    if guild is None:
        return True
    emojis = getattr(guild, "emojis", None)
    if emojis is None:
        return True
    try:
        if hasattr(emojis, "values"):
            items = list(emojis.values())
        else:
            items = list(emojis)
    except Exception:  # noqa: BLE001 — не ломать рендер из-за кэша
        return True
    for emoji in items:
        raw_id = getattr(emoji, "id", None)
        try:
            emoji_obj_id = int(raw_id or 0)
        except (TypeError, ValueError):
            emoji_obj_id = -1
        if emoji_obj_id != int(emoji_id):
            continue
        name = getattr(emoji, "name", None)
        if name is not None and name != discord_name:
            continue
        anim = getattr(emoji, "animated", None)
        if anim is not None and bool(anim) != bool(animated):
            continue
        return True
    return False


def _custom_or_fallback(
    parsed: ParsedEmoji | None,
    *,
    guild: Any,
    fallback: str | None,
    source: str,
    trusted: bool = False,
) -> EmojiResolution:
    # trusted=True — application-owned emoji (S21 P1.1): они не
    # обязаны присутствовать в guild.emojis, guild-check
    # пропускаем. Explicit overrides (env/EMOJI_IDS) по-прежнему
    # проходят guild-check как раньше.
    if parsed is not None and (
        trusted or _guild_has_emoji(
            guild, parsed.name, parsed.emoji_id,
            animated=parsed.animated,
        )
    ):
        return _resolution_custom(parsed, source=source)
    if parsed is not None:
        source = "guild_missing"
    return _resolution_text(fallback, source=source)


def _app_emoji_parsed(spec: EmojiSpec) -> ParsedEmoji | None:
    """Application Emoji cache lookup по точному Discord-имени.

    Возвращает None при miss/не загруженном провайдере —
    безопасный fallback, никаких HTTP на render-path."""
    try:
        from services.app_emoji_provider import get as _app_get
        emoji = _app_get(spec.discord_name)
    except Exception:  # noqa: BLE001 — провайдер опционален
        return None
    if emoji is None:
        return None
    try:
        eid = int(getattr(emoji, "id", 0) or 0)
        name = str(getattr(emoji, "name", "") or "")
    except (TypeError, ValueError):
        return None
    if not eid or name != spec.discord_name:
        return None
    return ParsedEmoji(
        name=name,
        emoji_id=eid,
        animated=bool(getattr(emoji, "animated", False)),
    )


def _rz_custom(spec: EmojiSpec) -> tuple[ParsedEmoji | None, str]:
    """Custom ID для rz-spec: profile env -> generic env -> rz_* EMOJI_IDS.

    ``EMOJI_IDS`` читается только по Discord-имени ``rz_*``: legacy
    ключи вроде ``coin`` не должны случайно подменять ``rz_coin``.
    """
    profile = _emoji_profile()
    vars_to_try: list[str] = []
    if profile in {"production", "staging"}:
        vars_to_try.append(
            f"RZ3_EMOJI_{profile.upper()}_{spec.key.upper()}"
        )
    vars_to_try.append(f"RZ3_EMOJI_{spec.key.upper()}")
    for var in vars_to_try:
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

    raw = EMOJI_IDS.get(spec.discord_name)
    if raw:
        parsed = _parse_custom_value(
            raw,
            default_name=spec.discord_name,
            require_rz=True,
            source=f"EMOJI_IDS[{spec.discord_name}]",
        )
        if parsed is not None:
            return parsed, f"emoji_ids:{spec.discord_name}"

    # S21 P1.1: application-owned emoji по точному canonical
    # имени — после explicit overrides, до unicode fallback.
    app = _app_emoji_parsed(spec)
    if app is not None:
        return app, "app_emoji"
    return None, "fallback"


def _legacy_em_text(name: str) -> str:
    """Прежняя семантика ``em()`` для legacy-ключей.

    Порядок сохранён: EMOJI_IDS -> DECORATIVE_EMOJI_KEYS ->
    config.get_emoji (EMOJI_* env, ranks/icons/games) -> FALLBACKS.
    Регистр ключа не меняется: rank-ключи вида ``Gold`` регистрозависимы.
    """
    raw = EMOJI_IDS.get(name, "")
    if raw:
        emoji_name, sep, emoji_id = raw.partition(":")
        if not sep:
            emoji_name, emoji_id = name, raw
        if emoji_id:
            return f"<:{emoji_name}:{emoji_id}>"
    try:
        from config import DECORATIVE_EMOJI_KEYS, get_emoji

        if name in DECORATIVE_EMOJI_KEYS:
            return ""
        result = get_emoji(name)
        if result and result != name:
            return result
    except Exception:  # config optional in tests/tools
        logger.debug("config emoji lookup failed for %r", name, exc_info=True)
    return FALLBACKS.get(name, name)


def _legacy_resolution(name: str) -> EmojiResolution:
    text = _legacy_em_text(name)
    parsed: ParsedEmoji | None = None
    if text.startswith("<"):
        tag = _FULL_TAG_RE.fullmatch(text.strip())
        if tag and _valid_id(tag.group("id")):
            parsed = ParsedEmoji(
                name=tag.group("name"),
                emoji_id=int(tag.group("id")),
                animated=bool(tag.group("anim")),
            )
    if parsed is not None:
        return EmojiResolution(
            text=text,
            custom=True,
            discord_name=parsed.name,
            emoji_id=parsed.emoji_id,
            animated=parsed.animated,
            source="legacy",
            fallback_used=False,
        )
    return _resolution_text(text, source="legacy", fallback_used=False)


def resolve_rz_emoji(name: str, *, guild: Any = None) -> EmojiResolution:
    """Разрешить ключ/alias/``rz_*`` через Social 5.0 registry.

    Порядок: ``RZ3_EMOJI_<PROFILE>_*`` -> ``RZ3_EMOJI_*`` ->
    ``EMOJI_IDS['rz_*']`` -> ``EmojiSpec.fallback``. ``guild`` —
    опциональная проверка доступности custom emoji по кэшу.
    """
    requested = str(name or "").strip().lower()
    if not requested:
        return _resolution_text("", source="empty")
    spec = _spec_for(requested)
    if spec is None:
        return _resolution_text("", source="unknown_rz")
    parsed, source = _rz_custom(spec)
    return _custom_or_fallback(
        parsed,
        guild=guild,
        fallback=spec.fallback,
        source=source,
        trusted=(source == "app_emoji"),
    )


def resolve_legacy_emoji(name: str) -> EmojiResolution:
    """Разрешить legacy-ключ по прежним правилам ``em()``."""
    return _legacy_resolution(str(name or ""))


def resolve_emoji(name: str, *, guild: Any = None) -> EmojiResolution:
    """Диспетчер для component helpers.

    ``rz_*``/aliases реестра → ``resolve_rz_emoji``; остальные ключи →
    ``resolve_legacy_emoji``. Для текста используйте ``em()``/
    ``rz_em()``: ``em()`` сохраняет legacy-семантику и не применяет
    aliases к старым ключам.
    """
    raw = str(name or "").strip()
    lowered = raw.lower()
    if lowered.startswith("rz_") or _spec_for(lowered) is not None:
        return resolve_rz_emoji(raw, guild=guild)
    return resolve_legacy_emoji(raw)


def rz_em(name: str, *, guild: Any = None) -> str:
    """Текстовый emoji из Social 5.0 ``rz_*`` registry."""
    return resolve_rz_emoji(name, guild=guild).text


def em(name: str, *, guild: Any = None) -> str:
    """Получить строку эмодзи для legacy-ключей.

    Сохраняет прежнее поведение: ``EMOJI_IDS`` ->
    ``DECORATIVE_EMOJI_KEYS`` -> ``config.get_emoji`` -> ``FALLBACKS``.
    Имена с префиксом ``rz_`` делегируются в новый registry.
    """
    requested = str(name or "")
    if requested.strip().lower().startswith("rz_"):
        return resolve_rz_emoji(requested, guild=guild).text
    return _legacy_em_text(requested)


_EMOJI_RANGES = (
    (0x1F000, 0x1FAFF),  # most pictographs
    (0x2600, 0x27BF),    # misc symbols + dingbats
    (0x2300, 0x23FF),    # misc technical (⌚ etc.)
    (0x25A0, 0x25FF),    # geometric shapes used as emoji (◀️ ▶️)
    (0x2B00, 0x2BFF),    # stars/arrows used as emoji
    (0x2139, 0x2139),    # ℹ
    (0x203C, 0x203C),    # ‼
    (0x2049, 0x2049),    # ⁉
    (0x3030, 0x3030),    # 〰
    (0x3297, 0x3299),    # ㊗ ㊙
)
_EMOJI_ALLOWED_EXTRA = {0x200D, 0xFE0F, 0x20E3}


def _looks_like_unicode_emoji(text: str) -> bool:
    """Строгая проверка unicode emoji для component emoji.

    Произвольный Unicode-текст/стрелки без emoji-блоков не считаются
    emoji; keycap-последовательности допускают ASCII-цифры/#/*.
    """
    value = str(text or "").strip()
    if not value:
        return False
    if value.startswith("<"):
        return bool(_FULL_TAG_RE.fullmatch(value))
    has_keycap = "\u20e3" in value
    saw_emoji = False
    for ch in value:
        code = ord(ch)
        if code in _EMOJI_ALLOWED_EXTRA:
            continue
        if ch in "0123456789#*" and has_keycap:
            continue
        if any(start <= code <= end for start, end in _EMOJI_RANGES):
            saw_emoji = True
            continue
        return False
    return saw_emoji or has_keycap


def _partial_emoji(parsed: ParsedEmoji) -> Any | None:
    try:
        import discord

        return discord.PartialEmoji(
            name=parsed.name,
            id=parsed.emoji_id,
            animated=parsed.animated,
        )
    except Exception:  # noqa: BLE001 — без discord в exotic env
        return None


def emoji_component(name: str, *, guild: Any = None) -> Any | None:
    """Emoji для Button/SelectOption.

    Принимает ``rz_*``/aliases registry, unicode emoji и полный
    ``<:name:id>``/``<a:name:id>`` tag. Произвольный текст и legacy
    декоративные ключи без emoji → ``None``. Custom emoji возвращается
    как ``discord.PartialEmoji``; unicode fallback — строкой.
    """
    text = str(name or "").strip()
    if not text:
        return None

    tag = _FULL_TAG_RE.fullmatch(text)
    if tag and _valid_id(tag.group("id")) and _valid_name(
        tag.group("name"), require_rz=False
    ):
        parsed = ParsedEmoji(
            name=tag.group("name"),
            emoji_id=int(tag.group("id")),
            animated=bool(tag.group("anim")),
        )
        if guild is None or _guild_has_emoji(
            guild, parsed.name, parsed.emoji_id, animated=parsed.animated
        ):
            return _partial_emoji(parsed)
        return None

    if _looks_like_unicode_emoji(text):
        return text

    res = resolve_emoji(text, guild=guild)
    if res.custom and res.discord_name and res.emoji_id:
        return _partial_emoji(
            ParsedEmoji(
                name=res.discord_name,
                emoji_id=res.emoji_id,
                animated=res.animated,
            )
        )
    if res.text and _looks_like_unicode_emoji(res.text):
        return res.text
    if res.fallback and _looks_like_unicode_emoji(res.fallback):
        return res.fallback
    return None
